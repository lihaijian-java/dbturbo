"""UTF-8 MySQL logical dumps. Validate all statements before sending any SQL."""
from dataclasses import dataclass, field
from hashlib import sha256, file_digest
from struct import Struct
import base64
import json
import os
from pathlib import Path
from functools import lru_cache
import mmap
import re
import zlib

import stage_progress


class Stop(Exception):
    """Safe to display. Never include row literals, SQL fragments or passwords."""


def require(condition, message):
    if not condition:
        raise Stop(message)


class ReadMap:
    """Reopen read-only mappings regularly to release previously scanned pages."""
    def __init__(self, stream, size, checkpoint=None):
        self.stream = stream
        self.size = size
        self.timestamp = os.fstat(stream.fileno()).st_mtime_ns
        self.mm = None
        self.until = 0
        digest = sha256()
        while chunk := stream.read(4*1024*1024):
            if checkpoint:
                checkpoint()
            digest.update(chunk)
        self.digest = digest.hexdigest()

    def check(self):
        st = os.fstat(self.stream.fileno())
        require(st.st_size == self.size and st.st_mtime_ns == self.timestamp,
                "Backup changed during analysis")

    def view(self, pos):
        if pos >= self.until:
            self.check()
            if self.mm is not None:
                self.mm.close()
            self.mm = mmap.mmap(self.stream.fileno(), 0, access=mmap.ACCESS_READ)
            self.until = pos + 64*1024*1024
        return self.mm

    def __enter__(self):
        return self

    def __exit__(self,kind,exc,tb):
        if self.mm is not None:
            self.mm.close()
        if kind is None:
            self.check()


class StreamScanner:
    """Single-pass buffered file scanner that hashes and yields slices with low fixed memory."""
    def __init__(self, stream, size, checkpoint=None, chunk_size=8*1024*1024):
        self.stream = stream
        self.size = size
        self.timestamp = os.fstat(stream.fileno()).st_mtime_ns
        self.checkpoint = checkpoint
        self.chunk_size = chunk_size
        self._digest = sha256()
        self.buf = bytearray()
        self.base = 0
        self.eof = False
        self.next_report = 512 * 1024 if stage_progress.observing() else size + 1
        stage_progress.report("scan", 0, size)

    def check(self):
        st = os.fstat(self.stream.fileno())
        require(st.st_size == self.size and st.st_mtime_ns == self.timestamp,
                "Backup changed during analysis")

    def fill(self, min_avail=1024*1024, keep_from=0):
        if keep_from > 0:
            del self.buf[:keep_from]
            self.base += keep_from
        while not self.eof and len(self.buf) < min_avail:
            if self.checkpoint:
                self.checkpoint()
            chunk = self.stream.read(self.chunk_size)
            if not chunk:
                self.eof = True
                break
            self._digest.update(chunk)
            self.buf.extend(chunk)
        return self.buf

    def finish(self):
        while not self.eof:
            if self.checkpoint:
                self.checkpoint()
            chunk = self.stream.read(self.chunk_size)
            if not chunk:
                self.eof = True
                break
            self._digest.update(chunk)
        self.check()
        stage_progress.report("scan", self.size, self.size)
        return self._digest.hexdigest()


def review_digest(stream):
    if not stage_progress.observing():
        return file_digest(stream, "sha256").hexdigest()
    total = os.fstat(stream.fileno()).st_size
    stage_progress.report("fingerprint", 0, total)
    digest = sha256()
    block = bytearray(1024 * 1024)
    view = memoryview(block)
    offset = 0
    while size := stream.readinto(block):
        digest.update(view[:size])
        offset += size
        stage_progress.report("fingerprint", offset, total)
    require(offset == total, "Backup changed during analysis")
    return digest.hexdigest()


def _read_private_index(args, index, path):
    with path.open('rb') as stream:
        digest = review_digest(stream)
    stage_progress.report("index_load")
    if args.engine == 'oceanbase-mysql':
        return Dump.load_cached(index, path, digest, args.source_db, args.database, private=True)
    from logical import Logical
    return Logical.load_cached(index, path, digest, args.engine, args.source_db, args.data_only, private=True)


def _reviewed(args, path, factory):
    # Separate GUI actions have separate address spaces. Only the optional
    # per-window index is disposable. Persistent resume mismatches stay fatal.
    index, save = stage_progress.review_index()
    if (index is None or not getattr(args, 'private', False) or
            getattr(args, 'command', None) not in ('plan', 'preflight') or path.stat().st_size < 8*1024**2):
        return factory()
    if index.is_file() and index.resolve() == index:
        try:
            hit = _read_private_index(args, index, path)
        except stage_progress.Cancelled:
            raise
        except Exception:
            # Corrupt, incompatible or stale cache. Re-parse this file from
            # scratch and show the full resulting plan before requesting consent.
            hit = None
        if hit is not None:
            stage_progress.report('index_hit', hit.size, hit.size)
            return hit
    result = factory()
    if save and (args.engine == 'oceanbase-mysql' or
                 sum(len(t.pieces) for t in result.tables.values()) <= 50000):
        stage_progress.report('index_save')
        try:
            if index.resolve() == index:
                result.save_cached(index, private=True)
        except stage_progress.Cancelled:
            raise
        except Exception:
            # The review index is not a checkpoint. An unwritable cache must
            # not prevent a fresh validation.
            pass
    return result


