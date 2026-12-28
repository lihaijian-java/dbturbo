"""Reusable Qt widgets and styling, all resources are local."""
from pathlib import Path
from PySide6.QtCore import Qt,QSize,QRectF,QPointF,Signal,QTimer
from PySide6.QtGui import QColor,QPen,QPainter,QPainterPath,QLinearGradient,QFont,QPixmap,QIcon
from PySide6.QtWidgets import (QWidget,QLabel,QFrame,QHBoxLayout,QVBoxLayout,QGridLayout,QPushButton,
    QLineEdit,QComboBox,QScrollArea,QDialog,QDialogButtonBox,QFileDialog,QSizePolicy,QGraphicsDropShadowEffect,
    QApplication,QToolButton,QAbstractItemView,QListView,QCheckBox,QProgressBar,QStyle)
import runtime
from art import SEA,INK,MINT,SECOND,BRAND,glyph,icon,picture
from picker import BoundedCombo

LEFT=Qt.AlignmentFlag.AlignLeft
TOP=Qt.AlignmentFlag.AlignTop
CENTER=Qt.AlignmentFlag.AlignCenter
RIGHT=Qt.AlignmentFlag.AlignRight
VC=Qt.AlignmentFlag.AlignVCenter
HAND=Qt.CursorShape.PointingHandCursor
FIT=QSizePolicy.Policy.Fixed
GROW=QSizePolicy.Policy.Expanding
PLAIN=Qt.TextFormat.PlainText
ASSETS=runtime.BASE/'assets'

