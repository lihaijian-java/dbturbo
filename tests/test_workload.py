"""Validate generated comparison inputs in every dialect."""
import tempfile
from pathlib import Path
import unittest

from workload import generate, PROFILES
from dump import Dump
from logical import Logical


class WorkloadTests(unittest.TestCase):
    def test_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            for key in PROFILES:
                with self.subTest(engine=key):
                    path=Path(temp)/(key+'.sql')
                    expected=generate(path,key,rows=100)
                    doc=Dump(path) if key=='oceanbase-mysql' else Logical(path,key)
                    self.assertEqual([t.rows for t in doc.tables.values()],expected)
                    with self.assertRaises(FileExistsError):
                        generate(path,key)
            path=Path(temp)/'wide.sql'
            expected=generate(path,'oceanbase-mysql',rows=60,tables=504,group=5,width=230)
            self.assertEqual([t.rows for t in Dump(path).tables.values()],expected)
            self.assertEqual(sum(expected),469)
