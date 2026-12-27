"""Check the actual distributables, not just the input trees. No database or network."""
from pathlib import Path, PurePosixPath
import argparse, hashlib, json, mmap, os, plistlib, shutil, stat, zipfile
from stage import B, ROOT, ENGINE_DIR, driver_manifest, VERSION, BUNDLED, PINS, FLAVOR, check, digest, RELEASE

DIST=RELEASE
PREFIX='DBTurbo-'
ARTIFACTS=[DIST/(PREFIX+suffix) for suffix in ('windows-x64.exe','macos-arm64.zip','macos-x64.zip')]
NOTICE=('NOTICE.txt','使用说明.md','THIRD_PARTY.md','LGPL-3.0.txt','GPL-3.0.txt','Go-LICENSE.txt')
SCRIPTS={p.name for p in (ROOT/'source').glob('*.py')}|{p.name for p in ENGINE_DIR.glob('*.py')}|{'build_info.py'}
BANNED={'.env','.sql','.log','.bak','.tmp','.pyc','.sqlite','.db','.sqlite3','.dmp','.pem','.key','.pfx','.p12','.kubeconfig','.war','.bat','.cmd'}
def ensure(ok,message):
    if not ok:raise ValueError(message)

def payload(exe):
    f=ROOT/'launcher/payload.zip'
    # Verify the release executable contains this exact full compressed image.
    with exe.open('rb') as e,f.open('rb') as a,mmap.mmap(e.fileno(),0,access=mmap.ACCESS_READ) as mm:
        head=a.read(4096)
        pos=mm.find(head)
        ensure(pos>=0,'Cannot locate embedded image')
        pos+=len(head)
        for block in iter(lambda:a.read(1024*1024),b''):
            ensure(block==mm[pos:pos+len(block)],'Embedded image differs from build')
            pos+=len(block)
        index=(B/'win-index.json').read_bytes()
        ensure(mm.find(hashlib.sha256(index).hexdigest().encode('ascii'))>=0,'File index not bound into EXE')
    return f