CSS="""
* {font-family: "$FACE";font-size:14px;color:#192F36;selection-background-color:#B6E9DD;selection-color:#103D36;}
QWidget#workspace,QStackedWidget#pages,QScrollArea#scroll,QWidget#stream {background:#F3F6F6;}
QScrollArea {border:0;background:transparent;}
QScrollArea > QWidget > QWidget {background:transparent;}
QLabel{background:transparent;border:none;}
QFrame#card {background:#FFFFFF;border:1px solid #DCE5E4;border-radius:14px;}
QFrame#header {background:#F3F6F6;}
QFrame#foot {background:white;border-top:1px solid #DCE4E3;}
QFrame#rule{background:#E4EAE9;border:0;}
QFrame#highlight {background:#E9F6F1;border:1px solid #C2E6DC;border-radius:10px;}
QFrame#warncard {background:#FFF8EC;border:1px solid #F3DDBA;border-radius:10px;}
QFrame#quiet{background:#F5F8F8;border-radius:9px;border:0;}
QFrame#file{background:#FAFFFD;border:1px dashed #88B6AD;border-radius:13px;}
QFrame#segments{background:#EEF4F3;border:1px solid #E7EEEC;border-radius:9px;}
QPushButton[role="segment"]{min-height:26px;padding:0 12px;font-size:13px;font-weight:500;background:transparent;color:#536B70;border:1px solid transparent;border-radius:6px;}
QPushButton[role="segment"]:hover{color:#08776B;}
QPushButton[role="segment"]:checked{background:#FFFFFF;color:#096F62;border-color:#CDDCD9;font-weight:600;}
QPushButton[role="segment"]:focus{border-color:#6DAFA5;}
QLineEdit[readOnly="true"]{background:#F6F9F8;color:#325B58;border-color:#DDE8E6;}
QFrame#file[active="true"] {background:#ECFBF6;border:2px dashed #078776;}
QFrame#file[filled="true"] {background:white;border:1px solid #CDDFDB;}
QLabel[look="title"] {font-size:25px;font-weight:700; color:#142D33;}
QLabel[look="heading"] {font-size:17px;font-weight:700;color:#183338;}
QLabel[look="label"] {font-size:13px;font-weight:600;color:#395058;}
QLabel[look="body"] {font-size:14px;color:#3F565D;}
QLabel[look="muted"] {font-size:13px;color:#627681;}
QLabel[look="small"] {font-size:12px;color:#63767D;}
QLabel[look="strong"] {font-size:14px;font-weight:600;color:#233D45;}
QLabel[look="value"] {font-size:22px;font-family:"$NUMBER";font-weight:600;color:#162E36;}
QLabel[look="mono"] {font-size:13px;font-family:"$MONO";color:#455F65;}
QLabel[look="success"] {font-size:13px;color:#087366;font-weight:600;}
QLabel[look="warning"] {font-size:13px;color:#915510;}
QPushButton[role="version"]{font-size:12px;font-weight:500;background:transparent;color:#A5D2CA;text-align:left;border:1px solid transparent;min-height:30px;padding:0 8px;}
QPushButton[role="version"]:hover,QPushButton[role="version"]:focus{background:#1D464A;color:#FFFFFF;border-color:#37615F;}
QLabel[look="logo"] {font-family:"$NUMBER";font-size:21px;font-weight:700;color:#F8FFFD;}
QLabel[look="subLogo"] {font-size:12px;font-weight:500;color:#ACDCD4;letter-spacing:0.7px;}
QLabel[look="badge"] {font-size:12px;font-weight:500;padding:4px 9px;border-radius:6px;color:#087166;background:#E1F4EE;}
QLabel[look="amber"] {font-size:12px;font-weight:500;padding:4px 9px;border-radius:6px;color:#865218;background:#FFF1D9;}
QLabel[look="grey"] {font-size:12px;padding:4px 9px;border-radius:6px;color:#536B74;background:#EBF0F2;}
QLabel[look="chip"] {font-size:13px;font-weight:500;color:#176B60;}
QPushButton{background:#FFFFFF;color:#29464E;border:1px solid #CBDAD9;border-radius:8px;padding:0 16px;font-weight:500;min-height:36px;}
QPushButton:hover {background:#F4FBF8;border:1px solid #6BAFA3;color:#085F54;}
QPushButton:pressed{background:#E3F3EE;}
QPushButton:focus {border:1px solid #078776;}
QPushButton[role="main"]{background:#08786B;border:1px solid #08786B;color:#FFFFFF;font-weight:600;padding:0 21px;min-height:40px;}
QPushButton[role="main"]:hover {background:#096B60;border-color:#056055;}
QPushButton[role="main"]:pressed {background:#075247;}
QPushButton[role="main"]:focus {border:2px solid #30BB9E;}
QPushButton[role="alt"]{color:#116F65;background:#fff;border-color:#C0D7D3;min-height:38px;}
QPushButton[role="alt"]:hover{background:#ECF8F4;border-color:#89C7B9;}
QPushButton[role="soft"]{color:#0D6F62;background:#E5F4F0;border:1px solid #E5F4F0;font-size:13px;min-height:32px;padding:0 12px;}
QPushButton[role="soft"]:hover{background:#D2EEE6;border-color:#B3E7DA;}
QPushButton[role="link"]{color:#08786B;background:transparent;border:1px solid transparent;font-size:13px;min-height:29px;padding:0 6px;}
QPushButton[role="link"]:hover,QPushButton[role="link"]:focus {background:#E5F5EE;}
QPushButton[role="danger"]{color:#AD3C28;background:transparent;border:1px solid transparent;font-size:13px;min-height:29px;padding:0 6px;}
QPushButton[role="danger"]:hover,QPushButton[role="danger"]:focus{background:#FFF0EC;border-color:#F0CAC1;}
QPushButton[role="delete"]{color:white;background:#AA3925;border:1px solid #9F3522;font-weight:600;padding:0 18px;min-height:40px;}
QPushButton[role="delete"]:hover,QPushButton[role="delete"]:focus{background:#902E1C;border-color:#902E1C;}
QPushButton[role="nav"]{background:transparent;color:#C5DAD9;border:none;border-radius:8px;text-align:left;padding:0 15px;min-height:44px;font-size:15px;font-weight:500;}
QPushButton[role="nav"]:hover{background:#204A4B;color:white;}
QPushButton[role="nav"]:checked{color:white;background:#14685F;font-weight:600;}
QPushButton[role="nav"]:focus{border:1px solid #65BFB0;}
QPushButton[role="strip"] {background:white;border:1px solid #DBE4E3;border-radius:11px;text-align:left;min-height:48px;font-size:14px;padding:0 18px;}
QPushButton[role="strip"]:hover{border:1px solid #7FBEB1;background:#FAFFFC;}
QPushButton:disabled,QPushButton[role="danger"]:disabled,QPushButton[role="main"]:disabled,QPushButton[role="alt"]:disabled,QPushButton[role="link"]:disabled,QPushButton[role="soft"]:disabled {background:#EDF2F2;border-color:#E5EDEC;color:#8A9E9D;}
QPushButton[role="nav"]:disabled,QPushButton[role="version"]:disabled {background:transparent;color:#89ABA6;border-color:transparent;}
QToolButton{background:transparent;border:none;border-radius:6px;padding:3px;}
QToolButton:hover{background:#DBF1EB;}
QLineEdit,QComboBox{background:#FFFFFF;color:#162F36;border:1px solid #CFDAD9;border-radius:7px;min-height:37px;font-size:14px;padding:0 11px;}
QComboBox{padding-right:24px;}
QLineEdit:hover,QComboBox:hover{border:1px solid #8EB5AD;}
QLineEdit:focus,QComboBox:focus{border:1px solid #178E7D;background:#FBFFFE;}
QLineEdit:disabled,QComboBox:disabled{background:#F6F8F8;color:#788C8E;border-color:#DFE7E6;}
QLineEdit[invalid="true"]{border-color:#B54935;}
QComboBox::drop-down {border:0;width:30px;}
QComboBox::down-arrow {image:url("$ASSETS/down.png");width:15px;height:15px;}
QComboBox QAbstractItemView,QListView {background:#fff;color:#1B3B40;border:1px solid #CDDDDA;outline:none;selection-background-color:#E1F5EC;selection-color:#0C6156;padding:3px;}
QComboBox QAbstractItemView::item,QListView::item{min-height:32px;padding:2px 8px;border-radius:4px;}
QComboBox QAbstractItemView::item:selected,QListView::item:selected{background:#DFF4EE;color:#0A6057;}
QCheckBox {color:#435C62;font-size:13px;spacing:8px;padding:3px 0;}
QCheckBox::indicator{border:1px solid #A9BDBB;border-radius:4px;background:white;width:14px;height:14px;}
QCheckBox::indicator:checked{background:#08786B;border-color:#08786B;image:url("$ASSETS/check.png");}
QCheckBox::indicator:hover,QCheckBox::indicator:focus{border:1px solid #08786B;}
QProgressBar{background:#E7EFED;border:none;border-radius:5px;min-height:10px;max-height:10px;}
QProgressBar::chunk{background:#099781;border-radius:5px;}
QScrollBar:vertical{background:transparent;width:9px;margin:1px;}
QScrollBar::handle:vertical{background:#C4D2D1;min-height:35px;border-radius:4px;}
QScrollBar::handle:vertical:hover{background:#95AEAC;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{border:0;height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:none;}
QDialog{background:#FFFFFF;}
QToolTip{background:#143338;color:white;border:0;padding:5px;}
QTableWidget{background:white;border:0;gridline-color:#E3EBEA;outline:none;}
QTableWidget::item{padding-left:6px;padding-right:6px;}
QTableWidget::item:selected{color:#085E54;background:#E1F5EE;}
QHeaderView::section{color:#52696D;background:#F4F8F7;font-weight:600;font-size:13px;border:0;border-bottom:1px solid #DEE7E6;padding:10px 7px;}
QTabWidget::pane{border:none;}
QTabBar::tab {padding:8px 16px;color:#5C7379;font-size:14px;background:transparent;border-bottom:2px solid transparent;}
QTabBar::tab:selected {color:#086C61;border-color:#08786B;font-weight:600;}
"""
def install_styles(app):
    family='Microsoft YaHei UI' if runtime.WIN else 'PingFang SC'
    number='Bahnschrift' if runtime.WIN else 'Avenir Next'
    app.setStyle('Fusion')
    app.setApplicationName(runtime.PRODUCT)
    app.setApplicationDisplayName(runtime.WINDOW_TITLE)
    app.setWindowIcon(QIcon(str(ASSETS/'app.png')))
    font=QFont(family)
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(CSS.replace('$FACE',family).replace('$NUMBER',number).replace(
        '$MONO','Consolas' if runtime.WIN else 'Menlo').replace('$ASSETS',ASSETS.as_posix()))
    from PySide6.QtCore import QTranslator
    x=QTranslator(app)
    tr=runtime.LIB/'PySide6'/('translations' if runtime.WIN else 'Qt/translations')/'qtbase_zh_CN.qm'
    if x.load(str(tr)):app.installTranslator(x)


