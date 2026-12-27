"""Export UI. Connection state is separate from the restore destination."""
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QDialog, QFileDialog, QListWidget, QListWidgetItem, QProgressBar, QWidget

from art import SEA
from exporter import DATA_ONLY
from form import RestoreForm
from ui_parts import (Dialog, ElideLabel, FIT, GROW, box, button, combo, edit, field, frame,
                      duration, label, size_text, symbol)

CHECK = Qt.CheckState.Checked
CLEAR = Qt.CheckState.Unchecked
FORMATS = [('SQL 脚本', '.sql'), ('Gzip 压缩', '.sql.gz'), ('ZIP 压缩', '.zip')]


class TableDialog(Dialog):
    def __init__(self, parent, names, selected):
        super().__init__(parent, '选择导出表', 560)
        self.layout_box.addWidget(label('选择导出表','heading'))
        self.find = edit('搜索表名')
        self.find.setClearButtonEnabled(True)
        self.layout_box.addWidget(self.find)
        row = box(h=True,s=10)
        self.count = label('', 'muted')
        row.addWidget(self.count,1)
        row.addWidget(button('全选可见项','link',slot=lambda:self.toggle(True)))
        row.addWidget(button('取消可见项','link',slot=lambda:self.toggle(False)))
        self.layout_box.addLayout(row)
        self.items = QListWidget()
        self.items.setAccessibleName('导出表清单')
        self.items.setUniformItemSizes(True)
        self.items.setStyleSheet('QListWidget{background:white;color:#183739;border:1px solid #DAE5E3;'
                                 'border-radius:8px;padding:4px;} QListWidget::item{padding:6px;}'
                                 'QListWidget::item:selected{background:#D9F3ED;color:#006B5E;}')
        self.items.setFixedHeight(min(344, max(76, self.limit-240)))
        self.layout_box.addWidget(self.items)
        selected = set(names if selected is None else selected)
        self.entries = []
        for name in names:
            item = QListWidgetItem(name)
            item.setCheckState(CHECK if name in selected else CLEAR)
            self.items.addItem(item)
            self.entries.append(item)
        self.yes = self.bottom('应用选择')
        self.items.itemChanged.connect(self.update_count)
        self.find.textChanged.connect(self.filter)
        self.update_count()

    def filter(self, text):
        for item in self.entries:
            item.setHidden(text.casefold() not in item.text().casefold())

    def toggle(self, checked):
        self.items.blockSignals(True)
        for item in self.entries:
            if not item.isHidden():
                item.setCheckState(CHECK if checked else CLEAR)
        self.items.blockSignals(False)
        self.update_count()

    def selected(self):
        return [item.text() for item in self.entries if item.checkState()==CHECK]

    def update_count(self, *_):
        n = len(self.selected())
        self.count.setText(f'已选 {n:,} / {len(self.entries):,} 张表')
        self.yes.setEnabled(n>0)


