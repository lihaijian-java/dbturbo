"""Build a native Windows GUI EXE. Runtime files are data resources linked by Go."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import hashlib, json, os, re, stat, struct, subprocess, time, zipfile
from stage import FLAVOR, packaged_files, ROOT,B,VERSION,digest,RELEASE
from inspect_native import inspect_win

OUT=RELEASE
APP='DBTurbo-windows-x64.exe'
LAUNCH=ROOT/'launcher'
STAMP=(2026,12,26,0,0,0)


def utf16(s):return (s+'\0').encode('utf-16le')
def align(data):return data+b'\0'*(-len(data)%4)
def block(name,content=b'',kids=(),kind=1):
    datum=struct.pack('<HHH',0,len(content)//(2 if kind else 1),kind)+utf16(name)
    data=align(datum)+content
    for child in kids:data=align(data)+child
    return struct.pack('<H',len(data))+data[2:]


def version_resource(update=False):
    v=[int(x) for x in VERSION.split('.')]+[0]
    vhi=v[0]*65536+v[1];vlo=v[2]*65536+v[3]
    info=struct.pack('<13I',0xFEEF04BD,0x10000,vhi,vlo,vhi,vlo,0x3f,0,0x40004,1,0,0,0)
    values={'ProductName':'DBTurbo','FileDescription':'DBTurbo · 数据库快传助手',
            'InternalName':'DBTurbo','OriginalFilename':APP,
            'FileVersion':VERSION+'.0','ProductVersion':VERSION}
    if update:
        values.update(FileDescription='DBTurbo · 版本管理',InternalName='DBTurbo.Releases',OriginalFilename='updater.exe')
    texts=block('StringFileInfo',kids=[block('080404B0',kids=[block(k,utf16(v)) for k,v in values.items()])])
    lang=block('VarFileInfo',kids=[block('Translation',struct.pack('<HH',0x0804,1200),kind=0)])
    return block('VS_VERSION_INFO',info,[texts,lang],kind=0)


MANIFEST=f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<assemblyIdentity type="win32" name="DBTurbo.Desktop" version="{VERSION}.0" processorArchitecture="amd64"/>
<description>DBTurbo</description>
<trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
<requestedExecutionLevel level="asInvoker" uiAccess="false"/>
</requestedPrivileges></security></trustInfo>
<compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
<supportedOS Id="{{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}}"/>
</application></compatibility>
<application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
<dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
<dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
<longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
</windowsSettings></application></assembly>""".encode("utf-8")


def resource(path,update=False):
    # A newly linked EXE can be temporarily locked while Windows inspects it.
    # Only retry on an unchanged input, with a new resource handle each time.
    if path.resolve()!=path or not path.is_file() or path.stat().st_nlink!=1:
        raise ValueError('Expected a regular binary in the staging directory')
    original=digest(path)
    for delay in (0, .35, .9, 2, 4):
        if delay:
            time.sleep(delay)
            if path.resolve()!=path or path.stat().st_nlink!=1 or digest(path)!=original:
                raise RuntimeError('Binary changed while waiting to write resources')
        try:
            _write_resource(path,update)
            return
        except OSError as exc:
            if getattr(exc,'winerror',None) not in (5,32,33,110,1224) or delay==4:
                raise
            print('Waiting for exclusive resource access',path.name,exc.winerror,flush=True)


def _write_resource(path,update):
    dll=c.WinDLL("kernel32",use_last_error=True)
    begin=dll.BeginUpdateResourceW
    begin.argtypes=[w.LPCWSTR,w.BOOL];begin.restype=w.HANDLE
    write=dll.UpdateResourceW
    write.argtypes=[w.HANDLE,c.c_void_p,c.c_void_p,w.WORD,c.c_void_p,w.DWORD];write.restype=w.BOOL
    end=dll.EndUpdateResourceW
    end.argtypes=[w.HANDLE,w.BOOL];end.restype=w.BOOL
    def add(t,n,data):
        obj=c.create_string_buffer(data)
        if not write(handle,t,n,0x804,obj,len(data)):raise c.WinError(c.get_last_error())
    handle=begin(str(path),False)
    if not handle:raise c.WinError(c.get_last_error())
    try:
        ico=(B/'icon.ico').read_bytes();count=struct.unpack_from('<H',ico,4)[0]
        group=bytearray(ico[:6])
        for index in range(count):
            pos=6+16*index
            size,start=struct.unpack_from('<II',ico,pos+8)
            group.extend(ico[pos:pos+12]+struct.pack('<H',index+1))
            add(3,index+1,ico[start:start+size])
        add(14,1,bytes(group))
        add(24,1,MANIFEST.replace(b'DBTurbo.Desktop',b'DBTurbo.Releases') if update else MANIFEST)
        add(16,1,version_resource(update))
    except BaseException:
        end(handle,True)
        raise
    if not end(handle,False):raise c.WinError(c.get_last_error())


