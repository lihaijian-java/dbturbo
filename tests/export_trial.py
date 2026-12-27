"""GUI round trips in new, temporary databases. No external database or credentials."""
from contextlib import closing
from pathlib import Path
import gzip
import zipfile
import os
import sqlite3
import sys
import tempfile

project = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(project/'tests'))
import ui_trial as ui
from db_trial import network
from export_ui import TableDialog
from backups import prepare
from logical import Logical
from ui_trial import action, launch, setup_profile, app


def choose(d):
    assert isinstance(d,TableDialog)
    d.toggle(False)
    assert not d.yes.isEnabled()
    d.find.setText('objects')
    d.toggle(None)
    assert d.selected()==['objects']
    d.toggle(None)
    assert not d.yes.isEnabled()
    d.toggle(True)
    assert d.yes.isEnabled() and d.selected()==['objects']
    d.find.clear()
    d.yes.click()


def local(t):
    setup_profile(t)
    src = t/'源库.sqlite'
    dst = t/'还原库.sqlite'
    partial = t/'仅数据.sqlite'
    ddl = 'CREATE TABLE objects(id INTEGER PRIMARY KEY, title TEXT, data BLOB, price NUMERIC(9,2))'
    with closing(sqlite3.connect(src)) as db:
        db.execute(ddl)
        db.execute('CREATE INDEX ix_title ON objects(title)')
        db.execute('CREATE TABLE empty_table(k INTEGER PRIMARY KEY)')
        db.execute('CREATE VIEW sample_view AS SELECT title FROM objects')
        db.executemany('INSERT INTO objects VALUES(?,?,?,?)',
                   ((i, None if i%7==0 else "值;O'Brien\\\n,第"+str(i)+"行🌱",
                     b'\x00\xff' if i%2 else b'', i+0.25) for i in range(25001)))
        db.commit()
    before=src.read_bytes()
    w=launch()
    w.export_btn.click()
    f=w.export
    assert w.pages.currentWidget()==f
    f.dbtype.setCurrentIndex(f.dbtype.findData('sqlite'))
    f.sqlite_path.setText(str(src))
    action(w,f.probe,'connected')
    aborted=t/'cancelled.sql'
    f.path.setText(str(aborted))
    action(w,f.start_button,'cancelled',cancel_export=True)
    assert not aborted.exists() and not list(t.glob('.sqlrk-*'))
    backup=t/'还原测试.sql.gz'
    f.path.setText(str(backup))
    assert f.format.currentData()=='.sql.gz'
    events=action(w,f.start_button,'exported')
    for stage in ('checking','compress','check_zip'):
        assert any(s==stage and a and a==b for s,a,b in events),events
    assert f.result and f.use_file.isVisible()
    text=gzip.decompress(backup.read_bytes()).decode()
    assert 'sample_view' not in text and text.count('INSERT INTO')==51
    assert 'CREATE INDEX' in text and 'CREATE TABLE empty_table' in text
    assert src.read_bytes()==before
    f.use_file.click()
    assert not w.form.sqlite_path.text() and w.form.key()=='sqlite'
    assert w.form.drop.path==str(backup)
    dst.touch()
    w.form.sqlite_path.setText(str(dst))
    action(w,w.form.primary,'verified',True)
    w.nav[0].click()
    w.export_btn.click()
    action(w,f.pick_tables,'listed',selector=choose)
    assert f.selection==['objects']
    f.content.setCurrentIndex(1)
    file=t/'selected.sql'
    f.path.setText(str(file))
    action(w,f.start_button,'exported')
    content=file.read_text('utf8')
    assert 'INSERT INTO' in content and 'CREATE TABLE' not in content and 'empty_table' not in content
    f.use_file.click()
    assert w.form.values()['data_only']
    with closing(sqlite3.connect(partial)) as db:
        db.execute(ddl)
    w.form.sqlite_path.setText(str(partial))
    action(w,w.form.primary,'verified',True)
    w.nav[0].click()
    w.export_btn.click()
    f.content.setCurrentIndex(f.content.findData('ddl'))
    assert f.content.currentData()=='ddl'
    schema=t/'结构.zip'
    f.path.setText(str(schema))
    events=action(w,f.start_button,'exported')
    assert any(s=='ddl' and a==b==1 for s,a,b in events),events
    with zipfile.ZipFile(schema) as z:
        assert len(z.namelist())==1
        sql=z.read(z.namelist()[0]).decode()
        assert 'CREATE TABLE' in sql and 'CREATE INDEX' in sql and 'INSERT INTO' not in sql
        assert 'empty_table' not in sql
    f.use_file.click()
    empty=t/'结构.sqlite'
    empty.touch()
    w.form.sqlite_path.setText(str(empty))
    assert not w.form.values().get('data_only')
    action(w,w.form.primary,'verified',True)
    with closing(sqlite3.connect(empty)) as db:
        assert db.execute('SELECT COUNT(*) FROM objects').fetchone()==(0,)
        assert db.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()==[('ix_title',)]
    w.close()
    with closing(sqlite3.connect(src)) as first:
        rows=first.execute('SELECT * FROM objects ORDER BY id').fetchall()
    assert src.read_bytes()==before
    for path in (dst,partial):
        with closing(sqlite3.connect(path)) as second:
            assert second.execute('SELECT * FROM objects ORDER BY id').fetchall()==rows
            names={r[0] for r in second.execute('SELECT name FROM sqlite_schema')}
            assert ('empty_table' in names and 'ix_title' in names)==(path==dst)
    print('PASS SQLite 25001 rows, empty table, index, Unicode, NULL, binary, filtered inversion, data-only, structure-only, ZIP and Gzip progress, cancellation, no changes to source',flush=True)