def parsed_backup(args, factory):
    """Reuse this worker's validated statement index only after checking the entire file again."""
    cache = getattr(args,'parsed_cache',None)
    path = Path(args.backup).resolve(strict=True)
    key = (path,args.engine,args.database,args.source_db,args.data_only)
    if cache is not None and key in cache:
        with path.open('rb') as stream:
            require(review_digest(stream)==cache[key].digest, 'Reviewed backup changed')
        return cache[key]
    # Fast resume/verify: load sealed statement index from job_dir after full-file SHA-256 verification.
    job_dir = getattr(args, 'job_dir', None)
    if job_dir and getattr(args, 'command', None) in ('resume', 'verify'):
        idx_path = Path(job_dir).resolve() / 'dump-index.bin'
        if idx_path.is_file():
            try:
                with path.open('rb') as stream:
                    actual_sha = review_digest(stream)
                if args.engine == 'oceanbase-mysql':
                    cached = Dump.load_cached(idx_path, path, actual_sha, args.source_db, args.database,
                                              private=getattr(args, 'private', False))
                else:
                    from logical import Logical
                    cached = Logical.load_cached(idx_path, path, actual_sha, args.engine,
                                                 args.source_db, args.data_only,
                                                 private=getattr(args, 'private', False))
                if cached is not None:
                    if cache is not None:
                        cache[key] = cached
                    return cached
            except (Stop, stage_progress.Cancelled):
                raise
            except Exception:
                pass
    result = _reviewed(args, path, factory)
    if cache is not None:
        cache[key] = result
    return result


def ident(name):
    require(re.fullmatch(r'[\w$-]{1,64}', name, re.UNICODE), 'Unsupported identifier')
    return '`' + name + '`'


def label(raw):
    name = raw.strip(b'`').decode('utf-8')
    ident(name)
    return name


ID = rb'(?:`[^`\r\n]++`|[A-Za-z_$][A-Za-z0-9_$]*)'
QUAL = rb'(?:(?P<schema>' + ID + rb')\s*\.\s*)?(?P<name>' + ID + rb')'
CREATE = re.compile(rb'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?' + QUAL + rb'\s*(?=\()', re.I)
INSERT = re.compile(rb'INSERT\s+INTO\s+' + QUAL +
                    rb'\s*(?:\((?P<cols>\s*' + ID + rb'(?:\s*,\s*' + ID + rb')*\s*)\))?\s*VALUES\s*', re.I)
VIEW = re.compile(rb'CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+' + QUAL + rb'\s+AS\s+', re.I)
DROP = re.compile(rb'DROP\s+(?:TABLE|VIEW)\s+(?:IF\s+EXISTS\s+)?'+QUAL+rb'\s*;', re.I)
USE = re.compile(rb'USE\s+('+ID+rb')\s*;', re.I)
QUOTED = rb"""'(?:[^'\\]++|\\.|'')*+'"""
DQ = rb'''"(?:[^"\\]++|\\.|"")*+"'''
STRINGS = re.compile(QUOTED + b'|' + DQ, re.S)
# Quoted semicolons, doubled quotes, MySQL comments. Reject active comments inside SQL.
END = re.compile(rb'''(?:[^'"`;\x00]++|''' + QUOTED + b'|' + DQ + rb'''|`[^`]++`)*+;''', re.S)
HEADER = re.compile(rb'''(?:\s++|--[ \t][^\n]*+|#[^\n]*+|/\*(?![!+])(?:(?!\*/).)*\*/)+''', re.S)
ATOM = (rb"(?:" + QUOTED +
        rb"|(?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|NULL|[+-](?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|"
        rb"0[xX][0-9a-fA-F]+|[xXbB]'[0-9a-fA-F]*'|" + DQ + b')')
SIMPLE_ATOM = (rb"(?:'(?:[^']++|'')*+'|(?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|NULL|"
               rb"[+-](?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|0[xX][0-9a-fA-F]+|[xXbB]'[0-9a-fA-F]*')")
PLAIN_ATOM = (rb"(?:'[^']*+'|(?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|NULL|"
              rb"[+-](?:\d++(?:\.\d*+)?|\.\d++)(?:[eE][+-]?\d++)?|0[xX][0-9a-fA-F]+|[xXbB]'[0-9a-fA-F]*')")