def archive(target):
    win=target.suffix=='.exe'
    root='' if win else 'DBTurbo.app/Contents/Resources/'
    with zipfile.ZipFile(payload(target) if win else target) as z:
        names=z.namelist()
        ensure(len(names)==len({key.casefold() for key in names}),'Duplicate entries')
        if win:
            index=json.loads(z.read('file-index.json'))
            ensure(set(index)==set(names)-{'file-index.json'},'Missing Windows files')
            ensure(z.read('file-index.json')==(B/'win-index.json').read_bytes(),'Manifest mismatch')
        else:
            content='DBTurbo.app/Contents/'
            info=plistlib.loads(z.read(content+'Info.plist'))
            ensure(info['CFBundleShortVersionString']==info['CFBundleVersion']==VERSION and
                   info['CFBundleName']==info['CFBundleDisplayName']==info['CFBundleExecutable']=='DBTurbo' and
                   info['CFBundleIdentifier']=='io.github.sqlrestorekit.desktop','Invalid application metadata')
            for name in ['MacOS/DBTurbo','Resources/python/bin/python3.11','Resources/java/bin/java','Resources/assets/updater']:
                item=z.getinfo(content+name)
                ensure(item.create_system==3 and (item.external_attr>>16)&0o111,'Mac executable flag not set')
            ensure(set(n for n in names if not n.startswith(root))=={content+t for t in
                   ('Info.plist','MacOS/DBTurbo','_CodeSignature/CodeResources')},'Unexpected bundle layout')
        helper=z.read(root+('assets/updater.exe' if win else 'assets/updater'))
        public=(ROOT/'launcher/updater/release.pub').read_bytes().strip()
        ensure(len(public)>100 and public in helper and b'DBTurbo-update-v1.txt' in helper,'Missing update verifier')
        original=z.read(root+'assets/jdbc/manifest.json')
        ensure(original==driver_manifest(),'JDBC catalog changed')
        optional=tuple(sorted(PINS[k]['file'] for k in BUNDLED if PINS[k].get('redistribute') is not True))
        ensure(f'OPTIONAL_JARS = {optional!r}' in z.read(root+'scripts/build_info.py').decode('utf8'),
               'Wrong offline driver inventory')
        bridge=z.read(root+'assets/bridge.jar')
        bridge_sha=hashlib.sha256(bridge).hexdigest()
        ensure(f'BRIDGE_SHA = "{bridge_sha}"' in z.read(root+'scripts/build_info.py').decode('utf-8'),'Incorrect JDBC helper')
        ensure(bridge_sha==digest(B/'win/assets/bridge.jar'),'Different JDBC helper across platforms')
        jars=json.loads(original)
        ensure(len(jars)==26,'Missing drivers')
        ensure({key[len(root+'assets/jdbc/'):] for key in names if key.startswith(root+'assets/jdbc/')}=={'manifest.json'}|{PINS[k]['file'] for k in BUNDLED},'Unexpected JDBC file')
        ensure({key[len(root+'scripts/'):] for key in names if key.startswith(root+'scripts/')}==SCRIPTS,'Unexpected scripts')
        for file in [*(ROOT/'source').glob('*.py'), *ENGINE_DIR.glob('*.py')]:
            ensure(z.read(root+'scripts/'+file.name)==file.read_bytes(),'Stale module '+file.name)
        ensure(z.read(root+'LICENSE')==(ROOT/'LICENSE').read_bytes(),'Missing license')
        for doc in NOTICE:ensure(z.read(root+doc)==(ROOT/'docs'/doc).read_bytes(),'Missing or stale notice')
        for license_file in (ROOT/'docs/licenses').glob('*.txt'):
            ensure(z.read(root+'licenses/'+license_file.name)==license_file.read_bytes(),'Missing third party license')
        leaked_jars=[n for n in names if n.endswith('.jar') and '/jdbc/' in n and n not in
                     {root+'assets/jdbc/'+PINS[k]['file'] for k in BUNDLED}]
        ensure(not leaked_jars,'Unexpected JDBC dependency')
        leaks=[str(p).encode(c) for p in (ROOT,Path.home()) for c in ('utf8','utf-16le')]
        for name in names:
            p=PurePosixPath(name)
            ensure(not p.is_absolute() and '..' not in p.parts and not any(k in name for k in (':','\\','\0')),'Unsafe name')
            if name == root+'assets/example.sql':
                ensure(z.read(name)==(ROOT/'docs/示例/SQLite试用.sql').read_bytes(),'Unexpected demo content')
            else:ensure(p.suffix.lower() not in BANNED and not ({'__pycache__','profiles','diagnostics','jobs','.git'}&set(p.parts)),'Private or unexpected file '+name)
            data=z.read(name)
            if win and name!='file-index.json':
                ensure(hashlib.sha256(data).hexdigest()==index[name]['Hash'] and len(data)==index[name]['Size'],'Corrupt '+name)
            if name.startswith(root+'assets/jdbc/') and name.endswith('.jar'):
                ensure(hashlib.sha256(data).hexdigest()==jars[p.name]['sha256'],'JDBC mismatch')
            if name.startswith(root+'scripts/'):
                compile(data,name,'exec')
                ensure(not any(x in data for x in leaks),'Local build path found')
            if name.startswith(root+'lib/') and p.suffix in ('.py','.json','.pth'):
                ensure(not any(x in data for x in leaks),'Local runtime path found')
        print('PASS',target.name,'files',len(names),'JDBC files',len(BUNDLED),FLAVOR,'scripts',len(SCRIPTS),flush=True)

def deliver():
    for f in ARTIFACTS:
        ensure(f.resolve()==f and f.is_file(),'Missing output')
        archive(f)
    shutil.copyfile(ROOT/'LICENSE',DIST/'LICENSE')
    for name in NOTICE:shutil.copyfile(ROOT/'docs'/name,DIST/name)
    (DIST/'示例').mkdir(exist_ok=True)
    for name in ('SQLite试用.sql','先读我.md'):
        shutil.copyfile(ROOT/'docs/示例'/name,DIST/'示例'/name)
    if (B/'review/home.png').is_file():shutil.copyfile(B/'review/home.png',DIST/'界面预览.png')
    if (B/'review/picker-1.png').is_file():shutil.copyfile(B/'review/picker-1.png',DIST/'数据库选择.png')
    if (B/'review/picker-search-1.png').is_file():shutil.copyfile(B/'review/picker-search-1.png',DIST/'搜索示例.png')
    blob=''.join(digest(f)+'  '+f.name+'\n' for f in ARTIFACTS)
    (DIST/'SHA256SUMS.txt').write_text(blob,encoding='utf8',newline='\n')
    print(blob,end='')

if __name__=='__main__':deliver()
