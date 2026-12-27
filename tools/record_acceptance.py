"""Only copy acceptance records that are bound to the actual released EXE."""
import json,shutil
from stage import RELEASE,VERSION,B,ROOT,digest,ALL_DRIVERS

def save():
    raw=json.loads((B/'portable-report.json').read_text(encoding='utf-8-sig'))
    exe=RELEASE/'DBTurbo-windows-x64.exe'
    if raw['sha256'].lower()!=digest(exe):raise RuntimeError('Stale Windows report')
    fields=('selftest','repeat','window','databaseTests','exportTests','invalidCache','dropdowns','demo')
    if any(raw.get(f) is not True for f in fields):raise RuntimeError('Incomplete Windows validation')
    check=raw['report']
    if check['version']!=VERSION or check['status']!='passed' or len(check['probes'])!=28 or not all(check['probes'].values()):
        raise RuntimeError('Invalid self-test report')
    manifest=(RELEASE/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines()
    for item in manifest:
        sha,name=item.split('  ')
        if digest(RELEASE/name)!=sha:raise RuntimeError('Output changed')
    if len(manifest)!=(3 if ALL_DRIVERS else 4):raise RuntimeError('Missing packages')
    clean={key:raw[key] for key in fields}
    clean['sha256']=raw['sha256'].lower()
    clean['selfTestSeconds']=[raw['coldTestSeconds'],raw['secondTestSeconds']]
    clean['runtime']={k:check[k] for k in ('version','platform','python','qt','driverFiles','probes','sqlite','gui')}
    (RELEASE/'Windows验收.json').write_text(json.dumps(clean,indent=2)+'\n',encoding='utf-8')
    shutil.copyfile(ROOT/'docs/验收记录.md',RELEASE/'验收记录.md')
    print('PASS',VERSION,'release manifest and all Windows checks',clean['sha256'][:16])
if __name__=='__main__':save()
