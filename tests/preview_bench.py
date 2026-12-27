"""Measure two consecutive offline reviews in real isolated windows (no database)."""
from pathlib import Path
from statistics import median
import json
import sys
import tempfile
import time

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project / 'tests'))
if len(sys.argv) != 3:
    raise SystemExit('usage: preview_bench.py RUNTIME GENERATED_OB_ZIP')
sample = Path(sys.argv[2]).resolve(strict=True)
from ui_trial import setup_profile, launch, action
from backups import prepare


def measure(file, repeats=3):
    cold, warm = [], []
    last = None
    for _ in range(repeats):
        w = launch()
        f = w.form
        f.dbtype.setCurrentIndex(f.dbtype.findData('oceanbase-mysql'))
        f.inputs['database'].setText('trialdb')
        f.drop.set_file(str(file))
        for results, stage in ((cold, 'index_save'), (warm, 'index_hit')):
            start = time.perf_counter()
            events = action(w, f.drop.inspect, 'planned', limit=600)
            results.append(round(time.perf_counter()-start, 4))
            stages = {s for s, _, _ in events}
            if stage not in stages or (stage == 'index_hit' and 'scan' in stages):
                raise AssertionError(('Uncacheable or too small', sorted(stages)))
            assert f.drop.details.isVisible()
            snapshot = (w.channel.last['sha256'], f.drop.total, sum(row[1] for row in f.drop.entries))
            assert last in (None, snapshot)
            last = snapshot
        folder = Path(w.channel.review_stage.path())
        w.close()
        assert not folder.exists()
    print('MEASURE', json.dumps(dict(kind=file.suffix, sql_sha256=last[0], tables=last[1],
                                     visible_rows=last[2], first=cold, repeated=warm,
                                     first_median=median(cold), repeated_median=median(warm))), flush=True)


with tempfile.TemporaryDirectory(dir=project/'build', prefix='ui-perf-') as tmp:
    setup_profile(Path(tmp))
    with prepare(sample) as extracted:
        measure(extracted)
    if sample.suffix.lower() in ('.zip', '.gz'):
        measure(sample)
