"""Progress for the current pass and a bounded, local-only table review."""
from time import monotonic

from PySide6.QtCore import Qt, QTimer, QAbstractTableModel, QModelIndex
from PySide6.QtWidgets import QFrame, QTableView, QAbstractItemView, QHeaderView, QProgressBar

from ui_parts import (ElideLabel, Dialog, box, combo, duration, edit, label, size_text,
                      FIT, GROW, RIGHT, VC)


TITLES = {
    'index_load':'读取分析结果', 'index_save':'保存分析结果', 'index_hit':'已复用分析结果',
    'identify':'检查备份格式', 'unpack':'解压备份', 'scan':'解析 SQL', 'fingerprint':'核对文件指纹',
    'connect':'连接目标库', 'catalog':'读取表清单', 'sessions':'检查活跃会话', 'structure':'核对表结构',
    'objects':'核对目标表', 'kept':'核对保留表', 'checkpoint':'核对断点', 'connecting':'连接源库',
    'reading':'导出表数据', 'ddl':'导出表结构', 'checking':'回读 SQL', 'compress':'压缩备份',
    'check_zip':'回读压缩包', 'publishing':'保存备份', 'driver':'检查驱动', 'install':'下载并核对驱动',
}
TABLE_STAGES = {'objects','structure','kept','checkpoint','reading','ddl'}
ACTION = {'new':'新建表','keep':'保留','replace':'重建并留存原表','append':'写入已有空表'}


def describe_stage(event):
    stage = event.get('activity') or event.get('stage','')
    title = TITLES.get(stage,'正在准备')
    done, total = event.get('units',0), event.get('total_units',0)
    if stage in ('reading','ddl'):
        done, total = event.get('objects',0), event.get('tables',0)
    if stage in TABLE_STAGES:
        text = f'已完成 {done:,} / {total:,} 张表' if total else '等待读取表清单'
        if stage == 'reading':
            text += f"    ·    {event.get('rows',0):,} 行    ·    {size_text(event.get('bytes',0))}"
    elif total:
        text = f'{size_text(done)} / {size_text(total)}'
    elif stage=='unpack':
        text = f'已展开 {size_text(done)}'
    else:
        text = {
            'index_load':'文件指纹已核对，正在读取本机临时索引','index_save':'正在加密本次分析结果，关闭窗口后清理',
            'identify':'核对文件头和可用空间','driver':'等待驱动响应','install':'等待组件并核对摘要',
            'connect':'等待目标库响应','connecting':'等待源库响应','publishing':'正在写入最终文件'
        }.get(stage,'等待数据库响应')
    return title, text, done, total


