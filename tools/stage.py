"""Assemble the three runtime trees from byte-pinned inputs."""
from pathlib import Path, PurePosixPath
import argparse, hashlib, json, os, re, shutil, sys, tarfile, zipfile, subprocess, tempfile

ROOT=Path(__file__).resolve().parents[1]
B=ROOT/'build'
PINS=json.loads((ROOT/'tools/pins.json').read_bytes())
ENGINE_DIR=ROOT/'engine'
TARGETS=('win','arm','mac')
VERSION=(ROOT/'VERSION').read_text(encoding='ascii').strip()
if not re.fullmatch(r'\d+\.\d+\.\d+', VERSION):raise ValueError("Invalid version")
ALL_DRIVERS=os.environ.get('SQLRK_ALL_DRIVERS')=='1'
FLAVOR='offline' if ALL_DRIVERS else 'public'
RELEASE=(ROOT/'dist'/FLAVOR/VERSION)
BUNDLED={k for k,v in PINS.items() if 'maven' in v and (ALL_DRIVERS or v.get('redistribute') is True)}
if not ALL_DRIVERS and len(BUNDLED)!=18:raise ValueError('Review the public JDBC allowlist')


def packaged_files(stage):
    for path in sorted(stage.rglob('*')):
        if path.is_file():
            yield path,path.relative_to(stage).as_posix()
    for key in sorted(BUNDLED):
        file=src(key)
        yield file,'assets/jdbc/'+file.name