ROW = re.compile(rb'\(\s*'+ATOM+rb'(?:\s*,\s*'+ATOM+rb')*+\s*\)\s*([,;])\s*',re.I|re.S)
@lru_cache(maxsize=256)
def row_pattern(width):
    require(0<width<=4096, 'Unsupported column count')
    return re.compile(rb'\(\s*'+ATOM+rb'(?:\s*,\s*'+ATOM+rb'){'+str(width-1).encode()+rb'}\s*\)\s*([,;])\s*',re.I|re.S)

@lru_cache(maxsize=256)
def simple_row_matchers(width, plain=False):
    require(0<width<=4096, 'Unsupported column count')
    atom = PLAIN_ATOM if plain else SIMPLE_ATOM
    one = rb'\(\s*'+atom+rb'(?:\s*,\s*'+atom+rb'){'+str(width-1).encode()+rb'}\s*\)'
    m1 = re.compile(one+rb'\s*([,;])\s*',re.I).match
    m20 = re.compile(rb'(?:'+one+rb'\s*,\s*){19}'+one+rb'\s*([,;])\s*',re.I).match
    return m20, m1

@lru_cache(maxsize=128)
def compact_matchers(width):
    """Common literal-only INSERT shape. Unsupported shapes use the general parser."""
    require(0<width<=4096, 'Unsupported column count')
    value=rb"(?:-?[0-9]++(?:\.[0-9]++)?|NULL|'(?:[^'\\\x00]++|'')*+')"
    row=rb'\('+value+rb'(?:, ?'+value+rb'){'+str(width-1).encode()+rb'}\)'
    one=re.compile(row+rb'([,;])').match
    many=re.compile(rb'(?:'+row+rb', ?){19}'+row+rb'([,;])').match
    return many,one


def compact_span(buf,start,limit,width,prefer_single=False):
    # Locate the real terminator and count complete rows in the same pass.
    # Never use the first ';' as a boundary: a quoted field can contain it.
    group,one=compact_matchers(width)
    # Adjacent single-row INSERTs usually have the same shape. A comma
    # still requires the complete validation below, including the terminator.
    if prefer_single:
        first=one(buf,start,limit)
        if not first:
            return None
        if first[1]==b';':
            return first.end(),1
    count=0
    while start<limit:
        hit=group(buf,start,limit) if group and limit-start>=80 else None
        if hit:
            count+=20
        else:
            # No complete group fits here. Match the remaining rows once
            # each instead of retrying the whole group at every suffix.
            group=None
            hit=one(buf,start,limit)
            if not hit:
                return None
            count+=1
        start=hit.end()
        if hit[1]==b';':
            return start,count
        if start<limit and buf[start]==32:
            start+=1
    return None


TOK = re.compile(ATOM,re.I|re.S)
META = re.compile(rb'(?i)(?:SET\s+(?:NAMES\s+(?:utf8(?:mb[34])?)(?:\s+COLLATE\s+[\w]+)?|(?:SESSION\s+)?(?:foreign_key_checks|unique_checks|autocommit)\s*=\s*[01])|BEGIN|START\s+TRANSACTION|COMMIT|UNLOCK\s+TABLES|LOCK\s+TABLES\s+[^;]+?\s+WRITE)\s*;')
SCHEMA_HEADER = re.compile(rb'(?im)^(?:--\s*(?:Database export|Database|Source Schema|Source Database)\s*:\s*|--\s*Current Database:\s*)`?([\w$-]+)`?\s*$')
MAX_STMT = 128*1024*1024
_STR_TOKEN = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"|`[^`]*`|[(),]", re.S)
_SEC_INDEX = re.compile(r'^(?:UNIQUE\s+)?(?:KEY|INDEX)\b', re.I)


def validate_insert_rows(sql, start, width, simple=False):
    n = len(sql)
    i = start
    count = 0
    if simple:
        m20, m1 = simple_row_matchers(width, b"''" not in sql)
        while i < n:
            if n - i > 400:
                r = m20(sql, i)
                if r is not None:
                    i = r.end()
                    count += 20
                    if r[1] == b';':
                        require(i == n, 'Unsupported INSERT suffix')
                        return count
                    continue
            r = m1(sql, i)
            require(r is not None, 'Expected literal VALUES tuples')
            i = r.end()
            count += 1
            if r[1] == b';':
                require(i == n, 'Unsupported INSERT suffix')
                return count
        raise Stop('Unsupported INSERT suffix')
    match_row = row_pattern(width).match
    row = None
    while i < n:
        row = match_row(sql, i)
        require(row is not None, 'Expected literal VALUES tuples')
        i = row.end()
        count += 1
        if row[1] == b';':
            break
    require(count > 0 and i == n and row is not None and row[1] == b';', 'Unsupported INSERT suffix')
    return count


