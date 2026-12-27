"""Test only the packaged SQLite example via the ordinary private worker protocol."""
from pathlib import Path
import contextlib,json,os,sqlite3,subprocess,sys,tempfile
root=Path(__file__).resolve().parents[1]
image=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(image/'scripts'))
import runtime
runtime.start()
from privacy import history
with tempfile.TemporaryDirectory(prefix='demo-',dir=root/'build') as temp:
    base=Path(temp)
    os.environ['LOCALAPPDATA']=str(base)
    os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
    sample=root/'dist'/('offline' if os.getenv('SQLRK_ALL_DRIVERS')=='1' else 'public')/runtime.app_version()/'示例/SQLite试用.sql'
    assert sample.read_bytes()==(root/'docs/示例/SQLite试用.sql').read_bytes()
    db=base/'试用数据库.db'
    db.touch()
    values=dict(engine='sqlite',remember=False,backup=str(sample),database=str(db))
    def submit(action,expected):
        req=dict(action=action,values=values,password='')
        with subprocess.Popen(runtime.command('--worker'),stdin=subprocess.PIPE,stdout=subprocess.PIPE,**runtime.child_flags()) as child:
            child.stdin.write((json.dumps(req)+'\n').encode('ascii'));child.stdin.flush()
            consent=0
            for line in child.stdout:
                result=json.loads(line)
                if result['phase']=='confirm':
                    assert action=='restore' and not consent and result['tables']==2 and result['rows']==6
                    consent+=1
                    child.stdin.write((result['nonce']+'\n').encode('ascii'));child.stdin.flush()
            code=child.wait(timeout=45)
            assert result['phase']==expected and (code==0)==(expected!='error'),(action,result)
            assert consent==int(action=='restore')
    submit('plan','planned')
    submit('preflight','checked')
    submit('restore','verified')
    with contextlib.closing(sqlite3.connect(db)) as conn:
        groups=conn.execute('SELECT a.site_name, COUNT(*), SUM(b.duration) FROM demo_site a JOIN demo_observation b ON b.site_id=a.id GROUP BY a.id,a.site_name ORDER BY a.id').fetchall()
        assert groups==[('云顶站',2,9250.5),('北极星站',2,1749.5)]
        assert conn.execute('SELECT COUNT(*) FROM demo_observation WHERE remark IS NULL').fetchone()==(1,)
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name='ix_demo_observation_site'").fetchone()==(1,)
    submit('preflight','error')
    values['job']=history(runtime.ALIAS)[0].name
    submit('verify','verified')
    print('PASS bundled sample, 2 tables, 6 rows, 1 index, totals 9250.50 + 1749.50, NULL and duplicate protection')
