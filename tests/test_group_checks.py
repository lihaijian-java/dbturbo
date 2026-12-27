"""Bounded verification must catch missing data, even when a reader fails late."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import job
import ob
from dump import Stop


class Catalog:
    def __init__(self, fail=None):
        self.fail = fail
        self.counts = {}
        for kind, size, n in (("empty", 0, 92), ("small", 3, 57), ("large", 4096, 2)):
            self.counts.update({f"{kind}{i}": size for i in range(n)})
        self.calls = []
        self.mutex = threading.Lock()

    def ids(self):
        return {k: i for i, k in enumerate(self.counts, 1)}

    def bulk_structures(self, tables):
        return {k: "sig" for k in tables}

    def part(self, k):
        return {"phase": "done", "id": self.ids()[k], "sig": "sig"}

    def record(self, names):
        with self.mutex:
            self.calls.append(names)
        if self.fail == "exception" and "small56" in names:
            raise OSError("reader interrupted")

    def bulk_check_empty(self, names):
        self.record(names)
        return ["empty91"] if self.fail == "empty" and "empty91" in names else []

    def bulk_check_counts(self, items):
        self.record([key for key, _ in items])
        for k, n in items:
            if n != self.counts[k] or self.fail == "small" and k == "small56":
                raise Stop(k)

    def count(self, k):
        self.record([k])
        return self.counts[k] + int(k == "large1" and self.fail == "large")

    def clone(self):
        # Share the instrumentation, like separate clients using one catalog.
        return self


class GroupChecks(unittest.TestCase):
    def check(self, db, workers=12):
        tables = {k: SimpleNamespace(name=k, rows=n) for k, n in db.counts.items()}
        pool = [db]
        with patch.object(job, "emit", side_effect=lambda **e: self.events.append(e["checked_tables"])):
            job._fast_verify(pool, SimpleNamespace(tables=tables), db, {"originals": {}},
                             dict.fromkeys(tables, "new"), workers)
        return len(pool)

    def test_catalog_slices_are_bounded_and_complete(self):
        db = Catalog()
        pool = [db]
        tables = {f"t{i}": object() for i in range(3200)}
        calls = []
        def read(batch):
            calls.append(len(batch))
            return dict.fromkeys(batch, "sig")
        db.bulk_structures = read
        self.assertEqual(job.catalog_signatures(pool,tables,16),dict.fromkeys(tables,"sig"))
        self.assertEqual(len(pool),4)
        self.assertEqual(max(calls),128)
        self.assertEqual(sum(calls),3200)
        db.bulk_structures = lambda batch: {}
        with self.assertRaisesRegex(Stop,"Incomplete catalog"):
            job.catalog_signatures(pool,tables,12)

    def test_catalog_uses_stored_spelling_without_function_on_column(self):
        for case, spelling in ((0,"MiXeD"),(1,"mixed"),(2,"MixED")):
            with self.subTest(case=case):
                db = object.__new__(ob.DB)
                db.lower_case = case
                table = SimpleNamespace(name="MiXeD",columns=("id",))
                def query(sql,params=None):
                    if "information_schema.TABLES" in sql:
                        return [(spelling,"BASE TABLE")]
                    self.assertNotIn("LOWER(TABLE_NAME)",sql)
                    self.assertNotIn("MiXeD",sql)
                    self.assertEqual(params,(spelling,))
                    is_group = "SELECT TABLE_NAME," in sql
                    cols = ("id","int","NO",None,"",None)
                    idx = ("PRIMARY",0,1,"id",None)
                    entry = cols if "information_schema.COLUMNS" in sql else idx
                    return [(spelling,)+entry if is_group else entry]
                db.all = query
                sig = db.structure("mixed",table)
                self.assertEqual(db.bulk_structures({"mixed":table}),{"mixed":sig})

    def test_exact_coverage_and_limits(self):
        for workers in (1, 2, 16):
            with self.subTest(workers=workers):
                db = Catalog()
                self.events = []
                self.assertEqual(self.check(db, workers), min(4, workers))
                self.assertCountEqual([k for group in db.calls for k in group], db.counts.keys())
                self.assertEqual(sorted(map(len, db.calls)), [1, 1, 9, 12, 24, 24, 40, 40])
                self.assertEqual(self.events, sorted(set(self.events)))
                self.assertEqual(self.events[-1], len(db.counts))

    def test_mismatch_or_read_failure_never_completes(self):
        for failure, cls in (("empty", Stop), ("small", Stop), ("large", Stop), ("exception", OSError)):
            with self.subTest(failure=failure):
                db = Catalog(failure)
                self.events = []
                with self.assertRaises(cls):
                    self.check(db)
                self.assertNotIn(len(db.counts), self.events)

    def test_empty_dump_does_not_create_connections(self):
        db = Catalog()
        db.counts.clear()
        self.events = []
        self.assertEqual(self.check(db), 1)
        self.assertFalse(self.events)


if __name__ == "__main__":
    unittest.main()
