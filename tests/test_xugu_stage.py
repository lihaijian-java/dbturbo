"""Staging protocol tests using a real SQLite transaction and a stub test catalog."""
from contextlib import closing, redirect_stdout
import io
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from connections import SQLite
from dump import Stop
from export_source import index_column
from job import Journal
from logical import Logical
from portable import execute
import xugu_stage


class Catalog(SQLite):
    key = "xugu"

    def query_rows(self, sql):
        match = re.fullmatch("SELECT SCHEMA_ID,TABLE_ID FROM USER_TABLES WHERE TABLE_NAME='(DBT_[A-F0-9]{24})'",sql)
        assert match
        return self.conn.execute("SELECT 1,rootpage FROM sqlite_schema WHERE type='table' AND name=?",match.groups()).fetchall()

    def scalar(self, sql):
        assert sql.startswith("SELECT COUNT(*) FROM USER_TRIGGERS ")
        return self.conn.execute("SELECT COUNT(*) FROM sqlite_schema WHERE type='trigger'").fetchone()[0]


class Staging(unittest.TestCase):
    def setUp(self):
        base=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(xugu_stage,"LIMIT",12))
        sql=base/"test.sql"
        sql.write_text("CREATE TABLE sample (id INTEGER PRIMARY KEY, amount INTEGER);\n"+
                       "".join(f"INSERT INTO sample VALUES ({i},{i});\n" for i in range(27))+
                       "CREATE INDEX amount_idx ON sample(amount);\n",encoding="utf8")
        database=base/"db"
        database.touch()
        self.args=SimpleNamespace(database=str(database),schema=None,backup=str(sql),engine="xugu",
                                  parallel=1,keep=[],keep_before=None,replace=[],batch_size=5)
        self.dump=Logical(sql, "xugu")
        self.job=base/"job"
        self.db=self.enterContext(closing(Catalog(self.args)))

    def op(self,cmd):
        self.args.command=cmd
        with Journal(self.job) as j, redirect_stdout(io.StringIO()) as output:
            execute(self.db,self.dump,self.args,j)
        return output.getvalue()

    def pause(self):
        update=Journal.update
        def pausing(j,k,s,phase,**kwargs):
            update(j,k,s,phase,**kwargs)
            if phase=="stage_ready" and s["rows"]==12:
                raise Stop("pause confirmed")
        with patch.object(Journal,"update",pausing),self.assertRaisesRegex(Stop,"pause confirmed"):
            self.op("restore")
        self.assertNotIn("sample",self.db.names())
        st=Journal(self.job).part("sample")
        self.assertEqual(st["phase"],"stage_ready")
        return st["stage"]

    def test_resume_and_table_progress(self):
        stage=self.pause()
        out=self.op("resume")
        self.assertIn('"write_rows": 15',out)
        self.assertNotIn(stage.lower(),self.db.names())
        self.assertEqual(self.db.conn.execute("SELECT SUM(amount) FROM sample").fetchone(),(351,))
        self.op("verify")

    def test_no_replay_after_unknown_commit(self):
        commit=self.db.commit
        def lost_receipt():
            commit()
            if Journal(self.job).part("sample").get("phase")=="stage_committing":
                raise OSError("connection closed")
        with patch.object(self.db,"commit",lost_receipt),self.assertRaises(OSError):
            self.op("restore")
        with self.assertRaisesRegex(Stop,"Uncertain staging"):
            self.op("resume")
        self.assertNotIn("sample",self.db.names())

    def test_detect_changed_data(self):
        stage=self.pause()
        self.db.conn.execute(f'UPDATE "{stage}" SET amount=-1 WHERE id=3')
        with self.assertRaisesRegex(Stop,"data drift"):
            self.op("resume")
        self.assertNotIn("sample",self.db.names())

    def test_existing_destination_refused(self):
        stage=self.pause()
        self.db.conn.execute("CREATE TABLE sample(old INTEGER)")
        with self.assertRaisesRegex(Stop,"Target or staging"):
            self.op("resume")
        self.assertIn(stage.lower(),self.db.names())
        self.assertEqual(self.db.conn.execute("SELECT old FROM sample").fetchall(),[])

    def test_index_column_resolves_only_unambiguous_real_columns(self):
        meta=[("Id",),("label",)]
        self.assertEqual(index_column("xugu",'"LABEL"',meta),"label")
        self.assertEqual(index_column("xugu","ID",meta),"Id")
        self.assertEqual(index_column("derby","ID",meta),"ID")
        for expr in ('"label" DESC','"a"',None,'UPPER(label)'):
            with self.assertRaises(Stop):
                index_column("xugu",expr,meta)
        with self.assertRaises(Stop):
            index_column("xugu","ID",meta+[("id",)])


if __name__=="__main__":
    unittest.main()