def split_secondary_indexes(body):
    """Split standalone KEY / UNIQUE KEY clauses from a validated CREATE TABLE body."""
    if not body.startswith('('):
        return None, ()
    items = []
    depth = 0
    start = 1
    suffix = ''
    for m in _STR_TOKEN.finditer(body):
        tok = m[0]
        if tok == '(':
            depth += 1
        elif tok == ')':
            depth -= 1
            if depth == 0:
                items.append(body[start:m.start()].strip())
                suffix = body[m.end():]
                break
        elif tok == ',' and depth == 1:
            items.append(body[start:m.start()].strip())
            start = m.end()
    if depth != 0 or not items:
        return None, ()
    base = []
    indexes = []
    for item in items:
        if _SEC_INDEX.match(item):
            indexes.append(item)
        else:
            base.append(item)
    if not indexes or not base:
        return None, ()
    return '(\n  ' + ',\n  '.join(base) + '\n)' + suffix, tuple(indexes)


def statements(data, window=None):
    """Offsets refer to the original bytes. Never execute input as a client script."""
    pos = 3 if data[:3] == b'\xef\xbb\xbf' else 0
    while pos < len(data):
        if window:data=window.view(pos)
        space = HEADER.match(data,pos)
        if space:
            pos = space.end()
        if pos >= len(data):
            break
        if data[pos:pos+1] == b';':
            pos += 1
            continue
        end = data.find(b';',pos,min(len(data),pos+MAX_STMT))
        require(end>=0,f'Offset {pos}: missing terminator or oversized statement')
        # Most exports end each INSERT with a single semicolon. For a possible
        # in-string delimiter use the lexical scanner instead of splitting blindly.
        if data[pos:pos+6].upper()==b'INSERT' and data[end-1:end]==b')':
            candidate = data[pos:end+1]
            if b'\\' not in candidate and b'"' not in candidate and candidate.count(b"'")%2==0:
                yield pos,candidate
                pos=end+1
                continue
        m=END.match(data,pos,min(len(data),pos+MAX_STMT))
        require(m is not None,f'Offset {pos}: unterminated or unsupported SQL')
        yield pos,data[pos:m.end()]
        pos=m.end()


def ddl_parts(body):
    """Split CREATE body at top-level commas after masking string defaults / comments."""
    clean=STRINGS.sub(b"''",body)
    clean=re.sub(rb'`([^`]+)`',lambda m: ident(label(m[1])).encode(),clean)
    require(not any(x in clean for x in (b'/*',b'*/',b'#',b'--',b';',b'\\',b'@')),
            'Unsupported DDL syntax')
    no_ids=re.sub(rb'`[^`]*`',b'col',clean)
    require(not re.search(rb'(?i)\b(SELECT|LIKE|REFERENCES|FOREIGN|TABLESPACE|DATA\s+DIRECTORY|INDEX\s+DIRECTORY|ENCRYPTION|OUTFILE|LOAD|GENERATED|TRIGGER|PROCEDURE|CONNECTION|ENGINE_ATTRIBUTE|UNION|PARTITION|AS\s*\()\b', no_ids),
            'Unsupported dependency, generated expression or table option')
    parts=[]
    depth=0
    start=1
    for match in re.finditer(rb'[(),]',clean):
        sym=match[0]
        if sym==b'(':
            depth+=1
        elif sym==b')':
            depth-=1
            if not depth:
                parts.append(clean[start:match.start()].strip())
                suffix=clean[match.end():]
                require(not re.search(rb'(?i)\b(?:PARTITION|AS|CONNECTION|UNION|DIRECTORY)\b',suffix),
                        'Unsupported table option')
                break
        elif depth==1:
            parts.append(clean[start:match.start()].strip())
            start=match.end()
    require(depth==0 and parts,'Unbalanced CREATE body')
    columns=[]
    for item in parts:
        if re.match(rb'(?i)^(?:(?:PRIMARY|UNIQUE|FULLTEXT|SPATIAL)\s+)?(?:KEY|INDEX)\b|^UNIQUE\s*\(',item):
            continue
        m=re.match(rb'('+ID+rb')\s+\w+',item)
        require(m is not None and not re.match(rb'(?i)(CONSTRAINT|CHECK|FOREIGN)\b',item),'Unsupported table constraint')
        columns.append(label(m[1]))
    require(columns and len({n.lower() for n in columns})==len(columns),'Invalid columns')
    return tuple(columns)


@dataclass(slots=True)
class Batch:
    offset:int
    size:int
    rows:int
    digest:bytes
    cols:tuple