def many_tables(t):
    setup_profile(t)
    src=t/'catalog.sqlite'
    names=[f'export_{i:04}_'+'观测记录'*6 for i in range(3103)]
    with closing(sqlite3.connect(src)) as db:
        db.execute("BEGIN")
        for name in names:
            db.execute('CREATE TABLE "'+name+'" (id INTEGER PRIMARY KEY)')
        db.commit()
    w=launch()
    w.export_btn.click()
    f=w.export
    f.dbtype.setCurrentIndex(f.dbtype.findData('sqlite'))
    f.sqlite_path.setText(str(src))

    def select_list(d):
        from PySide6.QtCore import Qt
        assert d.model.rowCount()==3103
        d.toggle(False)
        d.find.setText('EXPORT_00')
        assert d.model.rowCount()==100
        role=Qt.ItemDataRole.CheckStateRole
        first=d.model.index(0)
        assert d.model.setData(first,Qt.CheckState.Checked.value,role)
        assert d.selected()==names[:1]
        assert d.model.setData(first,Qt.CheckState.Unchecked.value,role)
        assert not d.yes.isEnabled()
        d.toggle(None)
        d.find.clear()
        assert d.selected()==names[:100] and d.model.rowCount()==3103
        d.yes.click()

    action(w,f.pick_tables,'listed',selector=select_list)
    assert f.selection==names[:100]
    assert isinstance(f.settings()['tables'],dict)
    f.content.setCurrentIndex(f.content.findData('ddl'))
    sql=t/'selection.sql'
    f.path.setText(str(sql))
    action(w,f.start_button,'exported')
    assert [e.name for e in Logical(sql,'sqlite').tables.values()]==names[:100]
    w.close()
    print('PASS GUI list of 3,103 long table names, filtered 100-table export, complete statement review',flush=True)


def fields(form,credentials,kind):
    args,pwd=credentials
    form.dbtype.setCurrentIndex(form.dbtype.findData(kind))
    for arg,val in zip(args[::2],args[1::2]):
        form.inputs[arg[2:]].setText(val)
    form.inputs['password'].setText(pwd)


def jdbc(t,kind):
    setup_profile(t)
    w=launch()
    sample=t/'original.sql'
    from fixtures import fixture
    fixture(sample,kind)
    with network(kind) as source:
        fields(w.form,source,kind)
        w.form.drop.set_file(str(sample))
        action(w,w.form.primary,'verified',True)
        w.nav[0].click()
        w.export_btn.click()
        f=w.export
        fields(f,source,kind)
        file=t/'roundtrip.zip'
        f.path.setText(str(file))
        action(w,f.probe,'connected')
        action(w,f.start_button,'exported')
        assert not f.inputs['password'].text()
        assert file.exists() and f.result
        with prepare(file) as raw:
            parsed=Logical(raw,kind)
            assert len(parsed.tables)==3 and sum(tab.rows for tab in parsed.tables.values())==2002
            assert list(parsed.rows(parsed.tables['first_table']))==[(1,"中文;O'Brien")]
            assert parsed.tables['mixed_data'].indexes
        f.use_file.click()
        assert not w.form.inputs['host'].text() and not w.form.inputs['password'].text()
    with network(kind) as target:
        fields(w.form,target,kind)
        action(w,w.form.primary,'verified',True)
        w.close()
    print('PASS',kind,'TCP source to separate destination, ZIP, primary keys, index, empty table, decimals and Unicode',flush=True)


if __name__=='__main__':
    os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
    try:
        for kind in sys.argv[2:] or ('sqlite','h2','derby'):
            with tempfile.TemporaryDirectory(dir=project/'build',prefix='export-trial-') as tmp:
                if kind=='sqlite':
                    local(Path(tmp))
                    many_tables(Path(tmp))
                else:jdbc(Path(tmp),kind)
    except Exception:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
