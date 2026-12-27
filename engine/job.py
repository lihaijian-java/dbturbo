"""Plan and run a high-throughput, resumable OceanBase restore with a durable journal."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import threading
import time

from dump import require, ident, Stop
from ob import packets, packets_for_ranges

_EMIT_LOCK = threading.Lock()


def emit(**obj):
    with _EMIT_LOCK:
        print(json.dumps(obj,ensure_ascii=False),flush=True)


def add_range(ranges, start, end):
    """Merge [start, end) into a sorted list of non-overlapping [a, b] intervals."""
    if start >= end:
        return list(ranges)
    items = sorted([list(r) for r in ranges] + [[start, end]])
    merged = [items[0]]
    for a, b in items[1:]:
        if a <= merged[-1][1]:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return merged


def missing_ranges(total, ranges):
    """Return uncovered [start, end) gaps within [0, total)."""
    if not ranges:
        return [(0, total)] if total > 0 else []
    gaps = []
    cur = 0
    for a, b in sorted(ranges):
        if a > cur:
            gaps.append((cur, min(a, total)))
        if b > cur:
            cur = b
    if cur < total:
        gaps.append((cur, total))
    return gaps


def _state_ranges(s):
    if 'done_ranges' in s:
        return [list(r) for r in s['done_ranges']]
    batch = int(s.get('batch', 0) or 0)
    return [[0, batch]] if batch > 0 else []


def _contiguous_batch(ranges):
    if ranges and ranges[0][0] == 0:
        return ranges[0][1]
    return 0


class WriteMeter:
    """Throughput over recent observations. ETA suppresses wild extrapolation during empty-table bursts."""
    def __init__(self,total,now=None):
        self.total=total
        t0=time.monotonic() if now is None else now
        self.started=t0
        self.points=deque([(t0,0)])

    def read(self,rows,now=None):
        now=time.monotonic() if now is None else now
        require(self.points[-1][1]<=rows<=self.total, "Inconsistent write count")
        while len(self.points)>1 and now-self.points[1][0]>=60:
            self.points.popleft()
        start,count=self.points[0]
        duration=now-start
        rate=(rows-count)/duration if duration>=2 else 0.0
        if now-self.points[-1][0]>=1:
            self.points.append((now,rows))
        # Avoid absurd months-away ETA when only a handful of rows have been written
        # (e.g. while creating hundreds of empty tables first).
        min_rows = min(500, max(1, self.total // 200))
        seconds = None
        if rate >= 5.0 and rows >= min_rows and rows < self.total:
            est = round((self.total - rows) / rate)
            if est < 30 * 86400:
                seconds = est
        return dict(attempted_rows=rows,write_rows=self.total,rows_per_second=round(rate,1),
                    data_only_eta_seconds=seconds)


def policy(d,a):
    keep={x.lower() for x in a.keep}
    replace={x.lower() for x in a.replace}
    if a.keep_before:
        keys=list(d.tables)
        name=a.keep_before.lower()
        require(name in keys,'Unknown --keep-before boundary')
        keep.update(keys[:keys.index(name)])
    require((keep|replace)<=d.tables.keys() and not keep&replace,'Unknown or conflicting table policy')
    return {k:'keep' if k in keep else 'replace' if k in replace else 'new' for k in d.tables}


def snapshot(db,d,actions):
    objects=db.objects()
    ids=db.ids()
    blocked=db.dependencies() if 'replace' in actions.values() else set()
    conflicts=[]
    originals={}
    for k,t in d.tables.items():
        require(all(b.size<=db.limit for b in t.batches),'Packet too large for '+k)
        if actions[k]=='new':
            if k in objects or k in ids:
                conflicts.append(k)
        elif objects.get(k)!='BASE TABLE' or not ids.get(k) or k in blocked:
            conflicts.append(k)
        else:
            originals[k]=ids[k]
    conflicts.extend(k for k in d.views if k in objects)
    if conflicts:
        raise Stop(f'{len(conflicts)} missing, protected or conflicting objects: '+', '.join(conflicts[:12]))
    return originals


def binding(a,d,db,actions):
    return dict(format=1,sha256=d.digest,source=d.source,host=a.host,port=a.port,
                database=a.database,user=a.user,identity=db.identity,policy=actions,
                local=a.local,parallel=a.parallel,threshold=a.large_rows,ssl_ca=a.ssl_ca)


def _bindings_compatible(saved, current):
    if saved == current:
        return True
    # Allow changing parallel concurrency safely when resuming an existing OceanBase job.
    s_cmp = dict(saved)
    c_cmp = dict(current)
    s_cmp.pop('parallel', None)
    c_cmp.pop('parallel', None)
    return s_cmp == c_cmp


class Journal:
    """Atomic durable checkpoints using a batched single-file store (plus legacy part-*.json read compatibility)."""
    def __init__(self,path,private=False,on_start=None,flush_interval=1.5):
        self.on_start=on_start
        self.private=private
        self.base=Path(path).resolve()
        require(not self.base.is_relative_to(Path(__file__).resolve().parents[1]),'Job must be outside the installation')
        self.file=self.base/'job.json'
        self.parts_file=self.base/('parts.bin' if private else 'parts.json')
        self._flush_interval=flush_interval
        self._lock=threading.RLock()
        self._parts=None
        self._dirty=False
        self._last_flush=0.0

    def __enter__(self):
        self.base.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.lock=(self.base/'writer.lock').open('a+b')
        self.lock.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise Stop('Job is busy') from None
        return self

    def __exit__(self,*exc):
        try:
            self.flush()
        finally:
            self.lock.close()

    def save(self,path,obj):
        tmp=path.with_suffix('.tmp')
        if self.private:
            from privacy import seal, atomic
            atomic(path,seal(obj))
            if path==self.file and self.on_start:
                action,self.on_start=self.on_start,None
                action()
            return
        with tmp.open('w',encoding='utf8') as f:
            json.dump(obj,f,ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)

    def read(self,path):
        require(path.is_file(),'Missing job state')
        if self.private:
            from privacy import unseal
            return unseal(path.read_bytes())
        return json.loads(path.read_text(encoding='utf8'))

    def checkpoint(self,k):
        return self.base/('part-'+hashlib.sha256(k.encode()).hexdigest()+'.json')

    def _ensure_loaded(self):
        if self._parts is not None:
            return
        loaded = {}
        # Read legacy per-table checkpoint files first (if resuming a v1.2.0 job).
        if self.base.is_dir():
            for p in self.base.glob('part-*.json'):
                try:
                    st = self.read(p)
                    if isinstance(st, dict) and 'key' in st:
                        loaded[st['key']] = st
                except Exception:
                    pass
        if self.parts_file.is_file():
            data = self.read(self.parts_file)
            if isinstance(data, dict):
                loaded.update(data)
        self._parts = loaded

    def part(self,k):
        with self._lock:
            self._ensure_loaded()
            state = self._parts.get(k)
            if state is not None:
                require(state.get('key')==k,'Unexpected checkpoint')
                return dict(state)
            p = self.checkpoint(k)
            if p.exists():
                state = self.read(p)
                require(not state or state['key']==k,'Unexpected checkpoint')
                if state:
                    self._parts[k] = dict(state)
                return state
            return {}

    def flush(self):
        with self._lock:
            if not self._dirty or self._parts is None:
                return
            self.save(self.parts_file, self._parts)
            self._dirty = False
            self._last_flush = time.monotonic()

    def record(self,k,s,phase,immediate=False,**values):
        """Internal state update (bypasses pause hook when draining in-flight worker results)."""
        with self._lock:
            self._ensure_loaded()
            s.update(key=k,phase=phase,**values)
            self._parts[k]=dict(s)
            self._dirty=True
            now=time.monotonic()
            if immediate or (now-self._last_flush)>=self._flush_interval:
                self.save(self.parts_file,self._parts)
                self._dirty=False
                self._last_flush=now

    def update(self,k,s,phase,**values):
        immediate = phase in ('publishing','committing') or values.pop('_immediate',False)
        self.record(k,s,phase,immediate=immediate,**values)

    def status(self):
        job=self.read(self.file)
        done=rows=0
        pending=[]
        for k in job['order']:
            s=self.part(k)
            done+=s.get('phase')=='done'
            rows+=s.get('rows',0)
            if s and s['phase']!='done':
                pending.append([k,s['phase'],s.get('rows',0)])
        emit(database=job['bind']['database'],complete=job.get('complete',False),
             done=done,objects=len(job['order']),accounted_rows=rows,expected=job['rows'],
             pending=pending[:5],last=job.get('finished'))


def inspect_keep(db,t,k,old):
    require(db.ids(t.name).get(k)==old and db.count(t.name)==t.rows,'Keep row count or ID mismatch: '+k)
    return db.structure(t.name,t)


def precheck_kept(db,d,actions,originals):
    kept_tables = {k: d.tables[k] for k, how in actions.items() if how == 'keep'}
    replace_tables = {k: d.tables[k] for k, how in actions.items() if how == 'replace'}
    if not kept_tables and not replace_tables:
        return {}
    sigs = db.bulk_structures({**kept_tables, **replace_tables})
    all_ids = db.ids()
    result={}
    for k,t in kept_tables.items():
        require(all_ids.get(k)==originals[k] and db.count(t.name)==t.rows,'Keep row count or ID mismatch: '+k)
        result[k]=sigs[k]
        if len(result)%100==0:
            emit(checked_kept=len(result))
    return result


def prepare(j,bind,originals,d,kept):
    require(not j.file.exists() and not j.parts_file.exists() and not any(j.base.glob('part-*.json')),
            'Use a new job or resume')
    job=dict(bind=bind,originals=originals,tag=secrets.token_hex(8),
             order=list(d.tables)+list(d.views),rows=sum(t.rows for t in d.tables.values()))
    j.save(j.file,job)
    for k,sig in kept.items():
        j.record(k,{},'done',id=originals[k],sig=sig,rows=d.tables[k].rows,kept=True)
    j.flush()
    return job


def new_id(db,name):
    num=db.ids(name).get(name.lower())
    require(num,'Cannot identify '+name)
    return num


def verify_load(db,k,t,s,all_ids=None):
    if s.get('summary'):
        stage=s['stage']
        sid=(all_ids.get(stage) if all_ids is not None else new_id(db,stage))
        require(sid==s['stage_id'] and db.structure(stage,t)==s['stage_sig']
                and db.fingerprint(stage,t)==s['summary'],'Retained staging data changed: '+k)
        require(db.fingerprint(t.name,t)==s['summary'],'Content aggregate mismatch: '+k)


def check_done(db,k,t,s,old=None):
    require(s.get('phase')=='done','Missing checkpoint: '+k)
    require(new_id(db,t.name)==s['id'] and db.count(t.name)==t.rows and db.structure(t.name,t)==s['sig'],
            'Completed object drift: '+k)
    if old:
        require(new_id(db,s['rollback'])==old,'Rollback copy missing or changed')
    verify_load(db,k,t,s)


def targets(db,k,old,cand,prev,stage,s):
    ids=db.ids(k,cand,prev,stage)
    require(ids.get(k)==old and prev not in ids and ids.get(cand)==s.get('candidate_id')
            and ids.get(stage)==s.get('stage_id'),'Unexpected target or auxiliary ID: '+k)


def publish(db,j,t,k,old,cand,prev,stage,s,own_ids=None):
    db.quiet(own_ids)
    tname=t.name
    ids=db.ids(tname,cand,prev,stage)
    recovered=ids.get(k)==s['candidate_id'] and ids.get(prev)==old and cand not in ids
    if recovered:
        require(s['phase']=='publishing','Unexpected earlier swap')
        verify_load(db,k,t,s)
    else:
        if old and ids.get(prev)==old and k not in ids and ids.get(cand)==s['candidate_id']:
            require(s['phase']=='publishing','Unexpected earlier rename')
            db.execute('RENAME TABLE '+ident(prev)+' TO '+ident(tname))
            raise Stop('Prior split rename reverted. Inspect and resume')
        require(ids.get(k)==old and prev not in ids and ids.get(cand)==s.get('candidate_id')
                and ids.get(stage)==s.get('stage_id'),'Unexpected target or auxiliary ID: '+k)
        if old:
            require(k not in db.dependencies() and db.structure(tname,t)==s['sig'],
                    'Existing table incompatible: '+k)
        require(db.structure(cand,t)==s['sig'] and db.count(cand)==t.rows,'Candidate drift')
        if s.get('summary'):
            require(db.fingerprint(cand,t)==s['summary'],'Candidate summary drift')
        j.update(k,s,'publishing')
        rename=(ident(tname)+' TO '+ident(prev)+', ') if old else ''
        try:
            db.execute('RENAME TABLE '+rename+ident(cand)+' TO '+ident(tname))
        except Exception:
            now=db.ids(tname,prev,cand)
            if old and now.get(prev)==old and k not in now and now.get(cand)==s['candidate_id']:
                db.execute('RENAME TABLE '+ident(prev)+' TO '+ident(tname))
            raise
    now=db.ids(tname,prev,cand)
    require(now.get(k)==s['candidate_id'] and now.get(prev)==old and cand not in now
            and db.count(tname)==t.rows and db.structure(tname,t)==s['sig'],'Published object check failed')
    if old:
        emit(replaced=k,rollback=prev)
    if s.get('stage_id'):
        emit(verified_stage_retained=stage)
    j.update(k,s,'done',_immediate=True,id=s['candidate_id'],rows=t.rows,rollback=prev if old else None)


def _legacy_table(db,j,job,k,t,f,idx,report,own_ids=None):
    """Legacy stage+append or replace swap path (also resumes v1.2.0 mid-stage tables)."""
    s=j.part(k)
    old=job['originals'].get(k)
    if s.get('phase')=='done':
        return
    if job['bind']['policy'][k]=='keep':
        sig=inspect_keep(db,t,k,old)
        j.update(k,s,'done',id=old,sig=sig,rows=t.rows,kept=True)
        return
    big=t.rows>=job['bind']['threshold']
    prefix='obr_'+job['tag']+'_'+str(idx)
    cand,prev,stage=[prefix+'_'+x for x in ('ready','prior','load')]
    if s.get('phase') in ('ready','publishing'):
        publish(db,j,t,k,old,cand,prev,stage,s,own_ids)
        return
    if not s:
        targets(db,k,old,cand,prev,stage,s)
        db.execute(t.create(cand))
        j.update(k,s,'checking',candidate_id=new_id(db,cand),rows=0,batch=0)
    targets(db,k,old,cand,prev,stage,s)
    sig=db.structure(cand,t)
    if old:
        require(db.structure(k,t)==sig,'Replacement schema mismatch: '+k)
    if s['phase']=='checking':
        j.update(k,s,'created',sig=sig)
    require(sig==s['sig'],'Candidate schema changed')
    if big and not s.get('stage_id'):
        db.create_stage(stage,cand)
        j.update(k,s,'created',stage_id=new_id(db,stage),stage=stage,stage_sig=db.structure(stage,t))
    dest=stage if big else cand
    if big:
        require(db.structure(stage,t)==s['stage_sig'],'Stage changed')
        require(db.count(cand)==0,'Uncertain APPEND result; inspect before proceeding')
    require(db.count(dest)==s['rows'],'Uncertain commit; do not replay. Inspect '+dest)
    require(sum(b.rows for b in t.batches[:s['batch']])==s['rows'],'Invalid checkpoint')
    for end,cols,n,values in packets(t,f,s['batch'],db.limit):
        method=db.write(dest,cols,values,n,big and db.local)
        j.update(k,s,'loading',batch=end,rows=s['rows']+n)
        report(k,s['rows'],method,n)
    require(s['rows']==t.rows and db.count(dest)==t.rows,'Loaded count mismatch')
    targets(db,k,old,cand,prev,stage,s)
    if big:
        summary=db.fingerprint(stage,t)
        require(summary[0]==t.rows,'Staging count mismatch')
        j.update(k,s,'appending',summary=summary,pre_id=s['candidate_id'])
        emit(indexing=k,rows=t.rows)
        db.append(cand,stage,t.rows)
        after=new_id(db,cand)
        require(after not in (old,s['stage_id']) and db.structure(cand,t)==s['sig']
                and db.fingerprint(cand,t)==summary,'APPEND verification failed')
        s['candidate_id']=after
        targets(db,k,old,cand,prev,stage,s)
    j.update(k,s,'ready')
    publish(db,j,t,k,old,cand,prev,stage,s,own_ids)


def _load_packets_parallel(pool,dest,k,t,d_path,j,s,report,max_bytes=2*1024**2,external_stop=None):
    """Stream packets sequentially from disk while all worker connections insert concurrently."""
    done_ranges = _state_ranges(s)
    gaps = missing_ranges(len(t.batches), done_ranges)
    if not gaps:
        return
    workers = min(len(pool), max(1, len(t.batches)))
    if workers == 1:
        with d_path.open('rb') as f:
            for b_start,b_end,cols,n,values in packets_for_ranges(t,f,gaps,pool[0].limit,max_bytes):
                if external_stop is not None and external_stop.is_set():
                    return
                method = pool[0].write(dest,cols,values,n,pool[0].local)
                done_ranges = add_range(done_ranges,b_start,b_end)
                new_rows = s['rows'] + n
                j.update(k,s,'loading',batch=_contiguous_batch(done_ranges),
                         done_ranges=done_ranges,rows=new_rows)
                report(k,new_rows,method,n)
        return

    task_q = queue.Queue(maxsize=workers * 2)
    result_q = queue.Queue(maxsize=workers * 4)
    stop_event = threading.Event()
    sentinel = object()

    def stopped():
        return stop_event.is_set() or (external_stop is not None and external_stop.is_set())

    def reader_thread():
        try:
            with d_path.open('rb') as f:
                for pkt in packets_for_ranges(t,f,gaps,pool[0].limit,max_bytes):
                    while not stopped():
                        try:
                            task_q.put(pkt, timeout=0.1)
                            break
                        except queue.Full:
                            continue
                    if stopped():
                        break
        except BaseException as exc:
            result_q.put(('err', exc))
        finally:
            for _ in range(workers):
                while True:
                    try:
                        task_q.put(sentinel, timeout=0.1)
                        break
                    except queue.Full:
                        if stopped():
                            try:
                                task_q.get_nowait()
                            except queue.Empty:
                                pass

    def worker_thread(wdb):
        try:
            while True:
                item = task_q.get()
                if item is sentinel:
                    return
                if stopped():
                    continue
                b_start,b_end,cols,n,values = item
                method = wdb.write(dest,cols,values,n,wdb.local)
                result_q.put(('ok', b_start, b_end, n, method))
        except BaseException as exc:
            stop_event.set()
            result_q.put(('err', exc))
        finally:
            result_q.put(('done', None))

    rt = threading.Thread(target=reader_thread, daemon=True)
    wts = [threading.Thread(target=worker_thread, args=(pool[i],), daemon=True) for i in range(workers)]
    rt.start()
    for wt in wts:
        wt.start()

    alive = workers
    first_exc = None
    last_report = 0.0
    pending_rows = 0
    try:
        while alive > 0:
            msg = result_q.get()
            kind = msg[0]
            if kind == 'done':
                alive -= 1
                continue
            if kind == 'err':
                if first_exc is None:
                    first_exc = msg[1]
                stop_event.set()
                continue
            _, b_start, b_end, n, method = msg
            done_ranges = add_range(done_ranges, b_start, b_end)
            new_rows = s['rows'] + n
            pending_rows += n
            if first_exc is None and not (external_stop is not None and external_stop.is_set()):
                try:
                    j.update(k,s,'loading',batch=_contiguous_batch(done_ranges),
                             done_ranges=done_ranges,rows=new_rows)
                except BaseException as exc:
                    # Pause or abort requested: stop dispatching, drain in-flight commits cleanly.
                    first_exc = exc
                    stop_event.set()
                    j.record(k,s,'loading',immediate=True,batch=_contiguous_batch(done_ranges),
                             done_ranges=done_ranges,rows=new_rows)
            else:
                stop_event.set()
                j.record(k,s,'loading',immediate=True,batch=_contiguous_batch(done_ranges),
                         done_ranges=done_ranges,rows=new_rows)
            now = time.monotonic()
            if first_exc is None and (now - last_report >= 0.8 or new_rows == t.rows):
                report(k, new_rows, method, pending_rows)
                pending_rows = 0
                last_report = now
        if pending_rows > 0:
            report(k, s['rows'], 'insert', pending_rows, silent=True)
            pending_rows = 0
    finally:
        stop_event.set()
        rt.join(timeout=5)
        for wt in wts:
            wt.join(timeout=30)
        j.flush()
    if first_exc is not None:
        raise first_exc


def _direct_large_table(pool,j,job,k,t,d_path,idx,report,own_ids,external_stop=None):
    """Fast direct-load path for large tables: defer secondary indexes, load in parallel, add indexes."""
    db = pool[0]
    s = j.part(k)
    old = job['originals'].get(k)
    if s.get('phase') == 'done':
        return
    # Resume legacy v1.2.0 mid-stage or ready/publishing tables safely.
    if s.get('stage_id') or s.get('phase') in ('ready','publishing','checking','created','appending'):
        with d_path.open('rb') as f:
            _legacy_table(db,j,job,k,t,f,idx,report,own_ids)
        return

    dest = t.name if old is None else f"obr_{job['tag']}_{idx}_ready"
    prev = f"obr_{job['tag']}_{idx}_prior" if old is not None else None
    if not s:
        create_sql, deferred_idx = t.create_deferred(dest)
        db.execute(create_sql)
        cid = new_id(db, dest)
        j.update(k,s,'loading',_immediate=True,direct=(old is None),candidate_id=cid,
                 deferred=list(deferred_idx),rows=0,batch=0,done_ranges=[])
    else:
        require(new_id(db, dest) == s['candidate_id'], 'Unexpected target ID: ' + k)
        require(db.count(dest) == s['rows'], 'Uncertain commit; do not replay. Inspect ' + dest)
        deferred_idx = tuple(s.get('deferred', ()))

    _load_packets_parallel(pool, dest, k, t, d_path, j, s, report,
                           max_bytes=2*1024**2, external_stop=external_stop)
    if external_stop is not None and external_stop.is_set():
        return
    require(s['rows'] == t.rows and db.count(dest) == t.rows, 'Loaded count mismatch: ' + k)

    if deferred_idx:
        emit(indexing=k, rows=t.rows)
        db.add_indexes(dest, deferred_idx)
        j.record(k, s, 'loading', immediate=True, deferred=[])

    sig = db.structure(dest, t)
    cid = new_id(db, dest)
    if old is None:
        j.update(k, s, 'done', _immediate=True, id=cid, sig=sig, rows=t.rows)
    else:
        s['candidate_id'] = cid
        s['sig'] = sig
        j.update(k, s, 'ready', _immediate=True)
        publish(db, j, t, k, old, dest, prev, f"obr_{job['tag']}_{idx}_load", s, own_ids)


def _fast_verify(pool,d,j,job,actions):
    """Bulk catalog verification + batched empty-table checks + parallel COUNT(*) verification."""
    db = pool[0]
    all_ids = db.ids()
    all_sigs = db.bulk_structures(d.tables)
    empty_names = []
    non_empty = []
    for k, t in d.tables.items():
        s = j.part(k)
        old = job['originals'].get(k) if actions[k] == 'replace' else None
        require(s.get('phase') == 'done', 'Missing checkpoint: ' + k)
        require(all_ids.get(k) == s['id'] and all_sigs.get(k) == s['sig'],
                'Completed object drift: ' + k)
        if old:
            require(all_ids.get(s['rollback']) == old, 'Rollback copy missing or changed')
        if s.get('summary'):
            verify_load(db, k, t, s, all_ids)
        if t.rows == 0:
            empty_names.append(t.name)
        else:
            non_empty.append((t.name, t.rows))

    if empty_names:
        non_empty_unexpected = db.bulk_check_empty(empty_names)
        if non_empty_unexpected:
            raise Stop('Completed object drift: ' + non_empty_unexpected[0])

    if non_empty:
        workers = min(len(pool), len(non_empty))
        if workers <= 1:
            for k, expected_rows in non_empty:
                require(db.count(k) == expected_rows, 'Completed object drift: ' + k)
        else:
            q = queue.Queue()
            for item in non_empty:
                q.put(item)
            err = []
            def verify_worker(wdb):
                while not err:
                    try:
                        k, expected_rows = q.get_nowait()
                    except queue.Empty:
                        return
                    try:
                        if wdb.count(k) != expected_rows:
                            err.append(Stop('Completed object drift: ' + k))
                            return
                    except BaseException as exc:
                        err.append(exc)
                        return
            threads = [threading.Thread(target=verify_worker, args=(pool[i],), daemon=True) for i in range(workers)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            if err:
                raise err[0]


def view_signature(db,k):
    ddl=db.one('SHOW CREATE VIEW '+ident(k))
    db.all('SELECT * FROM '+ident(k)+' LIMIT 0')
    return hashlib.sha256(str(ddl[1]).encode('utf8')).hexdigest()


def run(db,d,a,j):
    actions=policy(d,a)
    bind=binding(a,d,db,actions)
    verify=a.command=='verify'
    if not verify:
        db.quiet()
    if a.command in ('preflight','restore'):
        originals=snapshot(db,d,actions)
        kept=precheck_kept(db,d,actions,originals)
        emit(checked_kept=len(kept),new=sum(x=='new' for x in actions.values()),
             replace=[k for k,x in actions.items() if x=='replace'],packet_cap=db.limit)
        if a.command=='preflight':
            return
        db.quiet()
        job=prepare(j,bind,originals,d,kept)
    else:
        job=j.read(j.file)
        require(_bindings_compatible(job['bind'],bind) and job['order']==list(d.tables)+list(d.views),
                'Dump, options or destination differs from checkpoint')
        require(verify or not job.get('complete'),'Already complete; use verify')

    if not verify and j is not None:
        idx_file = j.base / 'dump-index.bin'
        if not idx_file.exists():
            try:
                d.save_cached(idx_file, private=j.private)
            except Exception:
                pass

    workers = max(1, min(int(getattr(a, 'parallel', 8) or 8), 16))
    pool = [db]
    try:
        if verify:
            non_empty_cnt = sum(1 for t in d.tables.values() if t.rows > 0)
            need = min(workers, max(1, non_empty_cnt))
            for _ in range(need - 1):
                pool.append(db.clone())
            _fast_verify(pool, d, j, job, actions)
            for k in d.views:
                s = j.part(k)
                require(s.get('phase') == 'done' and view_signature(db, k) == s['sig'], 'View drift: ' + k)
            emit(result='verified', tables=len(d.tables), views=len(d.views), rows=job['rows'])
            return

        # Pre-check already-done tables in bulk on resume (O(1) catalog queries instead of 4*N).
        done_tables = {}
        existing = {}
        for k, t in d.tables.items():
            s = j.part(k)
            existing[k] = s.get('rows', 0)
            if s.get('phase') == 'done':
                done_tables[k] = (t, s)
        if done_tables:
            all_ids = db.ids()
            all_sigs = db.bulk_structures({k: t for k, (t, _) in done_tables.items()})
            for k, (t, s) in done_tables.items():
                old = job['originals'].get(k) if not s.get('kept') else None
                require(all_ids.get(k) == s['id'] and all_sigs.get(k) == s['sig'],
                        'Completed object drift: ' + k)
                if old:
                    require(all_ids.get(s['rollback']) == old, 'Rollback copy missing or changed')

        pending_small = []
        pending_large = []
        pending_legacy = []
        threshold = job['bind']['threshold']
        for idx, (k, t) in enumerate(d.tables.items(), 1):
            s = j.part(k)
            if s.get('phase') == 'done':
                continue
            if actions[k] == 'keep':
                sig = inspect_keep(db, t, k, job['originals'][k])
                j.update(k, s, 'done', id=job['originals'][k], sig=sig, rows=t.rows, kept=True)
                continue
            if actions[k] == 'replace' or s.get('stage_id') or s.get('phase') in ('ready','publishing','checking','created','appending'):
                if t.rows >= threshold and not s.get('stage_id') and s.get('phase') not in ('ready','publishing','checking','created','appending'):
                    pending_large.append((idx, k, t))
                else:
                    pending_legacy.append((idx, k, t))
            elif t.rows >= threshold:
                pending_large.append((idx, k, t))
            else:
                pending_small.append((idx, k, t))

        # Largest tables first so big DML overlaps maximally with DDL and avoids tail stalls.
        if len(pending_large) > 1:
            pending_large.sort(key=lambda item: item[2].rows, reverse=True)

        overlap = bool(workers >= 2 and pending_large and
                       (len(pending_small) >= 2 or any(t.rows > 0 for _, _, t in pending_small)))
        need_workers = 1
        if overlap:
            need_workers = workers
        elif pending_large or len(pending_small) > 1:
            need_workers = min(workers, max(len(pending_small), min(workers, 8) if pending_large else 1))
        for _ in range(need_workers - 1):
            pool.append(db.clone())
        own_ids = {conn.conn_id for conn in pool}

        remaining = job['rows'] - sum(existing.values())
        written = 0
        completed_objects = len(done_tables) + sum(1 for k in d.tables if actions[k] == 'keep' and k not in done_tables)
        meter = WriteMeter(remaining)
        progress_lock = threading.Lock()
        last_emit = time.monotonic()

        def emit_progress(force=False):
            nonlocal last_emit
            with progress_lock:
                now = time.monotonic()
                if not force and now - last_emit < 1.2:
                    return
                last_emit = now
                snap = meter.read(written, now)
                objs = completed_objects
            emit(phase="committed", objects=objs, **snap)

        def report(name, n, method, delta_n=0, silent=False):
            nonlocal written
            with progress_lock:
                if delta_n:
                    written += delta_n
                if silent:
                    return
                metrics = meter.read(written)
                objs = completed_objects
            seconds = metrics['data_only_eta_seconds']
            eta = None
            if seconds is not None and seconds < 10**9:
                eta = (datetime.datetime.now().astimezone() +
                       datetime.timedelta(seconds=seconds)).isoformat(timespec='seconds')
            emit(table=name, rows=n, method=method, objects=objs,
                 rows_s=metrics['rows_per_second'], data_only_eta=eta, **metrics)

        emit_progress(force=True)

        # Phase 1 (& overlapped Phase 2): Parallel direct CREATE + INSERT for small/medium tables,
        # optionally overlapped with concurrent large-table parallel DML on a dedicated sub-pool.
        if pending_small:
            pending_meta = {}  # k -> (t, s)
            def flush_meta():
                if not pending_meta:
                    return
                with db._io_lock:
                    ids_map = db.ids()
                    sigs_map = db.bulk_structures({k: t for k, (t, _) in pending_meta.items()})
                for k, (t, s) in list(pending_meta.items()):
                    cid = ids_map.get(k)
                    require(cid, 'Cannot identify ' + k)
                    j.record(k, s, 'done', id=cid, sig=sigs_map[k], rows=t.rows)
                pending_meta.clear()
                j.flush()

            small_q = queue.Queue()
            for item in pending_small:
                small_q.put(item)
            done_q = queue.Queue()
            stop_all = threading.Event()

            def small_worker(wdb):
                with d.path.open('rb') as f:
                    while not stop_all.is_set():
                        try:
                            idx, k, t = small_q.get_nowait()
                        except queue.Empty:
                            return
                        try:
                            s = j.part(k)
                            tname = t.name
                            if s.get('phase') == 'loaded':
                                with wdb._io_lock:
                                    require(wdb.count(tname) == t.rows, 'Loaded count mismatch: ' + k)
                                done_q.put(('small_ok', k, t, s, 0))
                                continue
                            if t.rows == 0:
                                if not s:
                                    with wdb._io_lock:
                                        wdb.execute(t.create(tname))
                                done_q.put(('small_ok', k, t, s, 0))
                                continue
                            if not s:
                                # Medium tables (< large_rows) insert directly with indexes: OceanBase
                                # online ADD INDEX carries a fixed ~10-12s DDL state-machine overhead.
                                with wdb._io_lock:
                                    wdb.execute(t.create(tname))
                                start_batch = 0
                                done_rows = 0
                                deferred_idx = ()
                            else:
                                with wdb._io_lock:
                                    require(wdb.count(tname) == s.get('rows', 0),
                                            'Uncertain commit; do not replay. Inspect ' + k)
                                start_batch = int(s.get('batch', 0) or 0)
                                done_rows = int(s.get('rows', 0) or 0)
                                deferred_idx = tuple(s.get('deferred', ()))
                            pkt_count = 0
                            try:
                                for end, cols, n, values in packets(t, f, start_batch, wdb.limit, max_bytes=2*1024**2):
                                    with wdb._io_lock:
                                        wdb.write(tname, cols, values, n, wdb.local)
                                    done_rows += n
                                    start_batch = end
                                    pkt_count += 1
                                if deferred_idx:
                                    with wdb._io_lock:
                                        wdb.add_indexes(tname, deferred_idx)
                                    deferred_idx = ()
                                if pkt_count > 1 or s:
                                    with wdb._io_lock:
                                        require(wdb.count(tname) == t.rows, 'Loaded count mismatch: ' + k)
                            except BaseException:
                                # Persist partial progress cleanly so resume never replays committed packets.
                                try:
                                    with wdb._io_lock:
                                        cid = new_id(wdb, tname)
                                    j.record(k, s, 'loading', immediate=True, direct=True,
                                             candidate_id=cid, batch=start_batch,
                                             done_ranges=[[0, start_batch]] if start_batch else [],
                                             deferred=list(deferred_idx), rows=done_rows)
                                except Exception:
                                    pass
                                raise
                            done_q.put(('small_ok', k, t, s, t.rows - existing[k]))
                        except BaseException as exc:
                            stop_all.set()
                            done_q.put(('small_err', exc))
                            return

            def spawn_small(conns):
                for c in conns:
                    def _run_s(wdb=c):
                        try:
                            small_worker(wdb)
                        finally:
                            done_q.put(('small_exit', None))
                    th = threading.Thread(target=_run_s, daemon=True)
                    th.start()
                    wthreads.append(th)

            wthreads = []
            ddl_done_event = threading.Event()
            if overlap:
                dml_w = min(max(1, len(pool) // 2), 8)
                ddl_w = min(len(pool) - dml_w, len(pending_small))
                ddl_pool = pool[:ddl_w]
                dml_pool = pool[ddl_w:]
            else:
                ddl_pool = pool[:min(len(pool), len(pending_small))]
                dml_pool = []

            spawn_small(ddl_pool)
            alive_small = len(ddl_pool)
            dml_running = False
            dml_thread = None

            if overlap:
                dml_running = True
                def dml_coordinator():
                    try:
                        for idx, k, t in pending_large:
                            if stop_all.is_set():
                                break
                            use_pool = pool if ddl_done_event.is_set() else dml_pool
                            use_pool[0].quiet(own_ids)
                            _direct_large_table(use_pool, j, job, k, t, d.path, idx, report, own_ids,
                                                external_stop=stop_all)
                            if not stop_all.is_set():
                                done_q.put(('dml_table_done', k))
                        done_q.put(('dml_done', None))
                    except BaseException as exc:
                        stop_all.set()
                        done_q.put(('dml_err', exc))
                dml_thread = threading.Thread(target=dml_coordinator, daemon=True)
                dml_thread.start()
                pending_large = []  # Handled concurrently by dml_coordinator.

            first_exc = None
            try:
                while alive_small > 0 or dml_running:
                    msg = done_q.get()
                    kind = msg[0]
                    if kind == 'small_exit':
                        alive_small -= 1
                        if alive_small == 0:
                            if pending_meta:
                                flush_meta()
                            ddl_done_event.set()
                        continue
                    if kind == 'dml_table_done':
                        with progress_lock:
                            completed_objects += 1
                        emit_progress(force=True)
                        continue
                    if kind == 'dml_done':
                        dml_running = False
                        # Steal idle DML connections into the DDL lane if small tables remain!
                        if (first_exc is None and not stop_all.is_set()
                                and alive_small > 0 and not small_q.empty() and dml_pool):
                            alive_small += len(dml_pool)
                            spawn_small(dml_pool)
                        continue
                    if kind == 'dml_err':
                        dml_running = False
                        if first_exc is None:
                            first_exc = msg[1]
                        stop_all.set()
                        continue
                    if kind == 'small_err':
                        if first_exc is None:
                            first_exc = msg[1]
                        stop_all.set()
                        continue
                    _, k, t, s, delta_rows = msg
                    pending_meta[k] = (t, s)
                    with progress_lock:
                        written += delta_rows
                        completed_objects += 1
                    if first_exc is None and not stop_all.is_set():
                        try:
                            # Mark 'loaded' (triggers safe pause hook); flush_meta promotes to 'done' with id+sig.
                            j.update(k, s, 'loaded', batch=len(t.batches), rows=t.rows)
                        except BaseException as exc:
                            first_exc = exc
                            stop_all.set()
                        if len(pending_meta) >= 500:
                            flush_meta()
                        emit_progress()
            finally:
                stop_all.set()
                for th in wthreads:
                    th.join(timeout=60)
                if dml_thread is not None:
                    dml_thread.join(timeout=120)
                if pending_meta:
                    flush_meta()
            if first_exc is not None:
                raise first_exc
            emit_progress(force=True)

        # Phase 2 (when not overlapped): Parallel packet loading for large tables + deferred index builds.
        for idx, k, t in pending_large:
            db.quiet(own_ids)
            _direct_large_table(pool, j, job, k, t, d.path, idx, report, own_ids)
            with progress_lock:
                completed_objects += 1
            emit_progress(force=True)

        # Phase 3: Legacy / small replace tables.
        if pending_legacy:
            with d.path.open('rb') as f:
                for idx, k, t in pending_legacy:
                    _legacy_table(db, j, job, k, t, f, idx, report, own_ids)
                    with progress_lock:
                        completed_objects += 1
                    emit_progress(force=True)

        # Phase 4: Views (in dump order).
        for k, query in d.views.items():
            s = j.part(k)
            if s.get('phase') != 'done':
                db.execute('CREATE VIEW ' + ident(k) + ' AS ' + query)
                j.update(k, s, 'done', _immediate=True, sig=view_signature(db, k))
                completed_objects += 1

        j.flush()
        job.update(complete=True, finished=datetime.datetime.now().astimezone().isoformat(timespec='seconds'))
        j.save(j.file, job)
        emit(result='complete', tables=len(d.tables), views=len(d.views), rows=job['rows'])
    finally:
        for conn in pool[1:]:
            try:
                conn.close()
            except Exception:
                pass
