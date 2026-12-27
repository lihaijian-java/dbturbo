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
            drop="DROP INDEX mixed_data.ix_label" if key=="xugu" else "DROP INDEX ix_label"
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
        if key in ("gaussdb","db2"):
            # First row in each full batch is null. Server-side batch modes
            # must still bind and round-trip the subsequent typed values.
            sql=base/"null_first.sql"
            jobs=base/"null_first"
            rows=["CREATE TABLE typed_rows (id INTEGER PRIMARY KEY, label VARCHAR(80), "
                  "amount DECIMAL(18,3), day_col DATE, stamp_col TIMESTAMP);"]
            for i in range(256):
                day="2024-02-29 18:19:20" if key=="gaussdb" and i%2==1 else "2024-02-29"
                values="NULL,NULL,NULL,NULL" if i%127==0 else (
                    f"'中文;O''Brien {i}',-{i}.125,'{day}','2024-02-29 23:59:58.123'")
                rows.append(f"INSERT INTO typed_rows VALUES ({i},{values});")
            sql.write_text("\n".join(rows)+"\n",encoding="utf8")
            run("preflight")
            run("restore")
            run("verify")
            with closing(JDBC(a,secret)) as db:
                assert int(db.scalar("SELECT COUNT(label) FROM typed_rows"))==253
                assert db.scalar("SELECT label FROM typed_rows WHERE id=255")=="中文;O'Brien 255"
                if key=="gaussdb":
                    assert str(db.scalar("SELECT CAST(day_col AS TIMESTAMP) FROM typed_rows WHERE id=255")).startswith("2024-02-29 18:19:20")
                assert int(db.scalar("SELECT COUNT(*) FROM typed_rows WHERE amount IS NULL "
                                     "AND day_col IS NULL AND stamp_col IS NULL"))==3
            print("PASS",key,"null-first batches, dates and decimal fractions",flush=True)
            if key=="gaussdb":
                from exporter import export_request
                from runtime import BASE
                exported=base/"temporal.sql"
                events=[]
                export_request(a,secret,dict(file=str(exported),tables=["typed_rows"]),BASE,
                               lambda **event:events.append(event),lambda:False)
                assert events[-1]["phase"]=="exported" and events[-1]["rows"]==256
                data=exported.read_text(encoding="utf8")
                # No overwrite. The synthetic values never contain the quoted table name.
                assert '"typed_rows"' in data and "2024-02-29 18:19:20" in data and " AD'" not in data
                sql=base/"temporal_echo.sql"
                jobs=base/"temporal_echo_job"
                sql.write_text(data.replace('"typed_rows"','"temporal_echo"'),encoding="utf8")
                run("preflight")
                run("restore")
                run("verify")
                with closing(JDBC(a,secret)) as db:
                    assert int(db.scalar("SELECT COUNT(*) FROM typed_rows a JOIN temporal_echo b ON a.id=b.id "
                                         "AND a.day_col=b.day_col AND a.stamp_col=b.stamp_col AND a.amount=b.amount "
                                         "AND a.label=b.label"))==253
                print("PASS",key,"DATEA export and timestamp read-back",flush=True)
        if key=="xugu":
            # On an isolated test server exercise a real multi-transaction load
            # and stop immediately after one durable stage, before publication.
            from xugu_stage import LIMIT
            sql=base/"large.sql"
            jobs=base/"staged"
            total=2*LIMIT+17
            sql.write_text("CREATE TABLE segment_data (id INTEGER PRIMARY KEY, amount INTEGER);\n"+
                           "".join(f"INSERT INTO segment_data VALUES ({i},{i});\n" for i in range(total))+
                           "CREATE INDEX segment_amount ON segment_data(amount);\n",encoding="utf8")
            change=Journal.update
            class ExpectedPause(Exception):
                pass
            def pause(j,k,s,phase,**params):
                change(j,k,s,phase,**params)
                if phase=="stage_ready" and s["rows"]==LIMIT:
                    raise ExpectedPause()
            run("preflight")
            try:
                with patch.object(Journal,"update",pause):
                    run("restore")
            except ExpectedPause:
                pass
            else:
                raise AssertionError("No pause after first staging commit")
            checkpoint=Journal(jobs).part("segment_data")
            assert checkpoint["phase"]=="stage_ready" and checkpoint["rows"]==LIMIT
            with closing(JDBC(a,secret)) as db:
                names=db.names()
                assert "segment_data" not in names and checkpoint["stage"].lower() in names
            refuse("verify")
            run("resume")
            run("verify")
            with closing(JDBC(a,secret)) as db:
                names=db.names()
                assert "segment_data" in names and checkpoint["stage"].lower() not in names
                assert int(db.scalar("SELECT SUM(id) FROM segment_data"))==total*(total-1)//2
            print("PASS xugu staged",total,"rows, unpublished pause, resume, indexes, sum",flush=True)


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
        from bridge_trial import exercise_bridge
        exercise_bridge(db)
