"""Exercise the shipped window with an isolated profile and a fresh, synthetic SQLite file."""
import os, sys, tempfile, time, sqlite3, contextlib
from pathlib import Path
project=Path(__file__).resolve().parents[1]
source=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else project/'build/win'
sys.path.insert(0,str(source/'scripts'))
import runtime
runtime.start()
from PySide6.QtCore import QTimer,Qt
from gui import QApplication,install_styles,Window
from form import Confirmation
from driver_ui import DriverDialog
from engine_bridge import jobs,RUNNABLE
from privacy import read_profile
from ui_parts import Dialog

app=QApplication([])
install_styles(app)
errors=[]
def except_hook(typ,obj,tb):
    errors.append((typ.__name__,str(obj)[:220],tb.tb_lineno))
sys.excepthook=except_hook
out=project/'build/review'
out.mkdir(exist_ok=True)
kt=Qt.WidgetAttribute.WA_DontShowOnScreen
original=Dialog.__init__
def hide(dialog,*a,**kw):
    original(dialog,*a,**kw)
    dialog.setAttribute(kt)
Dialog.__init__=hide

def launch():
    w=Window();w.setAttribute(kt)
    w.resize(1100,750);w.show()
    app.processEvents()
    return w

def until(predicate,limit=60):
    end=time.monotonic()+limit
    while not predicate():
        app.processEvents()
        if errors:raise AssertionError(errors)
        if time.monotonic()>end:raise AssertionError('timeout')
        time.sleep(.012)
    for _ in range(3):app.processEvents()
    if errors:raise AssertionError(errors)

def action(w,which,expect,allow=False,pause=False,*,selector=None,cancel_export=False,limit=120,cancel_check=False):
    result=[];prompts=[];updates=[]
    def receive(msg):
        if msg.get('stage') or msg.get('activity'):
            updates.append((msg.get('stage') or msg.get('activity'),msg.get('units'),msg.get('total_units')))
        if msg.get('activity') and w.active in ('plan','preflight') and not cancel_check:
            assert w.form.transfer.isVisible() and w.form.transfer.bar.isVisible()
        if msg.get('phase')=='exporting':
            assert w.export.transfer.isVisible()
        if msg.get('phase')=='exporting':
            print('Export stage',msg['stage'],msg.get('rows'),flush=True)
        if msg.get('phase')=='exporting' and cancel_export and w.export.start_button.isEnabled():
            w.export.start_button.click()
        if msg.get('phase')=='restore' and pause:
            w.live.stop.click()
    def finish(msg):
        result.append(msg)
    def answer():
        d=app.activeModalWidget()
        if d is None:return
        if selector and d.windowTitle()=='选择导出表':
            selector(d)
        elif isinstance(d,Confirmation):
            if prompts:return
            assert not d.yes.isEnabled()
            prompts.append(True)
            if allow:
                d.consent.click();d.yes.click()
            else:d.reject()
        else:
            errors.append(('unexpected dialog',d.windowTitle(),w.channel.last.get('reason','')))
            d.reject()
    w.channel.event.connect(receive)
    w.channel.ended.connect(finish)
    timer=QTimer(w);timer.setInterval(30);timer.timeout.connect(answer);timer.start()
    which.click()
    assert not w.version_button.isEnabled()
    if cancel_check:
        assert w.form.cancel_check.isVisible() and w.form.cancel_check.isEnabled()
        w.form.cancel_check.click()
    until(lambda:bool(result),limit=limit)
    timer.stop()
    w.channel.event.disconnect(receive)
    w.channel.ended.disconnect(finish)
    final=result[-1]
    if final['phase']!=expect:raise AssertionError((expect,final))
    if allow and not prompts:raise AssertionError('Missing consent gate')
    assert w.version_button.isEnabled()
    print('UI',expect,flush=True)
    return updates

def setup_profile(t):
    import shutil
    from driver_store import artifacts, artifact_path, verified, bundled
    os.environ['LOCALAPPDATA']=str(t)
    for row in artifacts("h2 derby derbyclient derbyshared"):
        if bundled(row):continue
        jar=artifact_path(row)
        jar.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(project/'build'/'downloads'/row["file"],jar)
        verified(row)


