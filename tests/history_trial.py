"""Isolated local UI and checkpoint lifecycle. Never load the user's profile."""
from pathlib import Path
import os
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'tests'))
from ui_trial import app, launch, until, out
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QPushButton
from dump import Stop
from job import Journal
from privacy import alias_path, atomic, read_profile, write_profile, seal
from runtime import ALIAS
from task_store import change, records


def edit(form, key, value):
    form.inputs[key].setText(value)
    form.inputs[key].textEdited.emit(value)


def endpoint_trial(w, folder):
    import form
    import driver_ui
    sql = folder / 'test.sql'
    sql.write_text('SELECT 1;', encoding='utf8')
    for f, index in [(w.form, 0), (w.export, 5)]:
        w.navigate(index)
        f.dbtype.setCurrentIndex(f.dbtype.findData('oceanbase-mysql'))
        edit(f, 'host', 'localhost')
        assert f.conn.currentData() == 'loopback'
        edit(f, 'host', '192.0.2.100')
        assert f.conn.currentIndex() == -1 and not f.values().get('trusted_network')
        assert 'loopback' in f.conn.hidden_values
        f.conn.setCurrentIndex(f.conn.findData('private'))
        for name in ['database', 'user', 'schema']:
            f.inputs['password'].setText('fixture')
            edit(f, name, 'example')
            assert not f.inputs['password'].text() and f.values().get('trusted_network')
        if index == 0:
            assert f.drop.choose(str(sql)) and f.values().get('trusted_network')
        else:
            f.path.setText(str(folder / 'backup.sql'))
        w.navigate(3)
        w.navigate(index)
        assert f.conn.currentData() == 'private'
        f.by_url.click()
        assert f.url_error
        f.manual.click()
        assert f.values().get('trusted_network') and f.values()['host'] == '192.0.2.100'
        edit(f, 'port', '02881')
        assert f.values().get('trusted_network')
        edit(f, 'port', '2882')
        assert f.conn.currentIndex() == -1 and not f.values().get('trusted_network')
        f.conn.setCurrentIndex(f.conn.findData('private'))
        edit(f, 'host', '192.0.2.101')
        assert f.conn.currentIndex() == -1 and not f.values().get('trusted_network')
        f.conn.setCurrentIndex(f.conn.findData('ca'))
        f.inputs['ssl_ca'].setText('fixture.pem')
        edit(f, 'database', 'changed')
        assert f.values()['ssl_ca'] == 'fixture.pem'
        f.dbtype.setCurrentIndex(f.dbtype.findData('postgresql'))
        f.by_url.click()
        base = 'jdbc:postgresql://db.example.org:5432/'
        f.url.setText(base + 'first')
        assert f.conn.currentIndex() == -1
        f.conn.setCurrentIndex(f.conn.findData('private'))
        f.url.setText(base + 'second')
        assert f.values().get('trusted_network')
        f.url.setText(base + 'third?sslmode=verify-full')
        assert not f.conn.isEnabled() and f.values().get('tls')
        assert not f.values().get('trusted_network')
        f.url.setText('jdbc:postgresql://other.example.org/fourth')
        assert f.conn.isEnabled() and f.conn.currentIndex() == -1
        f.conn.setCurrentIndex(f.conn.findData('private'))
        f.manual.click()
        assert f.values().get('trusted_network')
        f.inputs['password'].setText('temporary')
        f.reveal.setChecked(True)
        w.navigate(3)
        assert not f.reveal.isChecked()
        f.clear_secret()
    # Loading saved settings must not access a drive or inherit a trust acknowledgement.
    old = form.classify
    def forbidden(*_):
        raise AssertionError('unexpected file access')
    try:
        form.classify = forbidden
        w.form.load(dict(engine='mysql', backup=str(sql), host='db.example.org', port='3306',
                         database='demo', trusted_network=True, remember=True))
        assert w.form.conn.currentIndex() == -1 and not w.form.values().get('trusted_network')
    finally:
        form.classify = old
    w.navigate(5)
    f = w.export
    f.scope.setCurrentIndex(1)
    f.selection = ['orders']
    f.selection_request = {'picked': [0]}
    f.selection_source = f.source_identity()
    f.content.setCurrentIndex(f.content.findData('ddl'))
    f.format.setCurrentIndex(1)
    assert not f.needs_selection() and f.settings()['tables']
    edit(f, 'database', 'different')
    assert f.needs_selection() and f.scope.currentData() == 'selected' and f.selection is None
    f.dbtype.setCurrentIndex(f.dbtype.findData('sqlite'))
    assert f.needs_selection() and f.content.currentData() == 'ddl'
    f.scope.setCurrentIndex(0)
    assert not f.needs_selection()
    w.navigate(2)
    initial = w.drivers.table.cellWidget(0, 1)
    w.navigate(3)
    w.navigate(2)
    assert initial is w.drivers.table.cellWidget(0, 1)
    old = driver_ui.manifest
    try:
        driver_ui.manifest = forbidden
        w.drivers.search.setText('mysql')
        assert 0 < w.drivers.table.rowCount() < 28
        w.drivers.search.clear()
    finally:
        driver_ui.manifest = old
    w.navigate(3)
    w.help.search.setText('回收站')
    assert sum(not card.isHidden() for card, _ in w.help.sections) == 1
    w.help.search.clear()
    # Use a stand-in: the test never reads or replaces the system clipboard.
    import pages
    from types import SimpleNamespace
    captured = []
    original = pages.QApplication
    try:
        pages.QApplication = SimpleNamespace(clipboard=lambda: SimpleNamespace(setText=captured.append))
        w.live.start('restore', dict(engine='mysql', backup='redact-me.sql', database='redact-me'))
        w.live.update_event(dict(phase='restore', rows=100, attempted_rows=65, objects=1, tables=2))
        w.live.update_event(dict(phase='failed', reason='redact-this-error'))
        w.live.copy.click()
        assert len(captured) == 1 and 'DBTurbo' in captured[0] and 'redact' not in captured[0]
    finally:
        pages.QApplication = original
    print('PASS local/remote defaults, scoped approval, URL enforcement, protected export scope, lazy panels')


