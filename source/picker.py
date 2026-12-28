"""Bounded, searchable Qt pickers with an explicit commit and full-row scrolling."""
from PySide6.QtCore import Qt,QEvent,QSize,QRect,QPoint,QTimer
from PySide6.QtGui import QColor,QFontMetrics,QPen
from PySide6.QtWidgets import (QComboBox,QApplication,QFrame,QLabel,QLineEdit,QListWidget,
    QListWidgetItem,QStyledItemDelegate,QAbstractItemView,QStyle,QVBoxLayout,QHBoxLayout,QWidget)
from art import SEA,icon,glyph

ROLE=Qt.ItemDataRole.UserRole
KEY=Qt.Key
ALIGN=Qt.AlignmentFlag.AlignVCenter|Qt.AlignmentFlag.AlignLeft
DOWN=QAbstractItemView.ScrollHint.EnsureVisible
NO_SCROLL=Qt.ScrollBarPolicy.ScrollBarAlwaysOff
HAND=Qt.CursorShape.PointingHandCursor
TEXT='#18393F'
BG='#E0F4EF'

def normalized(value):
    return ''.join(c for c in str(value).casefold() if c.isalnum())

def matches(query,*values):
    words=[normalized(token) for token in query.split() if normalized(token)]
    if not words:return True
    terms=[normalized(v) for v in values if v]
    return all(any(word in term for term in terms) for word in words)

