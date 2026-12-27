"""Pinned JDBC and embedded SQLite adapters. Never accept arbitrary URLs or driver properties."""
from contextlib import closing
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from catalog import PROFILES, route
from driver_store import selected, fingerprint
from dump import Stop, require

BLOCKED = {"mysql","information_schema","performance_schema","sys","oceanbase","pg_catalog","pg_toast",
           "template0","template1","master","tempdb","model","msdb","system","sysaux","sysibm","syscat"}
PRIVILEGED_USERS = {"sys","system","sysdba","sysadmin"}
_STARTED = None


def checked_name(name, *, service=False):
    pattern = r"[\w$#-]+(?:\.[\w$#-]+)*" if service else r"[\w$#-]+"
    require(isinstance(name,str) and len(name)<=128 and re.fullmatch(pattern,name) and name.lower() not in BLOCKED,
            "Expected a business catalog or schema")
    return name


def check_host(host):
    require(isinstance(host,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",host)
            and ".." not in host and not host.endswith("-"), "Enter a hostname or IPv4 address, without a URL")
    if re.fullmatch(r"[0-9.]+",host):
        from ipaddress import IPv4Address
        try: IPv4Address(host)
        except ValueError: raise Stop("请填写规范的 IPv4 地址。") from None
    else:
        require(all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",x)
                    for x in host.split(".")), "主机名格式不正确。")
    return host


def endpoint(a, check_network=True):
    key = a.engine
    p = PROFILES[key]
    require(route(key) in {"jdbc","ob-fast"}, "This provider needs a verified vendor driver or the underlying database")
    host, db = check_host(a.host), checked_name(a.database, service=(key=="oracle"))
    port = a.port or p.port
    require(0 < port < 65536, "Invalid port")
    require(a.user and re.fullmatch(r"[\w@.$#-]{1,128}", a.user), "Invalid username format")
    if a.schema:
        checked_name(a.schema)
    if check_network and host not in ("localhost", "127.0.0.1") and not a.trusted_network:
        require(getattr(a,"tls",False) or (key=="oceanbase-mysql" and getattr(a,"ssl_ca",None)),
                "Use verified TLS or an explicitly approved secure network/tunnel")
    prefix = "jdbc:" + p.prefix + ":"
    addr = f"{host}:{port}"
    if key=="oracle":
        return prefix + "thin:@//" + addr + "/" + db
    if key=="sqlserver":
        return prefix + "//" + addr + ";databaseName=" + db
    if key=="dm":
        return prefix + "//" + addr
    if key=="hana":
        return prefix + "//" + addr + "/?databaseName=" + db
    if key=="h2":
        return prefix + "tcp://" + addr + "/" + db + ";IFEXISTS=TRUE"
    if key=="teradata":
        return prefix + "//" + host + f"/DBS_PORT={port},DATABASE={db}"
    if key=="informix":
        require(getattr(a,"server",None), "Informix requires a server alias")
        return prefix + "//" + addr + "/" + db + ":INFORMIXSERVER=" + checked_name(a.server)
    return prefix + "//" + addr + "/" + db


def driver_for(key, embedded=False):
    global _STARTED
    p = PROFILES[key]
    require(p.jars, "No bundled JDBC driver")
    jars, cls = p.jars, p.driver
    if key == "derby" and embedded:
        jars, cls = "derby derbyshared", "org.apache.derby.iapi.jdbc.AutoloadedDriver"
    paths, cls = selected(key, jars, cls)
    import jpype
    if not jpype.isJVMStarted():
        # Disable external classpaths. Derby logs must stay out of the installation directory.
        log = os.devnull
        from runtime import jvm_path
        jpype.startJVM(str(jvm_path()), "-Dderby.stream.error.file="+log, "-Djava.awt.headless=true",
                       "-Dfile.encoding=UTF-8", "-XX:-CreateCoredumpOnCrash",
                       "-Xms16m", "-Xmx512m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=4",
                       classpath=paths, convertStrings=True, interrupt=False)
        _STARTED = paths
    require(paths==_STARTED, "Run each driver in a fresh process")
    try:
        cls_obj = jpype.JClass(cls)
        driver = cls_obj()
        require(isinstance(driver, jpype.JClass("java.sql.Driver")), "所选类不是 JDBC 驱动。")
        return driver
    except Stop:
        raise
    except Exception:
        raise Stop("无法加载驱动类，请检查 JAR 版本、类名和依赖。") from None


