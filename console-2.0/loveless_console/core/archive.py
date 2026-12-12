"""Session folders: every run's logs copied while the game runs (a hard reboot still leaves them), plus summaries.
Writes only under the console's data folder.
"""
import os, shutil, time, json

from .util import now_stamp, save_json


def copy(src, dst):
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        return True
    except OSError:
        return False


class Session:
    def __init__(self, sessions_dir, label='', interval_s=30):
        self.stamp = now_stamp()
        self.dir = os.path.join(sessions_dir, self.stamp + (('_' + label) if label else ''))
        os.makedirs(self.dir, exist_ok=True)
        self.started = time.time()
        self.interval_s = interval_s
        self._sigs = {}
        self._last = 0

    def copy_logs(self, paths, force=False):
        """paths: {source: path}. Copies what changed, at most every interval_s seconds unless forced."""
        if not force and time.time() - self._last < self.interval_s:
            return 0
        self._last = time.time()
        n = 0
        for src, p in (paths or {}).items():
            try:
                st = os.stat(p)
            except OSError:
                continue
            sig = (st.st_size, int(st.st_mtime))
            if not force and self._sigs.get(p) == sig:
                continue
            self._sigs[p] = sig
            name = os.path.basename(p)
            if len(paths) > 1 and not name.lower().startswith(src.lower()):
                name = '%s__%s' % (src, name) if src != os.path.splitext(name)[0] else name
            if copy(p, os.path.join(self.dir, 'logs', name)):
                n += 1
        return n

    def add_file(self, src, sub=''):
        dst = os.path.join(self.dir, sub, os.path.basename(src))
        return dst if copy(src, dst) else None

    def write_json(self, name, data):
        p = os.path.join(self.dir, name)
        save_json(p, data)
        return p

    def write_text(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return p

    def mark_crash(self, cause):
        self.write_text('CRASH', (cause or '') + '\n')


def rotate(sessions_dir, keep=40):
    """Keep the newest `keep` sessions; sessions with a crash are kept up to twice as long."""
    try:
        ds = sorted(d for d in os.listdir(sessions_dir) if os.path.isdir(os.path.join(sessions_dir, d)))
    except OSError:
        return 0
    removed = 0
    excess = ds[:-keep] if len(ds) > keep else []
    for d in excess:
        p = os.path.join(sessions_dir, d)
        if os.path.exists(os.path.join(p, 'CRASH')) and len(ds) - removed <= keep * 2:
            continue
        shutil.rmtree(p, ignore_errors=True)
        removed += 1
    return removed


def list_sessions(sessions_dir):
    try:
        return sorted((os.path.join(sessions_dir, d) for d in os.listdir(sessions_dir)
                       if os.path.isdir(os.path.join(sessions_dir, d))), reverse=True)
    except OSError:
        return []