def popup_rect(anchor,bounds,items,wanted,row,top,limit=8):
    """All measurements are logical Qt pixels, including on mixed-DPI monitors."""
    gap=5
    cap=max(1,min(8,limit,items))
    extra=top+12
    above=anchor.top()-bounds.top()-gap
    below=bounds.bottom()-anchor.bottom()-gap
    ideal=extra+cap*row
    # Keep the field and first result stable when there is adequate space below.
    up=below<ideal and above>below and (below<extra+min(cap,4)*row or above>=ideal)
    available=above if up else below
    rows=max(1,min(cap,(available-extra)//row))
    width=min(wanted,bounds.width())
    height=extra+row*rows
    x=min(max(bounds.left(),anchor.left()),bounds.right()-width+1)
    y=anchor.top()-height-gap if up else anchor.bottom()+1+gap
    y=min(max(bounds.top(),y),bounds.bottom()-height+1)
    return QRect(x,y,width,height),rows

class Row(QStyledItemDelegate):
    def __init__(self,picker):
        super().__init__(picker.list)
        self.picker=picker
        self.tick=glyph('check',SEA,17)
    def sizeHint(self,option,index):
        return QSize(140,self.picker.row)
    def paint(self,painter,option,index):
        p=self.picker
        original=index.data(ROLE)
        selected=original==p.owner.currentIndex()
        focus=bool(option.state & QStyle.StateFlag.State_Selected)
        hover=bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect=option.rect.adjusted(1,1,-2,-1)
        painter.save()
        try:
            painter.setRenderHint(painter.RenderHint.Antialiasing)
            if selected or focus or hover:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(BG if selected else '#EDF5F4' if focus else '#F3F8F7'))
                painter.drawRoundedRect(rect,6,6)
            font=option.font
            font.setPixelSize(14)
            font.setWeight(font.Weight.DemiBold if selected else font.Weight.Normal)
            painter.setFont(font)
            if selected:painter.drawPixmap(rect.left()+9,rect.center().y()-8,self.tick)
            textRect=rect.adjusted(32,0,-10,0)
            text=QFontMetrics(font).elidedText(index.data(),Qt.TextElideMode.ElideRight,textRect.width())
            painter.setPen(QColor('#075F54' if selected else TEXT))
            painter.drawText(textRect,ALIGN,text)
        finally:painter.restore()

class Picker(QFrame):
    def __init__(self,owner):
        super().__init__(owner,Qt.WindowType.Popup|Qt.WindowType.FramelessWindowHint)
        self.owner=owner
        self.setObjectName('choices')
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setAccessibleName((owner.accessibleName() or '选项')+'列表')
        self.row=36
        self.header=48 if owner.searchable else 0
        self.rows=0
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0)
        panel=QFrame(self);panel.setObjectName('choiceSurface')
        outer.addWidget(panel)
        body=QVBoxLayout(panel);body.setContentsMargins(5,5,5,5);body.setSpacing(0)
        self.searchBar=QWidget(panel)
        self.searchBar.setFixedHeight(48)
        search=QHBoxLayout(self.searchBar)
        search.setContentsMargins(4,4,9,8);search.setSpacing(10)
        self.input=QLineEdit(self.searchBar)
        self.input.setObjectName('choiceSearch')
        self.input.setPlaceholderText('搜索数据库名称或缩写')
        self.input.setAccessibleName('搜索数据库')
        self.input.setMaxLength(100)
        self.input.setClearButtonEnabled(True)
        self.input.addAction(icon('search','#59817A',16),QLineEdit.ActionPosition.LeadingPosition)
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self.refresh)
        self.counter=QLabel('28 项')
        self.counter.setObjectName('choiceCounter')
        search.addWidget(self.input,1);search.addWidget(self.counter)
        self.searchBar.setVisible(owner.searchable)
        body.addWidget(self.searchBar)
        self.list=QListWidget(panel)
        self.list.setObjectName('choiceList')
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setItemDelegate(Row(self))
        self.list.setHorizontalScrollBarPolicy(NO_SCROLL)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.setUniformItemSizes(True)
        self.list.setSpacing(0)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setMouseTracking(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.viewport().setCursor(HAND)
        self.list.itemClicked.connect(self.choose)
        self.list.setAccessibleName(owner.accessibleName() or '选项')
        self.list.installEventFilter(self)
        body.addWidget(self.list,1)
        self.empty=QLabel('没有匹配项，请换个关键词',panel)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setObjectName('choiceEmpty')
        self.empty.hide()
        body.addWidget(self.empty,1)
        self.setStyleSheet('''
        QFrame#choiceSurface{background:#FFFFFF;border:1px solid #A9C6C1;border-radius:10px;}
        QLineEdit#choiceSearch{background:#F5F9F9;min-height:32px;max-height:34px;border:1px solid #C9DAD7;
                              border-radius:6px;padding:0 5px;font-size:13px;}
        QLineEdit#choiceSearch:focus{background:white;border-color:#15907F;}
        QLabel#choiceCounter,QLabel#choiceEmpty {font-size:12px;color:#516E72;background:transparent;}
        QLabel#choiceEmpty{font-size:13px;}
        QListWidget#choiceList{border:0;margin:0;padding:0;outline:none;background:white;}
        QListWidget#choiceList::item{border:0;margin:0;padding:0;min-height:0;}
        QScrollBar:vertical{background:#F0F5F4;width:10px;margin:1px 0;border-radius:5px;}
        QScrollBar::handle:vertical{background:#91B3AC;min-height:26px;border-radius:5px;}
        QScrollBar::handle:vertical:hover{background:#518A81;}
        ''')
    def refresh(self,*unused):
        field=self.owner
        q=self.input.text().strip()
        chosen=field.currentIndex()
        self.list.setUpdatesEnabled(False)
        self.list.clear()
        current=-1
        width=field.width()
        fm=field.fontMetrics()
        for i in range(field.count()):
            if field.itemData(i) in field.hidden_values:continue
            title=field.itemText(i)
            width=max(width,fm.horizontalAdvance(title)+(134 if field.searchable else 70))
            if not matches(q,title,field.itemData(i),field.aliases.get(i,'')):continue
            item=QListWidgetItem(title)
            item.setData(ROLE,i)
            if i==chosen:current=self.list.count()
            self.list.addItem(item)
        count=self.list.count()
        self.counter.setText(str(count)+' 项')
        self.list.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.list.setUpdatesEnabled(True)
        anchor=QRect(field.mapToGlobal(QPoint(0,0)),field.size())
        screen=QApplication.screenAt(anchor.center()) or field.screen() or QApplication.primaryScreen()
        monitor=screen.availableGeometry().adjusted(9,9,-9,-9)
        window=field.window()
        own=QRect(window.mapToGlobal(QPoint(0,0)),window.size()).adjusted(7,7,-7,-7)
        area=monitor.intersected(own)
        if area.width()<310 or area.height()<self.header+5*self.row or not area.contains(anchor.center()):
            area=monitor
        width=max(width,324 if field.searchable else 212)
        # Fix the search box at one screen location for the entire interaction.
        # When an upward list narrows, keep the panel above the field, so the
        # input (and the IME candidate window) never jumps under the pointer.
        bounds,self.rows=popup_rect(anchor,area,field.count() if field.searchable else count,width,self.row,self.header,field.maxVisibleItems())
        if bounds.top()>anchor.bottom():
            self.rows=min(self.rows,max(1,count))
            bounds.setHeight(self.header+12+self.row*self.rows)
        self.setGeometry(bounds)
        self.list.setFixedHeight(self.rows*self.row)
        self.empty.setFixedHeight(self.rows*self.row)
        self.setFixedSize(bounds.size())
        self.move(bounds.topLeft())
        if count:
            self.list.setCurrentRow(max(0,current))
            self.list.scrollToItem(self.list.currentItem(),QAbstractItemView.ScrollHint.PositionAtCenter)
        self.update()
    def open_list(self,seed=''):
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay,False)
        self.input.blockSignals(True)
        self.input.setText(seed if self.owner.searchable else '')
        self.input.blockSignals(False)
        self.refresh()
        self.show()
        self.raise_()
        (self.input if self.owner.searchable else self).setFocus(Qt.FocusReason.PopupFocusReason)
        self.owner.update()
        def align():
            if self.isVisible() and self.list.currentItem():
                self.list.scrollToItem(self.list.currentItem(),DOWN)
        QTimer.singleShot(0,self,align)
    def choose(self,item):
        if item is None or not self.isVisible():return
        value=item.data(ROLE)
        if value is None or not 0<=value<self.owner.count():return
        self.dismiss()
        self.owner.setCurrentIndex(value)
        self.owner.activated.emit(value)
        self.owner.textActivated.emit(self.owner.currentText())
    def dismiss(self):
        self.hide()
        self.owner.setFocus(Qt.FocusReason.PopupFocusReason)
    def hideEvent(self,event):
        super().hideEvent(event)
        self.owner.update()
    def mousePressEvent(self,event):
        if not self.rect().contains(event.position().toPoint()):
            if self.owner.rect().contains(self.owner.mapFromGlobal(event.globalPosition().toPoint())):
                self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay,True)
            self.hide()
            event.accept()
            return
        super().mousePressEvent(event)
    def navigate(self,event):
        k=event.key()
        if k==KEY.Key_Escape:
            self.dismiss()
        elif k in (KEY.Key_Enter,KEY.Key_Return) or (not self.owner.searchable and k==KEY.Key_Space):
            self.choose(self.list.currentItem())
        elif k in (KEY.Key_Backtab,KEY.Key_Tab):
            self.dismiss()
            self.owner.focusNextPrevChild(k==KEY.Key_Tab and not event.modifiers()&Qt.KeyboardModifier.ShiftModifier)
        elif k in (KEY.Key_Down,KEY.Key_Up,KEY.Key_PageDown,KEY.Key_PageUp,KEY.Key_Home,KEY.Key_End):
            if k in (KEY.Key_Home,KEY.Key_End) and self.input.text():return False
            moves={KEY.Key_Down:1,KEY.Key_Up:-1,KEY.Key_PageDown:self.rows,KEY.Key_PageUp:-self.rows,
                   KEY.Key_Home:-1000,KEY.Key_End:1000}
            if self.list.count():
                row=max(0,min(self.list.count()-1,self.list.currentRow()+moves[k]))
                self.list.setCurrentRow(row)
                self.list.scrollToItem(self.list.currentItem(),DOWN)
        else:return False
        event.accept()
        return True
    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.KeyPress and self.navigate(event):return True
        return super().eventFilter(obj,event)
    def keyPressEvent(self,event):
        if not self.navigate(event):super().keyPressEvent(event)

