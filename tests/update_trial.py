"""Run the bundled update dialog without a network request or starting an installer."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

project = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(project / "tests"))
from ui_trial import launch, until, app
import build_info
import driver_store
import runtime
from updates import UpdateWorker, ERRORS


class Pipe(io.BytesIO):
    def __init__(self, history):
        super().__init__()
        self.history = history

    def write(self, msg):
        self.history.append(msg)
        return super().write(msg)


class FakeProcess:
    def __init__(self, events, history):
        self.stdin = Pipe(history)
        self.stdout = io.BytesIO(b''.join(json.dumps(e).encode()+b'\n' for e in events))

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0


def exercise(tmp):
    os.environ['LOCALAPPDATA'] = str(tmp)
    history = []
    answers = []
    actions = []

    def fake(args, **kw):
        assert Path(args[0]).parent == runtime.BASE / 'assets'
        assert 'shell' not in kw and len(args) == (2 if args[1] == 'check' else 4)
        actions.append(args[1:])
        return FakeProcess(answers.pop(0), history)

    info = dict(version='9.8.7', size=8388608, sha='9' * 64)
    with patch('updates.subprocess.Popen', side_effect=fake):
        w = launch()
        assert not actions
        w.set_busy(True)
        w.version_button.click()
        w.check_updates()
        assert not w.version_button.isEnabled() and not w.update_dialog
        w.set_busy(False)
        answers.append([dict(phase='checking'), dict(phase='available', **info)])
        w.version_button.click()
        d = w.update_dialog
        until(lambda: d.worker is None)
        assert d.go.text() == '下载更新' and d.next_action == 'download'
        assert len(actions) == 1
        d.update_stage(dict(phase='downloading', done=4194304, size=8388608))
        assert d.bar.isVisible() and d.bar.value() == 500 and '50%' in d.message.text()
        answers.append([dict(phase='verifying'), dict(phase='downloaded', path=str(tmp/'sample.exe'), **info)])
        d.go.click()
        until(lambda: d.worker is None)
        assert d.go.text() == '安装并重启' and d.next_action == 'install'
        assert actions[-1] == ['download', info['version'], info['sha']]
        assert len(actions) == 2 and not history and not d.committed
        answers.append([dict(phase='testing'), dict(phase='error', code='probe')])
        d.go.click()
        assert not d.back.isEnabled()
        d.reject()
        until(lambda: d.worker is None)
        assert d.isVisible() and not d.committed and d.message.text() == ERRORS['probe']
        assert actions[-1] == ['install', info['version'], info['sha']]
        assert not history
        d.reject()
        assert w.update_dialog is None
        for name in build_info.OPTIONAL_JARS:
            row = driver_store.manifest()[name]
            assert sha256((driver_store.cache()/row['sha256']/'driver.jar').read_bytes()).hexdigest() == row['sha256']

        w.nav[3].click()
        answers.append([dict(phase='current', version=runtime.app_version())])
        w.help.update_button.click()
        d = w.update_dialog
        # A failed launch probe preserves the previously verified update.
        assert d.next_action == 'install' and d.again.isVisible()
        d.again.click()
        until(lambda: d.worker is None)
        assert d.go.isHidden() and '最新' in d.summary.text()
        d.display(dict(phase='current', version='1.0.0'))
        assert '高于' in d.summary.text()
        for code, hint in ERRORS.items():
            d.display(dict(phase='error', code=code))
            app.processEvents()
            assert d.message.text() == hint and d.go.text() == '重新检查'
            assert not d.committed and d.height() <= d.limit
        d.reject()
        answers.append([dict(phase='cancelled')])
        w.version_button.click()
        d = w.update_dialog
        d.reject()
        until(lambda: d.worker is None)
        assert '已取消' in d.summary.text() and w.isVisible() and not d.committed
        d.reject()

        # A command to quit is produced only after the helper reports ready
        # during an explicit install. No installation is performed in this test.
        answers.append([dict(phase='ready')])
        check = UpdateWorker('check', {}, w)
        check.run()
        assert check.result['phase'] == 'error' and b'commit\n' not in history
        answers.append([dict(phase='testing'), dict(phase='ready')])
        install = UpdateWorker('install', info, w)
        install.run()
        assert install.result['phase'] == 'ready' and history.count(b'commit\n') == 1
        assert not answers
        w.close()
        app.processEvents()


def exercise_daily(tmp):
    """All release and cache events here come from a fake local helper."""
    import threading
    from updates import DAY
    from ui_trial import errors
    os.environ['LOCALAPPDATA'] = str(tmp)
    now = [1_800_000_000]
    info = dict(version='5.4.3', sha='6' * 64, size=8388608)
    saved = dict(info, phase='downloaded', path=str(tmp / 'update.exe'))
    answers, calls, history = [], [], []

    class InFlight(io.BytesIO):
        def __init__(self, blocked):
            self.blocked = blocked
            super().__init__(json.dumps(dict(phase='downloading', done=4194304, **info)).encode()+b'\n')

        def readline(self, *args):
            line = super().readline(*args)
            if not line:
                self.blocked.wait(8)
            return line

    class Delayed(FakeProcess):
        def __init__(self):
            super().__init__([], history)
            self.done = threading.Event()
            self.stdout = InFlight(self.done)
            parent = self
            class Interrupt(Pipe):
                def write(self, msg):
                    parent.done.set()
                    return super().write(msg)
            self.stdin = Interrupt(history)

    def fake(args, **kw):
        calls.append(args[1:])
        item = answers.pop(0)
        if item == 'pending':
            return Delayed()
        return FakeProcess([item], history)

    def opened():
        w = launch()
        w.updates.start()
        assert not w.updates.worker
        return w

    def complete(w):
        until(lambda: w.updates.worker is None)
        assert not w.updates.lock

    with patch('updates.time.time', side_effect=lambda: now[0]), patch('updates.subprocess.Popen', side_effect=fake):
        w = opened()
        u = w.updates
        assert u.enabled and w.help.daily.isChecked()
        w.set_busy(True)
        u.poll()
        assert not calls
        w.set_busy(False)
        answers.append('pending')
        u.poll()
        until(lambda: '50%' in w.version_button.text())
        assert not w.update_dialog and not w.update_notice.isVisible()
        # Only one of two windows may perform an automatic refresh.
        other = opened()
        other.updates.poll()
        assert not other.updates.worker and calls == [['auto']]
        other.close()
        w.set_busy(True)
        complete(w)
        assert not u.ready and history == [b'cancel\n']
        w.set_busy(False)
        answers.append(saved)
        u.poll()
        complete(w)
        assert calls[-1] == ['auto'] and u.ready == saved and w.update_notice.isVisible()
        assert not w.update_dialog and '已就绪' in w.version_button.text()
        n = len(calls)
        w.update_notice.click()
        d = w.update_dialog
        assert d.next_action == 'install' and d.go.text() == '安装并重启'
        assert d.daily.isChecked() and not d.worker and not d.committed
        d.reject()
        w.set_busy(True)
        assert not w.update_notice.isVisible()
        w.set_busy(False)
        u.poll()
        assert len(calls) == n
        w.close()
        w = opened()
        u = w.updates
        answers.append(saved)
        u.poll()
        complete(w)
        assert calls[-1] == ['cached', info['version'], info['sha']]
        assert u.ready and not w.update_dialog
        now[0] += DAY - 1
        u.poll()
        assert not u.worker and u.timer.isActive() and len(calls) == n+1
        now[0] += 1
        answers.append(dict(phase='error', code='network'))
        u.poll()
        complete(w)
        assert calls[-1] == ['auto'] and u.ready and u.problem
        assert not w.update_dialog
        w.version_button.click()
        d = w.update_dialog
        d.daily.click()
        assert not u.enabled and not w.help.daily.isChecked()
        d.reject()
        w.close()
        w = opened()
        u = w.updates
        now[0] += DAY
        assert not u.timer.isActive() and not u.enabled
        u.poll()
        assert not u.worker
        w.help.daily.click()
        assert u.enabled and u.timer.isActive()
        answers.append(dict(phase='error', code='package'))
        u.poll()
        complete(w)
        assert calls[-1][0] == 'cached' and not u.ready
        # The user can inspect or stop an existing transfer without starting a second one.
        answers.append('pending')
        u.poll()
        until(lambda: '50%' in w.version_button.text())
        count = len(calls)
        w.version_button.click()
        d = w.update_dialog
        assert d.worker is u.worker and '50%' in d.message.text()
        d.reject()
        complete(w)
        assert not d.worker and not d.committed and '已取消' in d.summary.text()
        d.reject()
        u.poll()
        assert not u.worker and len(calls) == count
        now[0] += DAY
        answers.append('pending')
        u.poll()
        until(lambda: '50%' in w.version_button.text())
        w.close()
        app.processEvents()
        assert u.stopping and not u.timer.isActive() and not u.lock
        assert all(x[0] in ('cached', 'auto') for x in calls)
        assert not answers and b'commit\n' not in history and not errors
        assert history == [b'cancel\n'] * 3
        for f in (tmp / 'SqlRestoreKit').glob('update-*.json'):
            assert b'update.exe' not in f.read_bytes() and b'password' not in f.read_bytes()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir=project/'build', prefix='trial-versions-') as tmp:
        exercise(Path(tmp))
        exercise_daily(Path(tmp) / 'daily')
    print('PASS in-app manual and daily updates, single download, task priority, offline cache, cancellation, driver retention and explicit install')