def seed(base, n, state, backup):
    job_id = f'{n:08x}' + '0123456789abcdef'
    p = base / 'jobs' / job_id
    p.mkdir(parents=True)
    data = dict(bind=dict(engine='oceanbase-mysql'), order=['orders', 'bill'], rows=4000+n,
                complete=state in ('verified', 'ready'))
    atomic(p / 'job.json', seal(data))
    atomic(p / 'status.bin', seal(dict(state=state)))
    atomic(p / 'parts.bin', seal({}))
    atomic(p / 'dump-index.bin', seal({}))
    write_profile(ALIAS, dict(job=job_id, database=f'demo_{n}', remember=True,
                              engine='oceanbase-mysql', backup=str(backup), trusted_network=True))
    return p


def packet(item):
    return [(item['id'], item['revision'])]


def store_trial(base, backup):
    p = seed(base, 1, 'paused', backup)
    item = records()[0]
    assert 'trusted_network' not in item['config']
    req = packet(item)
    assert not change('clean', req)
    assert not change('move', [('../jobs', item['revision'])])
    with Journal(base):
        try:
            change('move', req)
        except Stop:
            pass
        else:
            raise AssertionError('active profile lock ignored')
    with Journal(p):
        assert not change('move', req)
    extra = p / 'user-file.sql'
    extra.write_bytes(b'preserve')
    assert not change('move', req) and extra.read_bytes() == b'preserve'
    extra.unlink()
    atomic(p / 'status.bin', seal(dict(state='failed')))
    assert not change('move', req)
    req = packet(records()[0])
    assert change('move', req) == [p.name] and not read_profile(ALIAS).get('job')
    assert not records()
    trash = base / 'trash' / p.name
    req = packet(records(True)[0])
    linked = trash / ('part-' + '0'*64 + '.json')
    os.link(backup, linked)
    assert not change('purge', req)
    linked.unlink()
    extra = trash / 'test.db'
    extra.write_bytes(b'keep')
    assert not change('purge', req) and extra.read_bytes() == b'keep'
    extra.unlink()
    p.mkdir()
    assert not change('restore', req)
    p.rmdir()
    assert change('restore', req) == [p.name]
    assert records()[0]['phase'] == 'failed'
    # An unreadable record must remain visible but cannot be purged as a known job.
    bad = seed(base, 42, 'verified', backup)
    original = (bad / 'job.json').read_bytes()
    atomic(bad / 'job.json', b'damaged')
    locked = next(t for t in records() if t['id'] == bad.name)
    assert locked['phase'] == 'locked' and not change('move', packet(locked))
    atomic(bad / 'job.json', original)
    # Exercise the rollback of the latest profile on a transient file sharing error.
    from unittest.mock import patch
    req = packet(next(t for t in records() if t['id'] == bad.name))
    with patch.object(Path, 'rename', side_effect=PermissionError):
        assert not change('move', req)
    assert read_profile(ALIAS).get('job') == bad.name
    assert change('move', req) and change('purge', req)
    print('PASS stale selection, paused checkpoint, writer locks, unknown file, hard link and collision guards')


