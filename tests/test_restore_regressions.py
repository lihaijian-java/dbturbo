"""Timing, background readers, recovery and scheduling regressions. All fixtures are synthetic."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from dump import Dump, Stop
from test_perf_engine import FakeOBConn, FakeOBServer
from job import Journal, WriteMeter
import job
from portable import load_table, short_restore
import ob


class RestoreRegressions(unittest.TestCase):
    def test_broken_rollback_keeps_loading_checkpoint_and_original_cause(self):
        db=Mock(key="gaussdb")
        d=Mock(data_only=False)
        d.q.side_effect=lambda col:col
        t=SimpleNamespace(name="typed_rows",rows=1,columns=["id"])
        db.qualified.return_value="typed_rows"
        db.columns.return_value=[("id","INTEGER",4)]
        db.shape.return_value="shape"
        db.count.return_value=0
        journal=Mock()
        initial={"phase":"empty","shape":"shape"}
        failure=ValueError("synthetic driver detail")
        db.write.side_effect=failure
        db.rollback.side_effect=ConnectionError("closed")
        with self.assertRaisesRegex(Stop,"无法确认回滚") as caught:
            load_table(db,d,t,"t",journal,initial,SimpleNamespace(batch_size=16),lambda n:None)
        self.assertIs(caught.exception.__cause__, failure)
        self.assertNotIn("synthetic driver detail",str(caught.exception))
        db.rollback.assert_called_once()
        db.commit.assert_not_called()
        journal.update.assert_called_once_with("t",initial,"loading",rows=0)
        journal.record.assert_not_called()

    def test_short_task_runtime_is_only_selected_for_bounded_inputs(self):
        task=SimpleNamespace(size=8*1024**2,tables={'x':SimpleNamespace(rows=20000)})
        self.assertTrue(short_restore(task))
        task.tables['x'].rows+=1
        self.assertFalse(short_restore(task))
        task.tables['x'].rows=0
        task.size+=1
        self.assertFalse(short_restore(task))
        task.size=1024
        task.tables={i:SimpleNamespace(rows=1) for i in range(65)}
        self.assertFalse(short_restore(task))

    def test_rate_guards_and_stable_finish_time(self):
        meter = WriteMeter(6_600_000, now=0)
        for tick in (5, 40, 60, 110, 120):
            self.assertIsNone(meter.read(4, now=tick)['data_only_eta_seconds'])
        meter = WriteMeter(1_000_000, now=0)
        self.assertIsNone(meter.read(500, now=2)['data_only_eta_seconds'])
        first = meter.read(50_000, now=5)
        self.assertEqual(first['data_only_eta_seconds'], 95)
        for sec, rows in [(6, 50000), (7, 80000), (8, 80000), (9, 81000)]:
            info = meter.read(rows, now=sec)
            self.assertEqual(info['data_only_eta_seconds'] + sec, 100)
        # Never leave a stale finish time/speed visible while writes have stopped.
        waiting = meter.read(81000, now=45)
        self.assertIsNone(waiting['data_only_eta_seconds'])
        self.assertEqual(waiting['rows_per_second'], 0)
        self.assertIsNone(meter.read(1_000_000, now=46)['data_only_eta_seconds'])
        with self.assertRaises(Stop):
            meter.read(999_999, now=47)

    def test_initial_small_tables_do_not_predict_the_dominant_table(self):
        meter=WriteMeter(6_576_935,now=0,pending=[('lookup',3005),('main',6_573_930)])
        for tick,count in [(10,637),(23,1081),(36,1325),(51,2125),(63,2925)]:
            meter.received('lookup',count,now=tick)
            event=meter.read(count,now=tick)
            self.assertIsNone(event['data_only_eta_seconds'])
            self.assertGreater(event['rows_per_second'],0)
        meter.received('main',20_000,now=70)
        self.assertIsNone(meter.read(20_000,now=70)['data_only_eta_seconds'])
        self.assertEqual(meter.read(520_000,now=75)['data_only_eta_seconds'],61)
        # A normal mix and a single table do not need this extra gate.
        for plan in [[('a',500_000),('b',500_000)],[('a',1_000_000)]]:
            other=WriteMeter(1_000_000,now=0,pending=plan)
            self.assertEqual(other.read(50_000,now=5)['data_only_eta_seconds'],95)

    def test_main_first_estimate_ends_at_the_scheduled_table_boundary(self):
        m=WriteMeter(1_100_000,now=0,main_rows=1_050_000)
        self.assertEqual(m.read(100_000,now=10,tables=3200)["data_only_eta_seconds"],95)
        for t in range(20,101,10):
            large=m.read(10_000*t,now=t,tables=3200)
        self.assertEqual(large["write_rows"],1_100_000)
        self.assertEqual(large["main_write_rows"],1_050_000)
        self.assertEqual(large["data_only_eta_seconds"],5)
        self.assertFalse(m.table_tail)
        self.assertIsNone(m.read(1_050_000,now=105,tables=3200)["data_only_eta_seconds"])
        self.assertTrue(m.table_tail)
        self.assertIsNone(m.read(1_090_000,now=140,completed=3150,tables=3200)["data_only_eta_seconds"])
        with self.assertRaises(Stop):
            WriteMeter(100,main_rows=101)

    def test_steady_rate_and_change_of_speed(self):
        meter = WriteMeter(2_000_000, now=0)
        rows = 0
        for t in range(1, 61):
            rows += 10_000
            info = meter.read(rows, now=t)
        self.assertAlmostEqual(info['data_only_eta_seconds'], 140, delta=2)
        for t in range(61, 181):
            rows += 2_000
            info = meter.read(rows, now=t)
        self.assertAlmostEqual(info['data_only_eta_seconds'], 580, delta=120)

    def test_large_table_burst_is_not_projected_across_many_small_tables(self):
        meter = WriteMeter(600_000, now=0)
        first = meter.read(220_000, now=10, completed=100, tables=3200)
        self.assertGreater(first["data_only_eta_seconds"], 0)
        tail = meter.read(597_668, now=23, completed=285, tables=3200)
        self.assertIsNone(tail["data_only_eta_seconds"])
        self.assertGreater(tail["rows_per_second"], 0)
        # Keep the DDL-heavy tail free of stale row estimates below 5% remaining.
        almost=meter.read(599_900, now=29, completed=3100, tables=3200)
        self.assertIsNone(almost['data_only_eta_seconds'])
        self.assertIsNone(meter.read(600_000, now=30, completed=3200, tables=3200)['data_only_eta_seconds'])

    def test_metadata_guard(self):
        db = object.__new__(ob.DB)
        db.conn_id = 11
        for cmd, sql in [
            ('Query', '/* client */ SHOW FULL TABLES FROM sample'),
            ('Query', 'SELECT /*+ QUERY_TIMEOUT(100000) */ COUNT(*) FROM t'),
            ('Prepare', 'SELECT column_name FROM information_schema.columns WHERE table_name=?'),
            ('Execute', "SELECT * FROM t WHERE note='for update; delete'"),
            ('Query', "/*a*/ SELECT TABLE_NAME FROM information_schema.tables WHERE TABLE_NAME='abc';"),
            ('Query', "DESCRIBE " + chr(96) + "t" + chr(96)),
        ]:
            with self.subTest(sql=sql):
                db.all = lambda *_: [(12,cmd,sql), (13,'Query','INSERT INTO t VALUES (2)')]
                db.quiet({13})
        for sql in ('UPDATE t SET id=1', 'SET GLOBAL autocommit=1',
                    'SELECT * FROM t FOR /* wait */ UPDATE',
                    'SELECT id FROM t FOR SHARE', 'SELECT * INTO OUTFILE x FROM t',
                    'SHOW TABLES; DELETE FROM t', 'SELECT GET_LOCK(1,5)',
                    '/*!40101 DELETE FROM t */ SELECT 1', 'SELECT 1; ALTER TABLE t ADD x int'):
            with self.subTest(sql=sql), patch('time.sleep') as sleep:
                db.all = lambda *_: [(12,'Query',sql)]
                with self.assertRaises(Stop):
                    db.quiet()
                sleep.assert_not_called()

    def test_missing_or_duplicate_bulk_results_fail_closed(self):
        db = object.__new__(ob.DB)
        for result in [[], [('a', 0)], [('a', 0), ('a', 0)], [('b', 0), ('c', 0)]]:
            db.all = lambda *args: result
            with self.assertRaises(Stop):
                db.bulk_check_empty(['a', 'b'])
            with self.assertRaises(Stop):
                db.bulk_check_counts([('a', 0), ('b', 0)])
        db.all = lambda *args: [('b', 0), ('a', 1)]
        self.assertEqual(db.bulk_check_empty(['a', 'b']), ['a'])
        db.bulk_check_counts([('a', 1), ('b', 0)])

    def test_transient_no_statement_is_rechecked(self):
        db=object.__new__(ob.DB)
        db.conn_id = 11
        with patch('time.sleep') as sleep:
            with patch.object(db, 'all', side_effect=[[(22,'Query',None)], []]) as select:
                db.quiet()
                self.assertEqual(select.call_count, 2)
            with patch.object(db, 'all', return_value=[(23,'Execute',None)]) as select:
                with self.assertRaises(Stop):
                    db.quiet()
                self.assertGreater(select.call_count, 1)
                self.assertLess(select.call_count, 10)

    def test_dead_session_never_attempts_metadata_or_ddl_fallback(self):
        db = object.__new__(ob.DB)
        db._use_dba_objects = True
        for code in (2006,2013,2055):
            original=RuntimeError(code,'synthetic transport failure')
            with self.subTest(code=code), patch.object(db,'all',side_effect=original) as query:
                with self.assertRaises(RuntimeError) as caught:
                    db.ids('a')
                self.assertIs(caught.exception,original)
                self.assertTrue(db._use_dba_objects)
                query.assert_called_once()
                with patch.object(db,'execute',side_effect=original) as statement:
                    with self.assertRaises(RuntimeError) as caught:
                        db.add_indexes('a',['KEY i1(id)','KEY i2(txt)'])
                    self.assertIs(caught.exception,original)
                    statement.assert_called_once()
                query.assert_called_once()
            from write_budget import WriteBudget
            budget=WriteBudget(2)
            with patch.object(db,'all',side_effect=original),self.assertRaises(RuntimeError):
                with budget.slot(db):
                    self.fail('A failed connection must never receive a packet')
            self.assertEqual(budget.active,0)

    def test_lost_metadata_connection_drains_commits_and_preserves_first_failure(self):
        with tempfile.TemporaryDirectory() as temp,redirect_stdout(StringIO()):
            folder=Path(temp)
            sql=folder/'sample.sql'
            sql.write_text(''.join(f'CREATE TABLE t{i}(id INT);INSERT INTO t{i} VALUES(1);\n'
                                   for i in range(525)),encoding='utf8')
            d=Dump(sql,target='testdb')
            server=FakeOBServer()
            db=FakeOBConn(server,parallel=4)
            args=SimpleNamespace(command='restore',host='127.0.0.1',port=2881,database='testdb',
                                 user='u@t',keep=[],keep_before=None,replace=[],large_rows=100,
                                 local=False,parallel=4,ssl_ca=None)
            original=RuntimeError(2013,'synthetic disconnect')
            with patch.object(db,'bulk_structures',side_effect=original) as read:
                with self.assertRaises(RuntimeError) as error, Journal(folder/'job') as j:
                    job.run(db,d,args,j)
                self.assertIs(error.exception,original)
                read.assert_called_once()
            with Journal(folder/'job') as j:
                self.assertFalse(j.read(j.file).get('complete',False))
                self.assertGreaterEqual(len(server.tables),500)
                for key in server.tables:
                    self.assertEqual(j.part(key)['phase'],'loaded')
                args.command='resume'
                job.run(db,d,args,j)
                self.assertTrue(j.read(j.file)['complete'])
            with Journal(folder/'job') as j:
                args.command='verify'
                job.run(db,d,args,j)
            self.assertEqual(len(server.tables),525)
            self.assertEqual(server.queries['write'],525)
            self.assertTrue(all(info['rows']==1 for info in server.tables.values()))

    def test_main_table_first_pauses_before_catalog_and_resumes_once(self):
        class Pause(Exception):
            pass
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            sql=folder/'order.sql'
            sql.write_text('CREATE TABLE a(id INT);CREATE TABLE b(id INT);'
                           'CREATE TABLE c(id INT);'+''.join(
                           f'INSERT INTO c VALUES ({i});\n' for i in range(1200)))
            d=Dump(sql,target='testdb')
            server=FakeOBServer()
            db=FakeOBConn(server,parallel=4,write_delay=.001)
            db.limit=320
            args=SimpleNamespace(command='restore',host='127.0.0.1',port=2881,database='testdb',
                                 user='u@t',keep=[],keep_before=None,replace=[],large_rows=100,
                                 local=False,parallel=4,ssl_ca=None)
            old=Journal.update
            def pause(j,key,part,phase,**kw):
                old(j,key,part,phase,**kw)
                if key=='c' and phase=='loading' and part.get('rows',0)>0:
                    raise Pause()
            out=StringIO()
            with redirect_stdout(out),patch.object(job,'_load_main_first',return_value=True):
                with self.assertRaises(Pause),Journal(folder/'job') as j,patch.object(Journal,'update',pause):
                    job.run(db,d,args,j)
                self.assertEqual(set(server.tables),{'c'})
                saved=Journal(folder/'job').part('c')
                self.assertTrue(0<saved['rows']<1200)
                self.assertEqual(saved['rows'],server.tables['c']['rows'])
                resume_begin=len(out.getvalue())
                for command in ('resume','verify'):
                    args.command=command
                    with Journal(folder/'job') as j:
                        job.run(db,d,args,j)
                points=[json.loads(line) for line in out.getvalue()[resume_begin:].splitlines()
                        if 'main_write_rows' in line]
                self.assertTrue(points)
                self.assertEqual({p['main_write_rows'] for p in points},{1200-saved['rows']})
                self.assertEqual(set(server.tables),{'a','b','c'})
                self.assertEqual(server.tables['c']['rows'],1200)
                self.assertEqual(server.tables['a']['rows']+server.tables['b']['rows'],0)

    def test_delayed_start_cannot_skip_large_tables(self):
        # Force the coordinator to start after the main loop has stopped accepting new work.
        real_thread = threading.Thread
        ready = threading.Event()
        original = job.queue.Queue.get
        def wake(q, *args, **kwargs):
            if threading.current_thread() == threading.main_thread():
                ready.set()
            return original(q, *args, **kwargs)
        def thread(*args, **kwargs):
            f = kwargs.get('target')
            if getattr(f, '__name__', '') == 'dml_coordinator':
                def wait_for_main():
                    if not ready.wait(5):
                        raise AssertionError('Scheduler did not start')
                    f()
                kwargs['target'] = wait_for_main
            return real_thread(*args, **kwargs)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            sql = folder/'data.sql'
            sql.write_text('CREATE TABLE a(id INT);CREATE TABLE b(id INT);'
                           'CREATE TABLE c(id INT);INSERT INTO c VALUES (1),(2),(3);')
            d = Dump(sql, target='testdb')
            server = FakeOBServer()
            db = FakeOBConn(server,parallel=4)
            args = SimpleNamespace(command='restore',host='127.0.0.1',port=2881,database='testdb',
                                   user='u@t',keep=[],keep_before=None,replace=[],large_rows=2,
                                   local=False,parallel=4,ssl_ca=None)
            out=StringIO()
            with Journal(folder/'work') as j, redirect_stdout(out), \
                    patch.object(job.threading,'Thread',thread), patch.object(job.queue.Queue,'get',wake):
                job.run(db,d,args,j)
                self.assertEqual(j.part('c').get('phase'),'done')
                self.assertEqual(server.tables['c']['rows'],3)
                self.assertTrue(j.read(j.file)['complete'])
            points=[json.loads(line) for line in out.getvalue().splitlines() if 'attempted_rows' in line]
            self.assertEqual(points[-1]['attempted_rows'],3)
            self.assertEqual(points[-1]['objects'],3)
            self.assertEqual([p['attempted_rows'] for p in points],sorted(p['attempted_rows'] for p in points))


if __name__ == '__main__':
    unittest.main()