def ratio(bar, fraction, processed, total, tooltip):
    # Keep the fill and label in sync. Large files can exceed Qt's int range.
    if total:
        processed = max(0,min(processed,total))
        ticks = 1000 if processed==total else min(999,(processed*1000+total//2)//total)
        if bar.maximum()!=1000:
            bar.setRange(0,1000)
        bar.setValue(ticks)
        pct = '<0.1%' if 0<processed*1000<total else '100%' if ticks==1000 else f'{ticks/10:.1f}%'
    else:
        if bar.maximum()!=0:
            bar.setRange(0,0)
        pct = ''
    fraction.setText(pct)
    bar.setToolTip(tooltip)
    fraction.setToolTip(tooltip)
    bar.setAccessibleDescription(tooltip)


class TransferStrip(QFrame):
    """Keep stage, real counters, and a local clock visible even if the form scrolls."""
    def __init__(self):
        super().__init__()
        self.setObjectName('foot')
        self.setSizePolicy(GROW,FIT)
        panel = box(self,m=(32,11,32,12),s=8)
        head = box(h=True,s=12)
        self.title = label('','strong')
        self.details = ElideLabel('','muted')
        self.percent = label('','success')
        self.elapsed = label('','mono')
        self.elapsed.setToolTip('本次操作已用时间')
        head.addWidget(self.title)
        head.addWidget(self.details,1)
        head.addWidget(self.percent)
        head.addWidget(self.elapsed)
        panel.addLayout(head)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        panel.addWidget(self.bar)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.hide()

    def tick(self):
        self.elapsed.setText(duration(monotonic()-self.started))

    def start(self,stage):
        self.started = monotonic()
        self.tick()
        self.timer.start()
        self.update_stage({'stage':stage})
        self.show()

    def update_stage(self,event):
        title, detail, done, total = describe_stage(event)
        self.title.setText(title)
        self.details.display(detail)
        self.bar.setAccessibleName(title)
        if event.get('stage') in ('reading','ddl') and done==0:
            total = 0
        ratio(self.bar,self.percent,done,total,detail)

    def finish(self):
        self.timer.stop()
        self.hide()


class TablePlan(QAbstractTableModel):
    def __init__(self,entries,parent):
        super().__init__(parent)
        self.entries = [(name,rows,key,name.casefold()) for name,rows,key in entries]
        self.shown = self.entries[:]
        self.order = 1
        self.desc = True

    def rowCount(self,parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.shown)

    def columnCount(self,parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self,section,orientation,role):
        if role==Qt.ItemDataRole.DisplayRole and orientation==Qt.Orientation.Horizontal:
            return ('表名','备份行数','计划操作')[section]

    def data(self,index,role):
        if not index.isValid():return
        name,rows,key,_ = self.shown[index.row()]
        column = index.column()
        if role==Qt.ItemDataRole.ToolTipRole and column==0:
            return name
        if role==Qt.ItemDataRole.TextAlignmentRole and column:
            return (RIGHT | VC) if column==1 else Qt.AlignmentFlag.AlignCenter
        if role==Qt.ItemDataRole.DisplayRole:
            return (name,f'{rows:,}',ACTION[key])[column]

    def arrange(self):
        col = 3 if self.order==0 else self.order
        self.shown.sort(key=lambda entry:entry[col],reverse=self.desc)

    def sort(self,column,order):
        if not 0<=column<3:return
        self.beginResetModel()
        self.order = column
        self.desc = order==Qt.SortOrder.DescendingOrder
        self.arrange()
        self.endResetModel()

    def filter(self,term,action):
        term = term.casefold().strip()
        self.beginResetModel()
        self.shown = [entry for entry in self.entries if term in entry[3] and (not action or entry[2]==action)]
        self.arrange()
        self.endResetModel()


class Review(Dialog):
    def __init__(self,parent,entries,total):
        super().__init__(parent, '还原清单', 710)
        panel = self.layout_box
        controls = box(h=True,s=10)
        self.find = edit('搜索表名')
        self.find.setClearButtonEnabled(True)
        self.find.setAccessibleName('搜索表名')
        controls.addWidget(self.find,1)
        self.mode = combo()
        self.mode.setAccessibleName('按计划操作筛选')
        self.mode.addItem('全部操作','')
        used = {entry[2] for entry in entries}
        for key,text in ACTION.items():
            if key in used:self.mode.addItem(text,key)
        text_width = max(self.mode.fontMetrics().horizontalAdvance(s) for s in ACTION.values())
        self.mode.setMinimumWidth(max(174,text_width+63))
        controls.addWidget(self.mode)
        panel.addLayout(controls)
        self.summary = label('','muted',True)
        panel.addWidget(self.summary)
        self.model = TablePlan(entries,self)
        self.table = QTableView()
        self.table.setAccessibleName('备份表和计划操作')
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet('QTableView{border:1px solid #DFE9E8;background:white;alternate-background-color:#F6F9F9;'
                                 'selection-background-color:#DDFAF2;selection-color:#16564F;}'
                                 'QTableView::item{padding:0 11px;}')
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setColumnWidth(1,125)
        self.table.setColumnWidth(2,148)
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.table.sortByColumn(1,Qt.SortOrder.DescendingOrder)
        self.table.setSortingEnabled(True)
        self.table.setFixedHeight(min(400,max(206,46+len(entries)*32),max(72,self.limit-237)))
        panel.addWidget(self.table)
        note = '仅供核对，筛选不会更改还原范围。'
        if total>len(entries):note = f'仅列出前 {len(entries):,} 张表。'+note
        panel.addWidget(label(note,'small',True))
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.refine)
        self.find.textChanged.connect(lambda text:self.debounce.start(120))
        self.mode.currentIndexChanged.connect(self.refine)
        self.bottom('关闭',None)
        self.refine()

    def refine(self,*_):
        self.model.filter(self.find.text(),self.mode.currentData())
        rows = sum(entry[1] for entry in self.model.shown)
        self.summary.setText(f'当前显示 {len(self.model.shown):,} / {len(self.model.entries):,} 张表    ·    {rows:,} 行')


def show_review(parent,entries,total):
    dialog = Review(parent,entries,total)
    dialog.exec()
    dialog.deleteLater()