def driver_dependency_trial():
    """Probe both incomplete and complete user selections in real workers."""
    from gui import Channel
    from catalog import PROFILES
    from driver_store import inspect_local, recommendation
    import hashlib
    rows=recommendation('informix')
    files=[]
    for row in rows:
        jar=project/'build/downloads'/row['file']
        assert jar.resolve(strict=True)==jar and hashlib.sha256(jar.read_bytes()).hexdigest()==row['sha256']
        files.append(str(jar))
    assert len(files)==2
    channel=Channel(app)
    events=[]
    channel.ended.connect(events.append)
    for n in (1,2):
        events.clear()
        reviewed=inspect_local('informix',files[:n],PROFILES['informix'].driver)
        channel.start(dict(action='probe',engine='informix',driver=reviewed))
        work=Path(channel.driver_stage.path())
        assert work.is_dir()
        until(lambda:bool(events))
        msg,=events
        assert not work.exists() and channel.driver_stage is None
        if n==1:
            assert msg['phase']=='error' and 'BSON' in msg['reason']
        else:
            assert msg['phase']=='probed' and msg['available']
    print('PASS Informix dependency and local JAR cleanup on failure and success')


def run(t):
    setup_profile(t)
    os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
    user_sql=t/'测试数据.sql';db=t/'测试目标.sqlite'
    db.touch()
    user_sql.write_text('CREATE TABLE profile_a (id INTEGER PRIMARY KEY, value_a VARCHAR(80));\n'+
        ''.join(f"INSERT INTO profile_a VALUES ({i},'中文;示例{i}');\n" for i in range(1,7001))+
        'CREATE TABLE detail_b (id INTEGER PRIMARY KEY, price NUMERIC(15,2));\n'+
        'INSERT INTO detail_b VALUES (1,8.50),(2,9.00);\n',encoding='utf8',newline='\n')
    w=launch()
    assert w.pages.currentIndex()==0
    # Verify disclosure flags and secrets are cleared on changes.
    f=w.form
    f.drop.demo.click()
    assert f.key()=='sqlite' and Path(f.drop.path).read_bytes()==(project/'docs/示例/SQLite试用.sql').read_bytes()
    f.new_form()
    f.dbtype.setCurrentIndex(f.dbtype.findData('postgresql'))
    f.by_url.click()
    f.url.setText('jdbc:postgresql://db.example.org/sample?sslmode=verify-full')
    assert not f.url_error and f.conn.currentData()=='tls' and f.inputs['database'].text()=='sample'
    assert f.inputs['database'].isReadOnly() and not f.conn.isEnabled() and 'url' not in f.values()
    f.inputs['password'].setText('test-placeholder')
    f.url.setText('jdbc:postgresql://db.example.org/sample?password=removed')
    assert f.url_error and not f.url.text() and not f.inputs['password'].text() and not f.values()['host']
    f.manual.click()
    assert f.conn.isEnabled() and not f.inputs['database'].isReadOnly()
    assert f.inputs['password'].echoMode()==f.inputs['password'].EchoMode.Password
    f.inputs['password'].setText('non-secret-fixture')
    f.conn.setCurrentIndex(f.conn.findData('private'))
    f.extra.update(dict(replace='abc',trial=True))
    f.target_changed('host')
    assert not f.inputs['password'].text() and not f.extra and f.conn.currentData()=='loopback'
    for k in RUNNABLE:
        f.dbtype.setCurrentIndex(f.dbtype.findData(k));app.processEvents()
        assert f.key()==k
        assert f.sqlite.isVisible()==(k=='sqlite')
        assert f.inputs['host'].isVisible()==(k!='sqlite')
    w.nav[2].click()
    assert w.pages.currentIndex()==2
    counts=[sum(w.drivers.state(k)==v for k in RUNNABLE) for v in ('native','ready','missing','custom')]
    assert counts[0]>=2 and counts[0]+counts[1]>=4 and sum(counts)==28
    for i,n in enumerate([28,*counts]):
        w.drivers.filter.setCurrentIndex(i);app.processEvents()
        assert w.drivers.table.rowCount()==n
    w.drivers.filter.setCurrentIndex(0)
    w.drivers.search.setText('mysql');app.processEvents()
    assert w.drivers.table.rowCount()>=2
    w.drivers.search.clear();app.processEvents()
    w.drivers.begin(['sqlite','h2'])
    until(lambda:not w.drivers.active)
    assert not w.drivers.fail and w.drivers.ticks==2
    driver_dependency_trial()
    w.nav[0].click()
    f.dbtype.setCurrentIndex(f.dbtype.findData('sqlite'))
    f.drop.set_file(str(user_sql))
    f.sqlite_path.setText(str(db))
    f.remember.setChecked(True)
    assert f.values()['database']==str(db)
    action(w,f.drop.inspect,'cancelled',cancel_check=True)
    assert not jobs() and db.stat().st_size==0
    events=action(w,f.drop.inspect,'planned')
    assert any(stage=='scan' and a==b and a for stage,a,b in events),events
    assert f.drop.details.isVisible() and len(f.drop.entries)==2
    from transfer_ui import Review
    review=Review(w,f.drop.entries,f.drop.total)
    review.show();app.processEvents()
    model=review.model
    assert review.mode.width()>=review.mode.fontMetrics().horizontalAdvance('全部操作')+52
    assert model.rowCount()==2 and model.shown[0][1]==7000 and '7,002' in review.summary.text()
    review.table.sortByColumn(1,Qt.SortOrder.AscendingOrder)
    assert model.shown[0][1]==2 and review.mode.count()==2
    review.mode.setCurrentIndex(1)
    review.find.setText('PROFILE_a')
    until(lambda:model.rowCount()==1)
    assert model.shown[0][0]=='profile_a' and '7,000' in review.summary.text()
    review.find.setText('not-present')
    until(lambda:not model.rowCount())
    review.reject();review.deleteLater()
    action(w,f.probe,'connected')
    action(w,f.secondary,'cancelled',cancel_check=True)
    assert not jobs()
    events=action(w,f.secondary,'checked')
    assert any(stage=='objects' and a==b==2 for stage,a,b in events),events
    assert '7,002' in f.drop.subtitle.raw
    action(w,f.primary,'cancelled')
    with contextlib.closing(sqlite3.connect(db)) as dbconn:
        assert not dbconn.execute("SELECT name FROM sqlite_master").fetchall()
    w.live.back.click()
    action(w,f.primary,'paused',True,True)
    assert jobs()[0]['phase']=='paused' and len(jobs())==1
    assert w.live.history.isVisible()
    w.live.history.click();until(lambda:not w.history.loading)
    assert len(w.history.items)==1 and w.history.items[0]['phase']=='paused'
    assert not w.history.bulk.isEnabled()
    w.grab().save(str(out/'paused.png'))
    w.close()
    w=launch()
    current=jobs()[0]
    w.load_job(current)
    assert w.form.job and not w.form.job_complete and w.form.key()=='sqlite'
    action(w,w.form.primary,'verified',True)
    assert len(jobs())==1 and jobs()[0]['phase']=='verified'
    with contextlib.closing(sqlite3.connect(db)) as dbconn:
        assert dbconn.execute('SELECT COUNT(*) FROM profile_a').fetchone()==(7000,)
        assert dbconn.execute('SELECT SUM(price) FROM detail_b').fetchone()==(17.5,)
        assert dbconn.execute('SELECT value_a FROM profile_a where id=1').fetchone()==('中文;示例1',)
    w.load_job(jobs()[0])
    action(w,w.form.primary,'verified')
    w.live.back.click()
    assert not w.form.job
    w.close()
    print('PASS 28 forms, driver filters, offline probe, no-write cancellation, safe stop, restart, resume, verified contents')

