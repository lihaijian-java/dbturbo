"""Backpressure, packet boundaries and safe fallback for OceanBase."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import sys
import tempfile
import threading
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'engine'))
import job
import ob
from dump import Dump
from write_budget import WriteBudget


class WriterTests(unittest.TestCase):
    def test_limits_follow_pressure_and_recover_gradually(self):
        b=WriteBudget(8)
        b.observe([(50,1000,50,900),(200,1000,100,900)])
        self.assertEqual(b.limit,4)
        b.observe([(490,1000,380,850)])
        self.assertEqual(b.limit,4)
        b.observe([(560,1000,380,850)])
        self.assertEqual(b.limit,3)
        b.observe([(620,1000,400,500)])
        self.assertEqual(b.limit,2)
        b.observe([(840,1000,400,500)])
        self.assertEqual(b.limit,1)
        b.observe([(100,1000,100,850)])
        self.assertEqual(b.limit,1)
        for _ in range(16):
            b.feedback(.1)
        self.assertEqual(b.limit,4)
        b.feedback(4)
        self.assertEqual(b.limit,2)
        b.observe([(100,3*1024**3,100,900)])
        for _ in range(110):
            b.feedback(.2)
        self.assertEqual(b.limit,8)

    def test_large_writer_cannot_barge_in_front_of_queued_tables(self):
        b=WriteBudget(1)
        b.next_sample=float("inf")
        blocked=threading.Event()
        before=b.condition.wait
        def wait(*args,**kwargs):
            blocked.set()
            return before(*args,**kwargs)
        b.condition.wait=wait
        order=[]
        def run(name):
            with b.slot(None):
                order.append(name)
        helpers=[]
        with b.slot(None):
            for name in ("first","second","third"):
                blocked.clear()
                t=threading.Thread(target=run,args=(name,),daemon=True)
                t.start()
                helpers.append(t)
                self.assertTrue(blocked.wait(3))
                with b.condition:
                    self.assertEqual(len(b.pending),len(helpers))
        # The original writer immediately asks for its next packet.
        run("large")
        for t in helpers:
            t.join(3)
            self.assertFalse(t.is_alive())
        self.assertEqual(order,["first","second","third","large"])
        self.assertFalse(b.pending)
        self.assertEqual(b.active,0)

    def test_no_catalog_privileges_and_no_automatic_replay(self):
        db=Mock()
        db.all.side_effect=PermissionError('not available')
        db.write_budget=b=WriteBudget(4)
        db.write.side_effect=RuntimeError('commit unknown')
        with self.assertRaisesRegex(RuntimeError,'commit unknown'):
            job._insert(db,'tab',('id',),b'(1)',1)
        self.assertEqual(b.active,0)
        db.write.assert_called_once()
        self.assertIsNone(job._insert(db,'tab',('id',),b'(2)',1,lambda:True))
        db.write.assert_called_once()
        db.all.assert_called_once()
        self.assertEqual(b.active,0)
        self.assertNotIn('memstore_pct',b.snapshot())

    def test_coalescer_respects_statement_and_recovery_ranges(self):
        with tempfile.TemporaryDirectory() as base:
            p=Path(base)/'sample.sql'
            chunk='INSERT INTO t VALUES '+','.join('(1)' for _ in range(3000))+';\n'
            p.write_text('CREATE TABLE t (id INT);\n'+chunk*7,encoding='utf8')
            t=Dump(p).tables['t']
            with p.open('rb') as f:
                self.assertEqual([x[2] for x in ob.packets(t,f,0,2**22)],[6000,6000,6000,3000])
                parts=list(ob.packets_for_ranges(t,f,[(1,4),(5,7)],2**22))
            self.assertEqual([(x[0],x[1],x[3]) for x in parts],[(1,3,6000),(3,4,3000),(5,7,6000)])

    def test_lane_split_requires_small_tenant_and_substantial_catalog(self):
        split=job._mixed_lanes
        budget=WriteBudget(8)
        self.assertEqual(split(8,3102,6576935,None),4)
        self.assertEqual(split(8,3102,6576935,budget),4)
        budget.observe([(100,3*1024**3,100,900)])
        self.assertEqual(split(8,3102,6576935,budget),4)
        budget.observe([(100,858993440,100,900)])
        self.assertEqual(split(8,3102,6576935,budget),2)
        self.assertEqual(split(8,3199,600000,budget),2)
        self.assertEqual(split(8,12,450525,budget),4)
        self.assertEqual(split(8,127,17000,budget),4)
        self.assertEqual(split(8,128,10000000,budget),4)
        self.assertEqual(split(2,3102,6576935,budget),1)
        self.assertEqual(split(4,3102,6576935,budget),2)

    def test_dominant_table_gate_uses_the_remaining_work(self):
        budget=WriteBudget(8)
        budget.observe([(100,858993440,100,900)])
        def first(rows,small=3102,done=0,extra=3005,db=budget,workers=8,count=1):
            work=[(1,'t',SimpleNamespace(rows=rows))]*count
            return job._load_main_first(work,small,{'t':done},rows-done+extra,db,workers)
        self.assertTrue(first(6_573_930))
        self.assertTrue(first(6_573_930,done=1_000_000))
        self.assertFalse(first(6_573_930,done=6_500_000))
        self.assertFalse(first(6_573_930,db=None))
        self.assertFalse(first(6_573_930,workers=2))
        self.assertFalse(first(6_573_930,count=2))
        self.assertFalse(first(6_573_930,small=12))
        self.assertFalse(first(6_573_930,extra=2_000_000))
        self.assertFalse(first(596_915,small=3199))
        budget.observe([(100,3*1024**3,100,900)])
        self.assertFalse(first(6_573_930))

    def test_index_path_preserves_uniqueness(self):
        for size,kind,want in ((5000000,'KEY',False),(2**28,'KEY',True),(2**28,'UNIQUE KEY',False)):
            table=SimpleNamespace(rows=25000,size=size,create=lambda _: 'all',
                                  create_deferred=lambda _: ('partial',(kind+' ix (id)',)))
            sql,items=job._create_for_load(table,'tab')
            self.assertEqual(bool(items),want)
            self.assertEqual(sql,'partial' if want else 'all')
