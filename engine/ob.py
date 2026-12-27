"""OceanBase MySQL adapter. Only allow LOCAL from one armed memory buffer."""
import hashlib
import os
import re
import secrets
import ssl
import threading

from dump import Stop, require, ident

_LEADING_COMMENTS = re.compile(r'^(?:\s+|/\*(?!\+).*?\*/|--[^\n]*\n|#[^\n]*\n)+', re.S)
_READONLY_PREFIX = re.compile(r'^(?:SHOW|DESC|DESCRIBE|EXPLAIN|HELP|USE|SET)\b', re.I)
_SELECT_WRITE = re.compile(r'\b(?:FOR\s+UPDATE|LOCK\s+IN\s+SHARE\s+MODE|INTO\s+OUTFILE|INTO\s+DUMPFILE)\b', re.I)
_BENIGN_COMMANDS = {'sleep', 'daemon', 'binlog dump', 'binlog dump gtid', 'field list',
                    'init db', 'ping', 'statistics', 'connect', 'processlist'}
_MYSQL_TSV_ESC = {
    ord('0'): b'\\0', ord('b'): b'\\b', ord('n'): b'\\n', ord('r'): b'\\r',
    ord('t'): b'\\t', ord('Z'): b'\x1a', ord("'"): b"'", ord('"'): b'"', ord('\\'): b'\\\\',
}


def _is_readonly_session(command, info):
    cmd = str(command or '').strip().lower()
    if cmd in _BENIGN_COMMANDS:
        return True
    if cmd != 'query':
        return False
    if info is None:
        return True
    sql = _LEADING_COMMENTS.sub('', str(info)).strip()
    if not sql:
        return True
    if _READONLY_PREFIX.match(sql):
        return True
    if sql[:6].upper() == 'SELECT' and (len(sql) == 6 or not sql[6].isalnum() and sql[6] != '_'):
        return _SELECT_WRITE.search(sql) is None
    return False


def password(variable='OB_RESTORE_PASSWORD'):
    value=os.environ.pop(variable,None)
    if value is not None:
        return value
    import sys
    require(sys.stdin is not None and sys.stdin.isatty(),'Use the local password form or a secure process environment')
    if os.name=='nt':
        import msvcrt
        print('Database password (hidden):',flush=True)
        value=''
        while True:
            ch=msvcrt.getwch()
            if ch in '\r\n':
                return value
            if ch=='\x03':
                raise KeyboardInterrupt
            value=value[:-1] if ch=='\b' else value+ch
    import getpass, warnings
    with warnings.catch_warnings():
        warnings.simplefilter('error',getpass.GetPassWarning)
        return getpass.getpass()


def memory_connection(c):
    class Result(c.MySQLResult):
        def _read_load_local_packet(self,packet):
            conn=self.connection
            token,buf=conn.armed or (None,None)
            conn.armed=None
            if not token or c.LoadLocalPacketWrapper(packet).filename!=token:
                conn.close()
                raise Stop('Unexpected LOCAL request blocked')
            for offset in range(0,len(buf),65536):
                conn.write_packet(buf[offset:offset+65536])
            conn.write_packet(b'')
            ok=conn._read_packet()
            require(ok.is_ok_packet(),'LOCAL protocol failure')
            self._read_ok_packet(ok)

    class Connection(c.Connection):
        armed=None
        def _read_query_result(self,unbuffered=False):
            require(not unbuffered,'Streaming cursors unsupported')
            self._result=None
            result=Result(self)
            result.read()
            self._result=result
            if result.server_status is not None:
                self.server_status=result.server_status
            return result.affected_rows
    return Connection


