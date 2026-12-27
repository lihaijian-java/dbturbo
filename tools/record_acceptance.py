"""Only copy acceptance records that are bound to the actual released EXE."""
import json,shutil,zipfile
from pathlib import Path
from package_checks import payload
from stage import RELEASE,VERSION,B,ROOT,digest,ALL_DRIVERS,FLAVOR,BUNDLED,PINS

def save():
    raw=json.loads((B/'portable-report.json').read_text(encoding='utf-8-sig'))
    exe=RELEASE/'DBTurbo-windows-x64.exe'
    if raw['sha256'].lower()!=digest(exe):raise RuntimeError('Stale Windows report')
    fields=('selftest','repeat','window','databaseTests','exportTests','updateDialog','updateProbe','invalidCache','dropdowns','demo')
    if any(raw.get(f) is not True for f in fields):raise RuntimeError('Incomplete Windows validation')
    check=raw['report']
    if check['version']!=VERSION or check['status']!='passed' or len(check['probes'])!=28 or not all(check['probes'].values()):
        raise RuntimeError('Invalid self-test report')
    manifest=(RELEASE/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines()
    for item in manifest:
        sha,name=item.split('  ')
        if digest(RELEASE/name)!=sha:raise RuntimeError('Output changed')
    # The portable test installs optional drivers into an isolated user
    # profile before exercising every adapter. Count shipped JARs separately.
    with zipfile.ZipFile(payload(exe)) as archive:
        included={p for p in archive.namelist() if p.startswith('assets/jdbc/') and p.endswith('.jar')}
    if included!={'assets/jdbc/'+PINS[k]['file'] for k in BUNDLED}:
        raise RuntimeError('Driver inventory differs from the release')
    expected=sum('maven' in item for item in PINS.values())
    if check['driverFiles']!=expected:
        raise RuntimeError('Incomplete driver test profile')
    if len(manifest)!=(3 if ALL_DRIVERS else 4):raise RuntimeError('Missing packages')
    clean={key:raw[key] for key in fields}
    clean['package']={'edition':FLAVOR,'jdbcFilesIncluded':len(included),
                      'jdbcFilesAddedForTests':expected-len(included)}
    clean['sha256']=raw['sha256'].lower()
    clean['selfTestSeconds']=[raw['coldTestSeconds'],raw['secondTestSeconds']]
    clean['runtime']={k:check[k] for k in ('version','platform','python','qt','driverFiles','probes','sqlite','gui')}
    (RELEASE/'Windows验收.json').write_text(json.dumps(clean,indent=2)+'\n',encoding='utf-8')
    for name in ('验收记录.md','性能对照.md','构建和发布.md'):
        shutil.copyfile(ROOT/'docs'/name,RELEASE/name)
    metrics=Path('benchmarks')/f'{VERSION}.json'
    if (ROOT/'docs'/metrics).is_file():
        (RELEASE/metrics.parent).mkdir(exist_ok=True)
        shutil.copyfile(ROOT/'docs'/metrics,RELEASE/metrics)
    for frame,label in (
        ('remaining','还原进度'),('completed','还原完成'),
        ('analysis','文件分析'),
        ('review-tables','表清单'),
        ('preflight','目标库预检'),
        ('zip-check','导出校验'),
        ('update','检查更新'),
    ):
        shutil.copyfile(B/f'review/{frame}.png',RELEASE/f'{label}.png')
    print('PASS',VERSION,'release manifest and all Windows checks',clean['sha256'][:16])
if __name__=='__main__':save()
