"""The quick path must preserve validated SQL boundaries, hashes and restart indexes."""
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
import dump
from dump import Dump, Stop


class TupleTests(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.sql=Path(work.name)/'test.sql'
        self.start=b"CREATE TABLE t (id INT, txt VARCHAR(120));\nINSERT INTO t VALUES (0,'first');\n"
        self.prefix=b"INSERT INTO t VALUES "

    def test_same_offsets_across_quotes_fallback_and_compact_rows(self):
        rows=[f"({i}, '大表;''示例,);')".encode("utf8") for i in range(107)]
        # Include column reordering, multiple concatenated statements,
        # a trailing escape, and non-compact literal forms on the fallback path.
        chunks=[self.prefix+b", ".join(rows)+b";", self.prefix+b"(1, 'O''Brien;');",
                self.prefix+b"""(-3,"a;b"),(4,'c\\\\d');""",self.prefix+b"(12.3e4, NULL) ;",
                self.prefix+b"(1,''),(2,''''),(3,';');", b"INSERT INTO t (txt,id) VALUES ('ok',8);"]
        data=self.start+b"".join(chunks)
        self.sql.write_bytes(data)
        with patch.object(dump,"compact_span",return_value=None):
            old=Dump(self.sql)
        results=[]
        def inspect(*args):
            hit=original(*args)
            results.append(hit)
            return hit
        original=dump.compact_span
        with patch.object(dump,"compact_span",side_effect=inspect):
            fast=Dump(self.sql)
        self.assertIn(107,[v[1] for v in results if v])
        self.assertEqual(fast.digest,old.digest)
        self.assertEqual(list(fast.tables['t'].batches),list(old.tables['t'].batches))
        self.assertEqual(fast.tables['t'].rows,116)
        for batch,expected in zip(list(fast.tables["t"].batches)[1:],chunks,strict=True):
            self.assertEqual(data[batch.offset:batch.offset+batch.size],expected)
            self.assertEqual(batch.digest,sha256(expected).digest())

    def test_switching_between_single_and_grouped_statements_validates_every_row(self):
        sizes=(1,39,2,20,1,21,107,19,60,1,1)
        pieces=[self.prefix+b", ".join([b"(1,'a;''b')"]*n)+b";" for n in sizes]
        self.sql.write_bytes(self.start+b"\n".join(pieces))
        with patch.object(dump,"compact_span",return_value=None):
            reference=Dump(self.sql)
        result=Dump(self.sql)
        self.assertEqual(list(reference.tables['t'].batches),list(result.tables['t'].batches))
        self.assertEqual([1,*sizes],[b.rows for b in result.tables['t'].batches])
        for rows in (1,19,20,21,38,41):
            extra=b",".join([b"(1,'x')"]*rows+[b"(2,'y',3);"])
            for first in (False,True):
                self.assertIsNone(dump.compact_span(extra,0,len(extra),2,first))
            self.sql.write_bytes(self.start+self.prefix+extra)
            with self.assertRaises(Stop):
                Dump(self.sql)

    def test_limit_must_contain_the_whole_statement(self):
        data=b"(1,'two;'),(2,NULL);extra"
        self.assertIsNone(dump.compact_span(data,0,7,2))
        self.assertIsNone(dump.compact_span(data,0,data.index(b"extra")-1,2))
        self.assertEqual(dump.compact_span(data,0,len(data),2),(data.index(b"extra"),2))

    def test_invalid_suffix_width_and_text_never_become_data(self):
        for body in (b"(2,'unterminated);",b"(1,NULL); UPDATE t SET txt='other';",
                     b"(2,now());",b"(2,'ok'),(3);",b"(2,'ok') ON DUPLICATE KEY UPDATE id=3;",
                     b"(1,'\xff');",b"(2,3,4);",b"(1,'a'),;",b"(1,'a')"):
            with self.subTest(body=body),self.assertRaises(Stop):
                self.sql.write_bytes(self.start+self.prefix+body)
                Dump(self.sql)
