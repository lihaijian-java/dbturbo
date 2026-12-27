"""Synthetic adapter checks in the Windows release. No pre-existing DB is accepted."""
from contextlib import contextmanager
import hashlib, json, os, secrets, socket, subprocess, sys, tempfile, time
from pathlib import Path

PROJECT=Path(__file__).resolve().parents[1]
source=Path(sys.argv[1]).resolve() if __name__=="__main__" else sys.modules["runtime"].BASE
sys.path.insert(0,str(source/'scripts'))
import runtime
if __name__ == "__main__":runtime.start()
from catalog import pinned_jars

def pinned(path,expected):
    if path.resolve()!=path or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise RuntimeError('Test input changed: '+path.name)
    return path

def fixtures():
    import restore, connections, portable, job
    sys.path.insert(1,str(PROJECT/'tests'))
    import fixtures as module
    for obj in (runtime,restore,connections,job,portable):
        if Path(obj.__file__).resolve().parent!=source/'scripts':raise ValueError('Not the packaged engine')
    return module

def testjars():
    for name,digest in [
        ('derbynet-10.17.1.0.jar','c2f8e2d9a12208121b614c4abe97a2486d8dfa7b79799e3ffa735ac0852c6ba3'),
        ('derbytools-10.17.1.0.jar','c1e24e47d944a7c4c6fa88ad1a0989d7cf37e4108dc2fbde8cb07e758087996e')]:
        yield str(pinned(PROJECT/'build'/'downloads'/name,digest))

def server(name):
    import jpype as j
    request=json.loads(sys.stdin.readline())
    folder=Path(request['folder'])
    if folder.resolve()!=folder or not folder.is_relative_to(PROJECT/'build') or any(folder.iterdir()):raise ValueError('Test folder required')
    key=request['db'];pw=request['test'];port=request['port']
    if name=='h2':paths=pinned_jars('h2')
    elif name=='derby':paths=[*pinned_jars('derby derbyshared'),*testjars()]
    else:raise ValueError('Test database only')
    j.startJVM(str(runtime.jvm_path()),'-Djava.awt.headless=true','-Dh2.bindAddress=127.0.0.1',
               '-Dderby.stream.error.file='+os.devnull,'-Dderby.system.home='+str(folder),'-Djava.net.preferIPv4Stack=true',
               '-XX:-CreateCoredumpOnCrash',classpath=paths,convertStrings=True,interrupt=False)
    cls=j.JClass
    cp=cls('java.lang.System').getProperty('java.class.path').split(os.pathsep)
    assert any(p.endswith('org.jpype.jar') and (Path(p).resolve()==source/'lib/org.jpype.jar') for p in cp)
    assert all(not Path(p).is_absolute() for p in cp if p.endswith('org.jpype.jar'))
    dm=cls('java.sql.DriverManager')
    if name=='h2':
        cls('org.h2.Driver')
        dm.getConnection('jdbc:h2:file:'+(folder/key).as_posix(),'loader',pw).close()
        svc=cls('org.h2.tools.Server').createTcpServer('-tcpPort',str(port),'-baseDir',str(folder),'-ifExists','-tcpDaemon')
        svc.start()
    else:
        sysprop=cls('java.lang.System')
        sysprop.setProperty('derby.authentication.provider','BUILTIN')
        sysprop.setProperty('derby.connection.requireAuthentication','true')
        sysprop.setProperty('derby.user.loader',pw)
        cls('org.apache.derby.iapi.jdbc.AutoloadedDriver')
        dm.getConnection('jdbc:derby:'+key+';create=true','loader',pw).close()
        host=cls('java.net.InetAddress').getByName('127.0.0.1')
        svc=cls('org.apache.derby.drda.NetworkServerControl')(host,port,'loader',pw)
        svc.start(None)
        for i in range(50):
            try:svc.ping();break
            except Exception:
                if i==49:raise
                time.sleep(.1)
    print('TEST_READY',flush=True)
    try:sys.stdin.readline()
    finally:
        if name=='h2':svc.stop()
        else:svc.shutdown()
        j.shutdownJVM()

@contextmanager
def network(name):
    ident='srk'+secrets.token_hex(6)
    pw=secrets.token_hex(14)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    with tempfile.TemporaryDirectory(dir=PROJECT/'build',prefix='check-db-') as t:
        folder=Path(t).resolve()
        req=dict(db=ident,test=pw,folder=str(folder),port=port)
        cmd=[str(runtime.interpreter()),'-I','-S','-B','-X','utf8',str(Path(__file__).resolve()),str(source),'--server',name]
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0,**runtime.child_flags()) as remote:
            try:
                remote.stdin.write((json.dumps(req)+'\n').encode('ascii'));remote.stdin.flush()
                for line in remote.stdout:
                    if line.strip()==b'TEST_READY':break
                else:raise RuntimeError('Temporary local server not ready')
                fields=['--host','127.0.0.1','--port',str(port),'--database',ident,'--user','loader','--schema',
                        'PUBLIC' if name=='h2' else 'LOADER']
                yield fields,pw
            finally:
                if remote.poll() is None:
                    try:
                        remote.stdin.write(b'close\n')
                        remote.stdin.flush()
                    except OSError:
                        pass
                try:remote.wait(timeout=20)
                except subprocess.TimeoutExpired:remote.kill();remote.wait();raise
                if remote.returncode:raise RuntimeError('Temporary server error')

if __name__=='__main__':
    action=sys.argv[2]
    if action=='--server':
        server(sys.argv[3])
    elif action in ('sqlite','h2','derby'):
        fixtures().embedded(action)
    elif action in ('h2-tcp','derby-tcp'):
        kind=action.split('-')[0]
        fixture=fixtures()
        with network(kind) as (args,password):
            fixture.exercise(kind,args,password)
        print('PASS',action,'loopback')
    else:raise ValueError('No external targets permitted')
