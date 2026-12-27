"""Portable restore. Validate before DDL. Use whole tables or isolated staged transactions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path
import queue
import threading
import time

from connections import JDBC, SQLite, Totals, signature
from dump import Stop, require, parsed_backup
from job import emit, policy, Journal, WriteMeter, VerifyMeter, grow_pool
from logical import Logical
import xugu_stage
import stage_progress


def expected(d,t,meta):
    totals=Totals(meta)
    with closing(d.rows(t)) as source:
        for row in source:
            totals.add(row)
    return totals.result()


def snapshot(db,d,t,mode,checkpoint=None):
    meta=db.columns(d,t)
    shape=db.shape(d,t,meta)
    if mode=="empty" and d.data_only:
        db.guard_existing(d,t)
    if checkpoint:
        require(shape==checkpoint["shape"], "Structure drift since checkpoint")
    if mode=="empty":
        require(db.count(d,t)==0, "Row count or data checksum differs from source or expected empty table")
        return shape,[0,"0"*64]
    if t.rows==0 and checkpoint and mode=="done" and checkpoint.get("totals")==[0,"0"*64]:
        require(db.count(d,t)==0, "Checkpoint content mismatch")
        return shape,[0,"0"*64]
    live=db.totals(d,t,meta)
    if checkpoint and mode=="done" and checkpoint.get("totals"):
        require(live==checkpoint["totals"], "Checkpoint content mismatch")
        return shape,live
    want=expected(d,t,meta)
    require(live==want, "Row count or data checksum differs from source or expected empty table")
    return shape,live


def index_sql(db,d,t):
    # The same generator serves JDBC, SQLite and staged Xugu tables.
    # Avoid forcing two UI receipts per tiny table in a many-table dump.
    notify=t.indexes and t.rows>=10_000
    if notify:
        emit(indexing=True)
    try:
        for unique,index,cols in t.indexes:
            prefix="CREATE UNIQUE INDEX " if unique else "CREATE INDEX "
            yield prefix+d.q(index)+" ON "+db.qualified(d,t.name)+" ("+",".join(map(d.q,cols))+")"
    finally:
        if notify:
            emit(indexed=True)


def row_batches(source,totals,limit):
    batch=[]
    size=0
    for row in source:
        batch.append(totals.add(row))
        for value in row:
            size+=len(value)*4 if isinstance(value,(str,bytes)) else 24
        if len(batch)>=limit or size>=8*1024*1024:
            yield batch
            batch=[]
            size=0
    if batch:
        yield batch


def blocks(d,t,totals,limit):
    with closing(d.rows(t)) as source:
        yield from row_batches(source,totals,limit)


def write_blocks(d,t,totals,limit,pipeline):
    """Overlap the next digest-checked block with driver I/O. One future per writer."""
    with closing(blocks(d,t,totals,limit)) as source:
        if not pipeline:
            yield from source
            return
        # The reader never owns a database connection or a journal. Closing this
        # generator (including on a failed write) waits for the single read to exit.
        with ThreadPoolExecutor(max_workers=1,thread_name_prefix="restore-reader") as reader:
            pending=reader.submit(next,source,None)
            while (chunk:=pending.result()) is not None:
                pending=reader.submit(next,source,None)
                yield chunk


def load_table(db,d,t,k,j,s,a,progress):
    if db.key=="xugu" and t.rows>xugu_stage.LIMIT and not d.data_only:
        return xugu_stage.load(db,d,t,k,j,s,a,progress,row_batches,index_sql)
    dest=db.qualified(d,t.name)
    fresh=not s and not d.data_only
    if not s:
        if fresh:
            j.update(k,s,"creating",rows=0)
            db.execute(t.create(dest))
            db.commit()
        meta=db.columns(d,t)
        if d.data_only:
            db.guard_existing(d,t)
        shape=db.shape(d,t,meta)
        require(db.count(d,t)==0,"Target no longer empty or changed")
        if db.key=="derby":
            # Derby can write system statements while compiling getIndexInfo.
            # End this metadata-only transaction before handing off to DML.
            db.commit()
        if fresh and t.rows==0 and not t.indexes:
            # CREATE is already committed. The final verification will check this
            # catalog signature and emptiness again; no empty DML transaction.
            j.update(k,s,"done",rows=0,shape=shape,totals=[0,"0"*64])
            return
        j.update(k,s,"empty",rows=0,shape=shape)
    else:
        require(s["phase"]=="empty", "Ambiguous table state; inspect locally")
        meta=db.columns(d,t)
        if d.data_only or (s.get("recovered") and db.key in {"mysql","mariadb","tdsql","postgresql","sqlite"}):
            db.guard_existing(d,t)
        require(db.shape(d,t,meta)==s["shape"] and db.count(d,t)==0, "Target no longer empty or changed")
    sql=("INSERT INTO "+dest+" ("+",".join(map(d.q,t.columns))+") VALUES ("+
         ",".join(["?"]*len(t.columns))+")")
    src=Totals(meta)
    j.update(k,s,"loading",rows=0)
    try:
        if t.rows > 0:
            pipeline=db.key!="sqlite" and t.rows>=max(10000,a.batch_size*2) and a.batch_size>=128
            with closing(write_blocks(d,t,src,a.batch_size,pipeline)) as source, closing(db.write(sql,meta,source)) as writes:
                for n in writes:
                    progress(n)
        require(src.count==t.rows and db.count(d,t)==t.rows, "Row count check before commit failed")
    except BaseException as failure:
        try:
            db.rollback()
        except Exception:
            # A disconnected driver cannot confirm the rollback. Retain
            # "loading" and the original failure, never publish an empty state.
            raise Stop("批次写入失败，无法确认回滚。请检查数据库连接和目标表，保留断点后从任务记录复核。") from failure
        # No commit was issued. Resume will verify emptiness and structure again.
        j.record(k,s,"empty",immediate=True,rows=0)
        raise
    j.update(k,s,"committing",totals=src.result())
    # SQLite index creation is transactional. Publish the table with its indexes
    # in one commit. Other dialects may implicitly commit on DDL.
    inline_indexes=db.key=="sqlite" and not d.data_only and t.indexes
    if inline_indexes:
        for idx_stmt in index_sql(db,d,t):
            db.execute(idx_stmt)
    db.commit()
    if not d.data_only and t.indexes and not inline_indexes:
        for idx_stmt in index_sql(db,d,t):
            db.execute(idx_stmt)
        db.commit()
    final_shape=db.shape(d,t,meta)
    require(db.count(d,t)==t.rows, "Post-commit row count check failed")
    if db.key=="derby":
        db.commit()
    j.update(k,s,"done",rows=t.rows,shape=final_shape,totals=src.result())


def _parallel_verify_done(pool, d, items, meter=None):
    """Verify completed tables concurrently across pooled JDBC connections."""
    q = queue.Queue()
    for item in items:
        q.put(item)
    err = []
    stop = threading.Event()

    def worker(wdb):
        while not stop.is_set():
            try:
                number, k, t, s = q.get_nowait()
            except queue.Empty:
                return
            try:
                snapshot(wdb, d, t, "done", s)
                wdb.rollback()
                if meter:
                    meter.add()
            except Stop as exc:
                stop.set()
                err.append(Stop(f"Object {number}: {exc}"))
                return
            except BaseException as exc:
                stop.set()
                err.append(exc)
                return

    threads = [threading.Thread(target=worker, args=(wdb,), daemon=True) for wdb in pool]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    if err:
        raise err[0]


def execute(db,d,a,j=None):
    actions=policy(d,a)
    require("replace" not in actions.values(),"Portable restore never overwrites existing tables")
    restore=a.command=="restore"
    preflight=a.command=="preflight"
    verify=a.command=="verify"
    total=sum(t.rows for t in d.tables.values())
    bind=dict(format=2,database="[local]",engine=a.engine,target=db.identity,sha256=d.digest,
              source=signature(d.source),data_only=d.data_only,policy=actions)
    job=dict(bind=bind,order=list(d.tables),rows=total,complete=False)
    if not preflight:
        if restore:
            require(not j.file.exists() and not j.parts_file.exists() and not any(j.base.glob("part-*.json")), "Job exists, use resume")
        else:
            current=j.read(j.file)
            require(all(current.get(k)==job[k] for k in ("bind","rows","order")), "Job, file, target or policy mismatch")
            job=current
            if verify:
                require(job.get("complete"), "Restore unfinished, use status")
    workers = max(1, min(int(getattr(a, "parallel", 4) or 4), 16))
    can_parallel = workers > 1 and bool(getattr(db, "can_clone", False))
    stage_progress.report("catalog")
    names=db.names()
    stage_progress.report("objects",0,len(d.tables))
    states={}
    pending=[]
    done_checks=[]
    for number,(k,t) in enumerate(d.tables.items(),1):
        s={} if preflight or restore else j.part(k)
        phase=s.get("phase")
        states[k]=s
        try:
            if "stage" in s:
                require(actions[k]=="new","Unexpected staging policy")
                xugu_stage.check_stage(db,d,t,s,names)
            elif phase=="done" or actions[k]=="keep" or d.data_only or s:
                require(names.get(k)==t.name, "Expected base table not found or ambiguous")
                if phase=="done":
                    done_checks.append((number,k,t,s))
                elif actions[k]=="keep":
                    require(not s,"Unexpected keep state")
                    shape,totals=snapshot(db,d,t,"keep")
                    states[k]={"shape":shape,"totals":totals}
                else:
                    require(phase in (None,"empty","loading"),"Ambiguous DDL or commit; inspect before continuing")
                    snapshot(db,d,t,"empty",s)
            else:
                require(k not in names,"An existing table or view prevents restore")
            if phase!="done":
                require(not verify and not job.get("complete"),"Missing completed checkpoint")
                if actions[k]!="keep":
                    pending.append(k)
            stage_progress.report("objects",number,len(d.tables))
        except Stop as exc:
            raise Stop(f"Object {number}: {exc}") from None

    meter=VerifyMeter(len(d.tables)) if verify else None
    if done_checks:
        # Derby's network metadata calls share SYSSTATEMENTS locks. Keep
        # parallel writes, but never wait on a second catalog reader here.
        if can_parallel and len(done_checks) > 3 and db.key!="derby":
            vpool = [db]
            try:
                grow_pool(vpool,min(workers,len(done_checks)))
                _parallel_verify_done(vpool, d, done_checks, meter)
            finally:
                for c in vpool[1:]:
                    try:
                        c.close()
                    except Exception:
                        pass
        else:
            for number,k,t,s in done_checks:
                try:
                    snapshot(db,d,t,"done",s)
                    if meter:
                        meter.add()
                except Stop as exc:
                    raise Stop(f"Object {number}: {exc}") from None
    db.rollback()
    if meter:
        require(meter.checked==meter.total,"Incomplete independent verification")
    if preflight or verify:
        emit(phase="verified" if verify else "preflight", tables=len(d.tables),rows=total,
             data_checksum="matched" if verify else "existing-objects-only",pending=len(pending))
        return
    if restore:
        j.save(j.file,job)
    idx_file = j.base / "dump-index.bin"
    if not idx_file.exists():
        try:
            d.save_cached(idx_file, private=j.private)
        except Exception:
            pass
    start=last=time.monotonic()
    written=0
    left={k:d.tables[k].rows-(states[k]["rows"] if "stage" in states[k] else 0) for k in pending}
    needed=sum(left.values())
    meter=WriteMeter(needed,start,pending=left.items())
    progress_lock=threading.Lock()

    def progress(key,n):
        nonlocal written,last
        with progress_lock:
            written+=n
            now=time.monotonic()
            if n:
                meter.received(key,written,now)
            if now-last>=2:
                snap=meter.read(written,now,completed=completed,tables=len(d.tables))
                last=now
            else:
                return
        emit(phase="writing",**snap)

    # Mark keep tables done first.
    completed=sum(1 for k in d.tables if states[k].get("phase")=="done")
    todo=[]
    for idx,(k,t) in enumerate(d.tables.items(),1):
        s=states[k]
        if s.get("phase")=="done":
            continue
        if actions[k]=="keep":
            j.update(k,s,"done",rows=t.rows)
            completed+=1
        else:
            todo.append((idx,k,t,s))

    emit(phase="committed",objects=completed,**meter.read(0))

    # Parallel multi-connection JDBC restore when workload exceeds tiny single-connection fixtures.
    use_parallel = can_parallel and len(todo) > 1 and (len(todo) > 3 or needed >= 5000)
    if use_parallel:
        # Schedule largest tables first (LPT) so big tables overlap with small tables.
        todo.sort(key=lambda item: item[2].rows, reverse=True)
        wcount = min(workers, len(todo))
        pool = [db]
        try:
            grow_pool(pool,wcount)
            for wdb in pool:
                wdb.tune_bulk(True)
            work_q = queue.Queue()
            for item in todo:
                work_q.put(item)
            stop_event = threading.Event()
            err = []

            def restore_worker(wdb):
                nonlocal completed, last
                while not stop_event.is_set():
                    try:
                        idx, k, t, s = work_q.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        if s.get("phase") == "loading":
                            j.update(k, s, "empty", rows=0)
                        emit(phase="table", ordinal=idx, expected=t.rows)
                        if s.get("phase") == "empty":
                            s["recovered"] = True
                        load_table(wdb,d,t,k,j,s,a,lambda n,key=k:progress(key,n))
                        with progress_lock:
                            completed += 1
                            now = time.monotonic()
                            should_emit = completed == len(d.tables) or completed % 25 == 0 or now - last >= 2
                            if should_emit:
                                snap = meter.read(written, now, completed=completed, tables=len(d.tables))
                                objs = completed
                                last = now
                        if should_emit:
                            emit(phase="committed", objects=objs, **snap)
                    except BaseException as exc:
                        stop_event.set()
                        err.append(exc)
                        return

            threads = [threading.Thread(target=restore_worker, args=(wdb,), daemon=True) for wdb in pool]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            j.flush()
            if err:
                raise err[0]
        finally:
            for wdb in pool:
                try:
                    wdb.tune_bulk(False)
                except Exception:
                    pass
            for c in pool[1:]:
                try:
                    c.close()
                except Exception:
                    pass
    else:
        db.tune_bulk(True)
        try:
            for idx,k,t,s in todo:
                if s.get("phase")=="loading":
                    j.update(k,s,"empty",rows=0)
                emit(phase="table",ordinal=idx,expected=t.rows)
                if s.get("phase")=="empty":
                    s["recovered"]=True
                load_table(db,d,t,k,j,s,a,lambda n,key=k:progress(key,n))
                completed+=1
                if completed==len(d.tables) or completed%50==0 or time.monotonic()-last>=3:
                    with progress_lock:
                        now=time.monotonic()
                        snap=meter.read(written,now,completed=completed,tables=len(d.tables))
                        last=now
                    emit(phase="committed",objects=completed,**snap)
        finally:
            try:
                db.tune_bulk(False)
            except Exception:
                pass
    require(completed==len(d.tables) and written==needed,"Incomplete portable restore")
    for k,t in d.tables.items():
        part=j.part(k)
        require(part.get('phase')=="done" and part.get("rows")==t.rows,"Incomplete table checkpoint: "+k)
    j.flush()
    job.update(complete=True,finished=datetime.now().astimezone().isoformat())
    j.save(j.file,job)
    emit(phase="restored",tables=len(d.tables),written=written,elapsed=round(time.monotonic()-start,2))


def short_restore(d):
    """Only use the JVM startup profile for known, bounded input sizes."""
    return (d.size<=8*1024**2 and len(d.tables)<=64 and
            sum(t.rows for t in d.tables.values())<=20_000)


def portable(a,secret=None):
    d=parsed_backup(a,lambda:Logical(a.backup,a.engine,a.source_db,a.data_only))
    if getattr(a,"expected_sha",None):
        require(d.digest==a.expected_sha, "Selected backup changed; repeat review")
    actions=policy(d,a)
    emit(engine=a.engine,sha256=d.digest,bytes=d.size,tables=len(d.tables),rows=sum(t.rows for t in d.tables.values()),
         kept=sum(x=="keep" for x in actions.values()),ignored_controls=d.ignored,skipped_drops=d.skipped_drops,
         indexes=sum(len(t.indexes) for t in d.tables.values()))
    stage_progress.review(d,actions)
    if a.command=="plan":
        return d.digest
    stage_progress.report("connect")
    if a.engine=="sqlite":
        db=SQLite(a)
    else:
        from ob import password
        db=JDBC(a,secret if secret is not None else password("SQLRK_RESTORE_PASSWORD"),
                short_task=short_restore(d))
    try:
        if a.command=="preflight":
            execute(db,d,a)
        else:
            j=Journal(a.job_dir,private=getattr(a,'private',False),on_start=getattr(a,'on_start',None))
            if a.command!="restore":
                require(j.file.is_file(),"No matching job")
            with j:
                execute(db,d,a,j)
        return d.digest
    finally:
        db.close()
