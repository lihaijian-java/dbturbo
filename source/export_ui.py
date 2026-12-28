"""Export UI. Connection state is separate from the restore destination."""
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, Signal, QAbstractListModel, QModelIndex
from PySide6.QtWidgets import QDialog, QFileDialog, QListView, QWidget

from art import SEA
from exporter import DATA_ONLY, selection_packet
from form import RestoreForm
from ui_parts import (Dialog, ElideLabel, FIT, GROW, box, button, combo, edit, field, frame,
                      duration, label, size_text, symbol)

CHECK = Qt.CheckState.Checked
CLEAR = Qt.CheckState.Unchecked
FORMATS = [('SQL 脚本', '.sql'), ('Gzip 压缩', '.sql.gz'), ('ZIP 压缩', '.zip')]


class TableChoices(QAbstractListModel):
    """One view, no per-table widgets. Hidden selections survive filtering."""
    def __init__(self, names, selected, parent):
        super().__init__(parent)
        self.names = names
        self.folded = [s.casefold() for s in names]
        self.chosen = set(names)
        if selected is not None:
            self.chosen.intersection_update(selected)
        self.visible = names

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.visible)

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsUserCheckable

    def data(self, index, role):
        if not index.isValid():
            return None
        name = self.visible[index.row()]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return name
        if role == Qt.ItemDataRole.CheckStateRole:
            return CHECK if name in self.chosen else CLEAR

    def setData(self, index, value, role):
        if not index.isValid() or role != Qt.ItemDataRole.CheckStateRole:
            return False
        name = self.visible[index.row()]
        if value in (CHECK, CHECK.value):
            self.chosen.add(name)
        else:
            self.chosen.discard(name)
        self.dataChanged.emit(index, index, [role])
        return True

    def filter(self, text):
        term = text.strip().casefold()
        self.beginResetModel()
        self.visible = [s for s,key in zip(self.names,self.folded) if term in key] if term else self.names
        self.endResetModel()

    def toggle(self, checked):
        if not self.visible:
            return
        if checked is None:
            self.chosen.symmetric_difference_update(self.visible)
        elif checked:
            self.chosen.update(self.visible)
        else:
            self.chosen.difference_update(self.visible)
        self.dataChanged.emit(self.index(0),self.index(len(self.visible)-1),[Qt.ItemDataRole.CheckStateRole])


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
        row.addWidget(button('反选','link',slot=lambda:self.toggle(None)))
        self.layout_box.addLayout(row)
        self.items = QListView()
        self.items.setAccessibleName('导出表清单')
        self.items.setUniformItemSizes(True)
        self.items.setStyleSheet('QListView{background:white;color:#183739;border:1px solid #DAE5E3;'
                                 'border-radius:8px;padding:4px;} QListView::item{padding:6px;}'
                                 'QListView::item:selected{background:#D9F3ED;color:#006B5E;}')
        self.items.setFixedHeight(min(344, max(76, self.limit-240)))
        self.layout_box.addWidget(self.items)
        self.model = TableChoices(names, selected, self)
        self.items.setModel(self.model)
        self.yes = self.bottom('应用选择')
        self.model.dataChanged.connect(self.update_count)
        self.find.textChanged.connect(self.filter)
        self.update_count()

    def filter(self, text):
        self.model.filter(text)
        self.update_count()

    def toggle(self, checked):
        self.model.toggle(checked)

    def selected(self):
        return [s for s in self.model.names if s in self.model.chosen]

    def update_count(self, *_):
        n = len(self.model.chosen)
        self.count.setText(f'已选 {n:,} / {len(self.model.names):,} 张表')
        self.count.setToolTip(f'当前可见 {len(self.model.visible):,} 张表，筛选会保留隐藏项选择。')
        self.yes.setEnabled(n>0)


