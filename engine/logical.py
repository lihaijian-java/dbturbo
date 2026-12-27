"""Single-schema logical SQL. Treat input as data, never run the dump as a client script."""
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from array import array
import base64
import json
import os
from pathlib import Path
import re
import zlib

from catalog import PROFILES
from dump import Stop, require, MAX_STMT, check_mysql_control, ReadMap, StreamScanner
import stage_progress
from functools import lru_cache

ID = r'(?:[^\W\d][\w$#]*|"[\w$#-]+"|`[\w$#-]+`|\[[\w$#-]+\])'
NAME = rf'(?:(?P<owner>{ID})\s*\.\s*)?(?P<name>{ID})'
COLS = rf'(?P<cols>{ID}(?:\s*,\s*{ID})*)'
CREATE = re.compile(rf'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{NAME}\s*\(', re.I)
INSERT = re.compile(rf'INSERT\s+INTO\s+{NAME}\s*(?:\(\s*{COLS}\s*\))?\s*VALUES\s*', re.I)
COPY = re.compile(rf'COPY\s+{NAME}\s*\(\s*{COLS}\s*\)\s+FROM\s+stdin', re.I)
DROP = re.compile(rf'DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?{NAME}', re.I)
ALTER = re.compile(rf'ALTER\s+TABLE\s+(?:ONLY\s+)?{NAME}\s+ADD\s+(?P<key>.+)',re.I|re.S)
INDEX = re.compile(rf'CREATE\s+(?P<unique>UNIQUE\s+)?INDEX\s+(?P<idx>{ID})\s+ON\s+{NAME}\s*(?:USING\s+btree\s*)?\(\s*{COLS}\s*\)', re.I)
KEY = re.compile(rf'(?:CONSTRAINT\s+(?P<k>{ID})\s+)?(?P<t>PRIMARY\s+KEY|UNIQUE)\s*\(\s*{COLS}\s*\)',re.I)
MYSQL_KEY = re.compile(rf'(?P<u>UNIQUE\s+)?(?:KEY|INDEX)\s+(?P<k>{ID})\s*\(\s*{COLS}\s*\)(?:\s+USING\s+BTREE)?',re.I)
NUM = r"[+-]?(?:[0-9]++(?:\.[0-9]*+)?|\.[0-9]++)(?:[eE][+-]?[0-9]{1,3})?"
TYPES = (r"tinyint|smallint|mediumint|bigint|int(?:eger|2|4|8)?|numeric|decimal|dec|number|float[48]?|"
         r"double(?:\s+precision)?|real|bit|bool(?:ean)?|character(?:\s+varying)?|n?char|n?varchar2?|"
         r"(?:tiny|medium|long|n)?text|clob|nclob|(?:tiny|medium|long)?blob|binary|varbinary|bytea|"
         r"date|datetime2?|smalldatetime|timestamp|time|uuid|uniqueidentifier")
TYPE = re.compile(rf"(?P<type>{TYPES})\b(?:\s*\(\s*(?:max|\d{{1,6}}(?:\s*,\s*\d{{1,4}})?)(?:\s+(?:CHAR|BYTE))?\s*\))?(?:\s+WITHOUT\s+TIME\s+ZONE)?",re.I)
SUFFIX = re.compile(r"(?:\s*(?:ENGINE\s*=\s*InnoDB|(?:DEFAULT\s+)?(?:CHARSET|CHARACTER\s+SET)\s*=?\s*utf8(?:mb[34])?|COLLATE\s*=?\s*utf8\w+|AUTO_INCREMENT\s*=\s*\d+|ROW_FORMAT\s*=\s*(?:DYNAMIC|COMPACT|DEFAULT)))+",re.I)
SKIP = re.compile(rb"(?:\s++|--[^\r\n]*+|/\*(?![!+])(?:(?!\*/).)*\*/|(?im:^(?:GO|/|SET DEFINE OFF|\\(?:un)?restrict [A-Za-z0-9]+)[ \t]*\r?$))+", re.S)
CONTROL = re.compile(r"""(?ix)BEGIN(?:\s+TRANSACTION)?|COMMIT|END\s+TRANSACTION|START\s+TRANSACTION|UNLOCK\s+TABLES|
    SET\s+(?:NAMES\s+utf8(?:mb[34])?|(?:ANSI_NULLS|QUOTED_IDENTIFIER)\s+ON|(?:FOREIGN_KEY_CHECKS|UNIQUE_CHECKS|AUTOCOMMIT)\s*=\s*[01]|
    (?:client_encoding\s*=\s*'UTF-?8'|standard_conforming_strings\s*=\s*on|
    (?:statement_timeout|lock_timeout|idle_in_transaction_session_timeout|transaction_timeout)\s*=\s*0|
    (?:default_tablespace|default_table_access_method)\s*=\s*(?:''|heap)|check_function_bodies\s*=\s*false|
    xmloption\s*=\s*content|client_min_messages\s*=\s*warning|row_security\s*=\s*off))|
    SELECT\s+pg_catalog\.set_config\('search_path',\s*'',\s*false\)|
    PRAGMA\s+foreign_keys\s*=\s*(?:off|on|0|1)""")
