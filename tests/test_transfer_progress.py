"""The desktop observer counts work without recording object names in receipts."""
import gzip
import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'engine'))
import backups
import exporter
import stage_progress as stages
from connections import SQLite, projected_columns, kind
from dump import Dump, Stop, review_digest
from export_source import Dialect, sql_type
from logical import Logical


class Transfer(unittest.TestCase):
    def setUp(self):
        self.work=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.events=[]

    def observe(self,*params,**kwargs):
        return stages.observe(lambda *event:self.events.append(event),*params,**kwargs)

    def test_progress_runs_on_parsed_bytes_and_second_fingerprint_check(self):
        sql=self.work/'sample.sql'
        raw=(b"CREATE TABLE sample (id INTEGER PRIMARY KEY, label VARCHAR(80));\n"+
             b"INSERT INTO sample VALUES (1,'sample label');\n"*35000)
        sql.write_bytes(raw)
        for parser in (Dump,lambda f:Logical(f,"sqlite")):
            self.events.clear()
            with self.observe(),patch.object(stages,"monotonic",side_effect=range(500)):
                d=parser(sql)
                stages.set_phase("restore")
                with sql.open("rb") as f:self.assertEqual(review_digest(f),d.digest)
            self.assertEqual(d.digest,hashlib.sha256(raw).hexdigest())
            for stage in ("scan","fingerprint"):
                shown=[(p,n,t) for p,s,n,t in self.events if s==stage]
                self.assertEqual(shown[0][1:],(0,len(raw)))
                self.assertEqual(shown[-1][1:],(len(raw),len(raw)))
                self.assertTrue(any(0<n<len(raw) for _,n,_ in shown))
                self.assertEqual(shown,sorted(shown))
            self.assertNotIn("sample label",str(self.events))

    def test_independent_archive_progress_and_cancellation_cleanup(self):
        data=b"CREATE TABLE x(k INTEGER);\n"+b" "*2**21
        z=self.work/"sample.zip"
        with zipfile.ZipFile(z,'w',zipfile.ZIP_DEFLATED) as out:
            out.writestr("data.sql",data)
        g=self.work/"sample.sql.gz"
        g.write_bytes(gzip.compress(data))
        for archive in (z,g):
            self.events.clear()
            with self.observe(),patch.object(stages,"monotonic",side_effect=range(100)):
                with backups.prepare(archive) as f:
                    self.assertEqual(f.read_bytes(),data)
            self.assertFalse(f.exists())
            self.assertEqual(self.events[-1][1:],("unpack",len(data),len(data) if archive==z else 0))
        self.events.clear()
        with self.observe(lambda:len(self.events)>=2),patch.object(stages,"monotonic",side_effect=range(100)):
            with self.assertRaises(stages.Cancelled),backups.prepare(z):
                self.fail("cancelled read was accepted")
        self.assertFalse(stages.observing())

    def test_controls_end_before_writing_and_no_preview_during_restore(self):
        d=SimpleNamespace(tables={str(n):SimpleNamespace(name=f"t{n}",rows=n) for n in range(260)})
        actions=dict.fromkeys(d.tables,"keep")
        chunks=[]
        with self.observe(preview=chunks.append):
            stages.review(d,actions)
            stages.set_phase("restore")
            stages.review(d,actions)
        self.assertEqual(list(map(len,chunks)),[128,128,4])
        self.assertEqual(chunks[-1][-1],("t259",259,"keep"))
        self.assertEqual(self.events,[])
        with self.observe(lambda:True):
            with self.assertRaises(stages.Cancelled):stages.set_phase("confirm")
            stages.set_phase("restore")
            stages.report("connect")
            self.assertEqual(self.events,[("restore","connect",0,0)])

    def source(self):
        db=self.work/'source.sqlite'
        with closing(sqlite3.connect(db)) as conn:
            conn.executescript("CREATE TABLE objects (id INTEGER PRIMARY KEY, label TEXT);"
                               "CREATE TABLE empty_table (qty INTEGER);"
                               "CREATE INDEX ix ON objects(label);")
            conn.executemany("INSERT INTO objects VALUES (?,?)",((n,"private synthetic data"+str(n)) for n in range(2200)))
            conn.commit()
        return SimpleNamespace(database=str(db),engine="sqlite",backup=str(self.work/'other'),schema=None)

    def export(self,args,settings,cancel=lambda:False):
        exporter.export_request(args,None,settings,ROOT,lambda **msg:self.events.append(msg),cancel)

    def test_schema_export_never_selects_user_data_and_retains_indexes(self):
        a=self.source()
        dest=self.work/'structure.sql'
        log=[]
        init=SQLite.__init__
        def attach(db,*args,**kwargs):
            init(db,*args,**kwargs)
            db.conn.set_trace_callback(log.append)
        with patch.object(SQLite,'__init__',attach):
            self.export(a,dict(file=str(dest),structure_only=True))
        parsed=Logical(dest,'sqlite')
        self.assertEqual(self.events[-1]['rows'],0)
        self.assertEqual(len(parsed.tables),2)
        self.assertEqual(len(parsed.tables['objects'].indexes),1)
        self.assertNotIn("INSERT",dest.read_text())
        self.assertFalse(any('FROM MAIN."OBJECTS"' in q.upper() or "COUNT(" in q.upper() for q in log))
        with self.assertRaises(Stop):
            self.export(a,dict(file=str(self.work/'bad.sql'),structure_only=True,data_only=True))

    def test_archive_passes_report_their_own_independent_byte_counters(self):
        dest=self.work/'result.zip'
        self.export(self.source(),dict(file=str(dest)))
        with zipfile.ZipFile(dest) as file:
            actual=file.read('backup.sql')
        self.assertEqual(self.events[-1]['sha256'],hashlib.sha256(actual).hexdigest())
        self.assertEqual(self.events[-1]['rows'],2200)
        self.assertNotIn("private synthetic data",str(self.events))
        for stage in ("checking","compress","check_zip"):
            counts=[(e['units'],e['total_units']) for e in self.events if e.get('stage')==stage]
            self.assertEqual(counts[0],(0,len(actual)))
            self.assertEqual(counts[-1],(len(actual),len(actual)))
        self.assertEqual(self.events[-2]['stage'],'publishing')

    def test_cancel_on_validation_never_publishes(self):
        dest=self.work/'cancel.zip'
        self.export(self.source(),dict(file=str(dest)),lambda:any(e.get('stage')=='checking' for e in self.events))
        self.assertEqual(self.events[-1]['phase'],'cancelled')
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.work.glob('.sqlrk-*')),[])

    def test_large_name_list_stays_within_pipe_limit_and_roundtrips(self):
        names = [f"table_{i:05}_"+"数据"*24 for i in range(3103)]
        self.assertGreater(len(json.dumps(names)), 512*1024)
        events = []
        exporter.send_catalog(names,lambda **e:events.append(e))
        self.assertTrue(all(len(json.dumps(row))<512*1024 for row in events))
        flat = [name for row in events[:-1] for name in row['names']]
        self.assertEqual(exporter.checked_catalog(flat, events[-1]), names)
        with self.assertRaises(Stop):
            exporter.checked_catalog(flat[:-1],events[-1])
        packet = exporter.selection_packet(names,names[::2])
        self.assertLess(len(json.dumps(packet)),1000)
        self.assertEqual(exporter.resolve_selection(names,packet),names[::2])
        with self.assertRaises(Stop):
            exporter.resolve_selection(names[::-1], packet)
        with self.assertRaises(Stop):
            exporter.resolve_selection(names,dict(packet,picked=packet['picked'][:-2]+'ff'))
        with self.assertRaises(Stop):
            exporter.resolve_selection(names,dict(packet,picked=''))
        with self.assertRaises(Stop):
            exporter.resolve_selection(names, [names[0],names[0]])

    def test_gauss_datea_projection_keeps_time_separate_from_text(self):
        meta=[('created','datea',91,29,0,1),('memo','varchar',12,32,0,1)]
        self.assertEqual(kind('datea'),'date')
        d=Dialect('gaussdb')
        self.assertEqual(projected_columns('gaussdb',d,meta),'CAST("created" AS TIMESTAMP),"memo"')
        self.assertEqual(projected_columns('postgresql',d,meta),'"created","memo"')
        self.assertEqual(sql_type(meta[0],d),'"created" DATE')
