"""Signed release discovery and explicit installation. No resident service."""
import json
import re
import time
from pathlib import Path
import subprocess
import threading

from PySide6.QtCore import QLockFile, QObject, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QCheckBox, QProgressBar
from art import SEA
from ui_parts import Dialog, box, label, symbol, button, size_text, frame, VC, flag
import runtime


ERRORS = {
    'network': '连接 GitHub 失败。请检查网络、HTTPS 代理和系统时间，稍后重试。',
    'limit': 'GitHub 暂时限制了访问频率。请稍后再试，或打开发布页查看。',
    'storage': '无法读写更新文件。请检查缓存目录权限和磁盘空间。',
    'location': '当前位置无法就地更新。请使用可写入的本机文件夹，或打开下载目录手动安装。',
    'signature': '缺少有效的发布签名。请在正式版本发布完成后重试。',
    'package': '更新包与签名清单不符，已停止安装。请核对缓存和发布版本。',
    'version': '版本信息已改变。请重新检查更新。',
    'release': '发布信息不完整或不符合要求。请稍后重试。',
    'missing': '没有找到对应的正式版本或下载文件。',
    'probe': '新版启动自检未通过，已保留当前版本。',
    'drivers': '可选驱动暂时无法保留。请核对驱动中心和本机驱动缓存后重试。',
    'helper': '无法完成更新检查。请检查客户端是否完整，或前往发布页获取完整版本。',
}


class UpdateWorker(QThread):
    changed = Signal(object)

    def __init__(self, action, target, parent):
        super().__init__(parent)
        self.action = action
        self.target = target
        self.proc = None
        self.stopped = threading.Event()
        self.result = dict(phase='error', code='helper')

    def cancel(self):
        if self.action == 'install':
            return
        self.stopped.set()
        proc = self.proc
        if proc is not None:
            try:
                proc.stdin.write(b'cancel\n')
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def abort_background(self):
        proc = self.proc
        if self.action in ('auto', 'cached') and proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except OSError:
                pass

    def run(self):
        helper = runtime.BASE / 'assets' / ('updater.exe' if runtime.WIN else 'updater')
        committed = False
        proc = None
        try:
            if helper.resolve() != helper or not helper.is_file():
                return
            args = [str(helper), self.action]
            if self.action not in ('check', 'auto'):
                args.extend((self.target['version'], self.target['sha']))
            if self.action == 'install':
                try:
                    from build_info import OPTIONAL_JARS
                    from driver_store import preserve_optional
                    if OPTIONAL_JARS:
                        self.changed.emit(dict(phase='drivers'))
                        preserve_optional(OPTIONAL_JARS)
                except Exception:
                    self.result = dict(phase='error', code='drivers')
                    return
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=not runtime.WIN,
                                    **runtime.child_flags())
            self.proc = proc
            if self.stopped.is_set():
                self.cancel()
            final = None
            while raw := proc.stdout.readline(32769):
                if len(raw) > 32768:
                    return
                event = json.loads(raw)
                phase = event['phase']
                if phase == 'ready' and self.action == 'install':
                    # No Qt-owned process may be left waiting for this application.
                    # The install helper retains the old file until the launcher exits.
                    proc.stdin.write(b'commit\n')
                    proc.stdin.flush()
                    committed = True
                    self.result = event
                    return
                if phase in ('available', 'downloaded', 'current', 'cancelled', 'error'):
                    final = event
                else:
                    self.changed.emit(event)
            rc = proc.wait(timeout=5)
            if final and (rc == 0 or final['phase'] == 'error'):
                self.result = final
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        finally:
            self.proc = None
            if proc is not None:
                for pipe in (proc.stdin, proc.stdout):
                    try:
                        pipe.close()
                    except OSError:
                        pass
                if not committed and proc.poll() is None:
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            if self.stopped.is_set():
                self.result = dict(phase='cancelled')


DAY = 24 * 60 * 60


def _state_path(name):
    root = runtime.private_home()
    path = root / name
    if not root.is_absolute() or path.resolve() != path or path.is_symlink():
        raise OSError('unsafe preferences')
    return path


def _state(name):
    p = _state_path(name)
    try:
        if not p.is_file():
            if p.exists():
                raise OSError('unexpected settings path')
            return {}
        with p.open('rb') as handle:
            raw = handle.read(2049)
        if len(raw) <= 2048:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
    except (ValueError, RecursionError):
        pass
    raise OSError('invalid settings')


