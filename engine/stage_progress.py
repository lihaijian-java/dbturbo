"""Optional, in-process progress observers. No receipt, SQL, or connection strings."""
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

_current = ContextVar("transfer_progress", default=None)


class Cancelled(Exception):
    """Only raised before accepting a request to write."""


class Observer:
    def __init__(self, listener, cancelled=None, preview=None):
        self.listener = listener
        self.cancelled = cancelled
        self.preview = preview
        self.review_index = None
        self.save_index = False
        self.phase = "planning"
        self.last = None
        self.next = 0.0

    def check(self):
        if self.phase in ("planning", "preflight") and self.cancelled and self.cancelled():
            raise Cancelled()

    def update(self, stage, completed=0, total=0):
        now = monotonic()
        key = (self.phase, stage)
        if self.last == key and now < self.next and not (total and completed == total):
            return
        self.check()
        self.last = key
        self.next = now + 0.20
        self.listener(self.phase, stage, completed, total)


@contextmanager
def observe(listener, cancelled=None, preview=None):
    observer = Observer(listener, cancelled, preview)
    token = _current.set(observer)
    try:
        yield observer
    finally:
        _current.reset(token)


def observing():
    return _current.get() is not None


def review_index():
    active = _current.get()
    if active and active.phase in ("planning", "preflight"):
        return active.review_index, active.save_index
    return None, False


def set_phase(phase):
    active = _current.get()
    if active:
        if phase in ("checked", "confirm", "planned"):
            active.check()
        active.phase = phase


def report(stage, completed=0, total=0):
    active = _current.get()
    if active:
        active.update(stage, completed, total)


def review(dump, actions):
    active = _current.get()
    if not active or not active.preview or active.phase not in ("planning", "preflight"):
        return
    active.check()
    # This only travels through the private desktop pipe, never through stdout
    # receipts or the job journal. Bound both each line and the complete list.
    chunk = []
    for pos, (key, table) in enumerate(dump.tables.items()):
        if pos == 50_000:
            break
        action = actions[key]
        if action == "new" and getattr(dump, "data_only", False):
            action = "append"
        chunk.append((table.name, table.rows, action))
        if len(chunk) == 128:
            active.check()
            active.preview(chunk)
            chunk = []
    if chunk:
        active.preview(chunk)
