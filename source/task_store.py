"""Local history operations. No database connections or paths from a profile are used."""
import os
import re
import stat
from datetime import datetime

from dump import require
from privacy import alias_path, atomic, read_profile, seal, unseal
from runtime import ALIAS

_KEY = re.compile('[0-9a-f]{24}')
_META = ('job.json', 'settings.bin', 'status.bin', 'parts.bin', 'dump-index.bin')
_FILES = {*_META, 'writer.lock'}
_LEGACY = re.compile(r'part-[0-9a-f]{64}\.json')


def _check(p, directory=False, optional=False):
    try:
        st = p.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    require(expected(st.st_mode) and not getattr(st, 'st_file_attributes', 0) & 0x400
            and (directory or st.st_nlink == 1), 'Unexpected task link or file')
    return st


def _root(base, trashed, *, create=False):
    directory = base / ('trash' if trashed else 'jobs')
    require(directory.resolve() == directory, 'Unsafe history directory')
    if create:
        directory.mkdir(exist_ok=True, mode=0o700)
    _check(directory, directory=True, optional=not create)
    return directory


def _revision(folder):
    _check(folder, directory=True)
    stamps = []
    for name in _META:
        st = _check(folder / name, optional=name not in ('job.json', 'settings.bin'))
        stamps.append((st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size) if st else None)
    return tuple(stamps)


def _read(folder, trashed):
    require(_KEY.fullmatch(folder.name), 'Invalid task ID')
    revision = _revision(folder)
    data = unseal((folder / 'job.json').read_bytes())
    config = read_profile(ALIAS, folder.name, trashed=trashed)
    require(config.get('job') == folder.name, 'Mismatched history settings')
    detail = unseal((folder / 'status.bin').read_bytes()) if revision[2] else {}
    kind = data['bind'].get('engine', 'oceanbase-mysql')
    complete = data.get('complete') is True
    phase = detail.get('state', 'ready' if complete else 'interrupted')
    if phase == 'verified' and not complete:
        phase = 'interrupted'
    stamp = max(revision[0][2], revision[2][2] if revision[2] else 0) / 1e9
    datetime.fromtimestamp(stamp)
    require(isinstance(kind, str) and isinstance(phase, str) and isinstance(data['rows'], int)
            and all(isinstance(config.get(k, ''), str) for k in ('backup', 'database')), 'Bad task')
    return dict(id=folder.name, config=config, kind=kind, phase=phase, rows=data['rows'],
                tables=len(data['order']), stamp=stamp, complete=complete, revision=revision)


def records(trashed=False):
    base = alias_path(ALIAS)
    if not _check(base, directory=True, optional=True):
        return []
    directory = _root(base, trashed)
    if not directory.exists():
        return []
    items = []
    for folder in directory.iterdir():
        if not _KEY.fullmatch(folder.name):
            continue
        try:
            items.append(_read(folder, trashed))
        except Exception:
            items.append(dict(id=folder.name, config={}, kind='', phase='locked', rows=0,
                              tables=0, stamp=0, complete=False, revision=None))
    return sorted(items, key=lambda item: item['stamp'], reverse=True)


def _files(folder):
    # Never recurse. Reject the whole operation before touching a directory with
    # unknown files (including user exports), subdirectories or links.
    _check(folder, directory=True)
    paths = list(folder.iterdir())
    for path in paths:
        require(path.name in _FILES or _LEGACY.fullmatch(path.name), 'Unknown task file')
        _check(path)
    return paths


def _change_one(base, action, task_id, revision):
    from job import Journal
    require(_KEY.fullmatch(task_id) and revision, 'Invalid task')
    trashed = action in ('restore', 'purge')
    folder = _root(base, trashed) / task_id
    _files(folder)
    # Desktop workers hold the profile lock throughout, including confirmation.
    # Check the individual writer too, and close its handle before a Windows rename.
    with Journal(folder, private=True):
        item = _read(folder, trashed)
        require(item['revision'] == revision, 'Task changed since display')
        if action == 'clean':
            require(item['complete'] and item['phase'] == 'verified', 'Task is not verified')
    files = _files(folder)
    require(_revision(folder) == revision, 'Task changed')
    if action == 'purge':
        for path in sorted(files, key=lambda p: p.name in ('settings.bin', 'job.json')):
            _check(path)
            path.unlink()
        folder.rmdir()
        return
    dest = _root(base, not trashed, create=True) / task_id
    require(not os.path.lexists(dest), 'Task already exists')
    latest = base / 'settings.bin'
    previous = None
    if not trashed:
        # A failed rename (e.g. a Windows file lock) must not lose the latest profile.
        _check(latest, optional=True)
        if read_profile(ALIAS).get('job') == task_id:
            previous = latest.read_bytes()
            atomic(latest, seal({'remember': False}))
    try:
        folder.rename(dest)
    except OSError:
        if previous is not None:
            atomic(latest, previous)
        raise


def change(action, requests):
    """Apply only the IDs and versions that the user confirmed, under the writer lock."""
    from job import Journal
    require(action in ('move', 'clean', 'restore', 'purge') and requests, 'Invalid history action')
    require(action in ('clean', 'purge') or len(requests) == 1, 'Select one task')
    base = alias_path(ALIAS)
    _check(base, directory=True)
    _check(base / 'writer.lock', optional=True)
    changed = []
    with Journal(base):
        for task_id, revision in requests:
            try:
                _change_one(base, action, task_id, revision)
            except Exception:
                continue
            changed.append(task_id)
    return changed
