"""Render synthetic scenarios only, never open or record a user's window."""
from pathlib import Path
import os,sys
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
for doc,dest in [('使用说明.md','guide'),('THIRD_PARTY.md','licenses')]:
    r=w.help.reader(doc);r.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    r.show()
    capture(r,dest)
    r.close()
w.navigate(1)
capture(w,'history')
w.navigate(0)
w.form.dbtype.setCurrentIndex(w.form.dbtype.findData('sqlite'))
capture(w,'sqlite')
v=dict(engine='postgresql',port='5432',host='127.0.0.1',user='demo_user',schema='public',backup='D:/本机演示/sample.sql',database='sample')
w.form.load(v)
w.form.drop.counts(dict(tables=34,rows=120000,bytes=22154107))
capture(w,'pg')
w.live.start('restore',v);w.navigate(4)
w.live.update_event(dict(phase='restore',tables=34,rows=120000,attempted_rows=85032,objects=21,write_rows=120000,rows_per_second=3400,data_only_eta_seconds=18))
capture(w,'progress')
w.live.update_event(dict(phase='verified',tables=34,rows=120000))
capture(w,'completed')
d=Confirmation(w,v,dict(sha256='0'*64,tables=34,rows=120000),'restore')
d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
d.show()
capture(d,'confirm')
d.close()
w.close()
