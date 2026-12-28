"""Render synthetic scenarios only, never open or record a user's window."""
from pathlib import Path
import os,sys,time
root=Path(__file__).resolve().parents[1]
b=root/'build'
out=b/'review'
out.mkdir(exist_ok=True)
os.environ['LOCALAPPDATA']=str(out/'blank-user')
stage=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else b/'win'
assert stage.is_relative_to(b)
sys.path.insert(0,str(stage/'scripts'))
import runtime
runtime.start()
os.environ['QT_QPA_PLATFORM']='windows'
from PySide6.QtWidgets import QApplication
from gui import Window,install_styles
from form import Confirmation
from driver_ui import DriverDialog
from PySide6.QtCore import QTimer,Qt
from PySide6.QtGui import QFontDatabase
app=QApplication([])
install_styles(app)
print('Available font families',len(QFontDatabase.families()),flush=True)
w=Window()
w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
w.resize(1170,813)
w.show()
def capture(widget,name):
    for _ in range(4):app.processEvents()
    widget.repaint()
    assert widget.grab().save(str(out/(name+'.png')))
    print(name,widget.width(),widget.height(),'scroll max',w.form.area.verticalScrollBar().maximum(),flush=True)
capture(w,'home')
w.navigate(5)
capture(w,'export')
w.set_busy(True)
w.export.begin()
# Show real checked-byte progress on the export page.
w.export.progress(dict(phase='exporting',stage='check_zip',objects=34,tables=34,
                       units=14712307,total_units=22154107,rows=120000,bytes=22154107))
w.export.transfer.elapsed.setText('00:12')
capture(w,'zip-check')
w.set_busy(False)
w.export.initial()
from export_ui import TableDialog
d=TableDialog(w.export, ['catalog','observations','stations','weather'], ['catalog','stations'])
d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
d.show()
capture(d,'select')
d.close()
w.resize(1004,665)
capture(w,'export-small')
w.resize(1170,813)
w.navigate(0)
w.form.dbtype.setCurrentIndex(w.form.dbtype.findData('postgresql'))
w.form.by_url.click()
w.form.url.setText('jdbc:postgresql://db.example.org:5432/observatory?sslmode=verify-full')
w.form.inputs['user'].setText('sample')
capture(w,'url')
w.form.new_form()
w.resize(1004,665)
capture(w,'small')
w.resize(1170,813)
w.navigate(2)
capture(w,'drivers')
dialog = DriverDialog(w,'mysql')
dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
dialog.show()
capture(dialog, 'manage')
dialog.close()
w.navigate(3)
capture(w,'help')
from updates import UpdateDialog
u=UpdateDialog(w)
u.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
u.go.hide()
u.more.setEnabled(False)
u.back.setText('取消')
u.show()
capture(u,'update')
u.close()
for doc,dest in [('使用说明.md','guide'),('THIRD_PARTY.md','licenses')]:
    r=w.help.reader(doc);r.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    r.show()
    capture(r,dest)
    r.close()
w.navigate(1)
end=time.monotonic()+10
while w.history.loading and time.monotonic()<end:
    app.processEvents()
    time.sleep(0.01)
assert not w.history.loading
capture(w,'history')
w.navigate(0)
w.form.dbtype.setCurrentIndex(w.form.dbtype.findData('sqlite'))
capture(w,'sqlite')
v=dict(engine='postgresql',port='5432',host='127.0.0.1',user='demo_user',schema='public',backup='D:/本机演示/sample.sql',database='sample')
w.form.load(v)
w.form.drop.counts(dict(tables=34,rows=120000,bytes=22154107))
capture(w,'pg')
w.set_busy(True)
w.form.checking('preflight')
w.form.drop.subtitle.display('SQL 备份    ·    21.1 MiB')
w.form.transfer.update_stage(dict(activity='scan',units=14402700,total_units=22154107))
w.form.state('正在检查备份和目标库…','muted','timer')
capture(w,'analysis')
w.set_busy(False)
from transfer_ui import Review
review=Review(w,[('observations',112800,'new'),('stations',6000,'keep'),('regions',1200,'new'),
                 ('weather_daily',0,'new'),('weather_monthly',0,'new')],5)
review.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
review.show()
capture(review,'review-tables')
review.close()
w.live.start('restore',v);w.navigate(4)
w.live.update_event(dict(phase='preflight',activity='objects',units=24,total_units=34))
assert not w.live.readouts.isVisible() and w.live.fraction.text()=='70.6%'
capture(w,'preflight')
w.live.update_event(dict(phase='restore',tables=34,rows=120000,attempted_rows=85032,objects=21,write_rows=120000,rows_per_second=3400,data_only_eta_seconds=18))
w.live.start_time-=27;w.live.tick()
capture(w,'progress')
w.live.last_write-=25
w.live.tick()
assert w.live.metrics[3].text()=='等待回执' and '距上批' in w.live.detail.text()
w.live.update_event(dict(phase='restore',attempted_rows=90000,index_active=1))
assert w.live.metrics[3].text()=='索引处理中'
assert w.live.captions[3].text()=='处理状态'
w.live.start('resume',dict(v,engine='oceanbase-mysql'))
w.live.update_event(dict(phase='resume',tables=3200,objects=16,rows=6600000,
                         write_rows=6600000,attempted_rows=4,rows_per_second=0))