def probe(key):
    if key == "sqlite":
        return {"available": True, "version": sqlite3.sqlite_version}
    if route(key) not in {"jdbc","ob-fast"}:
        return {"available": False, "reason": route(key)}
    from types import SimpleNamespace
    a = SimpleNamespace(engine=key, host="127.0.0.1", port=None, database="sample", user="loader",
                        schema=None, server="example")
    if key == "oceanbase-mysql":
        import pymysql
        return {"available": True, "version": getattr(pymysql, "VERSION_STRING", "PyMySQL")}
    driver = driver_for(key)
    require(driver.acceptsURL(endpoint(a, False)), "Driver rejected generated URL")
    return {"available":True, "version":f"{driver.getMajorVersion()}.{driver.getMinorVersion()}"}


def signature(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def kind(typename):
    t = typename.lower().split("(")[0].strip()
    if t in {"bit","bool","boolean"}:
        return "boolean"
    if re.match(r"^(?:smallint|bigint|tinyint|mediumint|int|number|numeric|decimal|dec|double|float|real)", t):
        return "number"
    if "binary" in t or "blob" in t or t=="bytea":
        return "bytes"
    if t in {"date","time","timestamp","timestamp without time zone","datetime","datetime2","smalldatetime"}:
        return "date"
    return "text"


def field(v, dtype):
    if v is None:
        return None
    if dtype=="text":
        return v if type(v) is str else str(v)
    if dtype=="number":
        tv = type(v)
        if tv is int:
            return str(v)
        if tv is bool:
            return "1" if v else "0"
        value = v if tv is Decimal else Decimal(str(v))
        require(value.is_finite(),"Nonfinite numeric value")
        s = format(value, "f") if value else "0"
        return s.rstrip("0").rstrip(".") if "." in s else s
    if dtype=="boolean":
        if type(v) is bool:
            return v
        s=str(v).lower()
        require(s in ("true","false","t","f","0","1"), "Ambiguous boolean value")
        return s in ("true","t","1")
    if dtype=="bytes":
        if type(v) is bytes:
            return v.hex()
        if isinstance(v,str) and re.fullmatch(r"\\x(?:[\da-fA-F]{2})*",v):
            return v[2:].lower()
        require(isinstance(v,bytes), "Binary column needs explicit hex bytes")
        return v.hex()
    if dtype=="date":
        s=str(v).replace("T"," ")
        if "." in s:
            s=s.rstrip("0").rstrip(".")
        if s.endswith(" 00:00:00"):
            s=s[:-9]
        return s
    return str(v)


_MASK_256 = (1 << 256) - 1
_dumps_compact = json.JSONEncoder(separators=(",", ":")).encode


class Totals:
    """Order-independent, duplicate-sensitive row sums for data integrity checks."""
    def __init__(self, meta):
        self.types = tuple(kind(c[1]) for c in meta)
        self.width = len(self.types)
        self.count = self.sum = 0

    def add(self,row):
        require(len(row)==self.width, "Unexpected row shape")
        vals = [field(v,t) for v,t in zip(row,self.types)]
        h = int.from_bytes(hashlib.sha256(_dumps_compact(vals).encode()).digest(), "big")
        self.sum = (self.sum + h) & _MASK_256
        self.count += 1
        return row

    def result(self):
        return [self.count, f"{self.sum:064x}"]


def batch_accepted(key,counts,expected):
    if expected<1 or len(counts)!=expected:
        return False
    if all(n in (1,-2) for n in counts):
        return True
    # This particular openGauss driver uses a leading aggregate in batch mode.
    # The transaction still has to pass both full-content read-backs.
    return key=="opengauss" and counts[0]==expected and all(n==0 for n in counts[1:])


def safe_warnings(obj, *, gauss_ddl=False):
    warning = obj.getWarnings()
    while warning is not None:
        # The openGauss driver maps a successful implicit-index NOTICE to SQLWarning.
        if not (gauss_ddl and warning.getSQLState()=="00000" and warning.getErrorCode()==0
                and re.fullmatch(r'CREATE TABLE / (?:PRIMARY KEY|UNIQUE) will create implicit index "[^"\r\n]+" for table "[^"\r\n]+"',
                                 str(warning.getMessage()))):
            raise Stop("Driver reported a warning; check target constraints and conversion")
        warning=warning.getNextWarning()


class JDBC:
    def __init__(self, a, password, *, memory=False):
        self.key = key = a.engine
        self.profile = p = PROFILES[key]
        self._args = a
        self._secret = password
        self.can_clone = not memory
        require(route(key)=="jdbc", "This engine has no JDBC restore path")
        embedded = memory and key in {"derby","h2"}
        if memory:
            require(embedded and re.fullmatch(r"[a-z][a-z0-9_]{0,32}",a.database), "Invalid memory fixture")
            url = ("jdbc:h2:mem:" if key=="h2" else "jdbc:derby:memory:")+a.database
            if key=="derby":
                url+=";create=true"
        else:
            url=endpoint(a)
        driver=driver_for(key,embedded)
        import jpype
        self.J = jpype.JClass
        props=self.J("java.util.Properties")()
        props.setProperty("user",a.user)
        props.setProperty("password",password)
        if key in ("mysql","tdsql"):
            props.setProperty("characterEncoding","UTF-8")
            props.setProperty("rewriteBatchedStatements","true")
            props.setProperty("useServerPrepStmts","false")
            props.setProperty("cachePrepStmts","true")
            props.setProperty("allowLoadLocalInfile","false")
            props.setProperty("allowMultiQueries","false")
            props.setProperty("connectTimeout","15000")
        if key=="mariadb":
            props.setProperty("rewriteBatchedStatements","true")
            props.setProperty("useBulkStmts","true")
            props.setProperty("allowLocalInfile","false")
            props.setProperty("allowMultiQueries","false")
            props.setProperty("connectTimeout","15000")
        if key=="oceanbase-oracle":
            props.setProperty("rewriteBatchedStatements","true")
            props.setProperty("useServerPrepStmts","false")
            props.setProperty("connectTimeout","15000")
        if key in ("postgresql","teledbx","polardb-pg"):
            props.setProperty("reWriteBatchedInserts","true")
            if a.schema: props.setProperty("currentSchema",checked_name(a.schema))
            props.setProperty("connectTimeout","15")
            props.setProperty("stringtype","unspecified")
        if key=="sqlserver":
            props.setProperty("encrypt","true")
            props.setProperty("trustServerCertificate","false" if a.tls else "true")
            props.setProperty("useBulkCopyForBatchInsert","true")
        if key=="oracle":
            props.setProperty("defaultRowPrefetch","2000")
            if a.user.lower()=="sys":
                props.setProperty("internal_logon","sysdba")
        if a.tls:
            if key in {"mysql","mariadb","tdsql"}:
                props.setProperty("sslMode","verify-full" if key=="mariadb" else "VERIFY_IDENTITY")
            elif key=="postgresql":
                props.setProperty("sslmode","verify-full")
            else:
                require(key=="sqlserver","Use a verified tunnel for this engine")
        require(driver.acceptsURL(url), "Unsupported JDBC target")
        try:
            self.conn=driver.connect(url,props)
        finally:
            props.clear()
        require(self.conn is not None, "Driver refused target")
        try:
            meta=self.conn.getMetaData()
            product=str(meta.getDatabaseProductName())
            require(re.search(p.product,product,re.I) is not None, "Unexpected database product")
            require(meta.supportsTransactions() and meta.supportsBatchUpdates(), "Transactions or batching unavailable")
            self.conn.setAutoCommit(False)
            require(not self.conn.getAutoCommit(),"Explicit transactions unavailable")
            self.cat=self.conn.getCatalog()
            try:
                self.schema=self.conn.getSchema()
            except Exception:
                self.schema=None
            if p.family=="mysql":
                self.schema=None
                require(a.database==self.cat and not a.schema,"Unexpected MySQL catalog or schema")
                flags=self.scalar("SELECT @@session.sql_mode")
                require("NO_BACKSLASH_ESCAPES" not in flags and "ANSI_QUOTES" not in flags,
                        "Unsupported MySQL SQL mode")
                if "STRICT_ALL_TABLES" not in flags or "NO_AUTO_VALUE_ON_ZERO" not in flags:
                    self.execute("SET SESSION sql_mode=CONCAT_WS(',',NULLIF(@@session.sql_mode,''),'STRICT_ALL_TABLES','NO_AUTO_VALUE_ON_ZERO')")
                require(str(self.scalar("SELECT @@default_storage_engine")).lower()=="innodb","InnoDB required")
                if key=="mysql":
                    require("mariadb" not in str(self.scalar("SELECT VERSION()")).lower(),"Select MariaDB explicitly")
            elif key=="sqlserver":
                self.schema=self.scalar("SELECT SCHEMA_NAME()")
            elif p.family=="pg":
                self.schema=self.scalar("SELECT current_schema()")
            elif key in ("oracle","oceanbase-oracle"):
                self.schema=self.scalar("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
                if a.schema and self.schema!=a.schema:
                    self.execute('ALTER SESSION SET CURRENT_SCHEMA="'+checked_name(a.schema)+'"')
                    self.schema=self.scalar("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
            elif key=="dm":
                self.schema=self.scalar("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
                if a.schema and self.schema!=a.schema:
                    self.execute('SET SCHEMA "'+checked_name(a.schema)+'"')
                    self.schema=self.scalar("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
                require(self.schema==a.database,"For DM use the exact current schema as database")
            if key in ("postgresql","mysql","mariadb","tdsql","sqlserver","teledbx","opengauss"):
                require(a.database==self.cat,"Connected catalog mismatch")
            if key=="oceanbase-oracle":
                mode=self.scalar("SELECT SYS_CONTEXT('USERENV','CURRENT_SCHEMA') FROM DUAL")
                require(mode==a.database, "Require the selected OceanBase Oracle schema")
            if self.schema:
                checked_name(self.schema)
            if p.family!="mysql":
                require(self.schema and self.schema==a.schema, "Set --schema to the exact current schema")
            self.md=meta
            self.identity=signature([key,url,product,str(meta.getDatabaseProductVersion()),str(meta.getUserName()),
                                     self.cat,self.schema,str(meta.getDriverVersion()),a.tls,fingerprint(key)])
            self.conn.rollback()
        except BaseException:
            self.conn.close()
            raise

    def execute(self,sql):
        with closing(self.conn.createStatement()) as s:
            s.executeUpdate(sql)
            safe_warnings(s,gauss_ddl=self.key=='opengauss' and sql.startswith('CREATE TABLE '))

    def scalar(self,sql):
        with closing(self.conn.createStatement()) as s, closing(s.executeQuery(sql)) as rs:
            require(rs.next(),"Expected one result")
            return rs.getString(1)

    def names(self):
        result={}
        with closing(self.md.getTables(self.cat,self.schema,None,None)) as rs:
            while rs.next():
                if self.schema and rs.getString("TABLE_SCHEM")!=self.schema:
                    continue
                if self.cat and rs.getString("TABLE_CAT") not in (None,self.cat):
                    continue
                name=rs.getString("TABLE_NAME")
                t=rs.getString("TABLE_TYPE").upper()
                val=name if t in {"TABLE","BASE TABLE"} else None
                k=name.lower()
                result[k]=val if k not in result else None
        return result

    def qualified(self, d, name):
        owner = self.schema or self.cat
        return (d.q(owner)+"." if owner else "")+d.q(name)

    def columns(self,d,t):
        dest=self.qualified(d,t.name)
        with closing(self.conn.createStatement()) as s, closing(s.executeQuery("SELECT * FROM "+dest+" WHERE 1=0")) as rs:
            m=rs.getMetaData()
            cols=[(m.getColumnName(i),m.getColumnTypeName(i),m.getColumnType(i),
                   m.getPrecision(i),m.getScale(i),m.isNullable(i)) for i in range(1,m.getColumnCount()+1)]
        require(tuple(c[0] for c in cols)==t.columns, "Table column order or case mismatch")
        if self.profile.family=="mysql":
            require(str(self.scalar("SELECT ENGINE FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='"
                                    +t.name+"'")).lower()=="innodb","InnoDB required")
        return cols

    def query_rows(self,sql):
        with closing(self.conn.createStatement()) as stmt, closing(stmt.executeQuery(sql)) as rs:
            width=rs.getMetaData().getColumnCount()
            result=[]
            while rs.next():
                result.append(tuple(rs.getString(i) for i in range(1,width+1)))
            return result

    def guard_existing(self,d,t):
        # Even an apparently empty table can have triggers, rules, hidden rows or partitions.
        # Only rely on catalog checks we have an implementation for.
        if self.key=="postgresql":
            status=self.query_rows("SELECT c.relkind,c.relrowsecurity,c.relforcerowsecurity,"
                "c.relhasrules,c.relhassubclass,c.relispartition, EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t "
                "WHERE t.tgrelid=c.oid AND NOT t.tgisinternal) "
                "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                "WHERE c.relname='"+t.name+"' AND n.nspname='"+self.schema+"'")
            require(len(status)==1 and status[0][0]=="r" and all(
                str(x).lower() in {"f","false","0"} for x in status[0][1:]),
                "Unexpected PostgreSQL trigger, rule, RLS, partition or type")
        elif self.profile.family=="mysql":
            grants=self.query_rows("SHOW GRANTS FOR CURRENT_USER")
            targets={"*.*",(self.cat+".*").lower(),(self.cat+"."+t.name).lower()}
            visible=False
            for (line,) in grants:
                m=re.match(r"GRANT (.+?) ON (.+?) TO ",line,re.I)
                if m and m[2].replace("`","").lower() in targets:
                    visible |= bool(re.search(r"\b(?:ALL PRIVILEGES|TRIGGER)\b",m[1],re.I))
            require(visible,"Trigger visibility unconfirmed. Use a new table in an isolated schema.")
            require(self.scalar("SELECT COUNT(*) FROM information_schema.TRIGGERS WHERE "
                                "TRIGGER_SCHEMA=DATABASE() AND EVENT_OBJECT_TABLE='"+t.name+"'")=="0",
                    "Unexpected trigger on existing target")
        else:
            raise Stop("Existing table writes require proven trigger and row visibility checks")

    def shape(self,d,t,meta):
        # Bind to the exact table where a stable ID exists. Never store vendor DDL in the journal.
        dest=self.qualified(d,t.name)
        if self.profile.family=="mysql":
            ddl=self.query_rows("SHOW CREATE TABLE "+dest)[0][1]
            return signature([meta,re.sub(r"\bAUTO_INCREMENT=\d+\b","",ddl)])
        if self.key=="postgresql":
            identity=self.scalar("SELECT c.oid FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON "
                "n.oid=c.relnamespace WHERE c.relname='"+t.name+"' AND n.nspname='"+self.schema+"'")
            indexes=self.query_rows("SELECT indexname,indexdef FROM pg_catalog.pg_indexes WHERE "
                "schemaname='"+self.schema+"' AND tablename='"+t.name+"' ORDER BY indexname")
            return signature([meta,identity,indexes])
        identity=None
        if self.key=="sqlserver":
            identity=self.scalar("SELECT OBJECT_ID(N'"+dest+"')")
        elif self.key=="oracle":
            identity=self.scalar("SELECT OBJECT_ID FROM ALL_OBJECTS WHERE OWNER='"+self.schema+"' AND OBJECT_TYPE='TABLE' AND OBJECT_NAME='"+t.name+"'")
        indexes=[]
        with closing(self.md.getIndexInfo(self.cat,self.schema,t.name,False,True)) as rs:
            while rs.next():
                if rs.getString("INDEX_NAME") is None:
                    continue
                indexes.append(tuple(str(rs.getString(k) or "") for k in
                    ("INDEX_NAME","NON_UNIQUE","ORDINAL_POSITION","COLUMN_NAME","ASC_OR_DESC")))
        return signature([meta,identity,sorted(indexes)])

    def count(self,d,t):
        return int(self.scalar("SELECT COUNT(*) FROM "+self.qualified(d,t.name)))

    def totals(self,d,t,meta):
        totals=Totals(meta)
        sql="SELECT "+",".join(map(d.q,t.columns))+" FROM "+self.qualified(d,t.name)
        with closing(self.conn.createStatement()) as s:
            s.setFetchSize(-2147483648 if self.key in {"mysql","tdsql"} else 2048)
            with closing(s.executeQuery(sql)) as rs:
                types=tuple(enumerate(totals.types,1))
                get_bytes=rs.getBytes
                get_bool=rs.getBoolean
                was_null=rs.wasNull
                get_dec=rs.getBigDecimal
                get_str=rs.getString
                while rs.next():
                    row=[]
                    for i,typ in types:
                        if typ=="bytes":
                            v=get_bytes(i)
                            row.append(None if v is None else bytes(v))
                        elif typ=="boolean":
                            v=get_bool(i)
                            row.append(None if was_null() else bool(v))
                        elif typ=="number":
                            v=get_dec(i)
                            row.append(None if v is None else str(v.toPlainString()))
                        else:
                            row.append(get_str(i))
                    totals.add(row)
            safe_warnings(s)
        return totals.result()

    def write(self,sql,meta,blocks):
        BigDec=self.J("java.math.BigDecimal")
        Date,Time,Stamp=map(self.J,("java.sql.Date","java.sql.Time","java.sql.Timestamp"))
        # Precompute per-column binding plan once instead of regex-matching kind() on every cell.
        plan=[]
        is_mssql=self.key=="sqlserver"
        for i,col in enumerate(meta,1):
            jdbc_type=col[2]
            k=kind(col[1])
            plan.append((i,jdbc_type,k,is_mssql and jdbc_type in (-9,-15,-16,2011)))
        with closing(self.conn.prepareStatement(sql)) as stmt:
            set_null=stmt.setNull
            set_bytes=stmt.setBytes
            set_bool=stmt.setBoolean
            set_dec=stmt.setBigDecimal
            set_date=stmt.setDate
            set_time=stmt.setTime
            set_ts=stmt.setTimestamp
            set_nstr=stmt.setNString
            set_str=stmt.setString
            add_batch=stmt.addBatch
            for rows in blocks:
                for row in rows:
                    for value,(i,jdbc_type,k,use_nstr) in zip(row,plan):
                        if value is None:
                            set_null(i,jdbc_type)
                        elif type(value) is bytes:
                            set_bytes(i,value)
                        elif type(value) is bool:
                            set_bool(i,value)
                        elif type(value) is Decimal:
                            set_dec(i,BigDec(str(value)))
                        elif jdbc_type==91:
                            set_date(i,Date.valueOf(value))
                        elif jdbc_type==92:
                            set_time(i,Time.valueOf(value))
                        elif jdbc_type==93:
                            set_ts(i,Stamp.valueOf(value.replace("T"," ") if len(value)>10 else value+" 00:00:00"))
                        elif k=="number":
                            set_dec(i,BigDec(value))
                        elif k=="boolean":
                            set_bool(i,field(value,"boolean"))
                        elif k=="bytes":
                            set_bytes(i,bytes.fromhex(field(value,"bytes")))
                        elif use_nstr:
                            set_nstr(i,value)
                        else:
                            set_str(i,value)
                    add_batch()
                counts=stmt.executeBatch()
                require(batch_accepted(self.key,counts,len(rows)),"Batch result mismatch")
                safe_warnings(stmt)
                stmt.clearBatch()
                yield len(rows)

    def clone(self):
        require(self.can_clone and self._secret is not None, "Connection cloning unavailable")
        return JDBC(self._args, self._secret, memory=False)

    def tune_bulk(self, enable=True):
        if self.profile.family == "mysql":
            val = "0" if enable else "1"
            for stmt in (f"SET SESSION foreign_key_checks={val}", f"SET SESSION unique_checks={val}"):
                try:
                    self.execute(stmt)
                except Exception:
                    pass

    def commit(self):
        safe_warnings(self.conn)
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self._secret = None
        try:
            self.rollback()
        finally:
            self.conn.close()


class SQLite:
    key="sqlite"
    can_clone=False
    def tune_bulk(self, enable=True):
        pass
    def __init__(self,a, *, readonly=False):
        p=Path(a.database).resolve(strict=True)
        require(p.is_file() and not a.schema and p!=Path(a.backup).resolve(), "Select an existing SQLite database file")
        require(not p.is_relative_to(Path(__file__).resolve().parents[1]),"Keep data outside the installation")
        self.conn=sqlite3.connect(p.as_uri()+("?mode=ro" if readonly else "?mode=rw"),uri=True,isolation_level=None,timeout=5)
        self.conn.execute("PRAGMA trusted_schema=OFF")
        self.conn.execute("PRAGMA foreign_keys=ON")
        if readonly:
            self.conn.execute("PRAGMA query_only=ON")
            self.conn.execute("BEGIN")
        else:
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA temp_store=MEMORY")
            self.conn.execute("PRAGMA cache_size=-65536")
        st=p.stat()
        self.identity=signature(["sqlite",str(p),st.st_dev,st.st_ino])

    def names(self):
        return {n.lower():n if typ=="table" and "VIRTUAL TABLE" not in (sql or "").upper() else None
                for n,typ,sql in self.conn.execute("SELECT name,type,sql FROM main.sqlite_schema WHERE type IN ('view','table')")}

    def execute(self,sql):
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
        self.conn.execute(sql)

    def qualified(self,d,name):
        return d.q(name)

    def columns(self,d,t):
        cols=list(self.conn.execute("PRAGMA main.table_xinfo("+d.q(t.name)+")"))
        require(tuple(c[1] for c in cols)==t.columns and all(c[6]==0 for c in cols), "Unexpected SQLite columns")
        require(not self.conn.execute("SELECT 1 FROM main.sqlite_schema WHERE tbl_name=? AND type='trigger'",(t.name,)).fetchone(),
                "Unexpected trigger")
        return [(c[1],c[2],*c[3:]) for c in cols]

    def guard_existing(self,d,t):
        self.columns(d,t)

    def shape(self,d,t,meta):
        definitions=list(self.conn.execute("SELECT type,name,rootpage,sql FROM main.sqlite_schema "
            "WHERE tbl_name=? AND type IN ('index','table') ORDER BY type,name",(t.name,)))
        return signature([meta,definitions])

    def count(self,d,t):
        return int(self.conn.execute("SELECT COUNT(*) FROM "+d.q(t.name)).fetchone()[0])

    def totals(self,d,t,meta):
        totals=Totals(meta)
        for row in self.conn.execute("SELECT "+",".join(map(d.q,t.columns))+" FROM "+d.q(t.name)):
            totals.add(row)
        return totals.result()

    def write(self,sql,meta,blocks):
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
        for rows in blocks:
            if any(type(v) is Decimal for v in rows[0]):
                data=[tuple(str(v) if type(v) is Decimal else v for v in row) for row in rows]
            else:
                data=[tuple(str(v) if type(v) is Decimal else v for v in row)
                      if any(type(v) is Decimal for v in row) else row for row in rows]
            require(self.conn.executemany(sql,data).rowcount==len(data), "Unexpected write count")
            yield len(data)

    def rollback(self):
        self.conn.rollback()

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()