class ExportForm(RestoreForm):
    request = Signal(str)
    restore = Signal(object)
    cancel = Signal()

    def __init__(self):
        super().__init__(exporting=True)
        self.selection = self.selection_request = None
        self.selection_source = None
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
        self.scope.activated.connect(self.scope_activated)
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
        self.meter = self.transfer.bar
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
        self.reset_scope(pending=self.scope.currentIndex()==1)
        content=self.content.currentData()
        self.content.clear()
        self.content.addItem('表结构和数据',False)
        # Keep the data-only index stable when available.
        if self.key() in DATA_ONLY:
            self.content.addItem('仅数据',True)
        self.content.addItem('仅表结构','ddl')
        if content is not None and self.content.findData(content)>=0:
            self.content.setCurrentIndex(self.content.findData(content))
        self.alias.clear()
        self.alias_row.setVisible(self.key()=='informix' and not self.by_url.isChecked())
        self.update_hint()
        self.initial()

    def switch_input(self,active):
        super().switch_input(active)
        if hasattr(self,'alias_row'):
            self.alias_row.setVisible(self.key()=='informix' and not active)
            self.check_selection()

    def reset_scope(self,pending=False):
        self.selection = self.selection_request = self.selection_source = None
        self.scope.blockSignals(True)
        self.scope.setCurrentIndex(1 if pending else 0)
        self.scope.setItemText(1, '请重新选择表…' if pending else '选择指定表…')
        self.scope.blockSignals(False)
        self.scope.setToolTip('源连接已修改，请重新选择表。' if pending else '默认导出当前账号可见的全部普通表。')
        self.pick_tables.setText('重新选择表' if pending else '选择表')
        self.invalidate()

    def source_identity(self):
        values=self.values()
        return tuple(values.get(k) for k in ('engine','host','port','database','schema','user','server'))

    def needs_selection(self):
        return self.scope.currentIndex()==1 and (
            not self.selection or self.selection_source!=self.source_identity())

    def check_selection(self):
        if self.needs_selection():
            self.reset_scope(pending=True)
        else:self.invalidate()

    def invalidate(self,*_):
        self.result = None
        self.use_file.hide()
        self.initial()

    def target_changed(self,field_name):
        super().target_changed(field_name)
        if not self.freeze and hasattr(self,'scope'):
            self.check_selection()

    def values(self):
        values = super().values()
        if self.key()=='informix' and not self.by_url.isChecked():
            values['server'] = self.alias.text().strip()
        return values

    def scope_changed(self,*_):
        if self.scope.currentIndex()==0:
            self.reset_scope()
        elif not self.selection:
            self.reset_scope(pending=True)

    def scope_activated(self,index):
        if index==1:self.request.emit('tables')

    def select(self,names):
        d = TableDialog(self,names,self.selection)
        if d.exec()==QDialog.DialogCode.Accepted:
            self.selection = d.selected()
            self.selection_request = selection_packet(names, self.selection)
            self.selection_source = self.source_identity()
            self.pick_tables.setText('调整选择')
            self.scope.setItemText(1,f'已选 {len(self.selection):,} 张表')
            self.scope.setCurrentIndex(1)
            self.scope.setToolTip('\n'.join(self.selection[:12])+('…' if len(self.selection)>12 else ''))
            self.invalidate()
        d.deleteLater()

    def update_hint(self,*_):
        if self.content.currentData()=='ddl':
            text = '仅导出受支持的表结构、主键和普通索引，不读取表数据。'
        elif self.content.currentData() is True:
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
        return dict(file=self.path.text().strip(),tables=self.selection_request,
                    data_only=self.content.currentData() is True,structure_only=self.content.currentData()=='ddl')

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

    def begin(self):
        self.invalidate()
        self.clear_secret()
        self.in_export = True
        self.start_button.setText('取消导出')
        self.start_button.setEnabled(True)
        self.transfer.start('connecting')
        self.state('正在连接源库…','muted','timer')

    def progress(self,event):
        if not self.start_button.isEnabled():
            return
        self.transfer.update_stage(event)
        stage=event['stage']
        if stage=='reading':
            current=event.get('current_rows',0)
            self.state(f"本表已读取 {current:,} 行    ·    平均 {event['rows_per_second']:,} 行/秒",'muted','timer')
        elif stage=='publishing':
            self.start_button.setEnabled(False)
            self.state('校验通过，正在保存文件。','muted','timer')
        else:
            hint={'connecting':'正在连接源库。','catalog':'正在核对读取范围。','ddl':'仅读取表结构。'}
            self.state(hint.get(stage,f"已读取 {event.get('rows',0):,} 行，完成校验后保存。"),'muted','timer')

    def completed(self,event):
        self.result = dict(engine=self.key(), backup=self.path.text().strip(),data_only=self.content.currentData() is True)
        self.state(f"已导出 {event['tables']:,} 张表   ·   {event['rows']:,} 行   ·   "
                   f"{size_text(event['bytes'])}   ·   {duration(event['elapsed'])}",'success','ok')
        self.use_file.show()
        self.use_file.setToolTip('创建独立的还原任务，只带入文件和数据库类型。')

    def to_restore(self):
        if self.result:
            self.restore.emit(dict(self.result))
