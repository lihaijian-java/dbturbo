"""Read-only checks of Mach-O layout, standard CodeDirectory digests and resource seals.
This does not replace codesign, notarization, Gatekeeper or testing on a Mac.
"""
import hashlib, plistlib, struct, zipfile, stat
from pathlib import Path
from inspect_native import inspect_mac, mach

def check_code(path, target, resources=None):
    data=path.read_bytes()
    meta=mach(path,target)
    if not meta or not meta['signed'] or data[:4]!=b'\xcf\xfa\xed\xfe':raise ValueError('Missing signature on '+path.name)
    cursor=32
    for _ in range(struct.unpack_from('<I',data,16)[0]):
        op,size=struct.unpack_from('<II',data,cursor)
        if op==0x1D:
            start,n=struct.unpack_from('<II',data,cursor+8)
            break
        cursor+=size
    else:raise ValueError('No CodeDirectory')
    blob=data[start:start+n]
    magic,length,count=struct.unpack_from('>3I',blob)
    if magic!=0xfade0cc0 or length>len(blob):raise ValueError('Bad signing envelope '+path.name)
    found=0
    for i in range(count):
        kind,off=struct.unpack_from('>II',blob,12+i*8)
        if kind!=0 and not 0x1000<=kind<0x1005:continue
        m,length,ver,flags,offset,identifier,special,slots,limit,sz,algo,platform,power=struct.unpack_from('>9I4B',blob,off)
        body=blob[off:off+length]
        if m!=0xfade0c02 or offset+slots*sz>length or power>24:raise ValueError('Invalid CodeDirectory')
        h={1:hashlib.sha1,2:hashlib.sha256,3:hashlib.sha256,4:hashlib.sha384}[algo]
        step=1<<power if power else limit
        if limit>start or (limit+step-1)//step!=slots:raise ValueError('Invalid code length '+path.name)
        for j in range(slots):
            block=data[j*step:min((j+1)*step,limit)]
            if h(block).digest()[:sz]!=body[offset+j*sz:offset+(j+1)*sz]:
                raise ValueError('Invalid page hash '+path.name)
        if resources:
            if not flags&2 or body[identifier:].split(b'\0')[0].decode()!='io.github.sqlrestorekit.desktop':
                raise ValueError('Expected local development signature')
            for slot,res in resources.items():
                if special<slot or body[offset-slot*sz:offset-(slot-1)*sz]!=h(res).digest()[:sz]:
                    raise ValueError('Invalid app resource signature')
        found+=1
    if not found:raise ValueError('No CodeDirectory in '+path.name)
    return meta

def validate(root,target):
    info=(root/'Info.plist').read_bytes()
    header=plistlib.loads(info)
    resources=(root/'_CodeSignature/CodeResources').read_bytes()
    main=root/'MacOS'/header['CFBundleExecutable']
    obj=check_code(main,target,{1:info,3:resources})
    if obj['minimum']>(13,0):raise ValueError('Unexpected launcher compatibility')
    files=plistlib.loads(resources)['files2']
    base=root/'Resources'
    actual={p.relative_to(root).as_posix():p for p in base.rglob('*') if p.is_file()}
    if set(actual)!=set(files):
        raise ValueError('Bundle file list mismatch '+repr(sorted(set(actual)^set(files))[:5]))
    for name,entry in files.items():
        if entry.get('hash2')!=hashlib.sha256(actual[name].read_bytes()).digest():
            raise ValueError('Invalid bundle digest: '+name)
    native,_=inspect_mac(base,target,True)
    for p,record in native:
        if record['minimum']>(13,0):raise ValueError('Unexpected OS version')
        check_code(p,target)
    print('Bundle validated:',len(actual),'sealed resources,',len(native)+1,'native executable signatures checked (static)',flush=True)
    return {main}|{p for p,_ in native}

def check_archive(path,contents,executables):
    expected={p.relative_to(contents.parent.parent).as_posix():p for p in contents.rglob('*') if p.is_file()}
    with zipfile.ZipFile(path) as z:
        if len(z.namelist())!=len(expected) or set(z.namelist())!=set(expected):raise ValueError('Unexpected file list in Mac archive')
        for e in z.infolist():
            p=expected[e.filename]
            mode=e.external_attr>>16
            if e.create_system!=3 or not stat.S_ISREG(mode) or bool(mode&0o111)!=(p in executables):
                raise ValueError('Unexpected Unix permissions: '+e.filename)
            if z.read(e)!=p.read_bytes():raise ValueError('Corrupt archive: '+e.filename)
