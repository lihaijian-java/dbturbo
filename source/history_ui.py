"""Filterable local task history with reversible cleanup."""
from datetime import datetime
from pathlib import Path
from threading import Thread
from PySide6.QtCore import Signal, QTimer
from PySide6.QtWidgets import QWidget, QProgressBar, QDialog, QPushButton
from art import SEA, icon
from form import NAMES
from ui_parts import (CENTER, GROW, FIT, frame, box, scroll, edit, combo, Dialog,
                      label, button, symbol, ElideLabel, flag)

_STATES = {'verified': ('已复核', 'badge'), 'paused': ('已暂停', 'amber'),
           'locked': ('不可读取', 'grey'), 'failed': ('需检查', 'amber'),
           'interrupted': ('待续跑', 'amber'), 'ready': ('待复核', 'grey')}
_ACTIONS = {'move': '移入回收站', 'clean': '清理已复核', 'restore': '恢复记录', 'purge': '永久删除'}


def _work(result, trashed, action, requests):
    # Never touch a widget from the worker, even if a window closes during a read.
    from task_store import change, records
    if action:
        try:
            result['changed'] = change(action, requests)
        except Exception:
            result['busy'] = True
    try:
        result['items'] = records(trashed)
    except Exception:
        result['error'] = True


class History(QWidget):
    chosen = Signal(object)
    create = Signal()
    writing = Signal(bool)
    removed = Signal(object)
    PAGE = 12

    def __init__(self):
        super().__init__()
        self.trashed = self.loading = self.reload = self.failed = False
        self.items = []
        self.shown = []
        self.page = 0
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.poll)
        root = box(self, s=10)
        self.tools = QWidget()
        top = box(self.tools, m=(32, 0, 32, 0), s=9)
        bar = box(h=True, s=8)
        self.search = edit('搜索文件、数据库或任务 ID')
        self.search.setAccessibleName('搜索任务记录')
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon('search'), self.search.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self.filter_items)
        bar.addWidget(self.search, 1)
        self.status = combo()
        self.status.setAccessibleName('按任务状态筛选')
        for name, key in [('全部状态', 'all'), ('待处理', 'unfinished'), ('已复核', 'verified'),
                          ('已暂停', 'paused'), ('需检查', 'failed'), ('待续跑', 'interrupted'),
                          ('待复核', 'ready'), ('不可读取', 'locked')]:
            self.status.addItem(name, key)
        self.status.currentIndexChanged.connect(self.filter_items)
        self.status.setMinimumWidth(136)
        bar.addWidget(self.status)
        self.reload_btn = button('刷新', 'soft', 'refresh', self.refresh)
        self.switch = button('回收站', 'alt', 'trash', self.switch_view)
        bar.addWidget(self.reload_btn)
        bar.addWidget(self.switch)
        top.addLayout(bar)
        row = box(h=True, s=8)
        self.count = ElideLabel('', 'muted')
        self.bulk = button('清理已复核', 'link', slot=self.cleanup)
        self.bulk.setEnabled(False)
        row.addWidget(self.count, 1)
        row.addWidget(self.bulk)
        top.addLayout(row)
        self.feedback = label('', 'muted', True)
        self.feedback.hide()
        top.addWidget(self.feedback)
        root.addWidget(self.tools)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        root.addWidget(self.progress)
        self.area, self.body = scroll()
        root.addWidget(self.area, 1)
        self.pager = QWidget()
        row = box(self.pager, h=True, m=(32, 0, 32, 12), s=10)
        self.prev = button('上一页', 'soft', slot=lambda: self.turn(-1))
        self.next = button('下一页', 'soft', slot=lambda: self.turn(1))
        self.number = label('', 'muted')
        row.addStretch()
        for part in (self.prev, self.number, self.next):
            row.addWidget(part)
        self.pager.hide()
        root.addWidget(self.pager)

    def switch_view(self):
        if self.loading:
            return
        self.set_view(not self.trashed)
        self.refresh()

    def set_view(self, trashed):
        self.trashed = trashed
        flag(self.bulk, 'role', 'danger' if trashed else 'link')
        self.switch.setText('返回任务' if self.trashed else '回收站')
        self.switch.setIcon(icon('back' if self.trashed else 'trash', SEA, 16))
        self.items = []
        self.reset_filters()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.width()
        pad = 12 if width < 650 else 24 if width < 850 else 32
        self.tools.layout().setContentsMargins(pad, 0, pad, 0)
        self.body.setContentsMargins(pad, 0, pad, 14)
        self.pager.layout().setContentsMargins(pad, 0, pad, 12)
        self.search.setPlaceholderText('搜索任务' if width < 650 else '搜索文件、数据库或任务 ID')
        self.reload_btn.setText('' if width < 580 else '刷新')
        self.reload_btn.setAccessibleName('刷新任务')

    def reset_filters(self):
        self.search.clear()
        self.status.setCurrentIndex(0)
        self.filter_items()

    def refresh(self):
        if self.loading:
            self.reload = True
        else:
            self.run_action()

    def run_action(self, action='', entries=()):
        if self.loading:
            return
        self.loading = True
        self.action = action
        self.feedback.hide()
        self.tools.setEnabled(False)
        self.area.setEnabled(False)
        self.pager.setEnabled(False)
        self.progress.show()
        self.count.display('正在处理所选记录…' if action else '正在读取本机任务…')
        requests = [(i['id'], i['revision']) for i in entries]
        if action:
            self.writing.emit(True)
        self.result = {'total': len(requests)}
        self.worker = Thread(target=_work, args=(self.result, self.trashed, action, requests),
                             daemon=not action, name='DBTurbo-history')
        self.worker.start()
        self.timer.start()

    def poll(self):
        if self.worker.is_alive():
            return
        self.timer.stop()
        self.tools.setEnabled(True)
        self.area.setEnabled(True)
        self.pager.setEnabled(True)
        self.progress.hide()
        self.loading = False
        self.failed = 'items' not in self.result
        self.items = self.result.get('items', [])
        if self.action:
            changed = self.result.get('changed', [])
            if self.action in ('move', 'clean') and changed:
                self.removed.emit(changed)
            self.writing.emit(False)
            skipped = self.result['total'] - len(changed)
            what = {'move': '已移入回收站', 'clean': '已移入回收站',
                    'purge': '已永久删除', 'restore': '已恢复'}[self.action]
            text = f'{what} {len(changed)} 条记录。'
            if self.result.get('busy'):
                text = '任务目录忙或不可写，请在任务结束后刷新重试。'
            elif skipped:
                text += f'有 {skipped} 条未完成，请检查占用、记录变化或文件权限。'
            self.feedback.setText(text)
            flag(self.feedback, 'look', 'warning' if skipped else 'success')
            self.feedback.show()
        self.filter_items(keep_page=True)
        if self.reload:
            self.reload = False
            self.refresh()

    def filter_items(self, *_, keep_page=False):
        if self.loading:
            return
        query = self.search.text().strip().casefold()
        state = self.status.currentData()
        self.shown = []
        for item in self.items:
            phase = item['phase']
            if state not in ('all', phase) and not (state == 'unfinished' and phase != 'verified'):
                continue
            v = item['config']
            tokens = (item['id'], Path(v.get('backup', '')).name, v.get('database', ''),
                      NAMES.get(item['kind'], ''), _STATES.get(phase, ('',))[0])
            if not query or any(query in token.casefold() for token in tokens):
                self.shown.append(item)
        self.page = min(self.page, self.last_page()) if keep_page else 0
        self.render()

    def candidates(self):
        return [item for item in self.shown if item['revision'] and
                (self.trashed or (item['phase'] == 'verified' and item['complete']))]

    def last_page(self):
        return max(0, (len(self.shown)-1) // self.PAGE)

    def turn(self, delta):
        self.page = min(max(0, self.page+delta), self.last_page())
        self.render()

    def render(self):
        while self.body.count():
            widget = self.body.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        n = len(self.shown)
        prefix = '回收站' if self.trashed else '本机任务'
        hint = '可恢复记录，永久删除后无法续跑' if self.trashed else '续跑和复核需要原备份'
        total = len(self.items)
        amount = f'{n:,} 条' if n == total else f'{n:,} / {total:,} 条'
        self.count.display(f'{prefix}  {amount}    ·    {hint}')
        count = len(self.candidates())
        name = '永久删除筛选结果' if self.trashed else '清理已复核'
        self.bulk.setText(name + (f' ({count:,})' if count else ''))
        self.bulk.setEnabled(bool(count))
        self.bulk.setToolTip('仅处理当前筛选结果中的可用记录，包含其他分页。')
        self.pager.setVisible(n > self.PAGE)
        self.number.setText(f'{self.page + 1} / {self.last_page() + 1}')
        self.next.setEnabled(self.page < self.last_page())
        self.prev.setEnabled(self.page > 0)
        if not n:
            self.placeholder()
        start = self.page * self.PAGE
        for item in self.shown[start:start+self.PAGE]:
            self.card(item)
        self.body.addStretch()
        self.area.verticalScrollBar().setValue(0)

    def placeholder(self):
        card, layout = frame('card', m=(22, 36, 22, 36), s=12)
        layout.setAlignment(CENTER)
        layout.addWidget(symbol('trash' if self.trashed else 'past', SEA, 36), 0, CENTER)
        if self.failed:
            title, desc = '暂时无法读取任务', '请检查本机账户和加密存储权限。'
            slot, name = self.refresh, '重新加载'
        elif self.items:
            title, desc = '未找到匹配的记录', '可按数据库类型、文件名、库名或任务 ID 搜索。'
            slot, name = self.reset_filters, '清除筛选'
        elif self.trashed:
            title, desc = '回收站为空', '移入回收站的任务可以恢复，原备份和数据库不受影响。'
            slot, name = self.switch_view, '返回任务'
        else:
            title, desc = '暂无还原任务', '开始写入后会在本机创建断点。仅预检不会生成记录。'
            slot, name = self.create.emit, '新建还原'
        layout.addWidget(label(title, 'heading'), 0, CENTER)
        layout.addWidget(label(desc, 'muted', True), 0, CENTER)
        layout.addWidget(button(name, 'alt', slot=slot), 0, CENTER)
        self.body.addWidget(card)

    def card(self, item):
        card, layout = frame('card', m=(16, 13, 16, 13), s=9)
        card.setSizePolicy(GROW, FIT)
        v, status = item['config'], item['phase']
        title, look = _STATES.get(status, ('待检查', 'grey'))
        row = box(h=True, s=8)
        row.addWidget(symbol('db', SEA, 19))
        row.addWidget(ElideLabel(NAMES.get(item['kind'], '加密记录'), 'heading'), 1)
        row.addWidget(label(title, look))
        if item['stamp']:
            row.addWidget(label(datetime.fromtimestamp(item['stamp']).strftime('%Y-%m-%d  %H:%M'), 'muted'))
        layout.addLayout(row)
        info = box(h=True, s=8)
        desc = box(s=6)
        backup = Path(v.get('backup', '')).name
        target = Path(v.get('database', '')).name if item['kind'] == 'sqlite' else v.get('database', '')
        caption = (backup+'    →    '+target) if backup else '连接与文件信息未保存'
        if status == 'locked':
            caption = '无法验证此记录，已保留原文件。'
        desc.addWidget(ElideLabel(caption, 'body'))
        desc.addWidget(ElideLabel(f"{item['tables']:,} 个对象    ·    {item['rows']:,} 行    ·    {item['id'][:8]}", 'muted'))
        info.addLayout(desc, 1)
        if status != 'locked':
            action = 'purge' if self.trashed else 'move'
            remove = button('永久删除' if self.trashed else '移除', 'danger' if self.trashed else 'link', slot=lambda: self.confirm(action, [item]))
            remove.setAccessibleName(_ACTIONS[action]+' '+item['id'][:8])
            info.addWidget(remove)
            if self.trashed:
                go = button('恢复', 'alt', 'back', lambda: self.confirm('restore', [item]))
            else:
                go = button('复核任务' if item['complete'] else '继续任务', 'alt',
                            'refresh' if item['complete'] else 'play', lambda: self.chosen.emit(item))
            info.addWidget(go)
        layout.addLayout(info)
        self.body.addWidget(card)

    def cleanup(self):
        self.confirm('purge' if self.trashed else 'clean', self.candidates())

    def confirm(self, action, entries):
        if self.loading or not entries:
            return
        name = _ACTIONS[action]
        d = Dialog(self, name, 480)
        d.layout_box.addWidget(label(name, 'heading'))
        n = len(entries)
        subject = f"任务 {entries[0]['id'][:8]}" if n == 1 else f'当前筛选结果中的 {n} 条记录（含其他页）'
        if action == 'purge':
            detail = '本机断点和任务设置将永久删除，无法恢复或继续这些任务。'
        elif action == 'restore':
            detail = '记录会回到任务列表，恢复后仍需核对原备份和连接。'
        else:
            detail = '记录和断点将移入回收站，恢复记录后可以继续使用。'
            if action == 'clean':
                detail = '只清理已复核任务。' + detail
        d.layout_box.addWidget(label(subject+'。'+detail, 'body', True))
        d.layout_box.addWidget(label('不会修改数据库、原备份或导出文件。', 'muted', True))
        ok = d.bottom(name)
        if action == 'purge':
            flag(ok, 'role', 'delete')
        for b in d.findChildren(QPushButton):
            if b != ok:
                b.setDefault(True)
                b.setFocus()
        accepted = d.exec() == QDialog.DialogCode.Accepted
        d.deleteLater()
        if accepted:
            self.run_action(action, entries)
