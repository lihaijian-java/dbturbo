"""Offline self-test. No user settings or data, only an isolated synthetic SQLite target."""
from pathlib import Path
import contextlib,json,os,secrets,sqlite3,subprocess,tempfile,sys,time
import runtime


def exercise_db(work):
    sample=work/'还原示例.sql'
    target=work/'隔离库.sqlite'
    sample.write_text("CREATE TABLE sample (id INTEGER PRIMARY KEY, label VARCHAR(64));\n"
        "INSERT INTO sample VALUES (1,'中文;示例'),(2,'本机检查');\n"
        "CREATE TABLE extra (id INTEGER PRIMARY KEY, amount DECIMAL(12,2));\n"+
        "".join(f'INSERT INTO extra VALUES ({i},{i}.25);\n' for i in range(1,201)),
        encoding='utf8',newline='\n')
    target.touch()
    values=dict(engine='sqlite',backup=str(sample),database=str(target),remember=True)
    test_secret='synthetic-'+secrets.token_hex(24)
    def run(action,accept=False):
        req=dict(action=action,values=values,password=test_secret)
        with subprocess.Popen(runtime.command('--worker'),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,**runtime.child_flags()) as child:
            child.stdin.write((json.dumps(req)+'\n').encode('ascii'));child.stdin.flush()
            got=0
            last={}
            for line in child.stdout:
                if test_secret.encode() in line:raise AssertionError('private data')
                ev=json.loads(line)
                if ev.get('phase')=='confirm':
                    got+=1
                    child.stdin.write(((ev['nonce'] if accept else 'cancel')+'\n').encode('ascii'));child.stdin.flush()
                last=ev
            code=child.wait(timeout=40)
            if got!=int(action=='restore'):raise RuntimeError('confirmation')
            return last['phase'],code
    def expect(action,result,accept=False):
        phase,rc=run(action,accept)
        if phase!=result or (rc==0)!=(result!='error'):raise RuntimeError(action+'-'+phase)
    expect('plan','planned');expect('connect','connected');expect('preflight','checked')
    expect('restore','cancelled')
    with contextlib.closing(sqlite3.connect(target)) as db:
        if db.execute('select count(*) from sqlite_master').fetchone()!=(0,):raise RuntimeError('cancel')
    expect('restore','verified',True)
    from privacy import read_profile,history
    jobs=history(runtime.ALIAS)
    if len(jobs)!=1:raise RuntimeError('job count')
    v=read_profile(runtime.ALIAS)
    if 'password' in v or v.get('backup')!=str(sample):raise RuntimeError('private form')
    for path in runtime.private_home().rglob('*'):
        if not path.is_file():continue
        data=path.read_bytes()
        if any(x.encode('utf8') in data for x in (test_secret,str(sample),sample.name,target.name,'中文;示例')):
            raise RuntimeError('private trace')
    values['job']=jobs[0].name
    expect('verify','verified')
    with contextlib.closing(sqlite3.connect(target)) as db:
        if db.execute('SELECT label FROM sample ORDER BY id').fetchall()!=[('中文;示例',),('本机检查',)]:
            raise RuntimeError('encoding')
        if db.execute('SELECT COUNT(*) FROM extra').fetchone()!=(200,):raise RuntimeError('rows')
        db.execute("UPDATE sample SET label='修改' WHERE id=2")
        db.commit()
    expect('verify','error')
    return True


def application_smoke():
    from PySide6.QtCore import Qt,qVersion
    from gui import QApplication,install_styles,Window
    app=QApplication.instance() or QApplication([])
    install_styles(app)
    w=Window()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    w.show()
    app.processEvents()
    for i in (1,2,3,0):w.navigate(i);app.processEvents()
    if w.drivers.table.rowCount()!=28 or w.form.dbtype.count()!=28:raise RuntimeError('catalog')
    w.close()
    return qVersion()


def self_test():
    from engine_bridge import RUNNABLE
    from driver_store import manifest, verified, artifact_path, installed, bundled
    output=runtime.private_home()/'diagnostics'
    output.mkdir(parents=True,exist_ok=True,mode=0o700)
    if output.resolve()!=output:return 2
    stamp=time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)
    report=output/('selftest-'+stamp+'.json')
    results=dict(status='running',version=runtime.app_version(),platform=sys.platform,python=sys.version.split()[0],
                 probes={},missing=[],sqlite=False,gui=False,driverFiles=0)
    step='initialization'
    def record():
        from privacy import atomic
        atomic(report,(json.dumps(results,ensure_ascii=False,indent=2)+'\n').encode('utf8'))
    record()
    try:
        with tempfile.TemporaryDirectory(prefix="sqlrk-check-") as t:
            path=Path(t).resolve()
            os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
            from shutil import copyfile
            for row in manifest().values():
                if artifact_path(row).exists():
                    origin = verified(row)
                    if bundled(row):
                        results['driverFiles'] += 1
                        continue
                    dest = path/'SqlRestoreKit'/'drivers'/row['sha256']/'driver.jar'
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    copyfile(origin, dest)
                    results['driverFiles'] += 1
            os.environ['LOCALAPPDATA']=str(path)
            step='gui'
            results['qt']=application_smoke();results['gui']=True
            step='jdbc'
            record()
            step='probes'
            for key in RUNNABLE:
                if not installed(key):
                    results['missing'].append(key)
                    continue
                req=json.dumps({'action':'probe','engine':key})+'\n'
                run=subprocess.run(runtime.command('--worker'),input=req.encode('ascii'),stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL,timeout=90,**runtime.child_flags())
                ok=False
                for line in run.stdout.splitlines():
                    try:event=json.loads(line)
                    except Exception:continue
                    if event.get('phase')=='probed' and event.get('engine')==key:ok=event.get('available') is True
                results['probes'][key]=ok and run.returncode==0
                record()
            step='sqlite'
            results['sqlite']=exercise_db(path)
            step='verification'
            if len(results['probes'])+len(results['missing'])!=len(RUNNABLE) or not all(results['probes'].values()):
                raise RuntimeError('Incomplete')
            results['status']='passed'
    except Exception as error:
        results.update(status='failed',stage=step,error=type(error).__name__)
    record()
    if sys.stdout is not None:
        print('SQLRK CHECK',results['status'],len(results['probes']),results.get('stage',''))
    return int(results['status']!='passed')