def accept(call, proceed=True):
    seen = []
    def answer():
        dialog = app.activeModalWidget()
        if not isinstance(dialog, QDialog):
            return
        seen.append(dialog.windowTitle())
        buttons = dialog.findChildren(QPushButton)
        assert any(b.isDefault() and b.text() == '取消' for b in buttons)
        dialog.accept() if proceed else dialog.reject()
    QTimer.singleShot(30, answer)
    call()
    assert seen


def history_trial(w, base, backup):
    for i in range(2, 20):
        seed(base, i, ['verified', 'paused', 'failed', 'ready', 'interrupted'][i % 5], backup)
    h = w.history
    def idle():
        until(lambda: not h.loading and not w.running)
        assert not h.failed
    w.resize(1170, 766)
    w.navigate(1)
    idle()
    assert len(h.items) == 19 and len(h.candidates()) == 3
    assert h.pager.isVisible()
    w.grab().save(str(out / 'history-many.png'))
    h.next.click()
    assert h.page == 1
    h.search.setText('demo_5')
    assert len(h.shown) == 1 and h.page == 0
    accept(h.bulk.click, False)
    assert not h.loading and len(records()) == 19
    accept(h.bulk.click)
    assert w.running
    idle()
    assert len(records()) == 18 and len(records(True)) == 1
    h.search.clear()
    h.status.setCurrentIndex(h.status.findData('paused'))
    assert not h.bulk.isEnabled() and h.shown
    item = h.shown[0]
    w.load_job(item)
    assert w.form.job == item['id']
    w.navigate(1)
    idle()
    accept(lambda: h.confirm('move', [item]))
    idle()
    assert not w.form.job and len(records()) == 17
    h.switch.click()
    idle()
    assert h.trashed and len(h.shown) == 2
    w.grab().save(str(out / 'history-trash.png'))
    paused = next(i for i in h.items if i['phase'] == 'paused')
    accept(lambda: h.confirm('restore', [paused]))
    idle()
    assert len(h.items) == 1 and len(records()) == 18
    accept(h.bulk.click, False)
    assert len(records(True)) == 1
    accept(h.bulk.click)
    idle()
    assert not records(True) and len(records()) == 18
    h.switch.click()
    idle()
    accept(h.bulk.click)
    idle()
    assert len(records()) == 16 and len(records(True)) == 2
    assert not any(i['phase'] == 'verified' for i in h.items)
    assert {i['phase'] for i in h.items} == {'paused', 'failed', 'ready', 'interrupted'}
    assert read_profile(ALIAS)['database'] == 'demo_19'
    print('PASS pagination, filtering, cancel, clean verified only, restore, purge and current form invalidation')


def main():
    with tempfile.TemporaryDirectory(dir=root / 'build', prefix='history-test-') as tmp:
        os.environ['LOCALAPPDATA'] = tmp
        folder = Path(tmp)
        base = alias_path(ALIAS)
        backup = folder / 'sales-demo.sql'
        backup.write_bytes(b'CREATE TABLE orders (id INTEGER);')
        w = launch()
        try:
            endpoint_trial(w, folder)
            store_trial(base, backup)
            history_trial(w, base, backup)
            assert backup.read_bytes() == b'CREATE TABLE orders (id INTEGER);'
        finally:
            w.close()
            app.processEvents()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