class BatchIndex:
    """Packed statements, split at record boundaries so growth never copies the entire index."""
    record = Struct('<QII32sI')
    BLOCK_ROWS = 65536

    def __init__(self,raw=None):
        self._block_size=self.BLOCK_ROWS*self.record.size
        self._largest=0
        self.columns=[]
        self.ids={}
        self._blocks=[]
        self._next_block()
        if raw is not None:
            require(len(raw)%self.record.size==0,'Corrupt batch index')
            self.extend_cached(raw)

    def _next_block(self):
        self._tail=bytearray()
        self._blocks.append(self._tail)

    @property
    def byte_size(self):
        return (len(self._blocks)-1)*self._block_size+len(self._tail)

    @property
    def raw(self):
        # The legacy JSON cache requires a single value. Large private jobs
        # stream the buffers instead, both for packing and for hashing.
        return self._tail if len(self._blocks)==1 else b''.join(self._blocks)

    def extend_cached(self,raw):
        """A protected frame can end inside a statement record or a table."""
        self._largest=None
        view=memoryview(raw)
        while view:
            if len(self._tail)==self._block_size:
                self._next_block()
            take=min(len(view),self._block_size-len(self._tail))
            self._tail.extend(view[:take])
            view=view[take:]

    def buffers(self,start=0,end=None):
        """Yield views of whole records in the requested half-open interval."""
        if end is None:
            end=len(self)
        require(0<=start<=end<=len(self),'Invalid statement range')
        pos=start*self.record.size
        stop=end*self.record.size
        while pos<stop:
            block,offset=divmod(pos,self._block_size)
            take=min(stop-pos,self._block_size-offset)
            yield memoryview(self._blocks[block])[offset:offset+take]
            pos+=take

    def digest(self):
        h=sha256()
        for part in self._blocks:
            h.update(part)
        return h.hexdigest()

    def append(self,b):
        self.add(b.offset,b.size,b.rows,b.digest,b.cols)

    def add(self,offset,size,rows,digest,cols):
        idx=self.ids.get(cols)
        if idx is None:
            idx=len(self.columns)
            self.columns.append(cols)
            self.ids[cols]=idx
        if len(self._tail)==self._block_size:
            self._next_block()
        self._tail.extend(self.record.pack(offset,size,rows,digest,idx))
        if self._largest is not None and size>self._largest:
            self._largest=size

    @property
    def largest(self):
        # Check each new connection's actual cap without constructing millions
        # of Batch objects on both preflight and confirmed execution.
        if self._largest is None:
            self._largest=max((entry[1] for part in self._blocks
                               for entry in self.record.iter_unpack(part)),default=0)
        return self._largest

    def __len__(self):
        return self.byte_size//self.record.size

    def __iter__(self):
        for part in self._blocks:
            for offset,size,rows,digest,idx in self.record.iter_unpack(part):
                yield Batch(offset,size,rows,digest,self.columns[idx])

    def __getitem__(self,index):
        if isinstance(index,slice):
            return (self[i] for i in range(*index.indices(len(self))))
        if index<0:index+=len(self)
        if not 0<=index<len(self):raise IndexError(index)
        block,pos=divmod(index*self.record.size,self._block_size)
        offset,size,rows,digest,idx=self.record.unpack_from(self._blocks[block],pos)
        return Batch(offset,size,rows,digest,self.columns[idx])


@dataclass
class Table:
    name:str
    body:str
    columns:tuple
    batches:BatchIndex=field(default_factory=BatchIndex)
    rows:int=0
    size:int=0

    def create(self,dest):
        return 'CREATE TABLE '+ident(dest)+' '+self.body

    def create_deferred(self,dest):
        base, indexes = split_secondary_indexes(self.body)
        if not indexes:
            return self.create(dest), ()
        return 'CREATE TABLE '+ident(dest)+' '+base, indexes

    def read(self,f,batch):
        f.seek(batch.offset)
        buf=f.read(batch.size)
        require(sha256(buf).digest()==batch.digest, 'Backup changed during restore')
        return buf[INSERT.match(buf).end():-1].strip()

    def values(self,f,start,end,limit):
        """Read dense single-row dumps in windows. Preserve per-statement integrity and numbering."""
        index=self.batches
        require(0<=start<=end<=len(index),'Invalid statement range')
        if end-start<128 or self.rows>len(index)*4:
            for i in range(start,end):
                b=index[i]
                require(b.size<=limit,'Single INSERT exceeds packet limit; re-export smaller batches')
                yield b.size,b.cols,b.rows,self.read(f,b)
            return

        record=index.record
        last=index[end-1]
        stop=last.offset+last.size
        base=-1
        data=prefix=b''
        for entries in index.buffers(start,end):
            count=len(entries)//record.size
            for i,(offset,size,rows,digest,idx) in enumerate(record.iter_unpack(entries)):
                require(size<=limit,'Single INSERT exceeds packet limit; re-export smaller batches')
                if offset<base or offset+size>base+len(data):
                    base=offset
                    # Avoid large speculative reads for interleaved tables.
                    window=min(512*1024,stop-offset)
                    if i+1<count and record.unpack_from(entries,(i+1)*record.size)[0]>offset+size+4096:
                        window=size
                    f.seek(offset)
                    data=f.read(max(size,window))
                pos=offset-base
                sql=data[pos:pos+size]
                require(sha256(sql).digest()==digest,'Backup changed during restore')
                if not prefix or not sql.startswith(prefix):
                    m=INSERT.match(sql)
                    require(m is not None,'Unexpected INSERT header')
                    prefix=sql[:m.end()]
                yield size,index.columns[idx],rows,sql[len(prefix):-1].strip()


