"""Desktop progress must not invent work, leak identifiers or revive an old ETA."""
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
import local_worker
import portable


class ProgressEvents(unittest.TestCase):
    def setUp(self):
        self.now=100.0
        self.sent=[]
        self.enterContext(patch.object(local_worker.time,"monotonic",side_effect=lambda:self.now))
        self.enterContext(patch.object(local_worker,"send",side_effect=lambda **e:self.sent.append(e)))
        self.enterContext(patch.object(local_worker,"receipt"))
        self.events=local_worker.Events("test")
        self.events.status("resume")
        self.write(rows=500000,tables=3000,attempted_rows=0,write_rows=400000,objects=250)

    def write(self,**values):
        self.now+=2
        self.events.write(json.dumps(values))

    def test_main_write_goal_is_numeric_and_does_not_replace_the_total(self):
        self.write(main_write_rows=390000,attempted_rows=365000,rows_per_second=1000,
                   data_only_eta_seconds=25,table="private_name")
        event=self.sent[-1]
        self.assertEqual(event["write_rows"],400000)
        self.assertEqual(event["main_write_rows"],390000)
        self.assertNotIn("private_name",str(event))
        self.write(attempted_rows=390000,data_only_eta_seconds=None)
        self.assertNotIn("data_only_eta_seconds",self.sent[-1])

    def test_table_updates_do_not_reset_finish(self):
        self.write(attempted_rows=12000,rows_per_second=1000,data_only_eta_seconds=388,
                   table="hidden",rows=12,objects=251)
        self.write(objects=260)
        event=self.sent[-1]
        self.assertNotIn("table",event)
        self.assertEqual(event["rows"],500000)
        self.assertEqual(event["data_only_eta_seconds"],386)
        self.now+=20
        self.write(objects=280)
        self.assertNotIn("data_only_eta_seconds",self.sent[-1])
        self.assertNotIn("rows_per_second",self.sent[-1])

    def test_late_callback_does_not_roll_back_progress(self):
        self.write(attempted_rows=18000,objects=290)
        self.write(attempted_rows=600,objects=252,data_only_eta_seconds=999)
        self.write(attempted_rows=20000,objects=284)
        self.assertEqual(self.sent[-1]["attempted_rows"],20000)
        self.assertEqual(self.sent[-1]["objects"],290)
        self.assertNotIn("data_only_eta_seconds",self.sent[-1])

    def test_overlapping_portable_indexes_clear_only_after_last_build(self):
        db=SimpleNamespace(qualified=lambda d,k:k)
        d=SimpleNamespace(q=str)
        t=SimpleNamespace(name="hidden",rows=12000,indexes=[(False,"ix",("id",))])
        with patch.object(portable,"emit",side_effect=self.write):
            first=portable.index_sql(db,d,t)
            second=portable.index_sql(db,d,t)
            self.assertTrue(next(first).startswith("CREATE INDEX"))
            next(second)
            first.close()
            self.write(attempted_rows=21000,rows_per_second=5000,data_only_eta_seconds=90)
            self.assertEqual(self.sent[-1]["index_active"],1)
            self.assertNotIn("data_only_eta_seconds",self.sent[-1])
            self.assertEqual(list(second),[])
            self.assertEqual(self.sent[-1]["index_active"],0)
            self.assertNotIn("data_only_eta_seconds",self.sent[-1])
            self.assertNotIn("hidden",str(self.sent))

    def test_index_and_verify_have_no_write_eta(self):
        self.write(attempted_rows=18000,rows_per_second=5000,data_only_eta_seconds=78)
        self.write(indexing="hidden",rows=7)
        self.assertEqual(self.sent[-1]["index_active"],1)
        self.assertNotIn("rows_per_second",self.sent[-1])
        self.write(attempted_rows=19000,rows_per_second=10,data_only_eta_seconds=1024)
        self.assertNotIn("data_only_eta_seconds",self.sent[-1])
        self.write(indexed=True)
        self.assertEqual(self.sent[-1]["index_active"],0)
        self.write(attempted_rows=21000,rows_per_second=50,data_only_eta_seconds=922)
        self.events.status("verify")
        self.write(checked_tables=820)
        self.assertEqual(self.sent[-1]["checked_tables"],820)
        for field in ("index_active","data_only_eta_seconds","rows_per_second"):
            self.assertNotIn(field,self.sent[-1])


if __name__=="__main__":
    unittest.main()