def flag(widget,key,value):
    widget.setProperty(key,value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def label(text='',look='body',wrap=False):
    w=QLabel()
    w.setTextFormat(PLAIN)
    w.setProperty('look',look)
    w.setWordWrap(wrap)
    w.setText(text)
    return w


def symbol(name,color=SEA,size=18):
    l=label()
    l.setFixedSize(size,size)
    l.setPixmap(glyph(name,color,size))
    return l


def button(text,role='',pic='',slot=None):
    w=QPushButton(text)
    w.setAutoDefault(False)
    w.setCursor(HAND)
    w.setProperty('role',role)
    if pic:
        size=19 if role=='nav' else 16
        color={'nav':'#CCE9E3','main':'#FFFFFF','alt':SEA,'soft':SEA,'link':SEA}.get(role,SECOND)
        w.setIcon(icon(pic,color,size));w.setIconSize(QSize(size,size))
    if slot is not None:w.clicked.connect(slot)
    return w


def edit(hint=''):
    w=QLineEdit()
    w.setPlaceholderText(hint)
    w.setMinimumWidth(45)
    w.setSizePolicy(GROW,FIT)
    return w


def combo(searchable=False):
    w=BoundedCombo(searchable)
    w.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    w.setMinimumWidth(75)
    w.setSizePolicy(GROW,FIT)
    w.setCursor(HAND)
    return w


def box(w=None,h=False,m=0,s=0):
    l=(QHBoxLayout if h else QVBoxLayout)(w) if w else (QHBoxLayout if h else QVBoxLayout)()
    l.setContentsMargins(*((m,)*4 if isinstance(m,int) else m))
    l.setSpacing(s)
    return l


def frame(name='card',h=False,m=0,s=0):
    w=QFrame();w.setObjectName(name)
    return w,box(w,h,m,s)


def rule():
    w=QFrame();w.setObjectName('rule');w.setFixedHeight(1)
    return w


def field(title,widget):
    host=QWidget()
    c=box(host,s=6)
    text=label(title,'label')
    text.setBuddy(widget)
    widget.setAccessibleName(title)
    c.addWidget(text);c.addWidget(widget)
    host.caption=text
    host.setSizePolicy(GROW,FIT)
    return host


def scroll():
    scroll=QScrollArea()
    scroll.setObjectName('scroll')
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    wrap=QWidget()
    wrap.setObjectName('stream')
    contents=box(wrap,m=(32,0,32,22),s=15)
    contents.setAlignment(TOP)
    scroll.setWidget(wrap)
    return scroll,contents


class ElideLabel(QLabel):
    def __init__(self,value='',look='body'):
        super().__init__()
        self.setProperty('look',look)
        self.setTextFormat(PLAIN)
        self.raw=value
        self.setMinimumWidth(30)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,FIT)
        self.display(value)
    def display(self,value):
        self.raw=str(value)
        self.setToolTip(self.raw)
        self.setText(self.fontMetrics().elidedText(self.raw,Qt.TextElideMode.ElideMiddle,max(self.width()-6,20)))
    def resizeEvent(self,e):
        super().resizeEvent(e)
        self.display(self.raw)