PG_ESC = {r"\b":"\b", r"\f":"\f", r"\n":"\n", r"\r":"\r", r"\t":"\t", r"\v":"\v", r"\\":"\\"}
MYSQL_ESC = {"0":"\0", "b":"\b", "n":"\n", "r":"\r", "t":"\t", "Z":"\x1a", "'":"'", '"':'"', "\\":"\\"}
_FAST_NUM = r"[+-]?(?:[0-9]{1,500}(?:\.[0-9]{0,500})?|\.[0-9]{1,500})(?:[eE][+-]?[0-9]{1,3})?"
_FAST_HEX = r"(?:[xX]'(?:[0-9a-fA-F]{2})*'|0[xX](?:[0-9a-fA-F]{2})++)"
_FAST_STR_MYSQL = r"[nN]?'(?:[^'\\]++|''|\\[0bnrtZ'\"\\])*+'"
_FAST_STR_STD = r"[nN]?'(?:[^']++|'')*+'"
_FAST_ATOM_MYSQL = rf"(?:{_FAST_STR_MYSQL}|{_FAST_NUM}|(?:NULL|TRUE|FALSE)\b|{_FAST_HEX})"
_FAST_ATOM_STD = rf"(?:{_FAST_STR_STD}|{_FAST_NUM}|(?:NULL|TRUE|FALSE)\b|{_FAST_HEX})"


@lru_cache(maxsize=256)
def _logical_row_matchers(width, mysql):
    atom = _FAST_ATOM_MYSQL if mysql else _FAST_ATOM_STD
    one = rf"\(\s*{atom}(?:\s*,\s*{atom}){{{width-1}}}\s*\)"
    m1 = re.compile(one + r"\s*(?:(,)\s*|$)", re.I | re.S).match
    m20 = re.compile(rf"(?:{one}\s*,\s*){{19}}{one}\s*(?:(,)\s*|$)", re.I | re.S).match
    # An exact, previously validated INSERT header plus one literal row is
    # common in line-oriented dumps. Match the real terminator in the same
    # pass, including semicolons and doubled quotes inside string literals.
    single = re.compile((one+r"\s*;").encode("ascii"),re.I|re.S).match
    return m20, m1, single


@dataclass(slots=True)
class Piece:
    offset: int
    size: int
    rows: int
    sha: bytes
    cols: tuple
    copy: bool = False
    spans: object = None
    header: int = 0


@dataclass
class Entity:
    name: str
    columns: tuple
    ddl: str = ""
    keys: list = field(default_factory=list)
    indexes: list = field(default_factory=list)
    pieces: list = field(default_factory=list)
    rows: int = 0
    options: str = ""

    def create(self, name):
        require(self.ddl, "Data-only backup needs an existing empty table")
        return "CREATE TABLE " + name + " (" + ", ".join([self.ddl] + self.keys) + ") " + self.options


def text_field(value):
    if value == r"\N":
        return None
    def unescape(m):
        require(m[0] in PG_ESC, "Unsupported COPY escape")
        return PG_ESC[m[0]]
    return re.sub(r"\\(?:.|$)",unescape,value)


def copy_rows(block, width):
    for line in block.split(b"\n")[:-1]:
        fields = line.removesuffix(b"\r").decode("utf-8").split("\t")
        require(len(fields)==width, "COPY field count mismatch")
        yield tuple(text_field(f) for f in fields)