def _save(name, state):
    from privacy import atomic
    atomic(_state_path(name), json.dumps(state, ensure_ascii=True).encode('ascii'))


def _hint(entry):
    # This is an untrusted cache lookup key, never a release or a path.
    v, h = entry.get('version'), entry.get('sha')
    if (isinstance(v, str) and isinstance(h, str) and re.fullmatch(r'[a-f0-9]{64}', h)
            and re.fullmatch(r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}', v)
            and tuple(map(int, v.split('.'))) > tuple(map(int, runtime.app_version().split('.')))):
        return dict(version=v, sha=h)
    return {}


class DailyUpdates(QObject):
    """Only the visible desktop client schedules work. No service or login item."""

    PREF = 'update-policy.json'
    STATE = 'update-status.json'
    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.poll)
        self.worker = self.lock = self.dialog = None
        self.active = self.stopping = self.deferred = False
        self.ready = {}
        self.progress = {}
        self.checked_hint = {}
        self.problem = ''
        self.enabled = self.preference()
        self.bind(window.help.daily)

    def preference(self):
        try:
            return _state(self.PREF).get('auto', True) is True
        except (OSError, RuntimeError):
            self.problem = ERRORS['storage']
            return False

    def bind(self, checkbox):
        checkbox.setChecked(self.enabled)
        checkbox.toggled.connect(self.set_enabled)

    def sync(self):
        for box in (self.window.help.daily, getattr(self.window.update_dialog, 'daily', None)):
            if box is not None and box.isChecked() != self.enabled:
                before = box.blockSignals(True)
                box.setChecked(self.enabled)
                box.blockSignals(before)
        self.changed.emit()

    def set_enabled(self, enabled):
        try:
            _save(self.PREF, {'auto': enabled})
        except (OSError, RuntimeError):
            self.problem = ERRORS['storage']
            self.sync()
            from ui_parts import notice
            notice(self.window.update_dialog or self.window, '未保存更新偏好', self.problem, True)
            return
        self.enabled = enabled
        self.problem = ''
        if enabled:
            self.schedule()
        else:
            self.timer.stop()
            if self.worker:
                self.worker.cancel()
        self.sync()

    def start(self):
        self.active = True
        self.schedule(10000)

    def schedule(self, delay=15000):
        if self.active and self.enabled and not self.stopping and not self.worker:
            self.timer.start(max(1000, min(delay, 3600000)))

    def poll(self):
        self.timer.stop()
        if not self.active or self.worker or self.stopping or not self.enabled:
            return
        if self.window.running or self.window.update_dialog or QApplication.activeModalWidget():
            self.schedule()
            return
        if not self.preference():
            self.enabled = False
            self.sync()
            return
        # Share a single automatic download across concurrently open windows.
        try:
            path = _state_path('daily-update.lock')
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock = QLockFile(str(path))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                self.schedule(60000)
                return
            try:
                record = _state(self.STATE)
            except (OSError, RuntimeError):
                record = {}
            last = record.get('last', 0)
            now = int(time.time())
            if type(last) is not int or last > now or last < 0:
                last = 0
            hint = _hint(record)
            if hint and hint != self.checked_hint:
                action = 'cached'
            elif now - last >= DAY:
                action = 'auto'
            else:
                lock.unlock()
                self.schedule((last + DAY - now) * 1000)
                return
            self.lock = lock
        except (OSError, RuntimeError):
            self.problem = ERRORS['storage']
            self.sync()
            self.schedule(3600000)
            return
        self.deferred = False
        self.progress = {'phase': 'verifying' if action == 'cached' else 'checking'}
        worker = self.worker = UpdateWorker(action, hint, self)
        worker.changed.connect(self.stage)
        worker.finished.connect(self.ended)
        self.changed.emit()
        worker.start()

    def stage(self, info):
        self.progress = info
        if self.dialog:
            self.dialog.update_stage(info)
        self.changed.emit()

    def remember(self, result, action):
        phase = result['phase']
        if action == 'install':
            if phase == 'error' and result.get('code') in ('signature', 'package', 'version', 'storage'):
                self.ready = {}
                self.checked_hint = {}
                self.changed.emit()
            return
        if phase == 'cancelled' and action != 'auto':
            return
        if phase == 'downloaded':
            self.ready = result
            self.problem = ''
        elif phase in ('available', 'current'):
            self.ready = {}
            self.problem = '请确认重新下载损坏的更新包。' if result.get('code') == 'refresh' else ''
        elif phase == 'cancelled':
            self.problem = ''
        elif phase == 'error':
            self.problem = ERRORS.get(result.get('code'), ERRORS['helper'])
            if action == 'cached':
                self.ready = {}
        self.checked_hint = _hint(self.ready)
        try:
            if action == 'cached' and phase == 'downloaded':
                return
            if action == 'cached':
                # Missing or changed while we were closed. Rediscover online,
                # but never silently replace an invalid download.
                _save(self.STATE, {})
            elif action == 'auto' or phase in ('downloaded', 'current'):
                _save(self.STATE, dict(last=int(time.time()), **self.checked_hint))
        except (OSError, RuntimeError):
            self.problem = ERRORS['storage']
        finally:
            self.changed.emit()

    def ended(self):
        worker = self.worker
        self.worker = None
        self.progress = {}
        result = worker.result
        worker.deleteLater()
        try:
            if self.stopping:
                return
            if not self.deferred and self.enabled:
                self.remember(result, worker.action)
        finally:
            if self.lock:
                self.lock.unlock()
                self.lock = None
        if self.dialog:
            dialog, self.dialog = self.dialog, None
            dialog.worker = None
            dialog.display(result)
        self.changed.emit()
        if not self.window.running and not self.window.update_dialog:
            self.schedule(15000 if self.deferred else 5000 if worker.action == 'cached' else 3600000)

    def present(self, dialog):
        self.timer.stop()
        if self.worker:
            self.dialog = dialog
            dialog.worker = self.worker
            dialog.back.setText('取消')
            dialog.more.setEnabled(False)
            dialog.go.hide()
            dialog.update_stage(self.progress)
        elif self.ready:
            dialog.display(self.ready)
        else:
            dialog.begin()

    def busy(self, active):
        if active:
            self.timer.stop()
            if self.worker:
                self.deferred = True
                self.worker.cancel()
        else:
            self.schedule()
        self.changed.emit()

    def shutdown(self):
        if self.stopping:
            return
        self.timer.stop()
        self.stopping = True
        if self.worker:
            self.worker.cancel()
            if not self.worker.wait(2400):
                self.worker.abort_background()
                self.worker.wait()
        if self.lock:
            self.lock.unlock()
            self.lock = None