class Side(QWidget):
    def paintEvent(self,event):
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        grad=QLinearGradient(0,0,170,self.height())
        grad.setColorAt(0,QColor('#112F37'));grad.setColorAt(1,QColor('#102E32'))
        painter.fillRect(self.rect(),grad)
        # Fine topographic lines echo the stack in the app mark.
        h=self.height()
        for i in range(22):
            path=QPainterPath(QPointF(-40,h-195+i*6))
            path.cubicTo(92,h-298+i*8,108,h-90+i*2,250,h-214+i*6)
            painter.setPen(QPen(QColor(79,203,174,42 if i%5 else 62),1))
            painter.drawPath(path)
        painter.end()


class Dialog(QDialog):
    def __init__(self,parent,title,width=520):
        super().__init__(parent)
        self.setWindowTitle(title);self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint,False)
        screen=parent.screen().availableGeometry()
        self.setMaximumWidth(max(240,screen.width()-32))
        self.setMinimumWidth(min(width,self.maximumWidth(),max(420,parent.width()-50)))
        self.limit=max(240,min(parent.window().height()-12,screen.height()-65))
        self.tight=self.limit<540
        self.layout_box=box(self,m=(20,14,20,14) if self.tight else (25,21,25,23),s=10 if self.tight else 15)
    def scrolling_body(self,widget,reserve,maximum=500):
        # Leave both the heading and confirmation buttons in view, regardless
        # of how many options or long paths need to scroll in the body.
        area=QScrollArea(self)
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(widget)
        widget.ensurePolished()
        needed=widget.sizeHint().height()+6
        if widget.hasHeightForWidth():
            needed=max(needed,widget.heightForWidth(max(240,self.minimumWidth()-72))+8)
        available=max(94,self.limit-reserve+(14 if self.tight else 0))
        area.setFixedHeight(min(available,maximum,needed))
        self.layout_box.addWidget(area,1)
        self.body_panel=area
        return area
    def showEvent(self,event):
        super().showEvent(event)
        area=getattr(self,'body_panel',None)
        if area is not None and self.height()>self.limit:
            area.setFixedHeight(max(75,area.height()-(self.height()-self.limit)-3))
            self.layout_box.activate()
            self.resize(self.width(),self.limit)
    def bottom(self,yes='确定',no='取消'):
        row=box(h=True,s=10);row.addStretch()
        if no:
            back=button(no,'',slot=self.reject);back.setMinimumHeight(39);row.addWidget(back)
        accept=button(yes,'main',slot=self.accept);row.addWidget(accept)
        self.layout_box.addLayout(row)
        return accept


def notice(parent,title,message,error=False):
    d=Dialog(parent,title,490)
    row=box(h=True,s=10)
    row.addWidget(symbol('error' if error else 'info','#BC6221' if error else SEA,23))
    row.addWidget(label(title,'heading'),1)
    d.layout_box.addLayout(row)
    text=label(message,'body',True)
    text.setMaximumWidth(550)
    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    d.layout_box.addWidget(text)
    d.bottom('知道了',None)
    d.exec()


def size_text(n):
    size=float(n)
    for unit in ('B','KiB','MiB','GiB','TiB'):
        if size<1024:break
        size/=1024
    return f'{size:.1f} {unit}' if unit!='B' else f'{n} B'


def duration(n):
    n=max(0,int(n))
    if n>=3600:return f'{n//3600:02d}:{n//60%60:02d}:{n%60:02d}'
    return f'{n//60:02d}:{n%60:02d}'