def view_query(query,source,target,objects):
    """Only ordinary SELECT/UNION views. Rewrite schema tokens in the AST, never literal text."""
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        raise Stop('Install sqlglot for view parsing')
    try:
        tree=sqlglot.parse_one(query,read='mysql')
        require(isinstance(tree,(exp.Select,exp.Union)),'Unsupported view')
        for node in tree.walk():
            require(not isinstance(node,(exp.Into,exp.Command,exp.DML,exp.DDL,exp.Anonymous,
                                         exp.Lock,exp.Parameter,exp.SessionParameter)),
                    'Unsupported view expression')
            if isinstance(node,(exp.Table,exp.Column)):
                require(not node.catalog, 'Unsupported cross-catalog reference')
                if node.db:
                    require(source and node.db.lower()==source.lower(),'Unknown view schema; supply --source-db')
                    node.set('db',exp.to_identifier(target,quoted=True) if target else None)
            if isinstance(node,exp.Table):
                require(node.name.lower() in objects,'Unknown or out-of-order view dependency')
        return tree.sql(dialect='mysql',identify=True,comments=False)
    except Stop:
        raise
    except Exception:
        raise Stop('Unable to safely parse view') from None


def check_mysql_control(sql):
    # Do not ignore modes that change decoding of literals. No version comment is executed.
    upper=sql.upper()
    require(not re.search(r"\b(?:NO_BACKSLASH_ESCAPES|ANSI_QUOTES|ANSI|PIPES_AS_CONCAT|IGNORE_SPACE)\b",upper),
            "Ambiguous MySQL SQL_MODE")
    if re.search(r"(?<![\w@])SQL_MODE\s*=",upper):
        require(re.search(r"(?<![\w@])SQL_MODE\s*=\s*(?:'NO_AUTO_VALUE_ON_ZERO'|@OLD_SQL_MODE)\s*\*/;?\s*$",upper),
                "Unsupported MySQL SQL_MODE assignment")
    for charset in re.findall(r"\bNAMES\s+['\x22]?(\w+)|\bCHARACTER_SET_CLIENT\s*=\s*['\x22]?(\w+)",upper):
        require("".join(charset) in {"UTF8","UTF8MB3","UTF8MB4"},"Only UTF-8 source encoding is supported")
    if re.search(r"(?<![\w@])TIME_ZONE\s*=",upper):
        require(re.search(r"(?<![\w@])TIME_ZONE\s*=\s*@OLD_TIME_ZONE\s*\*/;?\s*$",upper),
                "Review explicit source time zone before importing")