def unquote(value, mysql):
    text = value[value.index("'")+1:-1]
    if not mysql:
        return text.replace("''", "'")
    def mysql_char(m):
        if m[0]=="''":
            return "'"
        require(m[0][1] in MYSQL_ESC, "Unsupported MySQL string escape")
        return MYSQL_ESC[m[0][1]]
    return re.sub(r"''|\\.", mysql_char, text, flags=re.S)


@lru_cache(maxsize=64)
def _row_decoder(width, mysql):
    """Decode a checked row in a single regex pass. Wide/unusual rows use tuples()."""
    if not 0 < width <= 32:
        return None
    atom = _FAST_ATOM_MYSQL if mysql else _FAST_ATOM_STD
    pattern = r"\(\s*" + r"\s*,\s*".join([f"({atom})"]*width) + r"\s*\)\s*"
    return re.compile(pattern, re.I | re.S).match


def _literal(token, mysql):
    first = token[0]
    if first == "'" or (first in "nN" and token[1:2] == "'"):
        if not mysql or "\\" not in token:
            return token[1 if first == "'" else 2:-1].replace("''", "'")
        return unquote(token, True)
    if first in "xX":
        return bytes.fromhex(token[2:-1])
    if token[:2] in ("0x", "0X"):
        return bytes.fromhex(token[2:])
    if first in 'nNfFtT':
        return {"null": None, "true": True, "false": False}[token.lower()]
    return int(token) if len(token)<=18 and token.isdecimal() else Decimal(token)