class BoundedCombo(QComboBox):
    def __init__(self,searchable=False):
        super().__init__()
        self.searchable=searchable
        self.aliases={}
        self.hidden_values=set()
        self.panel=None
        self.setMaxVisibleItems(8)
        self.setCursor(HAND)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    def open_choices(self,seed=''):
        if not self.isEnabled() or not self.count():return
        if self.panel is None:self.panel=Picker(self)
        if self.panel.isVisible():return
        self.panel.open_list(seed)
    def showPopup(self):
        self.open_choices()
    def hidePopup(self):
        if getattr(self,'panel',None) is not None:self.panel.hide()
    def hideEvent(self,event):
        self.hidePopup()
        super().hideEvent(event)
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            if self.panel is not None and self.panel.isVisible():self.hidePopup()
            else:self.showPopup()
            event.accept()
            return
        super().mousePressEvent(event)
    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:event.accept()
        else:super().mouseReleaseEvent(event)
    def wheelEvent(self,event):
        # Scrolling the form must never silently change a database or trust mode.
        event.ignore()
    def keyPressEvent(self,event):
        if event.key() in (KEY.Key_F4,KEY.Key_Enter,KEY.Key_Return,KEY.Key_Space,KEY.Key_Up,KEY.Key_Down,
                           KEY.Key_PageDown,KEY.Key_PageUp,KEY.Key_Home,KEY.Key_End):
            self.showPopup()
            event.accept()
            return
        if event.text() and event.text().isprintable() and not event.modifiers()&(
                Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.MetaModifier):
            if self.searchable:self.open_choices(event.text())
            event.accept()
            return
        super().keyPressEvent(event)