class Dump:
    def __init__(self,path,source=None,target=None, *, checkpoint=None):
        self.path=Path(path).resolve(strict=True)
        self.source=source
        self.target=target
        self.tables={}
        self.views={}
        self.ignored=0
        self.skipped_drops=0
        self.size=self.path.stat().st_size
        require(self.size>0,'Empty backup')
        if target:
            ident(target)
        self._last_prefix=None
        self._last_table=None
        self._last_cols=None
        self._last_single=False
        with self.path.open('rb') as f:
            scanner=StreamScanner(f,self.size,checkpoint)
            buf=scanner.fill(8*1024*1024)
            header=SCHEMA_HEADER.search(buf[:8192])
            if header and not source:
                self.source=label(header[1])
            pos=3 if buf[:3]==b'\xef\xbb\xbf' else 0
            while True:
                if not scanner.eof and len(buf)-pos < 1024*1024:
                    buf=scanner.fill(8*1024*1024, keep_from=pos)
                    pos=0
                if checkpoint:
                    checkpoint()
                while True:
                    n=len(buf)
                    while pos<n and buf[pos] in (32,9,10,13):
                        pos+=1
                    if pos<n and buf[pos] in (45,35,47):
                        space=HEADER.match(buf,pos)
                        if space:
                            pos=space.end()
                            if pos==n and not scanner.eof:
                                buf=scanner.fill(8*1024*1024, keep_from=pos)
                                pos=0
                                continue
                            continue
                    if pos==n and not scanner.eof:
                        buf=scanner.fill(8*1024*1024, keep_from=pos)
                        pos=0
                        continue
                    break
                if pos>=len(buf):
                    break
                if buf[pos]==59:
                    pos+=1
                    continue
                abs_pos=scanner.base+pos
                if abs_pos>=scanner.next_report:
                    stage_progress.report("scan",abs_pos,self.size)
                    scanner.next_report=abs_pos+512*1024
                prefix=self._last_prefix
                if prefix is not None and buf.startswith(prefix,pos):
                    span=compact_span(buf,pos+len(prefix),min(len(buf),pos+MAX_STMT),len(self._last_cols),
                                      self._last_single)
                    if span:
                        stop,count=span
                        try:
                            self._record_insert(buf[pos:stop],abs_pos,count)
                        except UnicodeError:
                            raise Stop(f'Offset {abs_pos}: UTF-8 required') from None
                        pos=stop
                        continue
                # Ensure full statement is buffered up to MAX_STMT.
                while True:
                    limit=min(len(buf),pos+MAX_STMT)
                    end=buf.find(b';',pos,limit)
                    if end>=0:
                        break
                    if scanner.eof or len(buf)-pos>=MAX_STMT:
                        raise Stop(f'Offset {abs_pos}: missing terminator or oversized statement')
                    buf=scanner.fill(len(buf)+8*1024*1024)
                # Fast path: repeated INSERT header with simple literals (no \, ", or in-string ';').
                simple=False
                if prefix is not None and buf.startswith(prefix,pos) and end>pos and buf[end-1]==41:
                    cand=bytes(buf[pos:end+1])
                    if b'\\' not in cand and b'"' not in cand and (cand.count(b"'") & 1)==0:
                        try:
                            self._add_cached_insert(cand,abs_pos,len(prefix),True)
                        except (Stop,UnicodeError) as exc:
                            why=str(exc) if isinstance(exc,Stop) else 'UTF-8 required'
                            raise Stop(f'Offset {abs_pos}: {why}') from None
                        pos=end+1
                        continue
                # Fast path for non-cached INSERT statements ending in ');' without \ or ".
                b0=buf[pos]
                sql=None
                if (b0==73 or b0==105) and end>pos and buf[end-1]==41 and bytes(buf[pos:pos+6]).upper()==b'INSERT':
                    cand=bytes(buf[pos:end+1])
                    if b'\\' not in cand and b'"' not in cand and (cand.count(b"'") & 1)==0:
                        sql=cand
                        simple=True
                        pos=end+1
                if sql is None:
                    while True:
                        m=END.match(buf,pos,min(len(buf),pos+MAX_STMT))
                        if m is not None:
                            sql=bytes(buf[pos:m.end()])
                            pos=m.end()
                            break
                        if scanner.eof or len(buf)-pos>=MAX_STMT:
                            raise Stop(f'Offset {abs_pos}: unterminated or unsupported SQL')
                        buf=scanner.fill(len(buf)+8*1024*1024)
                try:
                    self.add(sql,abs_pos,simple=simple)
                except (Stop,UnicodeError) as exc:
                    why=str(exc) if isinstance(exc,Stop) else 'UTF-8 required'
                    raise Stop(f'Offset {abs_pos}: {why}') from None
            self.digest=scanner.finish()
        self._last_prefix=self._last_table=self._last_cols=None
        require(self.tables,'No tables found')
        objects=set(self.tables)
        for name in self.views:
            self.views[name]=view_query(self.views[name],self.source,target,objects)
            objects.add(name.lower())

    def _add_cached_insert(self,sql,pos,offset,simple):
        count=validate_insert_rows(sql,offset,len(self._last_cols),simple=simple)
        self._record_insert(sql,pos,count)

    def _record_insert(self,sql,pos,count):
        table=self._last_table
        cols=self._last_cols
        if not sql.isascii():
            sql.decode('utf8')
        table.batches.add(pos,len(sql),count,sha256(sql).digest(),cols)
        self._last_single=(count==1)
        table.rows+=count
        table.size+=len(sql)

    def schema(self,raw):
        if raw:
            actual=label(raw)
            if not self.source:
                self.source=actual
            require(actual.lower()==self.source.lower(),'Multiple source databases')

    def add(self,sql,pos, *, simple=False):
        if m:=CREATE.match(sql):
            self._last_prefix=None
            self.schema(m['schema'])
            name=label(m['name'])
            key=name.lower()
            require(key not in self.tables and key not in self.views,'Duplicate table name')
            body=sql[m.end():-1]
            self.tables[key]=Table(name,body.decode('utf8'),ddl_parts(body))
        elif m:=INSERT.match(sql):
            self.schema(m['schema'])
            table=self.tables.get(label(m['name']).lower())
            require(table is not None,'INSERT before CREATE')
            cols=tuple(label(x) for x in re.findall(ID,m['cols'])) if m['cols'] else table.columns
            require(len(set(cols))==len(cols) and set(cols)==set(table.columns),'INSERT column mismatch')
            use_simple=simple or (b'\\' not in sql and b'"' not in sql)
            count=validate_insert_rows(sql,m.end(),len(cols),simple=use_simple)
            if not sql.isascii():
                sql.decode('utf8')
            table.batches.add(pos,len(sql),count,sha256(sql).digest(),cols)
            table.rows+=count
            table.size+=len(sql)
            self._last_prefix=sql[:m.end()]
            self._last_single=(count==1)
            self._last_table=table
            self._last_cols=cols
        elif m:=VIEW.match(sql):
            self._last_prefix=None
            self.schema(m['schema'])
            name=label(m['name']).lower()
            require(name not in self.tables and name not in self.views,'Duplicate view')
            self.views[name]=sql[m.end():-1].decode('utf8')
        elif m:=USE.fullmatch(sql):
            self._last_prefix=None
            self.schema(m[1])
        elif m:=DROP.fullmatch(sql):
            self._last_prefix=None
            self.skipped_drops+=1
            self.schema(m["schema"])
            self.ignored+=1
        elif META.fullmatch(sql):
            self._last_prefix=None
            self.ignored+=1
        elif sql.startswith(b'/*!') and re.fullmatch(
                rb'(?is)/\*!\d+\s+(?:SET\s+(?:@OLD_|@saved_|character_set_client\s*=|SQL_|TIME_ZONE\s*=|UNIQUE_CHECKS\s*=|FOREIGN_KEY_CHECKS\s*=|NAMES\s+)[^;]*|ALTER TABLE [^;]+ (?:DISABLE|ENABLE) KEYS)\s*\*/;',sql):
            self._last_prefix=None
            check_mysql_control(sql.decode("utf8"))
            self.ignored+=1
        else:
            raise Stop('Unsupported statement; inspect before restore')

    def save_cached(self, path, private=False):
        import batch_cache
        path = Path(path)
        binary = private and sum(t.batches.byte_size for t in self.tables.values()) >= batch_cache.THRESHOLD
        tables_data = []
        for k, t in self.tables.items():
            tables_data.append([
                k, t.name, t.body, list(t.columns), t.rows, t.size,
                [list(c) for c in t.batches.columns],
                ([t.batches.byte_size, t.batches.digest()] if binary else
                 base64.b64encode(t.batches.raw).decode('ascii')),
            ])
        payload = {
            'format': 2 if binary else 1,
            'kind': 'dump',
            'digest': self.digest,
            'size': self.size,
            'source': self.source,
            'target': getattr(self, 'target', None),
            'ignored': self.ignored,
            'skipped_drops': self.skipped_drops,
            'views': list(self.views.items()),
            'tables': tables_data,
        }
        if binary:
            return batch_cache.save(path, payload, self.tables.values())
        raw = zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf8'), 6)
        if private:
            from privacy import MAGIC, crypt, atomic
            atomic(path, MAGIC + b'Z' + crypt(raw))
            return
        tmp = path.with_suffix('.tmp')
        with tmp.open('wb') as f:
            f.write(b'DBTX' + raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    @classmethod
    def load_cached(cls, path, sql_path, actual_sha, source_db, target_db, private=False):
        path = Path(path)
        if not path.is_file():
            return None
        binary = False
        with path.open('rb') as stream:
            if private:
                from privacy import MAGIC, crypt
                magic = stream.read(5)
                if magic == MAGIC + b'B':
                    import batch_cache
                    binary = True
                    payload = batch_cache.load(stream)
                elif magic == MAGIC + b'Z':
                    raw = crypt(stream.read(), decrypt=True)
                else:
                    return None
            else:
                if stream.read(4) != b'DBTX':
                    return None
                raw = stream.read()
        if not binary:
            payload = json.loads(zlib.decompress(raw).decode('utf8'))
            if payload.get('format') != 1 or payload.get('kind') != 'dump':
                return None
        if payload.get('digest') != actual_sha:
            raise Stop('Reviewed backup changed')
        sql_path = Path(sql_path).resolve(strict=True)
        if payload.get('size') != sql_path.stat().st_size:
            raise Stop('Reviewed backup changed')
        if source_db and payload.get('source') and payload.get('source').lower() != source_db.lower():
            return None
        if payload.get('target') != target_db:
            return None
        obj = cls.__new__(cls)
        obj.path = sql_path
        obj.source = payload.get('source')
        obj.target = target_db
        obj.digest = actual_sha
        obj.size = int(payload['size'])
        obj.ignored = int(payload.get('ignored', 0))
        obj.skipped_drops = int(payload.get('skipped_drops', 0))
        obj.views = {k: v for k, v in payload.get('views', ())}
        obj.tables = {}
        for k, name, body, cols, rows, size, bcols, batch_data in payload.get('tables', ()):
            if binary:
                bi=batch_data
            else:
                bi=BatchIndex(base64.b64decode(batch_data.encode('ascii')))
            for idx_c, col_list in enumerate(bcols):
                ct = tuple(col_list)
                bi.columns.append(ct)
                bi.ids[ct] = idx_c
            obj.tables[k] = Table(name, body, tuple(cols), bi, int(rows), int(size))
        require(obj.tables, 'No tables found')
        return obj