def to_tsv(values,width,rows):
    """Fast linear SQL VALUES -> OceanBase TSV converter. Falls back safely on unsupported literals."""
    n = len(values)
    pos = 0
    out = bytearray()
    for row_idx in range(rows):
        while pos < n and values[pos] in (32, 9, 10, 13):
            pos += 1
        if pos >= n or values[pos] != 40:  # '('
            return None
        pos += 1
        for col_idx in range(width):
            if col_idx:
                out.append(9)  # '\t'
            while pos < n and values[pos] in (32, 9, 10, 13):
                pos += 1
            if pos >= n:
                return None
            b = values[pos]
            if b == 39:  # '\''
                pos += 1
                seg_start = pos
                while pos < n:
                    ch = values[pos]
                    if ch == 39:
                        if pos + 1 < n and values[pos + 1] == 39:
                            out.extend(values[seg_start:pos])
                            out.append(39)
                            pos += 2
                            seg_start = pos
                            continue
                        out.extend(values[seg_start:pos])
                        pos += 1
                        break
                    elif ch == 92:  # '\\'
                        if pos + 1 >= n:
                            return None
                        esc = _MYSQL_TSV_ESC.get(values[pos + 1])
                        if esc is None:
                            return None
                        out.extend(values[seg_start:pos])
                        out.extend(esc)
                        pos += 2
                        seg_start = pos
                    elif ch == 9:
                        out.extend(values[seg_start:pos])
                        out.extend(b'\\t')
                        pos += 1
                        seg_start = pos
                    elif ch == 10:
                        out.extend(values[seg_start:pos])
                        out.extend(b'\\n')
                        pos += 1
                        seg_start = pos
                    elif ch == 13:
                        out.extend(values[seg_start:pos])
                        out.extend(b'\\r')
                        pos += 1
                        seg_start = pos
                    elif ch == 0:
                        out.extend(values[seg_start:pos])
                        out.extend(b'\\0')
                        pos += 1
                        seg_start = pos
                    else:
                        pos += 1
                else:
                    return None
            elif (b == 78 or b == 110) and values[pos:pos+4].upper() == b'NULL':
                out.extend(b'\\N')
                pos += 4
            elif (48 <= b <= 57) or b in (43, 45, 46):
                # Reject hex 0x... -> fall back to SQL INSERT.
                if b == 48 and pos + 1 < n and values[pos + 1] in (120, 88):
                    return None
                num_start = pos
                pos += 1
                while pos < n and values[pos] not in (44, 41, 32, 9, 10, 13):
                    pos += 1
                out.extend(values[num_start:pos])
            else:
                return None
            while pos < n and values[pos] in (32, 9, 10, 13):
                pos += 1
            if col_idx < width - 1:
                if pos >= n or values[pos] != 44:  # ','
                    return None
                pos += 1
            else:
                if pos >= n or values[pos] != 41:  # ')'
                    return None
                pos += 1
        out.append(10)  # '\n'
        while pos < n and values[pos] in (32, 9, 10, 13):
            pos += 1
        if row_idx < rows - 1:
            if pos >= n or values[pos] != 44:
                return None
            pos += 1
    return bytes(out) if pos == n else None


def packets(table,f,start,limit,max_bytes=16*1024**2):
    cap=min(limit,max_bytes)
    parts=[]
    size=rows=0
    cols=None
    for i in range(start,len(table.batches)):
        b=table.batches[i]
        require(b.size<=limit,'Single INSERT exceeds packet limit; re-export smaller batches')
        if parts and (cols!=b.cols or size+b.size>cap):
            yield i,cols,rows,b',\n'.join(parts)
            parts=[]
            size=rows=0
        cols=b.cols
        parts.append(table.read(f,b))
        size+=b.size
        rows+=b.rows
    if parts:
        yield len(table.batches),cols,rows,b',\n'.join(parts)


def packets_for_ranges(table,f,ranges,limit,max_bytes=2*1024**2):
    """Yield (b_start, b_end, cols, rows, values_bytes) covering each uncovered batch range."""
    cap=min(limit,max_bytes)
    for r_start,r_end in ranges:
        parts=[]
        size=rows=0
        cols=None
        p_start=r_start
        for i in range(r_start,r_end):
            b=table.batches[i]
            require(b.size<=limit,'Single INSERT exceeds packet limit; re-export smaller batches')
            if parts and (cols!=b.cols or size+b.size>cap):
                yield p_start,i,cols,rows,b',\n'.join(parts)
                parts=[]
                size=rows=0
                p_start=i
            cols=b.cols
            parts.append(table.read(f,b))
            size+=b.size
            rows+=b.rows
        if parts:
            yield p_start,r_end,cols,rows,b',\n'.join(parts)


