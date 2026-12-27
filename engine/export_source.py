"""Read ordinary tables in the selected catalog. All identifiers are checked and quoted."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from decimal import Decimal
import re

from catalog import PROFILES
import connections
import jdbc_batch
from connections import JDBC, SQLite, kind, safe_warnings
from dump import Stop, ident, require
from logical import Logical, TYPE
from ob import DB


@dataclass
class TableRead:
    columns: tuple
    ddl: str
    indexes: tuple
    rows: object


@contextmanager
def source(a, password):
    if a.engine == 'sqlite':
        with closing(SQLite(a, readonly=True)) as db:
            yield db
    elif a.engine == 'oceanbase-mysql':
        a.local = False
        with closing(DB(a, password, readonly=True)) as db:
            yield db
    else:
        with closing(JDBC(a, password)) as db:
            # Some drivers don't implement this optional hint. All queries below
            # are fixed metadata/SELECT operations, and close always rolls back.
            try:
                db.conn.setReadOnly(True)
            except Exception as exc:
                if not isinstance(exc, db.J('java.sql.SQLFeatureNotSupportedException')):
                    raise
            yield db


def table_names(db):
    if isinstance(db, DB):
        names = [n for n,t in db.objects().items() if t.upper() == 'BASE TABLE']
    elif isinstance(db, SQLite):
        names = [r[1] for r in db.conn.execute('PRAGMA main.table_list')
                 if r[0] == 'main' and r[2] == 'table' and not r[1].lower().startswith('sqlite_')]
    else:
        names = [n for n in db.names().values() if n is not None]
    require(names, '在当前库或模式下未找到可读取的普通表。请检查模式名和只读权限。')
    require(len({n.lower() for n in names}) == len(names), '存在仅大小写不同的表名，请先处理冲突。')
    return sorted(names, key=str.casefold)


class Dialect:
    q = Logical.q

    def __init__(self, key):
        self.key = key
        self.family = PROFILES[key].family
        self.mysql = self.family == 'mysql'
        if key == 'oceanbase-mysql':
            self.q = ident

    def cols(self, names):
        return '(' + ', '.join(map(self.q, names)) + ')'


def sql_type(col, dialect):
    name, typ, code, width, scale, nullable = col
    typ = ' '.join(str(typ).upper().split())
    aliases = {'CHARACTER VARYING':'VARCHAR', 'BINARY VARYING':'VARBINARY',
               'CHARACTER LARGE OBJECT':'CLOB', 'BINARY LARGE OBJECT':'BLOB',
               'INT2':'SMALLINT', 'INT4':'INTEGER', 'INT8':'BIGINT',
               'FLOAT4':'REAL', 'FLOAT8':'DOUBLE PRECISION', 'BOOL':'BOOLEAN',
               'BPCHAR':'CHAR', 'TIMESTAMP WITHOUT TIME ZONE':'TIMESTAMP',
               'TIME WITHOUT TIME ZONE':'TIME'}
    typ = 'DATE' if dialect.key == 'gaussdb' and typ == 'DATEA' else aliases.get(typ, typ)
    require(TYPE.fullmatch(typ), '当前列类型无法生成可靠的建表语句，请调整表范围或使用原生导出。')
    if typ in {'VARCHAR','NVARCHAR','VARBINARY','NCHAR','CHAR','CHARACTER','VARCHAR2','NVARCHAR2','BINARY'}:
        if width > 999999 and dialect.family == 'tsql' and typ.startswith(('VAR','NVAR')):
            typ += '(MAX)'
        elif width > 999999 and dialect.key == 'h2' and typ in {'VARCHAR','VARBINARY'}:
            pass  # Unbounded H2 column.
        elif width > 999999 and dialect.family == 'pg' and typ == 'VARCHAR':
            pass
        else:
            require(0 < width <= 999999, '列长度不明确，请检查表结构。')
            typ += f'({width})'
    elif typ in {'NUMERIC','DECIMAL','DEC','NUMBER'} and 0 < width <= 999999:
        require(0 <= scale <= 9999, '暂不支持负数或过大的小数位数。')
        typ += f'({width},{scale})'
    elif typ in {'TIMESTAMP','TIME','DATETIME2'} and dialect.key not in ('derby','sqlserver'):
        if 0 <= scale <= 9:
            typ += f'({scale})'
    return dialect.q(name) + ' ' + typ + (' NOT NULL' if nullable == 0 else '')


def index_column(key, value, meta):
    # Xugu returns quoted columns from getIndexInfo and uppercase names
    # from getPrimaryKeys. Resolve both against the actual SELECT metadata.
    if key != 'xugu':
        return value
    require(isinstance(value,str), '缺少索引列，无法导出。')
    match = re.fullmatch(r'"([\w$#-]{1,128})"',value)
    name = match[1] if match else value
    columns = [col[0] for col in meta if col[0].casefold() == name.casefold()]
    require(re.fullmatch(r'[\w$#-]{1,128}',name) and len(columns)==1,
            '无法唯一确定索引列，请使用原生导出。')
    return columns[0]


def structure(db, d, name, meta):
    """Portable core only. Never apply defaults, expressions or constraint code from metadata."""
    defs = [sql_type(col,d) for col in meta]
    primary = []
    with closing(db.md.getPrimaryKeys(db.cat, db.schema, name)) as rs:
        while rs.next():
            primary.append((rs.getInt('KEY_SEQ'), index_column(d.key,rs.getString('COLUMN_NAME'),meta)))
    pk = tuple(n for _, n in sorted(primary))
    if pk:
        defs.append('PRIMARY KEY ' + d.cols(pk))
    groups = {}
    with closing(db.md.getIndexInfo(db.cat, db.schema, name, False, True)) as rs:
        while rs.next():
            idx = rs.getString('INDEX_NAME')
            if idx is None:
                continue
            col = index_column(d.key,rs.getString('COLUMN_NAME'),meta)
            require(col and not rs.getString('FILTER_CONDITION') and rs.getString('ASC_OR_DESC') != 'D',
                    '表达式、降序或过滤索引需要原生导出。')
            groups.setdefault((idx, not rs.getBoolean('NON_UNIQUE')), []).append((rs.getInt('ORDINAL_POSITION'), col))
    indexes = []
    for (idx, unique), items in groups.items():
        cols = tuple(n for _, n in sorted(items))
        if unique and cols == pk:
            continue
        keyword = 'UNIQUE ' if unique else ''
        indexes.append('CREATE ' + keyword + 'INDEX ' + d.q(idx) + ' ON ' + d.q(name) + ' ' + d.cols(cols))
    return 'CREATE TABLE ' + d.q(name) + ' (\n  ' + ',\n  '.join(defs) + '\n)', tuple(indexes)


def jdbc_rows(rs, meta):
    types = [kind(col[1]) if col[2] not in (-2,-3,-4,2004) else 'bytes' for col in meta]
    if connections._BATCH_IO is not None:
        yield from jdbc_batch.read_rows(connections._BATCH_IO,rs,types)
        return
    while rs.next():
        row = []
        for i, typ in enumerate(types, 1):
            if typ == 'bytes':
                val = rs.getBytes(i)
                row.append(None if val is None else bytes(val))
            elif typ == 'boolean':
                val = rs.getBoolean(i)
                row.append(None if rs.wasNull() else bool(val))
            elif typ == 'number':
                val = rs.getBigDecimal(i)
                row.append(None if val is None else Decimal(str(val.toPlainString())))
            else:
                row.append(rs.getString(i))
        yield row


@contextmanager
def read_table(db, d, name, only, *, structure_only=False):
    require(not (only and structure_only), '导出内容设置冲突。')
    table = d.q(name)
    ddl, indexes = '', ()
    if isinstance(db, SQLite):
        meta = list(db.conn.execute('PRAGMA main.table_xinfo(' + table + ')'))
        require(meta and all(col[6] == 0 for col in meta), '不支持隐藏列或生成列。')
        cols = tuple(col[1] for col in meta)
        if not only:
            ddl, = db.conn.execute('SELECT sql FROM main.sqlite_schema WHERE type=? AND name=?',
                                   ('table',name)).fetchone()
            indexes = tuple(row[0] for row in db.conn.execute(
                "SELECT sql FROM main.sqlite_schema WHERE type='index' AND tbl_name=? AND sql IS NOT NULL ORDER BY name", (name,)))
        if structure_only:
            yield TableRead(cols, ddl, indexes, ())
            return
        with closing(db.conn.execute('SELECT ' + ','.join(map(d.q, cols)) + ' FROM main.' + table)) as rows:
            yield TableRead(cols, ddl, indexes, rows)
    elif isinstance(db, DB):
        from pymysql.cursors import SSCursor
        ddl = db.one('SHOW CREATE TABLE ' + table)[1]
        if structure_only:
            yield TableRead((), ddl, (), ())
            return
        cursor = db.conn.cursor(SSCursor)
        try:
            cursor.execute('SELECT * FROM ' + table)
            cols = tuple(c[0] for c in cursor.description)
            yield TableRead(cols, ddl, (), cursor)
        except BaseException:
            # An unbuffered cursor would otherwise drain all remaining rows on cancellation.
            db.close()
            raise
        else:
            cursor.close()
    else:
        dest = db.qualified(d, name)
        with closing(db.conn.createStatement()) as stmt:
            with closing(stmt.executeQuery('SELECT * FROM ' + dest + ' WHERE 1=0')) as rs:
                m = rs.getMetaData()
                meta = tuple((m.getColumnName(i), m.getColumnTypeName(i), m.getColumnType(i),
                              m.getPrecision(i), m.getScale(i), m.isNullable(i))
                             for i in range(1, m.getColumnCount()+1))
        cols = tuple(col[0] for col in meta)
        if not only:
            if d.mysql:
                ddl = db.query_rows('SHOW CREATE TABLE ' + dest)[0][1]
            else:
                ddl, indexes = structure(db,d,name,meta)
        if structure_only:
            yield TableRead(cols, ddl, indexes, ())
            return
        sql = 'SELECT ' + connections.projected_columns(d.key,d,meta) + ' FROM ' + dest
        with closing(db.conn.createStatement()) as stmt:
            stmt.setFetchSize(-2147483648 if d.key in ('mysql','tdsql') else 1024)
            with closing(stmt.executeQuery(sql)) as rs:
                yield TableRead(cols, ddl, indexes, jdbc_rows(rs,meta))
                safe_warnings(rs)
            safe_warnings(stmt)