def digest(path):
    with path.open('rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()


def check(path,checksum):
    if not path.is_file() or path.resolve()!=path or digest(path)!=checksum:
        raise ValueError('Missing or changed input: '+path.name)
    return path


def src(key):
    item=PINS[key]
    return check(B/'downloads'/item['file'],item['sha256'])


def safe(base,name):
    p=PurePosixPath(name)
    if not name or p.is_absolute() or '..' in p.parts or any(c in name for c in ('\\',':','\0')):
        raise ValueError('Unsafe path '+name)
    dst=base.joinpath(*p.parts)
    if dst.resolve()!=dst or not dst.is_relative_to(base):
        raise ValueError('Unsafe extraction path')
    return dst


def unpack(archive,dst,select):
    def put(name,handle):
        part=select(name)
        if not part: return
        out=safe(dst,part)
        out.parent.mkdir(parents=True,exist_ok=True)
        with handle() as f,out.open('wb') as stream: shutil.copyfileobj(f,stream,1024*1024)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for x in z.infolist():
                if not x.is_dir():
                    if x.external_attr>>28==10: raise ValueError('Zip link not allowed')
                    put(x.filename,lambda:z.open(x))
    else:
        with tarfile.open(archive,'r:gz') as z:
            for x in z:
                if x.isfile(): put(x.name,lambda:z.extractfile(x))
                elif x.issym() or x.islnk():
                    if select(x.name): raise ValueError('Unexpected tar link '+x.name)


def buildtools():
    def tool(n):
        return n if n.startswith('go/') and not n.startswith(('go/test/','go/doc/')) else None
    if not (B/'go/bin/go.exe').is_file(): unpack(src('go'),B,tool)
    if not (B/'rcodesign/rcodesign.exe').is_file():
        unpack(src('rcodesign'),B,lambda n:'rcodesign/'+n.split('/')[-1])
    print('Build tools ready under build/',flush=True)


def take_python(n):
    if not n.startswith('python/'): return
    if n.lower().endswith(('.bat','.cmd','.sh')):return
    x=n[7:]
    if x in {'bin/python3.11','lib/libpython3.11.dylib','LICENSE.txt'}: return n
    if '/' not in x and x.endswith(('.dll','.exe')):return n
    if x.startswith("DLLs/") and not re.match(r'DLLs/(_test|_ctypes_test|_tkinter|tcl|tk8)',x): return n
    rel=re.sub(r'^(?:Lib/|lib/python3\.11/)','',x)
    if x!=rel and not re.search(r'(^|/)(site-packages|__pycache__|tests?|idlelib|ensurepip|venv|turtledemo|tkinter|distutils|pydoc_data|lib2to3|config-[^/]+)(/|$)',rel):
        if not re.search(r'lib-dynload/(?:_tkinter|_test|_ctypes_test)',rel) and not rel.endswith(('.pyc','.pyo')):
            return n


def take_java(n):
    path=n.split('/',1)[-1]
    if path.startswith('Contents/Home/'):path=path[len('Contents/Home/'):]
    if not path.startswith('Contents/'):return 'java/'+path


MODULES='Core Gui Widgets Svg Network DBus OpenGL PrintSupport Xml'.split()
def take_qt(n):
    if '__pycache__' in n or n.endswith(('.pyo','.pyc','.pyi','.lib')):return
    if '.dist-info/' in n:return n
    if n.startswith('shiboken6/') and n.count('/')==1:return n
    if not n.startswith('PySide6/'): return
    x=n[8:]
    if '/' not in x:
        if x.endswith('.py') or re.fullmatch(r'(?:msvcp[^/]*|concrt140|vcruntime[^/]*|pyside6\.abi3)\.dll',x): return n
        if x.startswith('libpyside6.abi3.') and x.endswith('.dylib'):return n
        if any(x in ('Qt'+m+'.pyd','Qt6'+m+'.dll','Qt'+m+'.abi3.so') for m in MODULES):return n
    if x.startswith("Qt/lib/") and any(x.startswith("Qt/lib/Qt"+m+".framework/") for m in MODULES):return n
    if x.endswith('qtbase_zh_CN.qm'):return n
    if re.fullmatch(r'(?:Qt/)?plugins/(?:platforms|styles|imageformats|iconengines)/(?:lib)?q(?:cocoa|offscreen|windows|modernwindowsstyle|macstyle|svg|svgicon|ico|jpeg|icns|gif)\.(?:dll|dylib)',x):return n


def wheel_entry(name):
    return re.sub(r"^[^/]+\.data/(?:platlib|purelib)/","",name)


def driver_manifest():
    jars={item['file']:dict(sha256=item['sha256'],size=item['size'],source=item['maven'])
          for item in PINS.values() if 'maven' in item}
    if len(jars)!=26: raise ValueError('Unexpected JDBC catalog')
    return (json.dumps(jars,indent=2,sort_keys=True)+'\n').encode('utf8')


def local_jpype(stage):
    """Use the pinned module's own JAR relative to the verified worker root.
    JPype otherwise makes a support JAR copy in a writable ASCII-only temp
    directory when the Windows user profile or application path is non-ASCII.
    Leave the original wheel and the source tree untouched.
    """
    name='jpype/_core.py'
    path=safe(stage/'lib',name)
    old='    classpath = _classpath._SEP.join(java_class_path)'
    note='''    # DBTurbo modification (2026-12-26): the packaged worker owns
    # its immutable cwd. Resolve only bundled, verified JARs relative to it.
    _bundle_root = support_lib_p.parents[1]
    if Path.cwd() == _bundle_root and support_lib_p.parent.name == "lib":
        support_lib = str(support_lib_p.relative_to(_bundle_root))
        java_class_path = [str(Path(p).relative_to(_bundle_root))
                           if Path(p).is_relative_to(_bundle_root) else p
                           for p in java_class_path]
'''
    text=path.read_text(encoding='utf-8')
    src=text.replace(note,'')
    if src.count(old)!=1 or hashlib.sha256(src.encode('utf8')).hexdigest()!='ebecff5f268150a350d5f1fbabab1292234b54fbb3e4c6a048120538b49f131c':
        raise ValueError('Unexpected JPype source')
    path.write_text(src.replace(old,note+old),encoding='utf8',newline='\n')


def licenses(stage):
    folder=stage/'licenses'
    folder.mkdir(exist_ok=True)
    for doc in sorted((ROOT/'docs/licenses').glob('*.txt')):
        shutil.copyfile(doc,safe(folder,doc.name))
    # The public notice set stays the same for every local configuration.
    for key,v in PINS.items():
        if 'maven' not in v or not v.get('redistribute'):continue
        jar=src(key)
        with zipfile.ZipFile(jar) as z:
            for entry in z.namelist():
                if re.fullmatch(r'(?i)(?:META-INF/)?(?:license|notice)(?:\.txt)?',entry):
                    suffix=Path(entry).stem.upper()+'.txt'
                    safe(folder,jar.stem+'-'+suffix).write_bytes(z.read(entry))


def batch_jar(stage):
    """Build one platform-neutral helper. The client only needs its included JRE."""
    home=os.environ.get('JAVA_HOME')
    compiler=Path(home)/'bin'/('javac.exe' if os.name=='nt' else 'javac') if home else None
    javac=str(compiler) if compiler and compiler.is_file() else shutil.which('javac')
    if not javac:
        raise RuntimeError('Set JAVA_HOME to a JDK 17 or newer to build the JDBC helper')
    target=stage/'assets/bridge.jar'
    target.parent.mkdir(parents=True,exist_ok=True)
    if target.resolve()!=target:
        raise ValueError('Unsafe JDBC helper path')
    with tempfile.TemporaryDirectory(dir=B) as tmp:
        subprocess.run([javac,'--release','17','-encoding','UTF-8','-g:none','-proc:none',
                        '-classpath',tmp,'-d',tmp,str(ROOT/'tools/java/BatchIO.java')],check=True)
        entry='io/github/dbturbo/BatchIO.class'
        with zipfile.ZipFile(target,'w') as jar:
            jar.writestr(zipfile.ZipInfo(entry), (Path(tmp)/entry).read_bytes())
    return digest(target)


def engine_files(stage):
    licenses(stage)
    jdbc=stage/'assets/jdbc'
    jdbc.mkdir(exist_ok=True,parents=True)
    manifest=driver_manifest()
    (jdbc/'manifest.json').write_bytes(manifest)
    if set(jdbc.iterdir()) != {jdbc/'manifest.json'}:
        raise ValueError('Unexpected JDBC files. Use a fresh build directory.')
    scripts=stage/'scripts'
    scripts.mkdir(exist_ok=True,parents=True)
    seen=set()
    for directory in (ENGINE_DIR,ROOT/'source'):
        for file in directory.glob('*.py'):
            if file.name in seen or file.resolve()!=file: raise ValueError('Invalid module '+file.name)
            seen.add(file.name)
            shutil.copyfile(file,scripts/file.name)
    bridge=batch_jar(stage)
    optional=tuple(sorted(PINS[k]['file'] for k in BUNDLED if PINS[k].get('redistribute') is not True))
    (scripts/'build_info.py').write_text(
        f'VERSION = "{VERSION}"\nLOCK_SHA = "{hashlib.sha256(manifest).hexdigest()}"\nBRIDGE_SHA = "{bridge}"\n'
        f'OPTIONAL_JARS = {optional!r}\n',
        encoding='utf-8',newline='\n')
    shutil.copyfile(ROOT/'docs/示例/SQLite试用.sql',stage/'assets/example.sql')
    shutil.copyfile(ROOT/'LICENSE',stage/'LICENSE')
    for name in ['app.png','icon.icns','icon.ico','down.png','check.png']:
        if (B/name).is_file():shutil.copyfile(B/name,stage/'assets'/name)
    for item in ('NOTICE.txt','使用说明.md','LGPL-3.0.txt','GPL-3.0.txt','Go-LICENSE.txt','THIRD_PARTY.md'):
        f=ROOT/'docs'/item
        if f.exists():shutil.copyfile(f,stage/item)


def assemble(target,sync=False):
    stage=B/target
    if stage.exists() and stage.resolve()!=stage:raise ValueError("Unsafe stage location")
    stage.mkdir(parents=True,exist_ok=True)
    if not sync:
        print('Assembling',target,flush=True)
        unpack(src(target+'py'),stage,take_python)
        unpack(src(target+'java'),stage,take_java)
        family='win' if target=='win' else 'mac'
        for name in (('qt610','shiboken610') if target=='win' else ('qt693','shiboken693')):
            unpack(src(family+name),stage/'lib',take_qt)
        for key in ('sqlglot','packaging','pymysql'):
            unpack(src(key),stage/'lib',wheel_entry)
        if target=='win':unpack(src('winjpype'),stage/'lib',wheel_entry)
        if target!='win':
            for key in ['macjpype','maccrypto','pycparser',target+'cffi']:unpack(src(key),stage/'lib',wheel_entry)
        if target=='win':
            # JPype and other Python extensions load before Qt in worker processes.
            for p in (stage/'lib/PySide6').glob('msvcp*.dll'):shutil.copyfile(p,stage/'python'/p.name)
        if not (stage/'lib/PySide6/__init__.py').exists():raise ValueError('Missing Qt')
    local_jpype(stage)
    engine_files(stage)
    print('Ready',target,len(list(stage.rglob('*'))),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('targets',choices=TARGETS+('tools',),nargs='+')
    parser.add_argument('--sync',action='store_true',help='Refresh source and notices only')
    cfg=parser.parse_args()
    for target in cfg.targets:
        if target=='tools':buildtools()
        else:assemble(target,cfg.sync)