assert w.live.pbar.value()==0 and w.live.metrics[3].text()=='采样中'
assert w.live.fraction.text()=='<0.1%'
w.live.update_event(dict(phase='resume',tables=3200,objects=16,rows=6600000,
                         write_rows=6600000,attempted_rows=6075000,main_write_rows=6573930,
                         rows_per_second=41125,writer_limit=3,memstore_pct=56,data_only_eta_seconds=12))
assert not w.live.table_mode and '估时只含该表' in w.live.detail.text()
assert w.live.captions[3].text()=='预计大表写完' and w.live.metrics[3].text()=='不足 1 分钟'
assert w.live.fraction.text()=='92.0%'
capture(w,'main_table')
w.live.update_event(dict(phase='resume',objects=17,attempted_rows=6573930,rows_per_second=65000))
assert w.live.table_mode and w.live.metrics[3].text()=='处理剩余表'
w.live.start('resume',dict(v,engine='oceanbase-mysql'))
w.live.update_event(dict(phase='resume',tables=3200,rows=6600000,objects=1960))
w.live.update_event(dict(phase='resume',objects=2000,write_rows=4000000,attempted_rows=250000,
                         rows_per_second=12500,writer_limit=2,memstore_pct=45,data_only_eta_seconds=300))
assert w.live.pbar.value()==432 and w.live.fraction.text()=='43.2%'
assert w.live.pbar.maximum()==1000 and '2,850,000' in w.live.pbar.toolTip()
assert '累计 2,850,000 / 6,600,000 行' in w.live.detail.text()
w.live.last_table=None
w.live.start_time-=67;w.live.last_write-=45
w.live.tick()
assert 'MemStore' in w.live.detail.text() and w.live.metrics[2].text()=='—'
capture(w,'waiting')
w.live.table_samples.clear()
w.live.table_samples.append((time.monotonic()-10,1680))
w.live.update_event(dict(phase='resume',objects=2100,write_rows=4000000,attempted_rows=3980000,
                         rows_per_second=40000,data_only_eta_seconds=1))
assert w.live.metrics[3].text()=='处理剩余表' and '1,100' in w.live.detail.text()
assert w.live.table_fraction.text()=='65.6%' and w.live.table_line.isVisible()
assert w.live.table_bar.value()==656 and w.live.pbar.value()==997
assert '累计 6,580,000 / 6,600,000 行' in w.live.detail.text()
assert w.live.captions[2].text()=='近期表处理速度' and '表/s' in w.live.metrics[2].text()
assert w.live.captions[3].text()=='处理状态'
w.live.start_time-=10;w.live.tick()
capture(w,'remaining')
w.live.update_event(dict(phase='resume',objects=3180,write_rows=4000000,attempted_rows=3999980,
                         rows_per_second=20000,data_only_eta_seconds=1))
assert w.live.metrics[3].text()=='处理剩余表' and w.live.captions[2].text()=='近期表处理速度'
w.live.update_event(dict(phase='resume',objects=3200,attempted_rows=4000000))
w.live.update_event(dict(phase='verify',tables=3200,checked_tables=800,restore_seconds=76.31))
w.live.start_time-=4;w.live.verifying_since-=2;w.live.tick()
assert w.live.pbar.value()==250 and w.live.metrics[0].text()=='800 / 3,200'
assert not w.live.table_line.isVisible()
capture(w,'verifying')
assert w.live.metrics[2].text()=='01:16'
w.live.start_time-=9
w.live.update_event(dict(phase='verified',tables=3200,rows=6600000,attempted_rows=4000000,verify_seconds=10.16))
assert w.live.metrics[3].text()=='10.16 秒' and '本轮还原平均' in w.live.detail.text()
assert w.live.fraction.text()=='100%'
capture(w,'completed')
w.live.start('verify',v)
w.live.update_event(dict(phase='verified',tables=34,rows=120000,bytes=4096,verify_seconds=0.007))
assert w.live.metrics[2].text()=='4.0 KiB' and w.live.metrics[3].text()=='<0.01 秒'
w.live.start('restore',v)
assert w.live.captions[2].text()=='近期写入速度' and w.live.metrics[3].text()=='—'
d=Confirmation(w,v,dict(sha256='0'*64,tables=34,rows=120000),'restore')
d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
d.show()
capture(d,'confirm')
d.close()
w.close()