class UpdateDialog(Dialog):
    def __init__(self, parent):
        super().__init__(parent, '检查更新', 510)
        self.worker = None
        self.committed = False
        self.target = {}
        self.next_action = 'check'
        self.download = None
        top = box(h=True, s=9)
        top.addWidget(symbol('refresh', SEA, 20), 0, VC)
        top.addWidget(label('DBTurbo 更新', 'heading'), 1)
        top.addWidget(label('当前 v' + runtime.app_version(), 'badge'), 0, VC)
        self.layout_box.addLayout(top)
        panel, body = frame('card', m=(16, 15, 16, 15), s=10)
        self.summary = label('', 'strong', True)
        self.message = label('', 'muted', True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName('更新进度')
        body.addWidget(self.summary)
        body.addWidget(self.bar)
        body.addWidget(self.message)
        self.layout_box.addWidget(panel)
        self.daily = QCheckBox('每天自动检查并下载更新')
        parent.updates.bind(self.daily)
        preferences = box(s=2)
        preferences.addWidget(self.daily)
        if not self.tight:
            preferences.addWidget(label('仅在客户端空闲时连接 GitHub。安装和重启前需你确认。', 'muted', True))
        self.layout_box.addLayout(preferences)
        actions = box(h=True, s=9)
        self.more = button('发布页', 'link', slot=self.open_link)
        self.again = button('重新检查', 'link', slot=self.begin_check)
        self.again.hide()
        self.back = button('关闭', slot=self.reject)
        self.go = button('检查更新', 'main', slot=self.proceed)
        actions.addWidget(self.more)
        actions.addWidget(self.again)
        actions.addStretch()
        actions.addWidget(self.back)
        actions.addWidget(self.go)
        self.layout_box.addLayout(actions)
        self.update_stage(dict(phase='checking'))

    def open_link(self):
        if self.download:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.download.parent)))
        else:
            QDesktopServices.openUrl(QUrl(runtime.LATEST_RELEASE))

    def begin_check(self):
        self.begin('check')

    def proceed(self):
        self.begin(self.next_action)

    def begin(self, action='check'):
        if self.worker is not None or self.committed or self.parentWidget().running:
            return
        if action == 'check':
            self.target = {}
            self.download = None
            self.more.setText('发布页')
        self.back.setText('取消')
        self.back.setEnabled(action != 'install')
        self.more.setEnabled(False)
        self.again.hide()
        self.go.hide()
        self.update_stage(dict(phase='preparing' if action == 'install' else 'checking'))
        worker = self.worker = UpdateWorker(action, self.target, self)
        worker.changed.connect(self.update_stage)
        worker.finished.connect(self.ended)
        worker.start()

    def update_stage(self, info):
        phase = info['phase']
        flag(self.summary, 'look', 'strong')
        self.bar.setRange(0, 0)
        self.bar.show()
        if phase == 'downloading':
            done, total = info.get('done', 0), max(1, info.get('size', 0))
            self.bar.setRange(0, 1000)
            self.bar.setValue(done * 1000 // total)
            self.summary.setText('正在下载 v' + (info.get('version') or self.target.get('version', '')))
            self.message.setText(f'{size_text(done)}  /  {size_text(total)}     {done * 100 // total}%')
            return
        title, detail = {
            'checking': ('正在检查正式版本', '从 GitHub 获取发布信息，不发送数据库连接和任务数据。'),
            'verifying': ('正在校验更新包', '核对发布签名、文件大小和 SHA-256。'),
            'drivers': ('正在保留可选驱动', '将校验通过的可选驱动保存在当前用户的本机缓存。'),
            'preparing': ('正在准备安装', '创建临时副本，当前版本仍可使用。'),
            'testing': ('正在测试新版启动', '在独立目录测试新版窗口，不连接数据库。')
        }.get(phase, ('正在处理', '请稍候。'))
        self.summary.setText(title)
        self.message.setText(detail)

    def ended(self):
        worker = self.worker
        result = worker.result
        worker.deleteLater()
        self.worker = None
        self.parentWidget().updates.remember(result, worker.action)
        self.display(result)

    def display(self, event):
        phase = event['phase']
        if phase == 'ready':
            self.committed = True
            self.accept()
            return
        self.more.setEnabled(True)
        self.again.setVisible(phase == 'downloaded' and self.minimumWidth() >= 470)
        self.bar.hide()
        self.back.setEnabled(True)
        self.back.setText('关闭')
        self.next_action = 'check'
        self.go.setText('重新检查')
        self.go.setVisible(phase != 'current')
        look = 'strong'
        version = event.get('version')
        if phase == 'available':
            self.target = event
            self.next_action = 'download'
            self.go.setText('下载更新')
            title = '发现新版本 v' + version
            detail = '发布签名已通过。将下载本机适用的安装包（' + size_text(event['size']) + '），安装前会再次确认。'
            if event.get('code') == 'refresh':
                self.go.setText('重新下载')
                detail = '旧下载未通过校验。重新下载时将隔离损坏的缓存，保留当前程序。'
        elif phase == 'downloaded':
            self.target = event
            self.download = Path(event['path'])
            self.next_action = 'install'
            self.more.setText('下载目录')
            self.go.setText('安装并重启')
            title, look = 'v' + version + ' 已通过校验', 'success'
            detail = '安装会测试启动新版，保留旧版备份和本机任务记录。未保存的表单会清空。'
            from build_info import OPTIONAL_JARS
            if OPTIONAL_JARS:
                detail += '升级到公开版时，可选驱动将保留在本机，版本匹配时自动复用。'
        elif phase == 'current':
            title, look = '当前已是最新版本', 'success'
            detail = 'GitHub 最新正式版为 v' + version + '。'
            if version != runtime.app_version():
                title = '当前版本高于正式版'
                detail += '已保留当前版本。'
        elif phase == 'cancelled':
            title, detail = '已取消更新', '当前版本未更改。'
        else:
            title, look = '本次更新未完成', 'warning'
            detail = ERRORS.get(event.get('code'), ERRORS['helper'])
            if self.download and event.get('code') in ('signature', 'package'):
                self.download = None
                self.more.setText('发布页')
        flag(self.summary, 'look', look)
        self.summary.setText(title)
        self.message.setText(detail)
        self.layout_box.activate()
        self.adjustSize()

    def reject(self):
        if self.worker:
            if self.worker.action != 'install':
                self.back.setEnabled(False)
                self.back.setText('取消中…')
                self.worker.cancel()
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker:
            event.ignore()
            self.reject()
            return
        super().closeEvent(event)