class DB:
    def __init__(self,a,secret=None, *, readonly=False):
        from pymysql import connections
        require(a.user and a.user.strip(),'Invalid username format')
        self._args=a
        self._secret=password() if secret is None else secret
        self._readonly=readonly
        self._io_lock=threading.Lock()
        self._use_dba_objects=True
        self.database=a.database
        self.local=a.local
        self.parallel=a.parallel
        tls=ssl.create_default_context(cafile=a.ssl_ca) if a.ssl_ca else None
        require(not (readonly and a.local), "LOCAL unavailable for export")
        adapter=connections.Connection if readonly else memory_connection(connections)
        self.conn=adapter(
            host=a.host,port=a.port,user=a.user,database=a.database,password=self._secret,
            autocommit=True,charset='utf8mb4',ssl=tls,connect_timeout=12,
            read_timeout=3700,write_timeout=600,local_infile=a.local)
        if tls:
            require(self.conn._secure and isinstance(self.conn._sock,ssl.SSLSocket),'TLS missing')
        self.cur=self.conn.cursor()
        row=self.one('SELECT DATABASE(),CURRENT_USER(),VERSION(),@@ob_compatibility_mode,'
                     '@@lower_case_table_names,@@max_allowed_packet,@@sql_mode,@@time_zone,CONNECTION_ID()')
        lctn=int(row[4])
        db_ok=(row[0]==a.database) if lctn==0 else (str(row[0] or '').lower()==a.database.lower())
        require(db_ok and 'oceanbase' in str(row[2]).lower()
                and str(row[3]).upper()=='MYSQL' and lctn in (0,1,2),
                'Expected OceanBase MySQL (lower_case_table_names 0/1/2) and the selected database')
        self.lower_case=lctn
        self.identity=[str(x) for x in row[:5]]+[str(row[7])]
        self.conn_id=int(row[8])
        modes=set(str(row[6] or '').upper().split(','))-{''}
        require(not modes.intersection({'ANSI_QUOTES','NO_BACKSLASH_ESCAPES','ANSI'}),
                'Incompatible SQL mode')
        modes.update({'STRICT_ALL_TABLES','NO_AUTO_VALUE_ON_ZERO'})
        self.cur.execute('SET SESSION sql_mode=%s',(','.join(sorted(modes)),))
        self.cur.execute('SET SESSION ob_query_timeout=3600000000')
        self.cur.execute('SET SESSION ob_trx_timeout=3600000000')
        if not readonly:
            for stmt in ('SET SESSION foreign_key_checks=0', 'SET SESSION unique_checks=0'):
                try:
                    self.cur.execute(stmt)
                except Exception:
                    pass
        self.limit=min(32*1024**2,int(row[5])-65536)
        require(self.limit>0,'max_allowed_packet too small')
        if a.local:
            local=self.all("SHOW VARIABLES LIKE 'local_infile'")
            require(local and str(local[0][1]).upper() in ('ON','1'),'Use default INSERT mode')

    def clone(self):
        return DB(self._args, self._secret, readonly=self._readonly)

    def all(self,sql,params=None):
        self.cur.execute(sql,params)
        return self.cur.fetchall()

    def one(self,sql,params=None):
        rows=self.all(sql,params)
        require(len(rows)==1,'Unexpected query result')
        return rows[0]

    def execute(self,sql,rows=None):
        n=self.cur.execute(sql)
        require(self.cur._result.warning_count==0,'SQL returned warnings; inspect before retry')
        require(rows is None or n==rows,'Affected row mismatch')

    def objects(self):
        result={}
        for n,kind in self.all(
            'SELECT TABLE_NAME,TABLE_TYPE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()'):
            k=str(n).lower()
            require(k not in result,'Ambiguous case-only object name: '+k)
            result[k]=kind
        return result

    def ids(self,*names):
        # oceanbase.DBA_OBJECTS only scans logical tables (~4.5x faster than DBA_OB_TABLE_LOCATIONS
        # which enumerates every internal index and LOB auxiliary tablet).
        params=tuple(str(x).lower() for x in names) or None
        if self._use_dba_objects:
            try:
                q="SELECT LOWER(OBJECT_NAME),OBJECT_ID FROM oceanbase.DBA_OBJECTS WHERE OWNER=DATABASE() AND OBJECT_TYPE='TABLE'"
                if params:
                    q+=' AND LOWER(OBJECT_NAME) IN ('+','.join(['%s']*len(params))+')'
                result={}
                for n,i in self.all(q,params):
                    key=str(n).lower()
                    require(key not in result,'Ambiguous object ID')
                    result[key]=int(i)
                return result
            except Stop:
                raise
            except Exception:
                self._use_dba_objects=False
        q='SELECT DISTINCT LOWER(table_name),table_id FROM oceanbase.DBA_OB_TABLE_LOCATIONS WHERE database_name=DATABASE()'
        if params:
            q+=' AND LOWER(table_name) IN ('+','.join(['%s']*len(params))+')'
        result={}
        for n,i in self.all(q,params):
            key=str(n).lower()
            require(key not in result,'Ambiguous object ID')
            result[key]=int(i)
        return result

    def quiet(self,exclude_ids=None):
        own=set(exclude_ids or ())
        own.add(self.conn_id)
        rows=self.all(
            "SELECT id,command,info FROM information_schema.PROCESSLIST WHERE "
            "db=DATABASE() AND id<>CONNECTION_ID() AND command NOT IN ('Sleep','Daemon','Binlog Dump','Binlog Dump GTID')")
        for sid,cmd,info in rows:
            try:
                if int(sid) in own:
                    continue
            except (TypeError,ValueError):
                pass
            if not _is_readonly_session(cmd,info):
                raise Stop('Another target session is active. Stop external writers with authorization first')

    def dependencies(self):
        return {r[0].lower() for r in self.all(
            "SELECT EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS WHERE EVENT_OBJECT_SCHEMA=DATABASE() "
            "UNION SELECT TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE() "
            "AND REFERENCED_TABLE_NAME IS NOT NULL UNION SELECT REFERENCED_TABLE_NAME FROM "
            "information_schema.KEY_COLUMN_USAGE WHERE REFERENCED_TABLE_SCHEMA=DATABASE()")}

    def count(self,name):
        return int(self.one('SELECT COUNT(*) FROM '+ident(name))[0])

    def bulk_check_empty(self,names,batch_size=40):
        """Return names that are NOT empty using batched EXISTS queries."""
        non_empty=[]
        items=list(names)
        for i in range(0,len(items),batch_size):
            chunk=items[i:i+batch_size]
            parts=[f"SELECT %s AS n, EXISTS(SELECT 1 FROM {ident(name)} LIMIT 1) AS e" for name in chunk]
            for name,has_row in self.all(' UNION ALL '.join(parts),tuple(chunk)):
                if int(has_row):
                    non_empty.append(name)
        return non_empty

    def structure(self,name,t):
        cols=self.all("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA,COLLATION_NAME "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND LOWER(TABLE_NAME)=LOWER(%s) "
            "ORDER BY ORDINAL_POSITION",(name,))
        require(tuple(c[0].lower() for c in cols)==tuple(c.lower() for c in t.columns),
                'Column layout mismatch: '+name)
        indexes=self.all("SELECT INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() AND LOWER(TABLE_NAME)=LOWER(%s) "
            "ORDER BY INDEX_NAME,SEQ_IN_INDEX",(name,))
        return hashlib.sha256(repr((list(cols),list(indexes))).encode()).hexdigest()

    def bulk_structures(self,tables_map):
        """Fetch column & index signatures for many tables in just 2 catalog queries."""
        cols_by={}
        for row in self.all(
            "SELECT TABLE_NAME,COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA,COLLATION_NAME "
            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,ORDINAL_POSITION"):
            cols_by.setdefault(str(row[0]).lower(),[]).append(row[1:])
        idx_by={}
        for row in self.all(
            "SELECT TABLE_NAME,INDEX_NAME,NON_UNIQUE,SEQ_IN_INDEX,COLUMN_NAME,SUB_PART "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA=DATABASE() ORDER BY TABLE_NAME,INDEX_NAME,SEQ_IN_INDEX"):
            idx_by.setdefault(str(row[0]).lower(),[]).append(row[1:])
        sigs={}
        for k,t in tables_map.items():
            cols=cols_by.get(k,[])
            require(tuple(c[0].lower() for c in cols)==tuple(c.lower() for c in t.columns),
                    'Column layout mismatch: '+k)
            indexes=idx_by.get(k,[])
            sigs[k]=hashlib.sha256(repr((cols,indexes)).encode()).hexdigest()
        return sigs

    def add_indexes(self,name,clauses):
        if not clauses:
            return
        qname=ident(name)
        if len(clauses)>1:
            try:
                self.execute('ALTER TABLE '+qname+' '+', '.join('ADD '+c for c in clauses))
                return
            except Exception:
                existing={str(r[2]).lower() for r in self.all('SHOW INDEX FROM '+qname)}
                for clause in clauses:
                    m=re.match(r'(?:UNIQUE\s+)?(?:KEY|INDEX)\s+`?([^`\s(]+)`?',clause,re.I)
                    if m and m[1].lower() in existing:
                        continue
                    self.execute('ALTER TABLE '+qname+' ADD '+clause)
                return
        self.execute('ALTER TABLE '+qname+' ADD '+clauses[0])

    def fingerprint(self,name,t):
        # Compare fixed-width per-value CRCs (including a separate NULL marker).
        terms=["IF("+ident(c)+" IS NULL,'N',LPAD(HEX(CRC32(CAST("+ident(c)+
               " AS BINARY))),8,'0'))" for c in t.columns]
        crc="CRC32(CONCAT_WS('|',"+','.join(terms)+"))"
        row=self.one("SELECT COUNT(*),COALESCE(SUM("+crc+"),0),COALESCE(BIT_XOR("+crc+
                     "),0) FROM "+ident(name))
        require(self.cur._result.warning_count==0,'Aggregate returned warnings')
        return [int(v) for v in row]

    def create_stage(self,stage,candidate):
        self.execute('CREATE TABLE '+ident(stage)+' LIKE '+ident(candidate))
        indexes=self.all('SHOW INDEX FROM '+ident(stage))
        names={row[2] for row in indexes}
        for name in sorted(names-{'PRIMARY'}):
            self.execute('ALTER TABLE '+ident(stage)+' DROP INDEX '+ident(name))

    def write(self,name,cols,values,n,local):
        columns='('+','.join(map(ident,cols))+')'
        buf=to_tsv(values,len(cols),n) if (local and self.local) else None
        if buf is not None:
            token='obr_'+secrets.token_hex(16)
            self.conn.armed=(token.encode(),buf)
            try:
                self.execute(f"LOAD DATA /*+ PARALLEL({self.parallel}) */ LOCAL INFILE '{token}' "
                    f"INTO TABLE {ident(name)} CHARACTER SET utf8mb4 FIELDS TERMINATED BY '\\t' "
                    "ESCAPED BY '\\\\' LINES TERMINATED BY '\\n' "+columns,n)
                require(self.conn.armed is None,'LOCAL payload not requested')
                return 'local'
            except Exception as exc:
                # Error 1227: business user lacks FILE privilege for LOAD DATA LOCAL -> fall back cleanly.
                code = exc.args[0] if getattr(exc, 'args', None) else None
                if code == 1227:
                    self.local = False
                else:
                    raise
            finally:
                self.conn.armed=None
        # Connection runs with autocommit=True; a single INSERT is already atomic in 1 RTT.
        self.execute(('INSERT INTO '+ident(name)+columns+' VALUES ').encode()+values,n)
        return 'insert'

    def append(self,candidate,stage,n):
        self.execute(f'INSERT /*+ ENABLE_PARALLEL_DML PARALLEL({self.parallel}) APPEND */ INTO '
                     +ident(candidate)+' SELECT * FROM '+ident(stage),n)

    def close(self):
        self._secret=None
        if self.conn.open:
            self.conn.close()
