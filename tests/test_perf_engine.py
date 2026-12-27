"""Unit and simulated-OceanBase tests for performance & reliability optimizations."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import hashlib
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from dump import Dump, Stop, parsed_backup, split_secondary_indexes
import job
from job import Journal, WriteMeter, add_range, missing_ranges
from logical import Logical
import ob
from ob import _is_readonly_session, to_tsv
import portable


class FakeOBServer:
    """In-memory mock OceanBase catalog + table store to verify concurrency, resume, verify, and query counts."""
    def __init__(self):
        self.lock = threading.Lock()
        self.tables = {}       # name_lower -> {'id': int, 'cols': tuple, 'indexes': list, 'rows': list}
        self.views = {}        # name_lower -> ddl
        self.next_id = 1000
        self.next_conn_id = 10
        self.processlist = []  # [(id, cmd, info), ...]
        self.queries = {}      # op -> count

    def bump(self, op):
        with self.lock:
            self.queries[op] = self.queries.get(op, 0) + 1


class FakeOBConn:
    def __init__(self, server, local=False, parallel=4, write_delay=0.0):
        self.server = server
        self.local = local
        self.parallel = parallel
        self.write_delay = write_delay
        self.database = "testdb"
        self.identity = ["testdb", "u@t", "OceanBase 4.2", "MYSQL", "1", "+08:00"]
        self.limit = 16 * 1024 * 1024
        self._io_lock = threading.Lock()
        with server.lock:
            server.next_conn_id += 1
            self.conn_id = server.next_conn_id

    def clone(self):
        c = FakeOBConn(self.server, self.local, self.parallel, self.write_delay)
        c.limit = self.limit
        return c

    def close(self):
        pass

    def all(self, sql, params=None):
        self.server.bump("all")
        return []

    def one(self, sql, params=None):
        self.server.bump("one")
        m = re.match(r"SHOW CREATE VIEW `([^`]+)`", sql)
        if m:
            k = m[1].lower()
            with self.server.lock:
                return (k, self.server.views[k])
        return (0,)

    def execute(self, sql, rows=None):
        self.server.bump("execute")
        text = sql.decode("utf8") if isinstance(sql, bytes) else sql
        if m := re.match(r"CREATE TABLE `([^`]+)`\s*\((.*)\)", text, re.S | re.I):
            k = m[1].lower()
            body = text[text.index("("):]
            cols = []
            idxs = []
            base, sec = split_secondary_indexes(body)
            # Extract column names cleanly from body lines
            for part in body[1:body.rindex(")")].split(","):
                p = part.strip()
                if not p or re.match(r"(?:PRIMARY|UNIQUE|KEY|INDEX)\b", p, re.I):
                    if re.match(r"(?:UNIQUE\s+)?(?:KEY|INDEX)\b", p, re.I):
                        idxs.append(p)
                    continue
                cm = re.match(r"`([^`]+)`", p)
                if cm:
                    cols.append(cm[1])
            with self.server.lock:
                if k in self.server.tables:
                    raise RuntimeError("Table exists: " + k)
                self.server.next_id += 1
                self.server.tables[k] = {
                    "id": self.server.next_id,
                    "cols": tuple(cols),
                    "indexes": sorted(idxs),
                    "rows": 0,
                }
            return
        if m := re.match(r"CREATE VIEW `([^`]+)` AS (.+)", text, re.S | re.I):
            k = m[1].lower()
            with self.server.lock:
                self.server.views[k] = "CREATE VIEW `" + k + "` AS " + m[2]
            return
        if m := re.match(r"RENAME TABLE (.+)", text, re.I):
            pairs = [p.strip() for p in m[1].split(",")]
            with self.server.lock:
                for pair in pairs:
                    a, b = re.match(r"`([^`]+)` TO `([^`]+)`", pair, re.I).groups()
                    self.server.tables[b.lower()] = self.server.tables.pop(a.lower())
            return

    def add_indexes(self, name, clauses):
        self.server.bump("add_indexes")
        k = name.lower()
        with self.server.lock:
            self.server.tables[k]["indexes"] = sorted(self.server.tables[k]["indexes"] + list(clauses))

    def write(self, name, cols, values, n, local):
        if self.write_delay:
            time.sleep(self.write_delay)
        self.server.bump("write")
        k = name.lower()
        with self.server.lock:
            self.server.tables[k]["rows"] += n
        return "local" if local and to_tsv(values, len(cols), n) is not None else "insert"

    def objects(self):
        self.server.bump("objects")
        with self.server.lock:
            out = {k: "BASE TABLE" for k in self.server.tables}
            out.update({k: "VIEW" for k in self.server.views})
            return out

    def ids(self, *names):
        self.server.bump("ids")
        with self.server.lock:
            if not names:
                return {k: v["id"] for k, v in self.server.tables.items()}
            wanted = {x.lower() for x in names if x}
            return {k: v["id"] for k, v in self.server.tables.items() if k in wanted}

    def quiet(self, exclude_ids=None):
        self.server.bump("quiet")
        own = set(exclude_ids or ())
        own.add(self.conn_id)
        for sid, cmd, info in list(self.server.processlist):
            if sid in own:
                continue
            if not _is_readonly_session(cmd, info):
                raise Stop("Another target session is active. Stop external writers with authorization first")

    def dependencies(self):
        return set()

    def count(self, name):
        self.server.bump("count")
        with self.server.lock:
            return self.server.tables[name.lower()]["rows"]

    def bulk_check_empty(self, names, batch_size=40):
        self.server.bump("bulk_check_empty")
        with self.server.lock:
            return [n for n in names if self.server.tables[n.lower()]["rows"] != 0]

    def _sig_for(self, k, t):
        info = self.server.tables[k]
        cols = [(c, "varchar", "YES", None, "", None) for c in info["cols"]]
        idxs = [(idx, 1, 1, "c", None) for idx in info["indexes"]]
        return hashlib.sha256(repr((cols, idxs)).encode()).hexdigest()

    def structure(self, name, t):
        self.server.bump("structure")
        with self.server.lock:
            return self._sig_for(name.lower(), t)

    def bulk_structures(self, tables_map):
        self.server.bump("bulk_structures")
        with self.server.lock:
            return {k: self._sig_for(k, t) for k, t in tables_map.items()}


class PerformanceOptimizations(unittest.TestCase):
    def test_readonly_processlist_allows_navicat_and_blocks_writers(self):
        # Navicat refresh & monitoring queries must NOT kill restore.
        for cmd, info in [
            ("Sleep", None),
            ("Daemon", None),
            ("Field List", "t1"),
            ("Ping", None),
            ("Query", "SHOW TABLE STATUS FROM `testdb`"),
            ("Query", "SHOW FULL TABLES WHERE Table_type != 'VIEW'"),
            ("Query", "/* navicat */ SELECT TABLE_NAME FROM information_schema.TABLES"),
            ("Query", "DESC `orders`"),
            ("Query", "EXPLAIN SELECT * FROM orders"),
            ("Query", "SET NAMES utf8mb4"),
        ]:
            with self.subTest(cmd=cmd, info=info):
                self.assertTrue(_is_readonly_session(cmd, info))

        # Active writers MUST still be blocked.
        for cmd, info in [
            ("Query", None),
            ("Query", "INSERT INTO orders VALUES (1)"),
            ("Query", "UPDATE orders SET x=1"),
            ("Query", "DELETE FROM orders"),
            ("Query", "ALTER TABLE orders ADD COLUMN z INT"),
            ("Query", "DROP TABLE orders"),
            ("Query", "TRUNCATE TABLE orders"),
            ("Query", "RENAME TABLE a TO b"),
            ("Query", "SELECT * FROM orders FOR UPDATE"),
            ("Query", "SELECT * FROM orders LOCK IN SHARE MODE"),
            ("Query", "SELECT * FROM orders INTO OUTFILE '/tmp/x'"),
            ("Execute", "INSERT INTO orders VALUES (?)"),
        ]:
            with self.subTest(cmd=cmd, info=info):
                self.assertFalse(_is_readonly_session(cmd, info))

    def test_split_secondary_indexes_ob_ddl(self):
        body = (
            "(\n"
            "  `row_id` varchar(40) NOT NULL COMMENT '主键(唯一)',\n"
            "  `org_code` varchar(60) NOT NULL,\n"
            "  `sort_num` decimal(16,5) DEFAULT NULL,\n"
            "  PRIMARY KEY (`row_id`),\n"
            "  UNIQUE KEY `uk_org_row` (`org_code`, `row_id`) BLOCK_SIZE 16384 LOCAL,\n"
            "  KEY `idx_sort_num` (`sort_num`) BLOCK_SIZE 16384 LOCAL\n"
            ") ORGANIZATION INDEX DEFAULT CHARSET = utf8mb4 ROW_FORMAT = DYNAMIC"
        )
        base, indexes = split_secondary_indexes(body)
        self.assertEqual(2, len(indexes))
        self.assertIn("PRIMARY KEY (`row_id`)", base)
        self.assertNotIn("uk_org_row", base)
        self.assertNotIn("idx_sort_num", base)
        self.assertIn("ORGANIZATION INDEX DEFAULT CHARSET = utf8mb4", base)
        self.assertTrue(indexes[0].startswith("UNIQUE KEY `uk_org_row`"))
        self.assertTrue(indexes[1].startswith("KEY `idx_sort_num`"))

    def test_to_tsv_fast_linear_and_escapes(self):
        # Handles escaped quotes, newlines, tabs, backslashes, NULL, numbers, and >256 cols.
        vals = b"(1,'hello''world',NULL,-12.50,'a\\nb\\tc\\\\d'),\n(2,'plain',0,3.14,'ok')"
        tsv = to_tsv(vals, 5, 2)
        self.assertEqual(b"1\thello'world\t\\N\t-12.50\ta\\nb\\tc\\\\d\n2\tplain\t0\t3.14\tok\n", tsv)
        # Wide table (>256 cols) now supported.
        wide = b"(" + b",".join([b"1"] * 300) + b")"
        self.assertEqual(b"\t".join([b"1"] * 300) + b"\n", to_tsv(wide, 300, 1))
        # Hex falls back cleanly to None (uses SQL INSERT).
        self.assertIsNone(to_tsv(b"(1,0xdeadbeef)", 2, 1))

    def test_parallel_range_helpers(self):
        r = []
        r = add_range(r, 2, 4)
        r = add_range(r, 0, 1)
        self.assertEqual([[0, 1], [2, 4]], r)
        self.assertEqual([(1, 2), (4, 6)], missing_ranges(6, r))
        r = add_range(r, 1, 2)
        r = add_range(r, 4, 6)
        self.assertEqual([[0, 6]], r)
        self.assertEqual([], missing_ranges(6, r))

    def test_write_meter_suppresses_wild_early_eta(self):
        m = WriteMeter(6_576_935, now=0.0)
        # 4 rows after 60s during empty-table creation must NOT produce a months-away ETA!
        snap = m.read(4, now=60.0)
        self.assertIsNone(snap["data_only_eta_seconds"])
        # Once real throughput ramps up (50,000 rows/s), ETA is accurate.
        m2 = WriteMeter(1_000_000, now=0.0)
        snap2 = m2.read(50_000, now=5.0)
        self.assertEqual(10000.0, snap2["rows_per_second"])
        self.assertEqual(95, snap2["data_only_eta_seconds"])

    @patch.object(job, "_DEFER_INDEX_BYTES", 0)
    def test_simulated_ob_parallel_restore_resume_verify_and_query_reduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "dump.sql"
            lines = []
            # 250 empty tables + 10 small tables + 2 "large" tables (threshold=50)
            for i in range(250):
                lines.append(f"CREATE TABLE `empty_{i}` (`id` INT NOT NULL, PRIMARY KEY (`id`));")
            for i in range(10):
                lines.append(f"CREATE TABLE `small_{i}` (`id` INT NOT NULL, `v` VARCHAR(32), PRIMARY KEY (`id`));")
                vals = ",".join(f"({j},'s{j}')" for j in range(1, 6))
                lines.append(f"INSERT INTO `small_{i}` (`id`,`v`) VALUES {vals};")
            for i in range(2):
                lines.append(
                    f"CREATE TABLE `big_{i}` (`id` INT NOT NULL, `v` VARCHAR(32), "
                    f"PRIMARY KEY (`id`), KEY `idx_v_{i}` (`v`) BLOCK_SIZE 16384 LOCAL);"
                )
                for batch in range(12):
                    vals = ",".join(f"({batch*10+j},'b{j}')" for j in range(1, 11))
                    lines.append(f"INSERT INTO `big_{i}` (`id`,`v`) VALUES {vals};")
            sql.write_text("\n".join(lines) + "\n", encoding="utf8")

            d = Dump(sql)
            self.assertEqual(262, len(d.tables))
            self.assertEqual(290, sum(t.rows for t in d.tables.values()))

            server = FakeOBServer()
            # Simulate Navicat refreshing tables concurrently during the entire restore!
            server.processlist.append((999, "Query", "SHOW TABLE STATUS FROM `testdb`"))
            conn = FakeOBConn(server, parallel=4)
            job_dir = base / "job"

            def make_args(cmd):
                return SimpleNamespace(
                    command=cmd, host="127.0.0.1", port=2881, database="testdb",
                    user="u@t", keep=[], keep_before=None, replace=[],
                    large_rows=50, local=False, parallel=4, ssl_ca=None,
                )

            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("restore"), j)

            # Verify massive metadata query reduction!
            # Old engine ran ~7*262 = 1,834 ids() queries and ~4*262 = 1,048 structure() queries!
            self.assertLess(server.queries.get("ids", 0), 20)
            self.assertLess(server.queries.get("bulk_structures", 0), 10)
            self.assertLess(server.queries.get("structure", 0), 10)
            # Deferred secondary indexes were built after data load on both big tables!
            self.assertEqual(2, server.queries.get("add_indexes", 0))
            self.assertEqual(120, server.tables["big_0"]["rows"])
            self.assertEqual(120, server.tables["big_1"]["rows"])
            self.assertEqual(1, len(server.tables["big_0"]["indexes"]))

            # Fast bulk verify passes and uses O(1) bulk catalog queries!
            before_ids = server.queries.get("ids", 0)
            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("verify"), j)
            self.assertEqual(1, server.queries.get("ids", 0) - before_ids)
            # The 250 empty tables are checked in seven independently scheduled SQL groups.
            self.assertEqual(7, server.queries.get("bulk_check_empty", 0))

            # Active writer MUST still be rejected!
            server.processlist.append((1001, "Query", "DELETE FROM `big_0`"))
            with self.assertRaises(Stop):
                conn.quiet()

    def test_simulated_ob_parallel_pause_and_resume_large_table(self):
        class FakePaused(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "big.sql"
            lines = [
                "CREATE TABLE `t_empty` (`id` INT NOT NULL, PRIMARY KEY (`id`));",
                "CREATE TABLE `t_big` (`id` INT NOT NULL, `v` VARCHAR(32), "
                "PRIMARY KEY (`id`), KEY `idx_v` (`v`) BLOCK_SIZE 16384 LOCAL);",
            ]
            # Make 60 batches with small packet cap (> queue maxsize 8 + 4 workers) for deterministic mid-load pause.
            for b in range(60):
                vals = ",".join(f"({b*10+j},'val_{b}_{j}')" for j in range(1, 11))
                lines.append(f"INSERT INTO `t_big` (`id`,`v`) VALUES {vals};")
            sql.write_text("\n".join(lines) + "\n", encoding="utf8")

            d = Dump(sql)
            server = FakeOBServer()
            conn = FakeOBConn(server, parallel=4, write_delay=0.005)
            conn.limit = 500  # small packet cap so each INSERT is its own packet
            job_dir = base / "job"

            def make_args(cmd):
                return SimpleNamespace(
                    command=cmd, host="127.0.0.1", port=2881, database="testdb",
                    user="u@t", keep=[], keep_before=None, replace=[],
                    large_rows=50, local=False, parallel=4, ssl_ca=None,
                )

            # Inject a safe pause on the first loading update on t_big.
            orig_update = Journal.update
            hits = [0]
            def pause_mid_big(self_j, key, part, phase, **params):
                orig_update(self_j, key, part, phase, **params)
                if key == "t_big" and phase == "loading" and part.get("rows", 0) > 0:
                    hits[0] += 1
                    if hits[0] == 1:
                        raise FakePaused()

            Journal.update = pause_mid_big
            try:
                with self.assertRaises(FakePaused):
                    with Journal(job_dir) as j, redirect_stdout(StringIO()):
                        job.run(conn, d, make_args("restore"), j)
            finally:
                Journal.update = orig_update

            # Check mid-pause checkpoint: t_empty is done, t_big has partial rows matching DB!
            j_check = Journal(job_dir)
            self.assertEqual("done", j_check.part("t_empty")["phase"])
            big_state = j_check.part("t_big")
            self.assertEqual("loading", big_state["phase"])
            self.assertGreater(big_state["rows"], 0)
            self.assertLess(big_state["rows"], 600)
            self.assertEqual(server.tables["t_big"]["rows"], big_state["rows"])

            # Resume to completion and verify!
            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("resume"), j)
            self.assertEqual(600, server.tables["t_big"]["rows"])
            self.assertEqual(1, len(server.tables["t_big"]["indexes"]))

            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("verify"), j)

    def test_dump_and_logical_index_cache_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "cache.sql"
            sql.write_text(
                "CREATE TABLE `t1` (`id` INT NOT NULL, `v` VARCHAR(32), PRIMARY KEY (`id`), KEY `idx_v` (`v`));\n"
                "INSERT INTO `t1` (`id`,`v`) VALUES (1,'a'),(2,'b');\n"
                "INSERT INTO `t1` (`id`,`v`) VALUES (3,'c');\n"
                "CREATE TABLE `t2` (`id` INT NOT NULL, PRIMARY KEY (`id`));\n",
                encoding="utf8",
            )
            d = Dump(sql, target="demo")
            job_dir = base / "job_ob"
            job_dir.mkdir()
            idx_path = job_dir / "dump-index.bin"
            d.save_cached(idx_path, private=False)

            calls = [0]
            def factory_fail():
                calls[0] += 1
                return Dump(sql, target="demo")

            args = SimpleNamespace(
                backup=str(sql), engine="oceanbase-mysql", database="demo",
                source_db=None, data_only=False, job_dir=str(job_dir),
                command="resume", private=False, parsed_cache={},
            )
            reloaded = parsed_backup(args, factory_fail)
            self.assertEqual(0, calls[0])  # Loaded from cache, NOT reparsed!
            self.assertEqual(d.digest, reloaded.digest)
            self.assertEqual(list(d.tables.keys()), list(reloaded.tables.keys()))
            self.assertEqual(3, reloaded.tables["t1"].rows)
            self.assertEqual(2, len(reloaded.tables["t1"].batches))

            # Tampering with SQL must be rejected immediately via full-file SHA-256 check!
            orig_bytes = sql.read_bytes()
            sql.write_bytes(orig_bytes + b"\n")
            args.parsed_cache = {}
            with self.assertRaises(Stop):
                parsed_backup(args, factory_fail)
            sql.write_bytes(orig_bytes)

            # Corrupt cache falls back safely to full parse instead of breaking resume.
            idx_path.write_bytes(b"BADDATA")
            args.parsed_cache = {}
            reloaded2 = parsed_backup(args, factory_fail)
            self.assertEqual(1, calls[0])
            self.assertEqual(d.digest, reloaded2.digest)

            # Test Logical (portable all-DB) index cache including grouped spans & rows iteration!
            lg_sql = base / "logical.sql"
            lg_sql.write_text(
                "CREATE TABLE t1 (id INTEGER PRIMARY KEY, label VARCHAR(40));\n"
                "INSERT INTO t1 VALUES (1,'hello');\n"
                "INSERT INTO t1 VALUES (2,'world');\n"
                "CREATE INDEX ix_label ON t1(label);\n",
                encoding="utf8",
            )
            ld = Logical(lg_sql, "postgresql")
            lg_job = base / "job_pg"
            lg_job.mkdir()
            ld.save_cached(lg_job / "dump-index.bin", private=False)
            lg_calls = [0]
            def lg_factory():
                lg_calls[0] += 1
                return Logical(lg_sql, "postgresql")
            lg_args = SimpleNamespace(
                backup=str(lg_sql), engine="postgresql", database="demo",
                source_db=None, data_only=False, job_dir=str(lg_job),
                command="verify", private=False, parsed_cache={},
            )
            lg_reloaded = parsed_backup(lg_args, lg_factory)
            self.assertEqual(0, lg_calls[0])
            self.assertEqual(ld.digest, lg_reloaded.digest)
            self.assertEqual([(1, "hello"), (2, "world")], list(lg_reloaded.rows(lg_reloaded.tables["t1"])))
            self.assertEqual(ld.tables["t1"].indexes, lg_reloaded.tables["t1"].indexes)

            if os.name == "nt":
                # Also exercise Windows DPAPI-sealed dump-index.bin path!
                priv_ob = job_dir / "priv-ob.bin"
                d.save_cached(priv_ob, private=True)
                priv_reloaded = Dump.load_cached(priv_ob, sql, d.digest, None, "demo", private=True)
                self.assertIsNotNone(priv_reloaded)
                self.assertEqual(d.digest, priv_reloaded.digest)
                self.assertEqual(3, priv_reloaded.tables["t1"].rows)

                priv_lg = lg_job / "priv-lg.bin"
                ld.save_cached(priv_lg, private=True)
                priv_lg_reloaded = Logical.load_cached(priv_lg, lg_sql, ld.digest, "postgresql", None, False, private=True)
                self.assertIsNotNone(priv_lg_reloaded)
                self.assertEqual([(1, "hello"), (2, "world")], list(priv_lg_reloaded.rows(priv_lg_reloaded.tables["t1"])))

    def test_ob_dba_objects_fallback_and_1227_fallback(self):
        # Verify DB.ids prefers DBA_OBJECTS and falls back to DBA_OB_TABLE_LOCATIONS on error.
        fake = ob.DB.__new__(ob.DB)
        fake._use_dba_objects = True
        seen_sql = []
        def mock_all(sql, params=None):
            seen_sql.append(sql)
            if "DBA_OBJECTS" in sql:
                raise RuntimeError("view unavailable")
            return [("t1", 101), ("t2", 102)]
        fake.all = mock_all
        res = fake.ids()
        self.assertEqual({"t1": 101, "t2": 102}, res)
        self.assertFalse(fake._use_dba_objects)
        self.assertEqual(2, len(seen_sql))
        # Second call goes directly to DBA_OB_TABLE_LOCATIONS without retrying DBA_OBJECTS.
        res2 = fake.ids("t1")
        self.assertEqual(3, len(seen_sql))
        self.assertNotIn("DBA_OBJECTS", seen_sql[-1])

        # Verify DB.write catches error 1227 (missing FILE privilege) and falls back to INSERT!
        fake2 = ob.DB.__new__(ob.DB)
        fake2.local = True
        fake2.parallel = 8
        fake2.conn = SimpleNamespace(armed=None)
        executed = []
        def mock_exec(sql, rows=None):
            executed.append(sql)
            if isinstance(sql, str) and sql.startswith("LOAD DATA"):
                raise RuntimeError(1227, "Access denied; you need the FILE privilege")
        fake2.execute = mock_exec
        method = fake2.write("t1", ("id", "v"), b"(1,'a'),(2,'b')", 2, True)
        self.assertEqual("insert", method)
        self.assertFalse(fake2.local)
        self.assertEqual(2, len(executed))
        self.assertIsInstance(executed[1], bytes)

    def test_simulated_ob_overlapped_ddl_and_large_dml_with_pause_resume(self):
        class FakePaused(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "overlap.sql"
            lines = []
            # 40 empty tables + 5 medium tables (each 30 rows, < threshold=100, with secondary index)
            # + 2 large tables (each 250 rows, >= threshold=100, with secondary index).
            for i in range(40):
                lines.append(f"CREATE TABLE `e_{i}` (`id` INT NOT NULL, PRIMARY KEY (`id`));")
            for i in range(5):
                lines.append(
                    f"CREATE TABLE `m_{i}` (`id` INT NOT NULL, `v` VARCHAR(32), "
                    f"PRIMARY KEY (`id`), KEY `idx_m_{i}` (`v`) BLOCK_SIZE 16384 LOCAL);"
                )
                vals = ",".join(f"({j},'m{j}')" for j in range(1, 31))
                lines.append(f"INSERT INTO `m_{i}` (`id`,`v`) VALUES {vals};")
            for i in range(2):
                lines.append(
                    f"CREATE TABLE `big_{i}` (`id` INT NOT NULL, `v` VARCHAR(32), "
                    f"PRIMARY KEY (`id`), KEY `idx_b_{i}` (`v`) BLOCK_SIZE 16384 LOCAL);"
                )
                for b in range(25):
                    vals = ",".join(f"({b*10+j},'b{b}_{j}')" for j in range(1, 11))
                    lines.append(f"INSERT INTO `big_{i}` (`id`,`v`) VALUES {vals};")
            sql.write_text("\n".join(lines) + "\n", encoding="utf8")

            d = Dump(sql, target="testdb")
            server = FakeOBServer()
            conn = FakeOBConn(server, parallel=8, write_delay=0.002)
            conn.limit = 400
            job_dir = base / "job_ov"

            def make_args(cmd):
                return SimpleNamespace(
                    command=cmd, host="127.0.0.1", port=2881, database="testdb",
                    user="u@t", keep=[], keep_before=None, replace=[],
                    large_rows=100, local=False, parallel=8, ssl_ca=None,
                )

            # Inject pause mid-overlap on big_0!
            orig_update = Journal.update
            hits = [0]
            def pause_overlap(self_j, key, part, phase, **params):
                orig_update(self_j, key, part, phase, **params)
                if key == "big_0" and phase == "loading" and part.get("rows", 0) > 0:
                    hits[0] += 1
                    if hits[0] == 1:
                        raise FakePaused()

            Journal.update = pause_overlap
            try:
                with self.assertRaises(FakePaused):
                    with Journal(job_dir) as j, redirect_stdout(StringIO()):
                        job.run(conn, d, make_args("restore"), j)
            finally:
                Journal.update = orig_update

            # Index cache was written on restore!
            self.assertTrue((job_dir / "dump-index.bin").is_file())
            # Resume to completion using overlapped engine again!
            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("resume"), j)

            # The parallel packet threshold is independent from deferring indexes.
            self.assertEqual(0, server.queries.get("add_indexes", 0))
            self.assertTrue(all(len(server.tables[f"big_{i}"]["indexes"])==1 for i in range(2)))
            self.assertEqual(47, len(server.tables))
            self.assertEqual(250, server.tables["big_0"]["rows"])
            self.assertEqual(250, server.tables["big_1"]["rows"])
            for i in range(5):
                self.assertEqual(30, server.tables[f"m_{i}"]["rows"])
                self.assertEqual(1, len(server.tables[f"m_{i}"]["indexes"]))

            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("verify"), j)

    def test_portable_jdbc_parallel_restore_verify_and_pause_resume(self):
        class FakePaused(Exception):
            pass

        class FakeJDBCServer:
            def __init__(self):
                self.lock = threading.Lock()
                self.tables = {}    # lower -> {'name': str, 'cols': tuple, 'rows': list, 'indexes': list}
                self.clones = 0
                self.bulk_on = 0
                self.bulk_off = 0

        class FakeJDBCConn:
            key = "mysql"
            can_clone = True
            identity = "fake-jdbc-mysql"

            def __init__(self, server, write_delay=0.0):
                self.server = server
                self.write_delay = write_delay
                self._staged = {}  # lower -> list of uncommitted rows

            def clone(self):
                with self.server.lock:
                    self.server.clones += 1
                return FakeJDBCConn(self.server, self.write_delay)

            def tune_bulk(self, enable=True):
                with self.server.lock:
                    if enable:
                        self.server.bulk_on += 1
                    else:
                        self.server.bulk_off += 1

            def close(self):
                self._staged.clear()

            def names(self):
                with self.server.lock:
                    return {k: v["name"] for k, v in self.server.tables.items()}

            def qualified(self, d, name):
                return d.q(name)

            def execute(self, sql):
                if m := re.match(r"CREATE TABLE `([^`]+)` \((.+)\)", sql, re.I):
                    name = m[1]
                    cols = tuple(re.findall(r"`([^`]+)`\s+(?:INTEGER|VARCHAR)", m[2], re.I))
                    with self.server.lock:
                        self.server.tables[name.lower()] = {
                            "name": name, "cols": cols, "rows": [], "indexes": []
                        }
                elif m := re.match(r"CREATE (?:UNIQUE )?INDEX `([^`]+)` ON `([^`]+)`", sql, re.I):
                    idx, tbl = m[1], m[2].lower()
                    with self.server.lock:
                        self.server.tables[tbl]["indexes"].append(idx)

            def columns(self, d, t):
                return [(c, "INTEGER" if c == "id" else "VARCHAR", 4 if c == "id" else 12, 10, 0, 1)
                        for c in t.columns]

            def guard_existing(self, d, t):
                pass

            def shape(self, d, t, meta):
                with self.server.lock:
                    idxs = sorted(self.server.tables[t.name.lower()]["indexes"])
                return hashlib.sha256(repr((meta, idxs)).encode()).hexdigest()

            def count(self, d, t):
                k = t.name.lower()
                with self.server.lock:
                    base = len(self.server.tables[k]["rows"])
                return base + len(self._staged.get(k, ()))

            def totals(self, d, t, meta):
                from connections import Totals
                tot = Totals(meta)
                k = t.name.lower()
                with self.server.lock:
                    rows = list(self.server.tables[k]["rows"])
                for r in rows:
                    tot.add(r)
                return tot.result()

            def write(self, sql, meta, blocks):
                m = re.match(r"INSERT INTO `([^`]+)`", sql, re.I)
                k = m[1].lower()
                for rows in blocks:
                    if self.write_delay:
                        time.sleep(self.write_delay)
                    self._staged.setdefault(k, []).extend(rows)
                    yield len(rows)

            def commit(self):
                with self.server.lock:
                    for k, rows in self._staged.items():
                        self.server.tables[k]["rows"].extend(rows)
                self._staged.clear()

            def rollback(self):
                self._staged.clear()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "multi.sql"
            lines = []
            for i in range(8):
                lines.append(f"CREATE TABLE tbl_{i} (id INTEGER PRIMARY KEY, label VARCHAR(40));")
                row_cnt = 0 if i < 2 else (100 if i < 6 else 300)
                for r in range(1, row_cnt + 1):
                    lines.append(f"INSERT INTO tbl_{i} VALUES ({r},'row_{i}_{r}');")
                if row_cnt >= 300:
                    lines.append(f"CREATE INDEX ix_tbl_{i} ON tbl_{i}(label);")
            sql.write_text("\n".join(lines) + "\n", encoding="utf8")

            ld = Logical(sql, "mysql")
            server = FakeJDBCServer()
            db = FakeJDBCConn(server, write_delay=0.002)
            job_dir = base / "job_jdbc"

            def make_args(cmd):
                return SimpleNamespace(
                    command=cmd, engine="mysql", batch_size=50, parallel=4,
                    keep=[], keep_before=None, replace=[],
                )

            # Pause after 2 tables finish in parallel!
            orig_update = Journal.update
            done_hits = [0]
            lock_hits = threading.Lock()
            def pause_after_two(self_j, key, part, phase, **params):
                orig_update(self_j, key, part, phase, **params)
                if phase == "done":
                    with lock_hits:
                        done_hits[0] += 1
                        if done_hits[0] >= 2:
                            raise FakePaused()

            Journal.update = pause_after_two
            try:
                with self.assertRaises(FakePaused):
                    with Journal(job_dir) as j, redirect_stdout(StringIO()):
                        portable.execute(db, ld, make_args("restore"), j)
            finally:
                Journal.update = orig_update

            # Cloned connections & bulk tuning were engaged!
            self.assertGreaterEqual(server.clones, 3)
            self.assertGreaterEqual(server.bulk_on, 4)
            self.assertEqual(server.bulk_on, server.bulk_off)
            self.assertTrue((job_dir / "dump-index.bin").is_file())

            # Resume to completion & run parallel verify!
            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                portable.execute(db, ld, make_args("resume"), j)

            self.assertEqual(8, len(server.tables))
            self.assertEqual(300, len(server.tables["tbl_6"]["rows"]))
            self.assertEqual(300, len(server.tables["tbl_7"]["rows"]))
            self.assertEqual(["ix_tbl_6"], server.tables["tbl_6"]["indexes"])

            clones_before_verify = server.clones
            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                portable.execute(db, ld, make_args("verify"), j)
            # Parallel verify also cloned worker connections!
            self.assertGreater(server.clones, clones_before_verify)

    def test_privileged_usernames_allowed_while_system_databases_remain_blocked(self):
        from connections import endpoint
        for eng, usr, dbn, sch in [
            ("oceanbase-mysql", "root@sys", "app_db", None),
            ("oceanbase-mysql", "sys", "app_db", None),
            ("mysql", "sys", "app_db", None),
            ("dm", "SYSDBA", "APP_SCHEMA", "APP_SCHEMA"),
            ("oracle", "sys", "FREEPDB1", "APP_SCHEMA"),
            ("oracle", "system", "FREEPDB1", "APP_SCHEMA"),
        ]:
            a = SimpleNamespace(
                engine=eng, host="127.0.0.1", port=None, database=dbn,
                user=usr, schema=sch, server=None, tls=False,
                ssl_ca=None, trusted_network=False,
            )
            self.assertTrue(endpoint(a, check_network=False))

        # System databases MUST remain strictly blocked!
        for sys_db in ("mysql", "oceanbase", "sys", "information_schema", "master", "system"):
            bad = SimpleNamespace(
                engine="oceanbase-mysql" if sys_db in ("mysql", "oceanbase", "sys") else "mysql",
                host="127.0.0.1", port=None, database=sys_db,
                user="root@sys", schema=None, server=None, tls=False,
                ssl_ca=None, trusted_network=False,
            )
            with self.assertRaises(Stop):
                endpoint(bad, check_network=False)

    def test_ob_case_sensitive_lower_case_table_names_0_and_2(self):
        # Strictly case-sensitive mock OceanBase (simulates lower_case_table_names=0).
        class CaseSensitiveOBConn(FakeOBConn):
            def __init__(self, server, **kw):
                super().__init__(server, **kw)
                self.identity = ["testdb", "root@sys", "OceanBase 4.2", "MYSQL", "0", "+08:00"]

            def clone(self):
                c = CaseSensitiveOBConn(self.server, local=self.local, parallel=self.parallel)
                c.limit = self.limit
                return c

            def _exact(self, name):
                with self.server.lock:
                    info = self.server.tables.get(name.lower())
                    if info is None or info.get("exact") != name:
                        raise RuntimeError(f"Table '{name}' doesn't exist (case-sensitive)")
                    return info

            def execute(self, sql, rows=None):
                text = sql.decode("utf8") if isinstance(sql, bytes) else sql
                m = re.match(r"CREATE TABLE `([^`]+)`\s*\(", text, re.I)
                super().execute(sql, rows)
                if m:
                    with self.server.lock:
                        self.server.tables[m[1].lower()]["exact"] = m[1]

            def write(self, name, cols, values, n, local):
                self._exact(name)
                return super().write(name, cols, values, n, local)

            def add_indexes(self, name, clauses):
                self._exact(name)
                return super().add_indexes(name, clauses)

            def count(self, name):
                self._exact(name)
                return super().count(name)

            def bulk_check_empty(self, names, batch_size=40):
                for n in names:
                    self._exact(n)
                return super().bulk_check_empty(names, batch_size)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sql = base / "mixed_case.sql"
            lines = [
                "CREATE TABLE `EMPTY_DICT` (`ID` INT NOT NULL, PRIMARY KEY (`ID`));",
                "CREATE TABLE `Orders_Small` (`ID` INT NOT NULL, `Label` VARCHAR(32), PRIMARY KEY (`ID`));",
                "INSERT INTO `Orders_Small` (`ID`,`Label`) VALUES (1,'a'),(2,'b'),(3,'c');",
                "CREATE TABLE `Big_Fact` (`ID` INT NOT NULL, `Val` VARCHAR(32), "
                "PRIMARY KEY (`ID`), KEY `IDX_Val` (`Val`) BLOCK_SIZE 16384 LOCAL);",
            ]
            for b in range(12):
                vals = ",".join(f"({b*10+j},'v{j}')" for j in range(1, 11))
                lines.append(f"INSERT INTO `Big_Fact` (`ID`,`Val`) VALUES {vals};")
            sql.write_text("\n".join(lines) + "\n", encoding="utf8")

            d = Dump(sql, target="testdb")
            server = FakeOBServer()
            conn = CaseSensitiveOBConn(server, parallel=4)
            job_dir = base / "job_cs"

            def make_args(cmd):
                return SimpleNamespace(
                    command=cmd, host="127.0.0.1", port=2881, database="testdb",
                    user="root@sys", keep=[], keep_before=None, replace=[],
                    large_rows=50, local=False, parallel=4, ssl_ca=None,
                )

            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("restore"), j)
            self.assertEqual("EMPTY_DICT", server.tables["empty_dict"]["exact"])
            self.assertEqual("Orders_Small", server.tables["orders_small"]["exact"])
            self.assertEqual("Big_Fact", server.tables["big_fact"]["exact"])
            self.assertEqual(120, server.tables["big_fact"]["rows"])

            with Journal(job_dir) as j, redirect_stdout(StringIO()):
                job.run(conn, d, make_args("verify"), j)


if __name__ == "__main__":
    unittest.main()
