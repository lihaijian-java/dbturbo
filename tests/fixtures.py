"""Run an isolated self-test with a generated fixture. No business credentials or files."""
from contextlib import redirect_stdout, closing
from io import StringIO
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch

from restore import main, options
from connections import JDBC, SQLite
from dump import Stop

N=2001


def fixture(path,key):
    ch="NVARCHAR" if key=="sqlserver" else "VARCHAR2" if key=="oracle" else "VARCHAR"
    q="N" if key in ("sqlserver",) else ""
    s=["CREATE TABLE first_table (id INTEGER PRIMARY KEY, label "+ch+"(60));",
       f"INSERT INTO first_table (label,id) VALUES ({q}'中文;O''Brien',1);",
       "CREATE TABLE mixed_data (id INTEGER NOT NULL, label "+ch+"(80), amount DECIMAL(14,3), PRIMARY KEY (id));"]
    for i in range(1,N+1):
        z="NULL" if i%17==0 else q+"'数据;"+str(i)+"'"
        s.append(f"INSERT INTO mixed_data VALUES ({i},{z},{i}.120);")
    s+=["CREATE INDEX ix_label ON mixed_data(label);","CREATE TABLE empty_rows (id INTEGER);"]
    if key=="postgresql":
        s+=["CREATE TABLE copy_rows (id INTEGER, label TEXT);",
            "COPY copy_rows (id,label) FROM stdin;\n1\t复核\\t文本\n2\t\\N\n\\."]
    path.write_text("\n".join(s)+"\n",encoding="utf-8")


def exercise(key,args,secret,mem=None):
    import portable
    from job import Journal
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        sql=base/"fixture.sql"
        fixture(sql,key)
        jobs=base/"jobs"
        if key=="sqlite":
            db=base/"db.sqlite"
            db.touch()
            args=["--database",str(db)]
        def run(cmd,more=()):
            cli=[cmd,str(sql),"--engine",key]
            if cmd!="plan":
                cli.extend(args)
                cli+=["--batch-size","127"]
            if cmd in ("restore","resume","verify"):
                cli+=["--job-dir",str(jobs)]
            if cmd in ("restore","resume"):
                cli+=["--trial","--apply"]
            with redirect_stdout(StringIO()):
                main(cli+list(more),secret=secret)
        def refuse(cmd):
            try:
                run(cmd)
            except Stop:
                return
            raise AssertionError("unsafe result: "+cmd)

        run("plan")
        run("preflight")
        backend=SQLite if key=="sqlite" else JDBC
        original=backend.write

        def fail_midway(self,sql,meta,blocks):
            for n in original(self,sql,meta,blocks):
                yield n
                if "mixed_data" in sql.lower():
                    raise Stop("injected failure")
        try:
            with patch.object(backend,"write",fail_midway):
                run("restore")
        except Stop as ex:
            if str(ex)!="injected failure":
                raise
        else:
            raise AssertionError("failed to inject failure")
        journal=Journal(jobs)
        assert journal.part("first_table")["phase"]=="done"
        assert journal.part("mixed_data")["phase"]=="empty"
        start=time.monotonic()
        run("resume")
        elapsed=time.monotonic()-start
        run("verify")
        refuse("preflight")
        run("preflight",["--keep","first_table","--keep","mixed_data","--keep","empty_rows"]+
            (["--keep","copy_rows"] if key=="postgresql" else []))
        src=sql.read_bytes()
        sql.write_bytes(src+b"\n")
        refuse("verify")
        sql.write_bytes(src)
        if mem:
            db=mem
        else:
            a=options(["verify",str(sql),"--job-dir",str(jobs),"--engine",key]+args)
            db=SQLite(a) if key=="sqlite" else JDBC(a,secret)
        try:
            db.execute("UPDATE mixed_data SET amount=amount+1 WHERE id=1")
            db.commit()
            refuse("verify")
            db.execute("UPDATE mixed_data SET amount=1.120 WHERE id=1")
            db.commit()
            run("verify")
            drop="DROP INDEX ix_label"
            if key in ("mysql","mariadb","tdsql","sqlserver"):
                drop+=" ON mixed_data"
            db.execute(drop)
            db.commit()
        finally:
            if not mem:
                db.close()
        refuse("verify")
        print("PASS",key,"resume_rows",N,"resume_seconds",round(elapsed,2),
              "checks=plan,preflight,rollback,resume,verify,keep,conflict,file-drift,index-drift,same-count-corruption",flush=True)


def embedded(key):
    if key=="sqlite":
        return exercise(key,[],None)
    import portable
    password=secrets.token_urlsafe(12)
    ident="srk"+secrets.token_hex(6)
    args=["--host","127.0.0.1","--database",ident,"--user","loader","--schema","PUBLIC" if key=="h2" else "LOADER"]
    a=options(["preflight","sample.sql","--engine",key]+args)
    with closing(JDBC(a,password,memory=True)) as db:
        with patch.object(portable,"JDBC",return_value=db), patch.object(db,"close"):
            exercise(key,args,password,mem=db)
