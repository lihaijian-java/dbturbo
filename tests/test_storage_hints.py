"""Resource diagnostics must distinguish the affected host without echoing driver text."""
import errno
import io
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT/'engine'),str(ROOT/'source'),*sys.path]):
    import runtime
    with patch.object(runtime, 'activate'):
        import engine_bridge as bridge

DETAIL = "sensitive synthetic row, JDBC path or account"


class DriverError(Exception):
    def __init__(self, code, state):
        super().__init__(DETAIL)
        self.code = code
        self.state = state

    def getErrorCode(self):
        return self.code

    def getSQLState(self):
        return self.state


class ResourceHints(unittest.TestCase):
    def test_metadata_hints_are_scoped_and_do_not_include_driver_text(self):
        for code, state, key, marker in ((-23197, "IX000", "informix", "DB_LOCALE"),
                                         (-245, "IX000", "informix", "ISAM"),
                                         (9447, "42501", "gaussdb", "权限")):
            with self.subTest(code=code):
                error = DriverError(code, state)
                hint = bridge.short_error(error, engine_key=key)
                self.assertIn(marker, hint)
                self.assertNotIn(DETAIL, hint)
                if key == "informix":
                    self.assertNotIn(marker, bridge.short_error(error, engine_key="db2"))

    def test_local_file_and_sqlite(self):
        full = sqlite3.OperationalError(DETAIL)
        full.sqlite_errorcode = sqlite3.SQLITE_FULL
        for exc in (OSError(errno.ENOSPC, DETAIL), full):
            hint = bridge.short_error(exc)
            self.assertIn('本机写入空间不足', hint)
            self.assertNotIn(DETAIL,hint)
        self.assertNotIn('空间不足', bridge.short_error(PermissionError(errno.EACCES, DETAIL)))

    def test_server_storage_error_is_not_a_connection_error(self):
        for key in ('polardb-pg','postgresql','opengauss'):
            hint = bridge.short_error(DriverError(0,'53100'), engine_key=key)
            self.assertIn('服务器',hint)
            self.assertIn('53100',hint)
            self.assertNotIn(DETAIL,hint)
        self.assertNotIn('空间不足',bridge.short_error(DriverError(0,'53300')))
        self.assertIn('会话已中断',bridge.short_error(DriverError(0,'08006')))
        self.assertNotIn(DETAIL,bridge.short_error(DriverError(0,DETAIL)))

    def test_vendor_specific_storage_and_quota(self):
        for code in (1652,1653,1654,1536):
            err = DriverError(code,'72000')
            hint = bridge.short_error(err,engine_key='oracle')
            self.assertIn(f'ORA-{code:05d}',hint)
            self.assertIn('配额' if code==1536 else '表空间',hint)
            self.assertNotIn(DETAIL,hint)
            self.assertNotIn('ORA-',bridge.short_error(err,engine_key='mysql'))
        self.assertNotIn('配额',bridge.short_error(DriverError(1017,'28000'),engine_key='oracle'))

    def test_worker_forwards_only_safe_diagnostics(self):
        data = {'action':'restore','values':{'engine':'oracle'}}
        out = []
        with patch.object(sys,'stdin',io.StringIO(json.dumps(data)+'\n')), \
                patch.object(bridge,'process',side_effect=DriverError(1653,'72000')), \
                patch.object(bridge.engine,'send',side_effect=lambda **kw:out.append(kw)):
            self.assertEqual(bridge.worker(),2)
        self.assertEqual(len(out),1)
        self.assertEqual(out[0]['phase'],'error')
        self.assertIn('ORA-01653',out[0]['reason'])
        self.assertNotIn(DETAIL,str(out))