def preview_trial(t):
    """A warm check still rehashes every byte and re-reads the target catalog."""
    setup_profile(t)
    path=t/'review.sql'
    dst=t/'review.db'
    dst.touch()
    with path.open('w',encoding='utf8',newline='\n') as f:
        f.write('CREATE TABLE test_preview (id INTEGER PRIMARY KEY, sample VARCHAR(160));\n')
        for n in range(85000):
            f.write("INSERT INTO test_preview VALUES ("+str(n)+",'"+'z'*90+"');\n")
    assert path.stat().st_size>8*1024**2
    w=launch()
    form=w.form
    form.dbtype.setCurrentIndex(form.dbtype.findData('sqlite'))
    form.drop.set_file(str(path))
    form.sqlite_path.setText(str(dst))
    before=time.monotonic()
    cold=action(w,form.drop.inspect,'planned')
    middle=time.monotonic()
    assert any(s=='index_save' for s,_,_ in cold),cold[-5:]
    folder=Path(w.channel.review_stage.path())
    sealed=folder/'index.bin'
    assert sealed.is_file() and b'test_preview' not in sealed.read_bytes()
    warm=action(w,form.drop.inspect,'planned')
    finish=time.monotonic()
    assert 'scan' not in [s for s,_,_ in warm]
    assert {'index_hit','fingerprint'}<={s for s,_,_ in warm}
    follow=action(w,form.secondary,'checked')
    assert {'index_hit','objects'}<={s for s,_,_ in follow}
    assert not jobs()
    # Same path, mtime and file size do not constitute an identity.
    original=path.stat()
    with path.open('r+b') as f:
        pos=f.read(256).index(b'z'*30)
        f.seek(pos)
        f.write(b'k')
    os.utime(path,ns=(original.st_atime_ns,original.st_mtime_ns))
    changed=action(w,form.secondary,'checked')
    assert 'scan' in [s for s,_,_ in changed] and not any(s=='index_hit' for s,_,_ in changed)
    final=action(w,form.primary,'verified',True)
    assert any(s=='index_hit' for s,_,_ in final)
    with contextlib.closing(sqlite3.connect(dst)) as db:
        assert db.execute('SELECT COUNT(*) FROM test_preview').fetchone()==(85000,)
        assert db.execute('SELECT sample FROM test_preview WHERE id=0').fetchone()==('k'+'z'*89,)
    w.close()
    assert not folder.exists()
    print('PASS sealed per-window index, recheck and same-size modification',
          'cold/warm seconds',round(middle-before,3),round(finish-middle,3),flush=True)


