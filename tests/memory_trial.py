"""Windows measurements on synthetic data. Counts only the frontend and its active worker."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

PROJECT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROJECT/'tests'))
import ui_trial as ui
from db_trial import network
from export_trial import fields


class Usage(c.Structure):
    _fields_=[('cb',w.DWORD),('PageFaultCount',w.DWORD)]+[(n,c.c_size_t) for n in (
        'PeakWorkingSetSize','WorkingSetSize','QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage',
        'QuotaPeakNonPagedPoolUsage','QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage','PrivateUsage')]


open_process=c.windll.kernel32.OpenProcess
open_process.restype=w.HANDLE
open_process.argtypes=[w.DWORD,w.BOOL,w.DWORD]
close_handle=c.windll.kernel32.CloseHandle
close_handle.argtypes=[w.HANDLE]
info=c.windll.psapi.GetProcessMemoryInfo
info.argtypes=[w.HANDLE,c.POINTER(Usage),w.DWORD]


def memory(pid):
    handle=open_process(0x1000|0x10,False,pid)
    if not handle:return (0,0)
    try:
        usage=Usage()
        usage.cb=c.sizeof(Usage)
        if info(handle,c.byref(usage),usage.cb):
            return (usage.PrivateUsage,usage.WorkingSetSize)
    finally:
        close_handle(handle)
    return (0,0)


def mib(pair):
    return dict(privateMiB=round(pair[0]/1048576,1),workingSetMiB=round(pair[1]/1048576,1))


def measure(window,button,expect,name):
    peak=[0,0]
    total=[0,0]
    samples=0
    def sample():
        nonlocal samples
        p=window.channel.proc
        if not p or not p.processId():return
        mem=memory(p.processId())
        gui=memory(os.getpid())
        for n,value in enumerate(mem):
            peak[n]=max(peak[n],value)
            total[n]=max(total[n],value+gui[n])
        samples+=1
    timer=ui.QTimer(window)
    timer.setInterval(40)
    timer.timeout.connect(sample)
    start=time.monotonic()
    timer.start()
    ui.action(window,button,expect,allow=expect=='verified',limit=420)
    timer.stop()
    result=dict(seconds=round(time.monotonic()-start,2),samples=samples,worker=mib(peak),combined=mib(total))
    print(name,result,flush=True)
    assert samples and peak[0]>0
    return result


def run(folder,rows):
    os.environ['SQLRK_INTERNAL_TEST_WORKER']='1'
    ui.setup_profile(folder)
    sql=folder/'batch.sql'
    text="长文本测试"*21
    with sql.open('w',encoding='utf8',newline='\n') as out:
        out.write('CREATE TABLE readings (id INTEGER PRIMARY KEY, label TEXT);\n')
        for n in range(rows):
            out.write(f"INSERT INTO readings (id,label) VALUES ({n},'{text}{n}');\n")
    dst=folder/'target.sqlite'
    dst.touch()
    w=ui.launch()
    form=w.form
    data=dict(rows=rows,sourceMiB=round(sql.stat().st_size/1048576,1),ui=mib(memory(os.getpid())))
    print(data,flush=True)
    form.dbtype.setCurrentIndex(form.dbtype.findData('sqlite'))
    form.drop.set_file(str(sql))
    form.sqlite_path.setText(str(dst))
    data['plan']=measure(w,form.drop.inspect,'planned','SQLite parse')
    data['restore']=measure(w,form.primary,'verified','SQLite restore')
    w.nav[0].click()
    w.export_btn.click()
    ex=w.export
    ex.dbtype.setCurrentIndex(ex.dbtype.findData('sqlite'))
    ex.sqlite_path.setText(str(dst))
    backup=folder/'generated.sql.gz'
    ex.path.setText(str(backup))
    data['export']=measure(w,ex.start_button,'exported','SQLite export')
    data['compressedMiB']=round(backup.stat().st_size/1048576,2)
    if '--no-jdbc' not in sys.argv:
        w.nav[0].click()
        form.new_form()
        small=folder/'jdbc.sql'
        with small.open('w',encoding='utf8',newline='\n') as out:
            out.write('CREATE TABLE readings (id INTEGER PRIMARY KEY, label VARCHAR(255));\n')
            for n in range(12000):
                out.write(f"INSERT INTO readings VALUES ({n},'{text}{n}');\n")
        with network('h2') as src:
            fields(form,src,'h2')
            form.drop.set_file(str(small))
            data['jdbc_restore']=measure(w,form.primary,'verified','H2 TCP restore')
            w.nav[0].click()
            w.export_btn.click()
            fields(ex,src,'h2')
            ex.path.setText(str(folder/'h2.zip'))
            data['jdbc_export']=measure(w,ex.start_button,'exported','H2 TCP export')
    w.close()
    return data


if __name__=='__main__':
    try:
        with tempfile.TemporaryDirectory(dir=PROJECT/'build',prefix='perf-') as t:
            stats=run(Path(t),int(sys.argv[2]) if len(sys.argv)>2 else 200000)
        path=PROJECT/'build'/('memory-before.json' if '--baseline' in sys.argv else 'memory-after.json')
        path.write_text(json.dumps(stats,indent=2)+'\n',encoding='utf8')
    except Exception:
        import traceback
        traceback.print_exc()
        raise SystemExit(1)