def make_payload():
    index={}
    payload=LAUNCH/'payload.zip'
    stage=B/'win'
    with zipfile.ZipFile(payload,'w',allowZip64=True) as z:
        for p,name in packaged_files(stage):
            if name=='python/Lib/ctypes/macholib/fetch_macholib.bat':continue
            if p.resolve()!=p or (name!='assets/example.sql' and p.suffix.lower() in ('.env','.sql','.db','.log','.tmp','.pyc','.bat','.pdb')):
                raise RuntimeError('Unexpected file '+name)
            item=zipfile.ZipInfo(name,STAMP);item.external_attr=(stat.S_IFREG|0o644)<<16
            content=p.read_bytes()
            index[name]={'Hash':hashlib.sha256(content).hexdigest(),'Size':len(content)}
            method=zipfile.ZIP_STORED if p.suffix.lower() in ('.jar','.png','.icns','.ico') else zipfile.ZIP_DEFLATED
            z.writestr(item,content,compress_type=method,compresslevel=5)
        data=json.dumps(index,separators=(',',':'),sort_keys=True).encode('ascii')
        z.writestr('file-index.json',data,compress_type=zipfile.ZIP_DEFLATED)
    (B/'win-index.json').write_bytes(data)
    print('Bundled',len(index),'files',payload.stat().st_size,'bytes',flush=True)
    return hashlib.sha256(data).hexdigest()


def make():
    import pefile
    OUT.mkdir(exist_ok=True,parents=True)
    exe=B/'new-desktop.exe'
    env=dict(os.environ,GOROOT=str(B/'go'),GOCACHE=str(B/'gocache'),GOPATH=str(B/'gopath'),GOTMPDIR=str(B),
             GOFLAGS='',GOENV='off',GOTOOLCHAIN='local',GOPROXY='off',GOTELEMETRY='off',CGO_ENABLED='0',GOOS='windows',GOARCH='amd64')
    subprocess.run([str(B/'go/bin/go.exe'),'test','-buildvcs=false','-count=1','./updater'],
                   cwd=LAUNCH,check=True,env=env)
    helper=B/'win/assets/updater.exe'
    if helper.resolve()!=helper:raise ValueError('Unexpected updater path')
    subprocess.run([str(B/'go/bin/go.exe'),'build','-buildvcs=false','-trimpath','-ldflags',
                    '-s -w -buildid= -X main.version='+VERSION,'-o',str(helper),'./updater'],
                   cwd=LAUNCH,check=True,env=env)
    resource(helper,update=True)
    inspect_win(B/'win',strict=True)
    key=make_payload()
    subprocess.run([str(B/'go/bin/go.exe'),'test','-buildvcs=false','-count=1','.'],
                   cwd=LAUNCH,check=True,env=env)
    flags='-s -w -buildid= -H=windowsgui -X main.version='+VERSION+' -X main.indexHash='+key
    subprocess.run([str(B/'go/bin/go.exe'),'build','-buildvcs=false','-trimpath','-ldflags',flags,'-o',str(exe),'.'],
                   check=True,cwd=LAUNCH,env=env)
    resource(exe)
    with pefile.PE(str(exe),fast_load=True) as pe:
        pe.parse_data_directories(directories=[2])
        assert pe.OPTIONAL_HEADER.Subsystem==2 and pe.FILE_HEADER.Machine==0x8664
        assert {3,14,16,24}<={t.id for t in pe.DIRECTORY_ENTRY_RESOURCE.entries}
        assert pe.VS_FIXEDFILEINFO[0].Signature==0xFEEF04BD
    dest=OUT/APP
    if dest.resolve()!=dest or not dest.is_relative_to(ROOT):raise RuntimeError('Unsafe release path')
    exe.replace(dest)
    print('Windows release',dest.name,dest.stat().st_size,digest(dest),key[:14],flush=True)

if __name__=='__main__':make()
