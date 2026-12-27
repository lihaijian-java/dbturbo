"""Cross-build standalone macOS bundles with native CPU slices and ad-hoc signatures."""
import hashlib, json, os, plistlib, shutil, stat, struct, subprocess as sp, sys, zipfile
from pathlib import Path
from stage import FLAVOR, packaged_files, B, ROOT, VERSION, safe, digest, RELEASE
from inspect_native import CPU, mach
from mac_verify import validate,check_archive

# Preserve the bundle identity across upgrades, independent of the display name.
APP_ID='io.github.sqlrestorekit.desktop'
NATIVE={'arm':('arm64','arm64'),'mac':('amd64','x64')}
STAMP=(2026,12,26,0,0,0)

def launcher(arch,stage):
    out=B/('DBTurbo-'+arch)
    env=dict(os.environ,GOROOT=str(B/'go'),GOCACHE=str(B/'gocache'),GOPATH=str(B/'gopath'),GOTMPDIR=str(B),
             GOFLAGS='',GOENV='off',GOTOOLCHAIN='local',GOPROXY='off',GOTELEMETRY='off',CGO_ENABLED='0',GOOS='darwin',GOARCH=arch)
    sp.run([str(B/'go/bin/go.exe'),'build','-buildvcs=false','-trimpath','-ldflags','-s -w -buildid=','-o',str(out),'.'],
           cwd=ROOT/'launcher',check=True,env=env)
    helper=safe(stage,'assets/updater')
    sp.run([str(B/'go/bin/go.exe'),'build','-buildvcs=false','-trimpath','-ldflags',
            '-s -w -buildid= -X main.version='+VERSION,'-o',str(helper),'./updater'],
           cwd=ROOT/'launcher',check=True,env=env)
    return out

def sign(path,*options):
    result=sp.run([str(B/'rcodesign/rcodesign.exe'),'sign','-C','/dev/null','--digest','sha256','--timestamp-url','none',
                   *options,str(path)],capture_output=True)
    if result.returncode:raise RuntimeError('Local signing failed for '+path.name+' '+result.stderr.decode('utf8','replace')[-600:])

def native_slice(data,target):
    if data[:4] not in (b'\xca\xfe\xba\xbe',b'\xca\xfe\xba\xbf'):return data
    count=struct.unpack_from('>I',data,4)[0]
    if not 0<count<64:raise ValueError('Invalid universal header')
    cursor=8
    for i in range(count):
        if data[3]==0xbe:
            cpu,_,start,size,_=struct.unpack_from('>5I',data,cursor);cursor+=20
        else:
            cpu,_,start,size,_,_=struct.unpack_from('>IIQQII',data,cursor);cursor+=32
        if cpu==CPU[target]:
            if start+size>len(data):raise ValueError('Invalid slice')
            return data[start:start+size]
    raise ValueError('Missing architecture')

def release(target):
    arch,label=NATIVE[target]
    stage=B/target
    root=safe(B,'apple-'+FLAVOR+'-'+target+'/DBTurbo.app/Contents')
    exe=safe(root,'MacOS/DBTurbo')
    exe.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(launcher(arch,stage),exe)
    info=dict(CFBundleName='DBTurbo',CFBundleDisplayName='DBTurbo',CFBundleExecutable='DBTurbo',
              CFBundleIdentifier=APP_ID,CFBundleIconFile='icon.icns',CFBundleInfoDictionaryVersion='6.0',
              CFBundleDevelopmentRegion='zh_CN',CFBundleLocalizations=['zh_CN','en'],CFBundlePackageType='APPL',
              CFBundleShortVersionString=VERSION,CFBundleVersion=VERSION,LSMinimumSystemVersion='13.0',
              LSApplicationCategoryType='public.app-category.developer-tools',NSHighResolutionCapable=True,
              NSLocalNetworkUsageDescription='按您指定的主机和端口连接局域网中的数据库。',
              NSDownloadsFolderUsageDescription='读取或保存您选择的 SQL 备份文件。',
              NSDesktopFolderUsageDescription='读取或保存您选择的 SQL 备份文件和本地数据库。',
              NSDocumentsFolderUsageDescription='读取或保存您选择的 SQL 备份文件和本地数据库。')
    safe(root,'Info.plist').write_bytes(plistlib.dumps(info))
    base=root/'Resources'
    files=set()
    signed=thinned=0
    print('Packaging',label,flush=True)
    for p,name in packaged_files(stage):
        if name=='python/lib/python3.11/ctypes/macholib/fetch_macholib.bat':continue
        if p.resolve()!=p or (name!='assets/example.sql' and p.suffix.lower() in ('.env','.sql','.db','.log','.tmp','.pyc','.bat','.pdb')):
            raise RuntimeError('Unexpected file '+name)
        dest=safe(base,name);files.add(dest)
        dest.parent.mkdir(parents=True,exist_ok=True)
        native=mach(p,target) if p.suffix.lower() in ('.dylib','.so','','.11','.jnilib') else None
        if native:
            data=p.read_bytes()
            part=native_slice(data,target)
            dest.write_bytes(part)
            thinned+=int(len(data)!=len(part))
            if not native['signed']:
                identifier=APP_ID+'.runtime.'+hashlib.sha256(name.encode()).hexdigest()[:20]
                sign(dest,'--binary-identifier',identifier)
                signed+=1
        else:shutil.copyfile(p,dest)
    ico=safe(base,'icon.icns')
    shutil.copyfile(B/'icon.icns',ico);files.add(ico)
    if any(p.is_file() and p not in files for p in base.rglob('*')):raise ValueError('Untracked file; use a fresh apple staging folder')
    print('Native slices extracted:',thinned,'newly ad-hoc signed binaries:',signed,flush=True)
    sign(root.parent,'--shallow')
    binaries=validate(root,target)
    outname=f'DBTurbo-macos-{label}.zip'
    RELEASE.mkdir(exist_ok=True,parents=True)
    temp=safe(B,'new-'+outname)
    with zipfile.ZipFile(temp,'w') as z:
        for p in sorted(root.rglob('*')):
            if not p.is_file():continue
            name=p.relative_to(root.parent.parent).as_posix()
            if p.resolve()!=p:raise ValueError('Unexpected symlink')
            mode=0o755 if p in binaries else 0o644
            item=zipfile.ZipInfo(name,STAMP)
            item.create_system=3
            item.external_attr=(stat.S_IFREG|mode)<<16
            store=p.suffix.lower() in ('.jar','.png','.icns','.ico')
            z.writestr(item,p.read_bytes(),compress_type=zipfile.ZIP_STORED if store else zipfile.ZIP_DEFLATED,compresslevel=5)
    check_archive(temp,root,binaries)
    dest=safe(RELEASE,outname)
    temp.replace(dest)
    print('macOS release',dest.name,dest.stat().st_size,digest(dest),flush=True)

if __name__=='__main__':
    for platform in sys.argv[1:] or ('arm','mac'):release(platform)