class ExportForm(RestoreForm):
    request = Signal(str)
    restore = Signal(object)
    cancel = Signal()

    def __init__(self):
        super().__init__(exporting=True)
        self.selection = None
        self.result = None
        self.in_export = False
        self.drop.hide()
        self.bar.hide()
        self.remember.hide()
        self.action.connect(lambda _:self.request.emit('source_connect'))
        layout = self.area.widget().layout()
        self.alias = edit('Informix 服务别名')
        self.alias_row = field('服务别名',self.alias)
        self.card.layout().insertWidget(self.card.layout().indexOf(self.line),self.alias_row)
        self.alias.textEdited.connect(lambda _:self.target_changed('server'))
        self.output, panel = frame('card',m=(22,15,22,17),s=12)
        self.output.setSizePolicy(GROW,FIT)
        title = box(h=True,s=9)
        title.addWidget(symbol('folder', SEA, 21))
        title.addWidget(label('导出设置','heading'),1)
        title.addWidget(button('选择表','link','table',lambda:self.request.emit('tables')))
        self.pick_tables = title.itemAt(title.count()-1).widget()
        panel.addLayout(title)
        details = box(h=True,s=14)
        self.scope = combo()
        self.scope.addItem('全部普通表', 'all')
        self.scope.addItem('选择指定表…','selected')
        self.scope.currentIndexChanged.connect(self.scope_changed)
        self.content = combo()
        self.format = combo()
        for text,suffix in FORMATS:
            self.format.addItem(text+'  ('+suffix+')',suffix)
        for text,control in (('导出范围',self.scope),('导出内容',self.content),('文件格式',self.format)):
            details.addWidget(field(text,control),1)
        panel.addLayout(details)
        row = box(h=True,s=10)
        self.path = edit('选择保存位置，已有文件不会被覆盖')
        self.path.setAccessibleName('导出文件路径')
        self.path.setClearButtonEnabled(True)
        row.addWidget(self.path,1)
        row.addWidget(button('保存到…','alt','folder',self.choose_file))
        panel.addLayout(row)
        self.hint = label('','muted',True)
        panel.addWidget(self.hint)
        layout.insertWidget(layout.indexOf(self.card)+1,self.output)
        self.meter = QProgressBar()
        self.meter.setTextVisible(False)
        self.meter.hide()
        layout.insertWidget(layout.indexOf(self.output)+1,self.meter)
        self.primary.hide()
        self.secondary.hide()
        footer = self.footer.layout()
        self.use_file = button('转到还原','alt','new',self.to_restore)
        self.use_file.hide()
        footer.addWidget(self.use_file)
        self.start_button = button('开始导出','main','upload',self.do_export)
        footer.addWidget(self.start_button)
        self.content.currentIndexChanged.connect(self.update_hint)
        self.format.currentIndexChanged.connect(self.change_suffix)
        self.path.textChanged.connect(self.path_changed)
        self.dbtype.currentIndexChanged.connect(self.reset_options)
        self.reset_options()

    def initial(self):
        if hasattr(self,'output'):
            self.state('仅读取源表，导出完成后自动校验。')

    def reset_options(self,*_):
        self.reset_scope()
        self.content.clear()
        self.content.addItem('表结构和数据',False)
        if self.key() in DATA_ONLY:
            self.content.addItem('仅数据',True)
        self.alias.clear()
        self.alias_row.setVisible(self.key()=='informix' and not self.by_url.isChecked())
        self.update_hint()
        self.initial()

    def switch_input(self,active):
        super().switch_input(active)
        if hasattr(self,'alias_row'):
            self.alias_row.setVisible(self.key()=='informix' and not active)
            self.reset_scope()

    def reset_scope(self):
        self.selection = None
        self.scope.blockSignals(True)
        self.scope.setCurrentIndex(0)
        self.scope.setItemText(1, '选择指定表…')
        self.scope.blockSignals(False)
        self.scope.setToolTip('默认导出当前账号可见的全部普通表。')
        self.invalidate()

    def invalidate(self,*_):
        self.result = None
        self.use_file.hide()
        self.initial()

    def target_changed(self,field_name):
        super().target_changed(field_name)
        if not self.freeze and hasattr(self,'scope'):
            self.reset_scope()

    def values(self):
        values = super().values()
        if self.key()=='informix' and not self.by_url.isChecked():
            values['server'] = self.alias.text().strip()
        return values

    def scope_changed(self,*_):
        if self.scope.currentIndex()==0:
            self.reset_scope()
        elif self.selection is None:
            self.scope.blockSignals(True)
            self.scope.setCurrentIndex(0)
            self.scope.blockSignals(False)
            self.request.emit('tables')

    def select(self,names):
        d = TableDialog(self,names,self.selection)
        if d.exec()==QDialog.DialogCode.Accepted:
            self.selection = d.selected()
            self.scope.setItemText(1,f'已选 {len(self.selection):,} 张表')
            self.scope.setCurrentIndex(1)
            self.scope.setToolTip('\n'.join(self.selection[:12])+('…' if len(self.selection)>12 else ''))
            self.invalidate()
        d.deleteLater()

    def update_hint(self,*_):
        if self.content.currentData():
            text = '仅生成 INSERT，空表不写入文件。还原时需要结构匹配的空表。'
        else:
            text = '导出基础表、主键和普通索引，不包含视图、触发器或权限。'
        self.hint.setText(text+'  备份未加密，请妥善保存。')
        self.invalidate()

    def choose_file(self):
        suffix = self.format.currentData()
        default = self.path.text().strip() or datetime.now().strftime('backup-%Y%m%d-%H%M%S')+suffix
        name,_ = QFileDialog.getSaveFileName(self,'保存为新备份',default, '备份文件 (*'+suffix+')',
                                               options=QFileDialog.Option.DontConfirmOverwrite)
        if name:
            if not name.lower().endswith(suffix):
                name += suffix
            self.path.setText(name)

    def path_changed(self,text):
        for index,(_,suffix) in enumerate(FORMATS):
            if text.strip().lower().endswith(suffix):
                self.format.blockSignals(True)
                self.format.setCurrentIndex(index)
                self.format.blockSignals(False)
                break
        self.invalidate()

    def change_suffix(self,*_):
        text = self.path.text().strip()
        for _,suffix in FORMATS:
            if text.lower().endswith(suffix):
                self.path.setText(text[:-len(suffix)]+self.format.currentData())
                break
        self.invalidate()

    def settings(self):
        return dict(file=self.path.text().strip(),tables=self.selection,data_only=bool(self.content.currentData()))

    def do_export(self):
        if self.in_export:
            self.start_button.setEnabled(False)
            self.state('正在取消并清理临时文件…','muted','timer')
            self.cancel.emit()
        else:
            self.request.emit('export')

    def busy(self,active):
        super().busy(active)
        self.output.setEnabled(not active)
        self.use_file.setEnabled(not active)
        self.start_button.setEnabled(not active)
        if not active:
            self.in_export = False
            self.start_button.setText('开始导出')
            self.meter.hide()

    def begin(self):
        self.invalidate()
        self.clear_secret()
        self.in_export = True
        self.start_button.setText('取消导出')
        self.start_button.setEnabled(True)
        self.meter.setRange(0,0)
        self.meter.show()
        self.state('正在连接源库…','muted','timer')
        self.area.ensureWidgetVisible(self.meter)

    def progress(self,event):
        if not self.start_button.isEnabled():
            return
        if event['stage']=='reading':
            self.meter.setRange(0,max(1,event['tables']))
            self.meter.setValue(event['objects'])
            self.state(f"已完成 {event['objects']}/{event['tables']} 张表   ·   {event['rows']:,} 行   ·   "
                       f"{event['rows_per_second']:,} 行/秒   ·   {size_text(event['bytes'])}",'muted','timer')
        else:
            self.meter.setRange(0,0)
            status = {'connecting':'连接源库','checking':'核对 SQL 表名和行数',
                      'compress':'压缩备份','check_zip':'回读压缩包并校验内容'}[event['stage']]
            self.state(f"正在{status}…   ·   {event['rows']:,} 行   ·   {duration(event['elapsed'])}",'muted','timer')

    def completed(self,event):
        self.result = dict(engine=self.key(), backup=self.path.text().strip(),data_only=bool(self.content.currentData()))
        self.state(f"已导出 {event['tables']:,} 张表   ·   {event['rows']:,} 行   ·   "
                   f"{size_text(event['bytes'])}   ·   {duration(event['elapsed'])}",'success','ok')
        self.use_file.show()
        self.use_file.setToolTip('创建独立的还原任务，只带入文件和数据库类型。')

    def to_restore(self):
        if self.result:
            self.restore.emit(dict(self.result))
