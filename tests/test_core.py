"""Fast, offline tests. Requires only Python 3.11, no database credentials."""
from pathlib import Path
import gzip
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import backups
from catalog import PROFILES, route
from connection_url import example, parse_url
from driver_store import inspect_local, source_url
from dump import Stop
from logical import Logical


class Inputs(unittest.TestCase):
    def test_every_url_template_round_trips(self):
        for key, p in PROFILES.items():
            if key == "sqlite":
                continue
            with self.subTest(key=key):
                fields = parse_url(key, example(key))
                self.assertEqual("db.example.org", fields["host"])
                self.assertEqual(str(p.port), fields["port"])
                self.assertEqual("DEMO" if key == "dm" else "sample", fields["database"])
                self.assertFalse({"url", "password", "user"} & fields.keys())

    def test_common_forms(self):
        self.assertEqual("3306", parse_url("mysql", "mysql://localhost/db")["port"])
        oracle = parse_url("oracle", "jdbc:oracle:thin:@server:1521/service.example")
        self.assertEqual("service.example", oracle["database"])
        pg = parse_url("postgresql", "postgres://localhost/db?currentSchema=public&sslmode=verify-full")
        self.assertTrue(pg["tls"])
        self.assertEqual("public", pg["schema"])
        ms = parse_url("sqlserver", "jdbc:sqlserver://localhost;databaseName=db;encrypt=true;")
        self.assertTrue(ms["tls"])
        self.assertTrue(parse_url("mysql", "jdbc:mysql://localhost/db?sslMode=VERIFY_IDENTITY&characterEncoding=UTF-8")["tls"])
        self.assertEqual("db", parse_url("oceanbase-mysql", "jdbc:mysql://localhost:2881/db")["database"])

    def test_unsafe_and_ambiguous_urls_do_not_echo_input(self):
        bad = [
            ("mysql", "mysql://example:secret-value@localhost/db"),
            ("mysql", "jdbc:mysql://localhost/db?user=loader&password=secret-value"),
            ("mysql", "mysql://localhost/db?sslMode=DISABLED"),
            ("mysql", "mysql://localhost/db?allowMultiQueries=true"),
            ("mysql", "mysql://localhost/db?allowLoadLocalInfile=true"),
            ("mysql", "mysql://db.example:0/db"),
            ("mysql", "mysql://db.example:65536/db"),
            ("mysql", "mysql://database/other/db"),
            ("mysql", "mysql://127.0.0.999/db"),
            ("mysql", "mysql://host1,host2/db"),
            ("mysql", "mysql://host/other%3Fdb"),
            ("postgresql", "jdbc:mysql://localhost/db"),
            ("postgresql", "postgresql://localhost/db?currentSchema=a&currentSchema=b"),
            ("postgresql", "postgresql://localhost/db?sslmode=prefer"),
            ("oracle", "jdbc:oracle:thin:@test:1521:SID"),
            ("sqlserver", "jdbc:sqlserver://localhost;databaseName=db;trustServerCertificate=true"),
            ("h2", "jdbc:h2:mem:demo"),
            ("h2", "jdbc:h2:tcp://localhost/test;INIT=anything"),
            ("sqlite", "jdbc:sqlite:demo.db"),
        ]
        for key, url in bad:
            with self.subTest(key=key), self.assertRaises(Stop) as err:
                parse_url(key, url)
            self.assertNotIn("secret-value", str(err.exception))

    def test_public_lock(self):
        items = json.loads((ROOT / "tools/pins.json").read_bytes())
        rows = [p for p in items.values() if "maven" in p]
        self.assertEqual(26, len(rows))
        self.assertEqual(['jdbc', 'bson'], PROFILES['informix'].jars.split())
        self.assertEqual('org.mongodb:bson:3.8.0', items['jdbc-bson']['maven'])
        self.assertFalse(items['jdbc-bson']['redistribute'])
        self.assertEqual(18, sum(p["redistribute"] for p in rows))
        self.assertEqual(28, len(PROFILES))
        self.assertEqual(26, sum(route(k) == "jdbc" for k in PROFILES))
        for row in rows:
            self.assertEqual(source_url({"source": row["maven"]}), row["url"])
            self.assertRegex(row["sha256"], r"^[a-f0-9]{64}$")


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.sample = (ROOT / "docs/示例/SQLite试用.sql").read_bytes()

    def test_compressed_logical_backup(self):
        for ext in ("sql", "sql.gz", "zip"):
            with self.subTest(ext=ext):
                src = self.root / ("天文观测." + ext)
                if ext == "zip":
                    with zipfile.ZipFile(src, "w") as archive:
                        archive.writestr("subfolder/星空.sql", self.sample)
                elif ext == "sql.gz":
                    src.write_bytes(gzip.compress(self.sample))
                else:
                    src.write_bytes(self.sample)
                with backups.prepare(src) as p:
                    d = Logical(p, "sqlite")
                    self.assertEqual(2, len(d.tables))
                    self.assertEqual(6, sum(t.rows for t in d.tables.values()))
                    self.assertEqual(1, sum(len(t.indexes) for t in d.tables.values()))
                self.assertEqual(ext == "sql", p.exists())
                self.assertTrue(src.exists())

    def test_native_and_damaged_formats(self):
        for name, head in [("a.dmp", b"binary"), ("x.bak", b"TAPE"),
                           ("pg.sql", b"PGDMP"), ("db.sql", b"SQLite format 3\0"),
                           ("nontext.sql", b"x\0y"), ("utf.sql", b"\xff\xfe"),
                           ("empty.sql", b""), ("bad.zip", b"PK\003\004"),
                           ("bad.sql.gz", b"\x1f\x8btest"), ("nest.gz", gzip.compress(gzip.compress(self.sample)))]:
            p = self.root / name
            p.write_bytes(head)
            with self.subTest(name=name), self.assertRaises(Stop):
                with backups.prepare(p):
                    self.fail("unrecognized input accepted")

    def test_no_partial_or_multiple_scripts(self):
        z = self.root / "group.zip"
        with zipfile.ZipFile(z, "w") as archive:
            archive.writestr("first.sql", self.sample)
            archive.writestr("second.sql", self.sample)
        with self.assertRaises(Stop), backups.prepare(z):
            self.fail("ambiguous ZIP accepted")
        z.write_bytes(gzip.compress(self.sample))
        with patch.object(backups, "MAX_UNPACK", 8), self.assertRaises(Stop), backups.prepare(z):
            self.fail("limit ignored")

    def test_safe_sql_subset(self):
        p = self.root / "test.sql"
        p.write_bytes(b"DROP TABLE IF EXISTS demo_site;\n" + self.sample)
        self.assertEqual(1, Logical(p, "sqlite").skipped_drops)
        for command in ["DELETE FROM demo_site;", "DROP DATABASE example;", "CREATE TRIGGER x;",
                        "INSERT INTO demo_site VALUES(8,other());"]:
            p.write_bytes(self.sample + command.encode())
            with self.subTest(statement=command), self.assertRaises(Stop):
                Logical(p, "sqlite")

    def test_static_review_of_local_driver(self):
        jar = self.root / "example.jar"
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("org/example/Driver.class", b"fixture only")
        info = inspect_local("h2", [str(jar)], "org.example.Driver")
        self.assertEqual(64, len(info["files"][0]["sha256"]))
        with self.assertRaises(Stop):
            inspect_local("sqlite", [str(jar)], "org.example.Driver")
        with self.assertRaises(Stop):
            inspect_local("h2", [str(jar)], "other.Driver")
        with self.assertRaises(Stop):
            inspect_local("h2", [str(jar), str(jar)], "org.example.Driver")
        with zipfile.ZipFile(jar, "w") as z:
            z.writestr("org/example/Driver.class", b"fixture only")
            z.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nClass-Path: ../unselected.jar\n")
        with self.assertRaises(Stop):
            inspect_local("h2", [str(jar)], "org.example.Driver")


if __name__ == "__main__":
    unittest.main()