class Logical:
    def _init_dialect(self, key):
        self.engine_key = key
        self.profile = PROFILES[key]
        self.family = self.profile.family
        require(self.family not in {"pool","analytics"}, "Choose a supported relational database")
        self.mysql = self.family=="mysql"
        quoted = r"'(?:[^'\\]++|''|\\.)*+'" if self.mysql else r"'(?:[^']++|'')*+'"
        self.atom = re.compile(rf"(?:(NULL|TRUE|FALSE)\b|([xX]'[0-9a-f]*'|0x[0-9a-f]++)|({NUM})|([nN]?{quoted}))\s*",re.I|re.S)
        self.end = re.compile((r"(?:[^';\x00]++|"+quoted+r")*+;").encode(),re.S)
        self.ddl_tokens = re.compile(quoted+r"|[(),]",re.S)
        self.attr = re.compile(rf"(?:NOT\s+NULL|NULL|UNIQUE|PRIMARY\s+KEY|UNSIGNED|AUTO_INCREMENT|AUTOINCREMENT|DEFAULT\s+(?:NULL|TRUE|FALSE|CURRENT_TIMESTAMP(?:\(\))?|{NUM}|[nN]?{quoted})|COLLATE\s+[\w]+|CHARACTER\s+SET\s+utf8(?:mb[34])?|COMMENT\s+{quoted})(?=\s|$)",re.I|re.S)

    def __init__(self, path, key, source=None, data_only=False, *, checkpoint=None):
        self.path = Path(path).resolve(strict=True)
        self.source = source
        self.data_only = data_only
        self.tables = {}
        self.ignored = 0
        self.skipped_drops = 0
        self.size = self.path.stat().st_size
        require(self.size > 0, "Empty SQL file")
        self._init_dialect(key)
        self._prefix = None
        self._pending = None
        with self.path.open("rb") as f:
            scanner = StreamScanner(f, self.size, checkpoint)
            buf = scanner.fill(8*1024*1024)
            require(not bytes(buf[:16]).startswith((b"PGDMP",b"SQLite format ",b"PK\x03\x04",b"\x1f\x8b",b"\xff\xfe",b"TAPE")),
                    "Provide uncompressed UTF-8 logical SQL, not a native or compressed backup")
            pos = 3 if buf[:3]==b"\xef\xbb\xbf" else 0
            while True:
                if not scanner.eof and len(buf) - pos < 1024*1024:
                    trim = pos
                    if self._pending is not None:
                        pend_end = self._pending[0].offset + self._pending[0].size
                        if scanner.base + pos - pend_end <= 64:
                            trim = max(0, pend_end - scanner.base)
                        else:
                            self.finish_group()
                    buf = scanner.fill(8*1024*1024, keep_from=trim)
                    pos -= trim
                if checkpoint:
                    checkpoint()
                while True:
                    n = len(buf)
                    while pos < n and buf[pos] in (32, 9, 10, 13):
                        pos += 1
                    h = SKIP.match(buf, pos) if pos < n else None
                    if h:
                        pos = h.end()
                        if pos == n and not scanner.eof:
                            trim = pos
                            if self._pending is not None:
                                pend_end = self._pending[0].offset + self._pending[0].size
                                if scanner.base + pos - pend_end <= 64:
                                    trim = max(0, pend_end - scanner.base)
                                else:
                                    self.finish_group()
                            buf = scanner.fill(8*1024*1024, keep_from=trim)
                            pos -= trim
                            continue
                        continue
                    if pos == n and not scanner.eof:
                        trim = pos
                        if self._pending is not None:
                            pend_end = self._pending[0].offset + self._pending[0].size
                            if scanner.base + pos - pend_end <= 64:
                                trim = max(0, pend_end - scanner.base)
                            else:
                                self.finish_group()
                        buf = scanner.fill(8*1024*1024, keep_from=trim)
                        pos -= trim
                        continue
                    break
                if pos >= len(buf):
                    break
                abs_pos = scanner.base + pos
                if abs_pos >= scanner.next_report:
                    stage_progress.report("scan",abs_pos,self.size)
                    scanner.next_report = abs_pos + 512*1024
                try:
                    if self._prefix and buf.startswith(self._raw_prefix,pos):
                        hit=self._single(buf,pos+len(self._raw_prefix),min(len(buf),pos+MAX_STMT))
                        if hit:
                            raw=bytes(buf[pos:hit.end()])
                            if not raw.isascii():
                                raw.decode("utf8")
                            self._record_insert(abs_pos,raw,buf,scanner.base,1)
                            pos=hit.end()
                            continue
                    while True:
                        limit = min(len(buf), pos + MAX_STMT)
                        end = buf.find(b";", pos, limit)
                        m = None
                        if end >= 0:
                            # Fast path for statements without single quotes before ';'.
                            if buf.find(b"'", pos, end) < 0 and buf.find(b"\x00", pos, end) < 0:
                                raw = bytes(buf[pos:end+1])
                                next_pos = end + 1
                                break
                            # Fast path for simple INSERT ending in ');'.
                            if end > pos and buf[end-1] == 41:
                                cand = bytes(buf[pos:end+1])
                                if b"\x00" not in cand and (not self.mysql or b"\\" not in cand) and (cand.count(b"'") & 1) == 0:
                                    raw = cand
                                    next_pos = end + 1
                                    break
                            m = self.end.match(buf, pos, limit)
                            if m is not None:
                                raw = bytes(buf[pos:m.end()])
                                next_pos = m.end()
                                break
                        if scanner.eof or len(buf) - pos >= MAX_STMT:
                            raise Stop("Missing terminator, unsupported quoting or oversized statement")
                        buf = scanner.fill(len(buf) + 8*1024*1024)
                    statement = raw[:-1].decode("utf8").strip()
                    if self.family == "pg" and (copy := COPY.fullmatch(statement)):
                        self.finish_group()
                        self._prefix = None
                        pos = self.add_copy(scanner, next_pos, copy)
                        buf = scanner.buf
                    else:
                        self.add(statement, abs_pos, raw, buf, scanner.base)
                        pos = next_pos
                except (UnicodeError,Stop) as e:
                    msg = str(e) if isinstance(e,Stop) else "UTF-8 required"
                    raise Stop(f"Offset {abs_pos}: {msg}") from None
            self.digest = scanner.finish()
        self.finish_group()
        self._prefix = None
        require(self.tables, "No tables found")

    def q(self, name):
        require(re.fullmatch(r"[\w$#-]{1,128}", name), "Unsafe identifier")
        if self.mysql:
            return "`"+name+"`"
        if self.family == "tsql":
            return "["+name+"]"
        return '"'+name+'"'

    def name(self, token):
        if token[0] in '"[`':
            require(token[0]=='"' or token[0]=='[' and self.family in {"tsql","sqlite"}
                    or token[0]=='`' and self.family in {"mysql","sqlite"}, "Wrong identifier dialect")
            name = token[1:-1]
        else:
            name = self.profile.normalize(token)
        self.q(name)
        return name

    def owner(self, s):
        actual = self.name(s)
        if self.source is None:
            self.source = actual
        require(self.source == actual, "Multiple or mismatched source namespaces")

    def object(self,m):
        if m["owner"]:
            self.owner(m["owner"])
        return self.name(m["name"])

    def columns(self, text):
        cols = tuple(self.name(c.strip()) for c in text.split(","))
        require(0 < len(cols)<=2048 and len(set(c.lower() for c in cols))==len(cols), "Bad columns")
        return cols

    def key_clause(self,m,columns):
        cols = self.columns(m["cols"])
        require(set(cols)<=set(columns), "Unknown index column")
        names = "("+", ".join(map(self.q,cols))+")"
        prefix = self.q(self.name(m["k"]))+" " if m["k"] else ""
        if "u" in m.groupdict():
            return ("UNIQUE " if m["u"] else "") + "KEY "+prefix+names
        return ("CONSTRAINT "+prefix if prefix else "") + m["t"].upper()+" "+names

    def definition(self,name,body,*,primary=()):
        items = []
        depth = start = 0
        for m in self.ddl_tokens.finditer(body):
            token = m[0]
            if token=="(":
                depth += 1
            if token==")" and depth==0:
                items.append(body[start:m.start()].strip())
                tail = body[m.end():].strip()
                require(not tail or self.mysql and SUFFIX.fullmatch(tail), "Unsupported table options")
                break
            if token==")":
                depth -= 1
            if token=="," and depth==0:
                items.append(body[start:m.start()].strip())
                start=m.end()
        else:
            raise Stop("Unbalanced CREATE TABLE")
        cols, ddl, keys = [], [], []
        if self.engine_key == "db2":
            # Db2 SQL0542N: primary-key columns must explicitly disallow NULL.
            primary = set(primary)
            for item in items:
                k = KEY.fullmatch(item)
                if k and k["t"].upper().startswith("PRIMARY"):
                    primary.update(self.columns(k["cols"]))
        for item in items:
            if m:=KEY.fullmatch(item) or self.mysql and MYSQL_KEY.fullmatch(item):
                keys.append(m)
                continue
            field = re.fullmatch(rf"({ID})\s+(.+)",item,re.S)
            require(field, "Unsupported column syntax or constraint")
            col = self.name(field[1])
            rest = field[2]
            t = TYPE.match(rest)
            require(t, "Unknown type, computed field, reference or constraint")
            require(not rest[t.end():] or rest[t.end()].isspace(), "Bad type suffix")
            attrs = []
            rest = rest[t.end():].strip()
            while rest:
                a = self.attr.match(rest)
                require(a, "Unsupported column attribute")
                require(not ("'" in a[0] and "\\" in a[0]), "Ambiguous default/comment escape")
                attrs.append(a[0])
                rest=rest[a.end():].strip()
            if self.engine_key == "db2":
                flags = {" ".join(a.upper().split()) for a in attrs if "'" not in a}
                if col in primary or "PRIMARY KEY" in flags:
                    require(not flags.intersection({"NULL", "DEFAULT NULL"}),
                            "A Db2 primary key cannot be nullable")
                    if "NOT NULL" not in flags:
                        attrs.insert(0,"NOT NULL")
            ddl.append(" ".join([self.q(col),t[0],*attrs]))
            cols.append(col)
        require(0<len(cols)<=2048 and len(set(c.lower() for c in cols))==len(cols), "Invalid column names")
        return Entity(name,tuple(cols),", ".join(ddl),[self.key_clause(k,cols) for k in keys],options=tail)

    def tuples(self,s,pos,width):
        while True:
            require(s[pos:pos+1]=="(", "Expected literal row")
            pos+=1
            row=[]
            for i in range(width):
                while pos<len(s) and s[pos].isspace():
                    pos+=1
                m=self.atom.match(s,pos)
                require(m, "Expected literal, no SQL expressions")
                if m[1]:
                    value={"null":None,"true":True,"false":False}[m[1].lower()]
                elif m[2]:
                    raw=m[2]
                    value=bytes.fromhex(raw[2:-1] if raw.endswith("'") else raw[2:])
                elif m[3]:
                    token=m[3]
                    require(len(token)<1024, "Numeric literal too long")
                    # Small unsigned integers fit SQLite bindings without a
                    # Decimal -> text -> integer round trip. Preserve all others.
                    value=int(token) if len(token)<=18 and token.isdecimal() else Decimal(token)
                else:
                    value=unquote(m[4],self.mysql)
                row.append(value)
                pos=m.end()
                delim=")" if i==width-1 else ","
                require(s[pos:pos+1]==delim, "Column count or expression mismatch")
                pos+=1
            yield tuple(row)
            while pos<len(s) and s[pos].isspace():
                pos+=1
            if pos==len(s):
                return
            require(s[pos:pos+1]==",", "Unsupported INSERT suffix")
            pos+=1
            while pos<len(s) and s[pos].isspace():
                pos+=1

    def destination(self,m):
        name=self.object(m)
        k=name.lower()
        item=self.tables.get(k)
        if not item and self.data_only:
            require(m["cols"], "Data-only mode requires a complete column list")
            item=self.tables[k]=Entity(name,self.columns(m["cols"]))
        require(item and item.name==name,"Missing CREATE or case mismatch")
        cols=self.columns(m["cols"]) if m["cols"] else item.columns
        require(set(cols)==set(item.columns), "Expected all table columns")
        return item,cols

    def validate_rows(self, s, start, width):
        m20, m1, _ = _logical_row_matchers(width, self.mysql)
        i = start
        n = len(s)
        count = 0
        while i < n:
            if n - i > 400:
                r = m20(s, i)
                if r is not None:
                    i = r.end()
                    count += 20
                    if r[1]:
                        if i < n:
                            continue
                        return sum(1 for _ in self.tuples(s, start, width))
                    return count if i == n else sum(1 for _ in self.tuples(s, start, width))
            r = m1(s, i)
            if r is None:
                return sum(1 for _ in self.tuples(s, start, width))
            i = r.end()
            count += 1
            if r[1]:
                if i < n:
                    continue
                return sum(1 for _ in self.tuples(s, start, width))
            return count if i == n else sum(1 for _ in self.tuples(s, start, width))
        return sum(1 for _ in self.tuples(s, start, width))

    def add_copy(self, scanner, pos, m):
        item, cols = self.destination(m)
        buf = scanner.buf
        while True:
            line = re.compile(rb"[ \t]*\r?\n").match(buf, pos)
            if line is not None:
                break
            require(not scanner.eof and len(buf) - pos < MAX_STMT, "COPY header needs a newline")
            buf = scanner.fill(len(buf) + 8*1024*1024)
        start = pos = line.end()
        count = 0
        while True:
            while True:
                end = buf.find(b"\n", pos, min(len(buf), pos + MAX_STMT))
                if end >= 0:
                    break
                if scanner.eof:
                    require(bytes(buf[pos:pos+2]) == b"\\.", "COPY terminator missing")
                    end = len(buf)
                    break
                require(len(buf) - pos < MAX_STMT, "COPY terminator missing")
                buf = scanner.fill(len(buf) + 8*1024*1024)
            stop = bytes(buf[pos:end]).removesuffix(b"\r") == b"\\."
            if stop or pos - start >= 2**20:
                if count:
                    block = bytes(buf[start:pos])
                    require(sum(1 for _ in copy_rows(block, len(cols))) == count, "COPY size mismatch")
                    item.pieces.append(Piece(scanner.base + start, len(block), count, sha256(block).digest(), cols, True))
                    item.rows += count
                if stop:
                    return min(end + 1, len(buf))
                buf = scanner.fill(8*1024*1024, keep_from=pos)
                start = pos = 0
                count = 0
                continue
            pos = end + 1
            count += 1

    def finish_group(self):
        if self._pending is not None:
            piece, digest = self._pending
            piece.sha = digest.digest()
            self._pending = None

    def _record_insert(self,pos,raw,buf,base,count):
        item,cols=self._previous
        if self._pending is not None:
            piece,digest = self._pending
            end = piece.offset+piece.size
            if pos-end > 64 or pos+len(raw)-piece.offset > 1024*1024:
                self.finish_group()
        if self._pending is None:
            piece = Piece(pos,len(raw),count,b"",cols,header=len(self._prefix))
            item.pieces.append(piece)
            self._pending = piece,sha256(raw)
        else:
            if piece.spans is None:
                piece.spans = array("I",[0,piece.size])
            piece.spans.extend((pos-piece.offset,len(raw)))
            digest.update(buf[end-base:pos-base])
            digest.update(raw)
            piece.size = pos+len(raw)-piece.offset
            piece.rows += count
        item.rows += count

    def add(self,s,pos,raw,buf,base=0):
        # A dump can contain millions of short INSERTs. Reuse a validated header
        # only for byte-equivalent statements. Validate every VALUES tuple.
        same = self._prefix and s.startswith(self._prefix) and s[len(self._prefix):len(self._prefix)+1]=="("
        if same:
            item,cols = self._previous
        else:
            self.finish_group()
            self._prefix = None
            if m:=INSERT.match(s):
                item,cols = self.destination(m)
                self._prefix = s[:m.end()]
                self._previous = item,cols
                self._raw_prefix=self._prefix.encode("utf8")
                self._single=_logical_row_matchers(len(cols),self.mysql)[2]
        if self._prefix:
            count = self.validate_rows(s,len(self._prefix),len(cols))
            self._record_insert(pos,raw,buf,base,count)
        elif m:=CREATE.match(s):
            require(not self.data_only, "Use data-only mode only for INSERT or COPY without DDL")
            name=self.object(m)
            require(name.lower() not in self.tables, "Repeated table")
            self.tables[name.lower()]=self.definition(name,s[m.end():])
        elif m:=DROP.fullmatch(s):
            self.skipped_drops += 1
            self.object(m)
            self.ignored+=1
        elif m:=re.fullmatch(rf"USE\s+({ID})",s,re.I):
            self.owner(m[1])
            self.ignored+=1
        elif m:=ALTER.fullmatch(s):
            name=self.object(m)
            item=self.tables.get(name.lower())
            key=KEY.fullmatch(m["key"])
            require(item and name==item.name and key and not self.data_only, "Unsupported ALTER")
            item.keys.append(self.key_clause(key,item.columns))
            if self.engine_key == "db2" and key["t"].upper().startswith("PRIMARY"):
                # Reuse the column parser on validated, canonical DDL for a late key.
                item.ddl = self.definition(name,item.ddl+")",primary=self.columns(key["cols"])).ddl
        elif m:=INDEX.fullmatch(s):
            name=self.object(m)
            item=self.tables.get(name.lower())
            cols=self.columns(m["cols"])
            require(item and name==item.name and set(cols)<=set(item.columns) and not self.data_only, "Unexpected index")
            item.indexes.append((bool(m["unique"]),self.name(m["idx"]),cols))
        elif not s or CONTROL.fullmatch(s):
            self.ignored+=1
        elif self.mysql and (re.fullmatch(rf"LOCK\s+TABLES\s+{ID}\s+WRITE",s,re.I)
              or re.fullmatch(r"/\*!\d+\s+(?:SET\s+(?:@OLD_|@saved_|character_set_client\s*=|SQL_|TIME_ZONE\s*=|UNIQUE_CHECKS\s*=|FOREIGN_KEY_CHECKS\s*=|NAMES\s+)[^;]*|ALTER TABLE [^;]+ (?:DISABLE|ENABLE) KEYS)\s*\*/",s,re.I|re.S)):
            check_mysql_control(s)
            self.ignored+=1
        else:
            raise Stop("Unknown SQL. No statements sent; use a compatible logical export or native utility.")

    def checked_rows(self,s,pos,width,match):
        # Only called after statement validation AND the piece digest check.
        # Keep strict separators so a cached piece cannot silently lose a row.
        while match:
            result=match(s,pos)
            if not result:
                break
            yield tuple(_literal(token,self.mysql) for token in result.groups())
            pos=result.end()
            if pos==len(s):
                return
            require(s[pos]==",", "Unsupported INSERT suffix")
            pos+=1
            while pos<len(s) and s[pos].isspace():
                pos+=1
        yield from self.tuples(s,pos,width)

    def grouped_rows(self,raw,piece):
        spans = piece.spans
        width = len(piece.cols)
        match = _row_decoder(width,self.mysql)
        if spans is None:
            statement = raw[:-1].decode("utf8").strip()
            yield from self.checked_rows(statement,piece.header,width,match)
            return
        # Line-oriented SQL has exactly one tuple per span. Do not allocate
        # another generator for each row when the complete tuple matches.
        single=match if piece.rows*2==len(spans) else None
        mysql=self.mysql
        for i in range(0,len(spans),2):
            start = spans[i]
            statement = raw[start:start+spans[i+1]-1].decode("utf8").strip()
            if single and (hit:=single(statement,piece.header)) and hit.end()==len(statement):
                yield tuple(_literal(token,mysql) for token in hit.groups())
            else:
                yield from self.checked_rows(statement,piece.header,width,match)

    def rows(self,item):
        with self.path.open("rb") as f:
            for piece in item.pieces:
                f.seek(piece.offset)
                raw=f.read(piece.size)
                require(sha256(raw).digest()==piece.sha, "Backup changed during restore")
                if piece.copy:
                    rows=copy_rows(raw,len(piece.cols))
                else:
                    rows=self.grouped_rows(raw,piece)
                order=tuple(piece.cols.index(c) for c in item.columns) if piece.cols!=item.columns else ()
                for row in rows:
                    yield tuple(row[i] for i in order) if order else row

    def save_cached(self, path, private=False):
        path = Path(path)
        tables_data = []
        for k, e in self.tables.items():
            pieces_data = [
                [
                    p.offset, p.size, p.rows,
                    base64.b64encode(p.sha).decode("ascii"),
                    list(p.cols), bool(p.copy),
                    base64.b64encode(p.spans.tobytes()).decode("ascii") if p.spans is not None else "",
                    int(p.header),
                ]
                for p in e.pieces
            ]
            tables_data.append([
                k, e.name, list(e.columns), e.ddl, list(e.keys),
                [[bool(u), idx, list(cs)] for u, idx, cs in e.indexes],
                int(e.rows), e.options, pieces_data,
            ])
        payload = {
            "format": 2 if self.engine_key == "db2" else 1,
            "kind": "logical",
            "engine": self.engine_key,
            "data_only": bool(self.data_only),
            "digest": self.digest,
            "size": self.size,
            "source": self.source,
            "ignored": self.ignored,
            "skipped_drops": self.skipped_drops,
            "tables": tables_data,
        }
        raw = zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf8"), 6)
        if private:
            from privacy import MAGIC, crypt, atomic
            atomic(path, MAGIC + b"Z" + crypt(raw))
            return
        tmp = path.with_suffix(".tmp")
        with tmp.open("wb") as f:
            f.write(b"DBTX" + raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    @classmethod
    def load_cached(cls, path, sql_path, actual_sha, engine_key, source_db, data_only, private=False):
        path = Path(path)
        if not path.is_file():
            return None
        raw_bytes = path.read_bytes()
        if private:
            from privacy import MAGIC, crypt
            if raw_bytes[:5] != MAGIC + b"Z":
                return None
            raw = crypt(raw_bytes[5:], decrypt=True)
        else:
            if raw_bytes[:4] != b"DBTX":
                return None
            raw = raw_bytes[4:]
        payload = json.loads(zlib.decompress(raw).decode("utf8"))
        if (payload.get("format") != (2 if engine_key == "db2" else 1) or payload.get("kind") != "logical"
                or payload.get("engine") != engine_key or bool(payload.get("data_only")) != bool(data_only)):
            return None
        if payload.get("digest") != actual_sha:
            raise Stop("Reviewed backup changed")
        sql_path = Path(sql_path).resolve(strict=True)
        if payload.get("size") != sql_path.stat().st_size:
            raise Stop("Reviewed backup changed")
        if source_db is not None and payload.get("source") != source_db:
            return None
        obj = cls.__new__(cls)
        obj.path = sql_path
        obj.source = payload.get("source")
        obj.data_only = bool(data_only)
        obj.digest = actual_sha
        obj.size = int(payload["size"])
        obj.ignored = int(payload.get("ignored", 0))
        obj.skipped_drops = int(payload.get("skipped_drops", 0))
        obj._init_dialect(engine_key)
        obj.tables = {}
        for k, name, cols, ddl, keys, idxs, rows, opts, pieces_data in payload.get("tables", ()):
            pieces = []
            for off, sz, rcnt, sha_b64, pcols, is_copy, spans_b64, hdr in pieces_data:
                sp = None
                if spans_b64:
                    sp = array("I")
                    sp.frombytes(base64.b64decode(spans_b64.encode("ascii")))
                pieces.append(Piece(int(off), int(sz), int(rcnt),
                                    base64.b64decode(sha_b64.encode("ascii")),
                                    tuple(pcols), bool(is_copy), sp, int(hdr)))
            indexes = [(bool(u), idx, tuple(cs)) for u, idx, cs in idxs]
            obj.tables[k] = Entity(name, tuple(cols), ddl, list(keys), indexes, pieces, int(rows), opts)
        require(obj.tables, "No tables found")
        return obj
