"""Inspect the declared dependencies of our own embedded runtimes; never execute Apple code on Windows."""
from pathlib import Path
import sys,struct,collections,os
CPU={'arm':0x100000c,'mac':0x1000007}
BASE=Path(__file__).resolve().parents[1]

def string(data,off,sz):
    return data[off:off+sz].split(b'\0')[0].decode('utf8','replace')

def mach(path,target):
    with path.open('rb') as f:
        h=f.read(8)
        if len(h)<8:return None
        base=0
        if h[:4] in (b'\xca\xfe\xba\xbe',b'\xca\xfe\xba\xbf'):
            n=struct.unpack_from('>I',h,4)[0]
            if n>64:return None
            offsets={}
            for i in range(n):
                if h[3]==0xbe:cpu,_,start,_,_=struct.unpack('>5I',f.read(20))
                else:cpu,_,start,_,_,_=struct.unpack('>IIQQII',f.read(32))
                offsets[cpu]=start
            if CPU[target] not in offsets:raise ValueError('Architecture missing in '+str(path))
            base=offsets[CPU[target]]
        elif h[:4]!=b'\xcf\xfa\xed\xfe':return None
        f.seek(base)
        h=f.read(32)
        magic,cpu,_,kind,ncmd,size,_,_=struct.unpack('<8I',h)
        if magic!=0xfeedfacf or cpu!=CPU[target]:raise ValueError('Unexpected Mach-O architecture: '+str(path))
        cmds=f.read(size)
        start=minimum=0
        deps=[];paths=[];sign=False
        for i in range(ncmd):
            cmd,n=struct.unpack_from('<II',cmds,start)
            if cmd in (0xc,0x80000018,0x8000001f,0x80000023,0x8000001c):
                offset=struct.unpack_from('<I',cmds,start+8)[0]
                name=string(cmds,start+offset,n-offset)
                if cmd==0x8000001c:paths.append(name)
                elif cmd!=0x80000018:deps.append(name)
            elif cmd==0x32:minimum=struct.unpack_from('<I',cmds,start+12)[0]
            elif cmd==0x24:minimum=struct.unpack_from('<I',cmds,start+8)[0]
            elif cmd==0x1d:sign=True
            start+=n
        return dict(deps=deps,rpaths=paths,signed=sign,minimum=(minimum>>16,(minimum>>8)&0xff),kind=kind)


def inspect_mac(root,target,strict=False):
    issues=[]
    unsigned=[]
    versions=collections.Counter()
    names=collections.defaultdict(set)
    binaries=[]
    for p in root.rglob('*'):
        if not p.is_file():continue
        if p.suffix.lower() not in ('.dylib','.so','','.11','.jnilib'):continue
        obj=mach(p,target)
        if obj:
            names[p.name].add(p)
            binaries.append((p,obj))
            versions[obj['minimum']]+=1
            if not obj['signed']:unsigned.append(p)
    if len(binaries)<75:raise ValueError('No runtime found')
    for path,r in binaries:
        exedir=root/'python/bin'
        if path.is_relative_to(root/'java'):exedir=root/'java/bin'
        def subst(s):
            return s.replace('@loader_path',str(path.parent)).replace('@executable_path',str(exedir))
        libdirs=[Path(subst(s)) for s in r['rpaths']]+[root/'python/lib'] # PBS runtime search path
        for dep in r['deps']:
            if dep.startswith(('/usr/lib/','/System/Library/')):continue
            if dep.startswith('@rpath/'):
                name=dep[7:]
                candidates=[lib/name for lib in libdirs]
                # The worker supplies this exact absolute filename to JPype before
                # HotSpot loads the JRE's other native libraries into the process.
                if name=='libjvm.dylib' and path.is_relative_to(root/'java'):
                    candidates.append(root/'java/lib/server/libjvm.dylib')
                if name.startswith('libshiboken6.'):candidates.append(root/'lib/shiboken6'/name)
                if name.startswith('libpyside6.'):candidates.append(root/'lib/PySide6'/name)
            else:candidates=[Path(subst(dep))]
            if any(v.resolve().is_relative_to(root) and v.resolve().is_file() for v in candidates):continue
            issues.append((path.relative_to(root).as_posix(),dep,r['rpaths']))
    print(target,len(binaries),'native files. Max OS floor',max(versions),'unsigned',len(unsigned),'unresolved',len(issues))
    print('unsigned examples',[p.name for p in unsigned[:10]])
    for entry in issues[:16]:print(*entry)
    if strict and (issues or unsigned):raise RuntimeError('Native validation failed')
    return binaries,issues


def inspect_win(root,strict=False):
    import pefile
    paths=[x for x in root.rglob('*') if x.suffix.lower() in ('.pyd','.dll','.exe')]
    issues=[]
    for p in paths:
        pe=pefile.PE(str(p),fast_load=True)
        if pe.FILE_HEADER.Machine!=0x8664:raise ValueError(str(p))
        pe.parse_data_directories(directories=[1])
        for rec in getattr(pe,'DIRECTORY_ENTRY_IMPORT',[]):
            d=rec.dll.decode().lower()
            if d.startswith(('api-ms-','ext-ms-')): continue
            dirs=[p.parent,root/'python',root/'java/bin',root/'java/bin/server',root/'lib',root/'lib/PySide6',root/'lib/shiboken6']
            if any((x/d).is_file() for x in dirs):continue
            if not d.startswith(('msvcp14','vcruntime14','python3','qt6','concrt14')) and (Path(os.environ["SYSTEMROOT"])/'System32'/d).exists():continue
            issues.append((p.name,d))
        pe.close()
    print(len(paths),'x64 files; missing DLLs',issues[:20])
    if strict and issues:raise RuntimeError('Missing DLLs')

if __name__=='__main__':
    strict='--strict' in sys.argv
    for t in sys.argv[1:]:
        if t=='--strict':continue
        r=BASE/'build'/t
        if t in CPU:inspect_mac(r,t,strict)
        elif t=='win':inspect_win(r,strict)
