"""Guard the locale fallback and the independent Informix metadata dependency."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from connections import _informix_connection, safe_warnings, batch_accepted
from dump import Stop


class Properties(dict):
    setProperty = dict.__setitem__
    remove = dict.pop


class Error(Exception):
    def getErrorCode(self):
        return self.args[0]

    def getSQLState(self):
        return self.args[1]


class Driver:
    def __init__(self, *failures):
        self.errors = list(failures)
        self.calls = []

    def connect(self, url, props):
        self.calls.append((url, props.copy()))
        if self.errors:
            raise self.errors.pop(0)
        return self


class Gauss(unittest.TestCase):
    def test_native_batch_does_not_mask_mixed_counts(self):
        for vendor in ("gaussdb", "opengauss"):
            self.assertTrue(batch_accepted(vendor, [3, 0, 0], 3))
            for counts in ([3], [3, 1, 1], [3, -3, 0], [2, 0, 0]):
                self.assertFalse(batch_accepted(vendor, counts, 3))


class Informix(unittest.TestCase):
    def test_bulk_total_is_bound_to_driver_and_expected_count(self):
        self.assertTrue(batch_accepted("informix", [3, -2, -2], 3))
        self.assertFalse(batch_accepted("opengauss", [3, -2, -2], 3))
        self.assertFalse(batch_accepted("informix", [3, 0, 0], 3))
        for counts in ([3], [2, -2, -2], [3, 1, -2], [3, -3, -2]):
            self.assertFalse(batch_accepted("informix", counts, 3))

    def test_only_ignore_informix_transaction_notice_at_open(self):
        conn, notice = Mock(), Mock()
        conn.getWarnings.return_value = notice
        notice.getSQLState.return_value = "01I01"
        notice.getErrorCode.return_value = 0
        notice.getMessage.return_value = "Database has transactions"
        notice.getNextWarning.return_value = None
        safe_warnings(conn, informix_open=True)
        with self.assertRaises(Stop):
            safe_warnings(conn)
        notice.getSQLState.return_value = "01I04"
        notice.getMessage.return_value = "Database selected"
        safe_warnings(conn, informix_open=True)
        notice.getNextWarning.return_value = Mock()
        with self.assertRaises(Stop):
            safe_warnings(conn, informix_open=True)
        notice.getNextWarning.return_value = None
        notice.getMessage.return_value = "Data truncated"
        with self.assertRaises(Stop):
            safe_warnings(conn, informix_open=True)

    def test_utf8_and_quoted_identifiers(self):
        driver = Driver()
        self.assertIs(driver, _informix_connection(driver, "target", Properties()))
        [(url, props)] = driver.calls
        self.assertEqual(url, "target")
        self.assertEqual(props["DB_LOCALE"], "en_us.utf8")
        self.assertEqual(props["CLIENT_LOCALE"], "en_us.utf8")
        self.assertEqual(props["DELIMIDENT"], "y")
        self.assertEqual(props["IFX_LOCK_MODE_WAIT"], "8")
        self.assertEqual(props["IFX_USEPUT"], "1")

    def test_only_retry_explicit_database_locale_mismatch_once(self):
        driver = Driver(Error(-23197, "IX000"))
        self.assertIs(driver, _informix_connection(driver, "target", Properties()))
        [(url, props), (again, fallback)] = driver.calls
        self.assertEqual(url, again)
        props.pop("DB_LOCALE")
        self.assertEqual(fallback, props)
        driver = Driver(Error(-23197, "IX000"), Error(-23197, "IX000"))
        with self.assertRaises(Error):
            _informix_connection(driver, "target", Properties())
        self.assertEqual(len(driver.calls), 2)

    def test_no_retry_on_credentials_network_or_other_state(self):
        for err in (Error(-951, "28000"), Error(-23197, "08001"), Error(-1, "IX000"), TimeoutError()):
            with self.subTest(error=err):
                driver = Driver(err)
                with self.assertRaises(type(err)):
                    _informix_connection(driver, "target", Properties())
                self.assertEqual(len(driver.calls), 1)
