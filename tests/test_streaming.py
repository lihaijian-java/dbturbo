"""Regression tests for the compact SQL indexes and export publication."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from hashlib import sha256
import sqlite3
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'engine'))
from dump import Dump, Stop, parsed_backup
from logical import Logical
from ob import packets
from export_source import Dialect, source
from exporter import export_request, literal, publish


class Streaming(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        self.path = self.dir/'sample.sql'

    def test_runs_with_different_column_orders(self):
        self.path.write_text("""CREATE TABLE logs(id INTEGER, note TEXT);
INSERT INTO logs (note,id) VALUES ('A;B',1);
-- inside group
INSERT INTO logs (note,id) VALUES ('C''D',2),('F',3);
INSERT INTO logs VALUES (4,'end');
CREATE TABLE a(id INTEGER);
INSERT INTO a VALUES (6);INSERT INTO a VALUES (7);
INSERT INTO logs VALUES (8,'final');""",encoding='utf8')
        dump = Logical(self.path,'sqlite')
        self.assertEqual(3,len(dump.tables['logs'].pieces))
        self.assertEqual([(1,'A;B'),(2,"C'D"),(3,'F'),(4,'end'),(8,'final')],list(dump.rows(dump.tables['logs'])))
        self.assertEqual([(6,),(7,)],list(dump.rows(dump.tables['a'])))
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b'C', b'E'))
        with self.assertRaises(Stop):
            list(dump.rows(dump.tables['logs']))

    def test_review_cache_rejects_same_length_change(self):
        args = SimpleNamespace(backup=self.path,engine='sqlite',database='test',source_db=None,data_only=False,parsed_cache={})
        self.path.write_bytes(b'CREATE TABLE a(id INTEGER);INSERT INTO a VALUES (1);')
        original = parsed_backup(args,lambda:Logical(self.path,'sqlite'))
        self.assertIs(original, parsed_backup(args,lambda:None))
        self.path.write_bytes(self.path.read_bytes().replace(b'1',b'2'))
        with self.assertRaises(Stop):
            parsed_backup(args,lambda:None)

    def test_large_input_and_resume_numbering(self):
        rows=22000
        data=("CREATE TABLE "+chr(96)+"samples"+chr(96)+" ("+chr(96)+"v"+chr(96)+" VARCHAR(512));\n")
        row=("INSERT INTO samples VALUES ('"+"x"*490+"');\n").encode()
        self.path.write_bytes(data.encode()+row*rows)
        parsed=Logical(self.path,'mysql')
        self.assertLess(len(parsed.tables['samples'].pieces),20)
        self.assertEqual(rows,sum(1 for _ in parsed.rows(parsed.tables['samples'])))
        backup=Dump(self.path)
        t=backup.tables['samples']
        self.assertEqual(rows,len(t.batches))
        self.assertEqual(7,sum(x.rows for x in t.batches[:7]))
        self.assertEqual(sha256(row[:-1]).digest(),t.batches[-1].digest)
        with self.path.open('rb') as f:
            parts=list(packets(t,f,rows-23,2700))
        self.assertEqual(23,sum(n for _,_,n,_ in parts))
        self.assertEqual(rows,parts[-1][0])
        self.assertEqual(parsed.digest,backup.digest)

    def test_copy_and_insert(self):
        self.path.write_bytes(b"CREATE TABLE t (a int); INSERT INTO t VALUES (1);\nCOPY t(a) FROM stdin;\n2\n3\n\\.\nINSERT INTO t VALUES (4);")
        d=Logical(self.path,'postgresql')
        self.assertEqual([(1,),('2',),('3',),(4,)],list(d.rows(d.tables['t'])))

    def test_tampered_rows_not_accepted(self):
        for invalid in ("('test');DELETE FROM a;", "(fn());", "(2,3);","(NULL) RETURNING a;"):
            self.path.write_text("CREATE TABLE a(v TEXT);INSERT INTO a VALUES ('ok');INSERT INTO a VALUES "+invalid,encoding="utf8")
            with self.assertRaises(Stop):
                Logical(self.path,'sqlite')

    def test_mysql_escapes(self):
        d=Dialect('mysql')
        raw="a\\b';\n\0;\x1a"
        self.path.write_text("CREATE TABLE t (a VARCHAR(30), b BLOB);INSERT INTO t VALUES ("+
                             literal(raw,d)+","+literal(b'\0\xff',d)+");",encoding='utf8',newline='\n')
        parsed=Logical(self.path,'mysql')
        self.assertEqual([(raw,b'\0\xff')],list(parsed.rows(parsed.tables['t'])))

    def test_atomic_output(self):
        self.path.write_bytes(b'existing')
        temp=self.dir/'partial'
        temp.write_bytes(b'new')
        with self.assertRaises(Stop):
            publish(temp,self.path)
        self.assertEqual(b'existing',self.path.read_bytes())

    def test_source_is_read_only_and_cleanup_on_failure(self):
        path=self.dir/'in.sqlite'
        with closing(sqlite3.connect(path)) as db:
            db.executescript('CREATE TABLE t(id INTEGER, memo TEXT); INSERT INTO t VALUES (1,"test");')
            db.execute('INSERT INTO t VALUES (2,?)',('n\0l',))
            db.commit()
        args=SimpleNamespace(engine='sqlite',database=str(path),backup='example.sql',schema=None)
        with source(args,'') as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.conn.execute('DELETE FROM t')
        for subset in (['missing'],['t'],['t','t'],['t; drop table t'],[]):
            with self.assertRaises(Stop):
                export_request(args,'',dict(file=str(self.path),tables=subset),ROOT,lambda **m:None,lambda:False)
            self.assertFalse(self.path.exists())
            self.assertFalse(list(self.dir.glob('.sqlrk-*')))

if __name__=='__main__':
    unittest.main()
