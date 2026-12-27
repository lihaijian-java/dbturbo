"""Qt interaction tests, restricted to the disposable test window. No DB access."""
from pathlib import Path
import sys,os
from itertools import product
root=Path(__file__).resolve().parents[1]
image=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else root/'build/win'
sys.path.insert(0,str(image/'scripts'))
import runtime
runtime.start()
out=root/'build/review'
out.mkdir(parents=True,exist_ok=True)
os.environ['LOCALAPPDATA']=str(out/'blank-user')
os.environ['QT_SCALE_FACTOR']=scale=sys.argv[2] if len(sys.argv)>2 else '1'
from PySide6.QtCore import QEvent,Qt,QPoint,QPointF,QRect
from PySide6.QtGui import QKeyEvent,QMouseEvent,QPainter,QWheelEvent
from PySide6.QtWidgets import QApplication
from gui import Window,install_styles
from picker import Picker,popup_rect
from form import Advanced,Confirmation
from ui_parts import Dialog
app=QApplication([])
install_styles(app)
errors=[]
def intercept(t,obj,tb):
    import traceback
    traceback.print_exception(t,obj,tb)
    errors.append((t.__name__,str(obj)[:160]))
sys.excepthook=intercept
HIDDEN=Qt.WidgetAttribute.WA_DontShowOnScreen
w=Window();w.setAttribute(HIDDEN)
w.show()
def process():
    for _ in range(5):app.processEvents()
    if errors:raise AssertionError(errors[:2])
def click(node,pt=None):
    pos=pt or node.rect().center()
    for kind,btn in [(QEvent.Type.MouseButtonPress,Qt.MouseButton.LeftButton),(QEvent.Type.MouseButtonRelease,Qt.MouseButton.NoButton)]:
        app.sendEvent(node,QMouseEvent(kind,QPointF(pos),QPointF(node.mapToGlobal(pos)),Qt.MouseButton.LeftButton,btn,Qt.KeyboardModifier.NoModifier))
        process()
def keystroke(widget,key,text=''):
    app.sendEvent(widget,QKeyEvent(QEvent.Type.KeyPress,key,Qt.KeyboardModifier.NoModifier,text))
    process()
def wheel(node,delta):
    pos=node.rect().center()
    app.sendEvent(node,QWheelEvent(QPointF(pos),QPointF(node.mapToGlobal(pos)),QPoint(),QPoint(0,delta),
                                  Qt.MouseButton.NoButton,Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.ScrollUpdate,False))
    process()

def capture(name,p=None):
    process()
    pix=w.grab()
    if p:
        # Popups are separate native windows. Composite only these two Qt grabs at their actual positions.
        point=w.mapFromGlobal(p.mapToGlobal(QPoint(0,0)))
        painter=QPainter(pix);painter.drawPixmap(point,p.grab());painter.end()
        print(name,'offset',point.toTuple(),'size',p.size().toTuple(),'rows',p.rows,'height',p.list.viewport().height(),flush=True)
    assert pix.save(str(out/(name+'-'+scale+'.png')))
def check_geometry(p):
    process()
    assert p.isVisible()
    assert p.height()<=8*36+60 and p.rows<=8
    if p.list.count():
        assert p.list.viewport().height()==p.row*p.rows,(p.height(),p.list.viewport().height(),p.rows,p.row)
        assert p.list.sizeHintForRow(0)==p.row,(p.list.sizeHintForRow(0),p.row)
        assert p.list.horizontalScrollBar().maximum()==0
        assert p.list.verticalScrollBar().maximum()==max(0,p.list.count()-p.rows)
        assert p.list.visualItemRect(p.list.currentItem()).intersects(p.list.viewport().rect())
        for j in range(p.list.count()):
            rect=p.list.visualItemRect(p.list.item(j))
            if rect.intersects(p.list.viewport().rect()):
                assert rect.top()>=0 and rect.bottom()<p.list.viewport().height(),rect
    r=p.geometry()
    available=p.screen().availableGeometry().adjusted(-2,-2,2,2)
    assert available.contains(r),(r,available)
    anchor=QRect(p.owner.mapToGlobal(QPoint()),p.owner.size())
    assert not r.intersects(anchor),(r,anchor)