def run_network(t,kind):
    sys.path.insert(0,str(project/'tests'))
    from db_trial import network
    setup_profile(t)
    os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
    sample=t/'关联 校验.sql'
    sample.write_text("CREATE TABLE desktop_sample (id INTEGER PRIMARY KEY, label VARCHAR(90));\n"+
                      "".join(f"INSERT INTO desktop_sample VALUES ({i},'网络;示例{i}');\n" for i in range(1,503)),
                      encoding='utf8',newline='\n')
    with network(kind) as (args,password):
        fields={k[2:]:v for k,v in zip(args[::2],args[1::2])}
        assert fields['host']=='127.0.0.1'
        w=launch()
        f=w.form
        f.dbtype.setCurrentIndex(f.dbtype.findData(kind))
        import gzip, zipfile
        if kind=='h2':
            compressed=sample.with_suffix('.sql.gz')
            compressed.write_bytes(gzip.compress(sample.read_bytes()))
            dlg=DriverDialog(w,kind)
            dlg.setAttribute(kt)
            dlg.show()
            app.processEvents()
            assert not dlg.apply.isEnabled()
            dlg.files=[str(project/'build/downloads/h2-2.4.240.jar')]
            dlg.review_files()
            assert dlg.reviewed and not dlg.apply.isEnabled()
            dlg.trust.setChecked(True)
            dlg.apply.click()
            w.drivers.pending=dlg.choice
            w.drivers.begin([kind])
            until(lambda:not w.drivers.active)
            assert kind in w.drivers.custom
            dlg.deleteLater()
        else:
            compressed=sample.with_suffix('.zip')
            with zipfile.ZipFile(compressed,'w') as archive:
                archive.writestr('example.sql',sample.read_bytes())
        sample=compressed
        f.drop.set_file(str(sample))
        url='jdbc:'+('h2:tcp:' if kind=='h2' else 'derby:')+f"//{fields['host']}:{fields['port']}/{fields['database']}"
        f.by_url.click()
        f.url.setText(url)
        app.processEvents()
        assert not f.url_error and f.values()['database']==fields['database']
        for k in ('user','schema'):f.inputs[k].setText(fields[k])
        assert f.values()['port']==fields['port'] and 'url' not in f.values()
        f.inputs['password'].setText(password)
        f.remember.setChecked(False)
        action(w,f.probe,'connected')
        action(w,f.secondary,'checked')
        action(w,f.primary,'verified',True)
        assert not f.inputs['password'].text()
        items=jobs()
        assert len(items)==1 and items[0]['phase']=='verified'
        assert set(items[0]['config'])=={'job','remember'}
        assert items[0]['rows']==502
        w.load_job(items[0])
        assert not w.form.inputs['host'].text() and not w.form.inputs['password'].text()
        w.form.drop.set_file(str(sample))
        for k,v in fields.items():w.form.inputs[k].setText(v)
        w.form.inputs['password'].setText(password)
        action(w,w.form.primary,'verified')
        w.nav[0].click();assert w.form.job is None
        w.close()
        for p in runtime.private_home().rglob('*'):
            if p.is_file():
                data=p.read_bytes()
                assert password.encode() not in data and fields['database'].encode() not in data
    print('PASS GUI',kind,'URL, compressed SQL, network, consent, restore, verification, no saved connection and no password in records')

if __name__=='__main__':
    try:
        with tempfile.TemporaryDirectory(dir=project/'build',prefix='ui-test-') as tmp:run(Path(tmp))
        with tempfile.TemporaryDirectory(dir=project/'build',prefix='ui-review-') as tmp:preview_trial(Path(tmp))
        if '--tcp' in sys.argv:
            for engine in ('h2','derby'):
                with tempfile.TemporaryDirectory(dir=project/'build',prefix='ui-test-') as tmp:run_network(Path(tmp),engine)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
