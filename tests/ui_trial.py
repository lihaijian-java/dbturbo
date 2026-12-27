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

def action(w,which,expect,allow=False,pause=False,*,selector=None,cancel_export=False,limit=120):
    result=[];prompts=[]
    def receive(msg):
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
    until(lambda:bool(result),limit=limit)
    timer.stop()
    w.channel.event.disconnect(receive)
    w.channel.ended.disconnect(finish)
    final=result[-1]
    if final['phase']!=expect:raise AssertionError((expect,final))
    if allow and not prompts:raise AssertionError('Missing consent gate')
    print('UI',expect,flush=True)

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
    w.nav[0].click()
    f.dbtype.setCurrentIndex(f.dbtype.findData('sqlite'))
    f.drop.set_file(str(user_sql))
    f.sqlite_path.setText(str(db))
    f.remember.setChecked(True)
    assert f.values()['database']==str(db)
    action(w,f.drop.inspect,'planned')
    action(w,f.probe,'connected')
    action(w,f.secondary,'checked')
    assert '7,002' in f.drop.subtitle.raw
    action(w,f.primary,'cancelled')
    with contextlib.closing(sqlite3.connect(db)) as dbconn:
        assert not dbconn.execute("SELECT name FROM sqlite_master").fetchall()
    w.live.back.click()
    action(w,f.primary,'paused',True,True)
    assert jobs()[0]['phase']=='paused' and len(jobs())==1
    assert w.live.history.isVisible()
    w.live.history.click();app.processEvents()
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
        if '--tcp' in sys.argv:
            for engine in ('h2','derby'):
                with tempfile.TemporaryDirectory(dir=project/'build',prefix='ui-test-') as tmp:run_network(Path(tmp),engine)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
