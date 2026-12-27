"""Attach the exact upstream source archives separately from the three executables."""
import json
import zipfile

from stage import ROOT, B, RELEASE, VERSION, check, digest


def package():
    lock=ROOT/'tools/sources.json'
    items=json.loads(lock.read_bytes())
    if len(items)!=6:
        raise ValueError('Check source inventory')
    release_sums=RELEASE/'SHA256SUMS.txt'
    dest=RELEASE/'ThirdParty-Sources.zip'
    if dest.resolve()!=dest:
        raise ValueError('Unsafe output')
    sums=[line for line in release_sums.read_text('utf8').splitlines() if not line.endswith('  '+dest.name)]
    if len(sums)!=3:
        raise ValueError('Expected three binary packages')
    for line in sums:
        sha,name=line.split('  ')
        check(RELEASE/name,sha)
    with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_STORED) as z:
        def add(name,data):
            entry=zipfile.ZipInfo(name,(2026,1,1,0,0,0))
            entry.external_attr=0o100644<<16
            z.writestr(entry,data)
        for item in items.values():
            path=check(B/'downloads'/item['file'],item['sha256'])
            add(path.name,path.read_bytes())
        add('sources.json',lock.read_bytes())
        add('THIRD_PARTY.md',(ROOT/'docs/THIRD_PARTY.md').read_bytes())
    with zipfile.ZipFile(dest) as z:
        if z.testzip() is not None:
            raise ValueError('Source archive validation failed')
    sums.append(digest(dest)+'  '+dest.name)
    release_sums.write_text('\n'.join(sums)+'\n',encoding='utf8',newline='\n')
    print('PASS',VERSION,dest.name,dest.stat().st_size)


if __name__=='__main__':
    package()
