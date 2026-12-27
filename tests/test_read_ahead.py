"""Keep the optimized row decoder, read-ahead and reference parser interchangeable."""
import collections
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"engine"))
from dump import Stop
import logical as dialects
from logical import Logical, _row_decoder
from portable import write_blocks


class ReaderTests(unittest.TestCase):
    def test_decoder_matches_strict_parser(self):
        rng=random.Random(27524)
        common=["0", "0001", "-10", "+42.10", ".12", "31.", "-1e-30", "2.02e+010",
                "9"*20, "9"*510, "nUll", "true", "fAlSe", "x'00fF'", "0x4142", "X''",
                "N'🌱;引号''测试'", "''", "'A), (B'", "'多\n行'", "'0x11'"]
        for key in ["mysql","postgresql"]:
            logical=object.__new__(Logical)
            logical._init_dialect(key)
            pool=common+([r"'1\\,2\n3\'4'",r"'\0\b\r\Z'"] if logical.mysql else [r"'\007\0\'"])
            for width in [1,2,5,8,29,32,33,100]:
                match=_row_decoder(width,logical.mysql)
                for _ in range(5):
                    src=" ,\n ".join("( "+", \t".join(rng.choices(pool,k=width))+")" for _ in range(10))
                    wanted=list(logical.tuples(src,0,width))
                    rows=list(logical.checked_rows(src,0,width,match))
                    self.assertEqual(rows,wanted)
                    for a,b in zip(rows,wanted):
                        self.assertEqual(list(map(type,a)),list(map(type,b)))

    def test_repeated_single_row_and_fallback_keep_the_same_offsets(self):
        prefix="INSERT INTO 数据表 (编号,备注) VALUES "
        ddl="CREATE TABLE 数据表 (编号 INTEGER,备注 VARCHAR(500));\r\n"
        rows=["(1,NULL)", "(2,'引号并带;号''🌱')", "(3,'多\n行')", "(4,'x'), (5,';')",
              "(6, 'x')", "(7, N'中文')", "( 8,'a')", "(9,'x')", "(10,'带;号')"]
        raw=ddl+"".join(prefix+s+";\r\n" for s in rows)
        raw+="INSERT INTO 数据表 (备注,编号) VALUES ('换序',11);"
        raw+="INSERT INTO 数据表 (备注,编号) VALUES ('换序二',12);"
        matcher=dialects._logical_row_matchers
        def fallback(width,mysql):
            return (*matcher(width,mysql)[:2],lambda *_:None)
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'rows.sql'
            p.write_bytes(raw.encode())
            for engine in ('mysql','postgresql','sqlserver','sqlite'):
                with self.subTest(engine=engine):
                    actual=Logical(p,engine)
                    with patch.object(dialects,"_logical_row_matchers",fallback):
                        reference=Logical(p,engine)
                    a,b=actual.tables['数据表'],reference.tables['数据表']
                    self.assertEqual(a.rows,12)
                    self.assertEqual(a.pieces,b.pieces)
                    self.assertEqual(list(actual.rows(a)),list(reference.rows(b)))

    def test_repeated_header_never_skips_invalid_rows(self):
        prefix=b'INSERT INTO t VALUES '
        start=b'CREATE TABLE t (id INT, s TEXT);'+prefix+b"(1,'a');"+prefix+b"(2,'b');"
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'bad.sql'
            for suffix in (b"(3,'\xff');",b"(3,'abc);",b"(3);",b"(3,func());",b"(3,'x') junk;",
                           b"(4,'x');DELETE FROM t;",b"("+b'9'*1025+b",'x');"):
                p.write_bytes(start+prefix+suffix)
                with self.assertRaises(Stop):
                    Logical(p,"mysql")

    def test_reject_expression_or_short_row(self):
        doc=object.__new__(Logical)
        doc._init_dialect("mysql")
        for s in ["(10,2),(1)","(1,2),","(1,2),('a',now())","(4,0) garbage",
                  "(1,2),(0,'a') RETURNING id", "(3,4),(1,0x0)"]:
            with self.assertRaises((Stop,ValueError)):
                list(doc.checked_rows(s,0,2,_row_decoder(2,True)))

    def test_one_read_ahead_and_cleanup(self):
        log=collections.deque()
        done=threading.Event()
        ready=threading.Event()
        def blocks(*_):
            try:
                for i in range(10):
                    log.append(i)
                    if i==1:
                        ready.set()
                    yield i
            finally:
                done.set()
        with patch("portable.blocks",blocks):
            stream=write_blocks(None,None,None,500,True)
            try:
                self.assertEqual(next(stream),0)
                self.assertTrue(ready.wait(3))
                self.assertEqual(list(log),[0,1])
            finally:
                stream.close()
            self.assertTrue(done.is_set())
            self.assertEqual(list(log),[0,1])

    def test_digest_failure_reaches_writer(self):
        def blocks(*_):
            yield [(1,)]
            raise Stop("Backup changed during restore")
        with patch("portable.blocks",blocks):
            for enabled in (False,True):
                stream=write_blocks(None,None,None,500,enabled)
                self.assertEqual(next(stream),[(1,)])
                with self.assertRaisesRegex(Stop,"Backup changed"):
                    next(stream)