def show(c):
    if c.panel is None:
        c.panel=Picker(c);c.panel.setAttribute(HIDDEN)
    click(c)
    check_geometry(c.panel)
    return c.panel

def exercise():
    process()
    screen=app.primaryScreen().availableGeometry()
    print('Screen',screen.getRect(),'window',w.size().toTuple(),'scale',w.devicePixelRatioF(),flush=True)
    assert w.height()<=screen.height()-42 and w.width()<=screen.width()-12
    import ctypes
    text=ctypes.create_unicode_buffer(160)
    ctypes.windll.user32.GetWindowTextW(ctypes.c_void_p(int(w.winId())),text,len(text))
    print('Native title',repr(text.value),flush=True)
    assert app.applicationName()=='DBTurbo'
    assert w.windowTitle()==app.applicationDisplayName()=='DBTurbo · 数据库快传助手'
    if text.value:assert text.value==w.windowTitle()
    for index,page in [(0,w.form),(5,w.export)]:
        w.navigate(index);process()
        assert page.area.horizontalScrollBar().maximum()==0,(index,page.area.viewport().size())
        assert page.driver.geometry().right()<page.card.width()
        assert page.probe.geometry().right()<page.card.width()
    w.navigate(0);process()
    from PySide6.QtWidgets import QLabel
    for k,v in [('logo','DBTurbo'),('subLogo','数据库快传助手')]:
        parts=[c for c in w.side.findChildren(QLabel) if c.property('look')==k]
        assert len(parts)==1 and parts[0].text()==v and parts[0].width()>=parts[0].sizeHint().width(), k
    w.resize(min(1170,screen.width()-26),min(766,screen.height()-60))
    w.move(screen.left()+6,screen.top()+6)
    process()
    form=w.form; db=form.dbtype
    before=db.currentData()
    wheel(db,-120);assert db.currentData()==before
    p=show(db)
    assert p.list.count()==28
    capture('picker',p)
    wheel(p.list.viewport(),-120)
    assert p.list.verticalScrollBar().value()>0 and db.currentData()==before
    keystroke(p.input,Qt.Key.Key_End)
    assert p.list.currentRow()==27
    check_geometry(p);capture('picker-end',p)
    keystroke(p.input,Qt.Key.Key_Escape);assert not p.isVisible() and db.currentData()==before
    p=show(db)
    origin=p.input.mapToGlobal(QPoint(0,0))
    for search,match in [('ob',2),('达梦',1),('金仓',1),('sql server',1),('no_such_driver',0),('oceanbase',2)]:
        p.input.setText(search);process()
        assert p.list.count()==match,(search,p.list.count())
        check_geometry(p)
        assert (p.input.mapToGlobal(QPoint(0,0))-origin).manhattanLength()<=2
        if search=='ob':capture('picker-search',p)
        if not match:
            keystroke(p.input,Qt.Key.Key_Return);assert p.isVisible() and db.currentData()==before
    p.input.setText('达梦');process()
    keystroke(p.input,Qt.Key.Key_Return);assert db.currentData()=='dm' and not p.isVisible()
    p=show(db);assert p.input.text()==''
    p.input.setText('sqlite');process()
    click(p.list.viewport(),p.list.visualItemRect(p.list.item(0)).center())
    assert db.currentData()=='sqlite' and not p.isVisible()
    db.setCurrentIndex(0);process()
    p=show(db);keystroke(p.input,Qt.Key.Key_PageDown);assert p.list.currentRow()==p.rows
    keystroke(p.input,Qt.Key.Key_Escape)
    p=show(db);keystroke(p.input,Qt.Key.Key_Tab)
    assert not p.isVisible() and db.currentData()==before
    keystroke(db,Qt.Key.Key_P,'p');assert p.input.text()=='p'
    keystroke(p.input,Qt.Key.Key_Escape)
    db.setCurrentIndex(db.findData('oceanbase-mysql'));process()
    form.area.ensureWidgetVisible(form.conn);process()
    s=show(form.conn);capture('protection',s)
    assert not s.searchBar.isVisible()
    keystroke(s,Qt.Key.Key_Down);keystroke(s,Qt.Key.Key_Return)
    assert form.conn.currentData()=='ca'
    w.navigate(2);process()
    f=show(w.drivers.filter);capture('filter',f)
    keystroke(f,Qt.Key.Key_End);keystroke(f,Qt.Key.Key_Return)
    assert w.drivers.table.rowCount()==0
    w.drivers.filter.setCurrentIndex(0);w.drivers.search.setText('金仓');process()
    assert w.drivers.table.rowCount()>=1
    w.drivers.search.setText('xyzunknown');process()
    assert w.drivers.empty.isVisible() and not w.drivers.table.isVisible()
    w.drivers.search.clear()
    w.navigate(0);form.conn.setCurrentIndex(0);form.area.verticalScrollBar().setValue(0)
    w.resize(min(880,screen.width()-26),min(500,screen.height()-62));process()
    assert w.width()<=screen.width()-12 and w.height()<=screen.height()-42
    p=show(db);capture('picker-small',p)
    keystroke(p.input,Qt.Key.Key_Escape)
    db.setCurrentIndex(db.findData('oceanbase-mysql'));process()
    form.area.ensureWidgetVisible(form.conn);process()
    s=show(form.conn);capture('protection-small',s);keystroke(s,Qt.Key.Key_Escape)
    v=dict(host='127.0.0.1',port='2881',engine='oceanbase-mysql',database='demo',
           user='demo@demo',backup='D:/试用目录/'+'示例数据'*15+'.sql',keep='dict_a,dict_b',
           replace='fact',keep_before='fact',local=True,trusted_network=True)
    for name,d in [('advanced',Advanced(w,'oceanbase-mysql',{})),
                   ('confirmation',Confirmation(w,v,dict(sha256='0'*64,tables=10,rows=900),'restore')),
                   ('advanced2',Advanced(w,'informix',{})),('doc',w.help.reader('使用说明.md'))]:
        d.setAttribute(HIDDEN);d.show();process()
        print(name,'dialog',d.size().toTuple(),'limit',d.limit,flush=True)
        assert d.height()<=d.limit+4 and d.width()<screen.width(),(name,d.size(),d.limit)
        assert d.grab().save(str(out/(name+'-'+scale+'.png')))
        if name=='confirmation':
            assert d.details_scroll.verticalScrollBar().maximum()>0
            assert d.yes.isVisible() and d.yes.mapTo(d,QPoint(0,d.yes.height())).y()<d.height()
        if name=='advanced':assert d.options_scroll.verticalScrollBar().maximum()>0
        d.close()
    for k in ('polardb-oracle','oceanbase-oracle','kingbase8','sqlserver'):
        db.setCurrentIndex(db.findData(k));process()
        assert form.area.horizontalScrollBar().maximum()==0,(k,form.area.horizontalScrollBar().maximum())
        assert db.fontMetrics().horizontalAdvance(db.currentText())<=db.width()-42,(k,db.width())
    for x,top,height,y,count,width in product([0,100,-1920],[0,30],[416,500,635,768,1024],[0,.1,.25,.5,.75,.9,1],[0,1,4,8,28],[640,1000]):
        bounds=QRect(x,top,width,height)
        a=QRect(x+width-216,top+int((height-39)*y),216,39)
        r,n=popup_rect(a,bounds,count,324,36,48)
        assert 1<=n<=8 and r.height()==n*36+60 and bounds.contains(r) and not a.intersects(r),(a,r,bounds)
    process()
    print('PASS small/normal/edge geometry, filtering, Chinese and English, click, cancel, keyboard, scroll and all picker types',flush=True)
    w.close()
try:exercise()
except Exception:
    import traceback
    traceback.print_exc()
    raise SystemExit(1)
