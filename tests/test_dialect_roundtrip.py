"""Offline SQL codec coverage for every advertised dialect, without opening a connection."""
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"engine"))
from catalog import PROFILES
from dump import Dump, Stop
from export_source import Dialect, TableRead
from exporter import Progress, write_table, literal
from logical import Logical
from ob import packets


class Dialects(unittest.TestCase):
    def test_mysql_export_escape_order_and_number_bounds(self):
        d=Dialect("mysql")
        table=str.maketrans({"\\":r"\\","'":"''","\0":r"\0","\n":r"\n","\r":r"\r","\x1a":r"\Z"})
        for text in ["", "\\0\\Z", "\\'\n\r\0\x1a", "🌱;Ｏ'Brien","".join(map(chr,range(256)))]:
            self.assertEqual(literal(text,d),"'"+text.translate(table)+"'")
        self.assertEqual(literal(-42,d),"-42")
        self.assertEqual(literal(True,d),"1")
        self.assertEqual(literal("🌱'1",Dialect("sqlserver")),"N'🌱''1'")
        for value in (10**1023,Decimal("-Infinity"),float("nan")):
            with self.assertRaises(Stop):
                literal(value,d)
        with self.assertRaises(Stop):
            literal("a\0b",Dialect("postgresql"))

    def test_db2_primary_key_nullability(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/"db2.sql"
            p.write_text("""CREATE TABLE basic (id INTEGER PRIMARY  KEY, label VARCHAR(20) DEFAULT 'PRIMARY KEY');
CREATE TABLE composite (a INTEGER, "b" INT NOT NULL, c INT UNIQUE, CONSTRAINT pk PRIMARY KEY(a,"b"));
CREATE TABLE late (a INTEGER, b INT, c INT DEFAULT NULL);
ALTER TABLE late ADD PRIMARY KEY (a,b);
""",encoding="utf8")
            db = Logical(p,"db2")
            self.assertEqual(db.tables["basic"].ddl,
                             '"ID" INTEGER NOT NULL PRIMARY  KEY, "LABEL" VARCHAR(20) DEFAULT \'PRIMARY KEY\'')
            self.assertEqual(db.tables["composite"].ddl,
                             '"A" INTEGER NOT NULL, "b" INT NOT NULL, "C" INT UNIQUE')
            self.assertEqual(db.tables["late"].ddl,
                             '"A" INTEGER NOT NULL, "B" INT NOT NULL, "C" INT DEFAULT NULL')
            self.assertNotIn("NOT NULL",Logical(p,"oracle").tables["basic"].ddl)
            for clause in ("NULL PRIMARY KEY", "PRIMARY KEY DEFAULT NULL", "NULL, PRIMARY KEY(id)"):
                p.write_text(f"CREATE TABLE bad (id INTEGER {clause});",encoding="utf8")
                with self.assertRaisesRegex(Stop,"cannot be nullable"):
                    Logical(p,"db2")

    def test_every_dialect_writer_and_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            cols=('id','label','qty')
            rows=[(i,None if i%11==0 else f"O'Brien;中文\\{i}\nline",Decimal('100000000000012.350'))
                  for i in range(1,1004)]
            for key in PROFILES:
                with self.subTest(engine=key):
                    d=Dialect(key)
                    name='test_data'
                    text={'tsql':'NVARCHAR','oracle':'VARCHAR2'}.get(d.family,'VARCHAR')
                    ddl=(f'CREATE TABLE {d.q(name)} ({d.q(cols[0])} INTEGER NOT NULL,'
                         f'{d.q(cols[1])} {text}(100),{d.q(cols[2])} DECIMAL(22,3),'
                         f'PRIMARY KEY ({d.q(cols[0])}))')
                    target=Path(folder)/(key+'.sql')
                    with target.open('xb') as out:
                        progress=Progress(lambda **kw:None,lambda:False)
                        written=write_table(out,TableRead(cols,ddl,(),rows),d,name,False,progress)
                    self.assertEqual(written,len(rows))
                    self.assertEqual(progress.rows,len(rows))
                    if key=='oceanbase-mysql':
                        tab=Dump(target).tables[name]
                        with target.open('rb') as f:
                            data=list(packets(tab,f,0,2*1024**2))
                        self.assertEqual(sum(item[2] for item in data),len(rows))
                        self.assertTrue(all(item[1]==cols for item in data))
                        self.assertEqual(len(tab.batches),3)
                    else:
                        doc=Logical(target,key)
                        self.assertEqual(list(doc.rows(doc.tables[name])),rows)
