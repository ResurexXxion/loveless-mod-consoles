"""Following log files the way games write them.

Handles what the consoles met in practice:
- one log overwritten at every launch (X-Ray, FS25, Unity Player.log, tModLoader client.log);
- many logs at once (Kenshi, KCD2, Elden Ring DLL mods, ME LE ASI logs), some appearing mid-session;
- files opened and closed on every read so the game can still rotate or delete them;
- UTF-8, UTF-16 (with BOM) and ANSI text.
"""
import os, re, time

from .util import decode


class FileFollower:
    def __init__(self, path, from_start=True):
        self.path = path
        self.pos = 0
        self.partial = ''
        self.sig = None          # first bytes: a changed header means the game rewrote the file
        self.enc = None
        self.last_growth = time.time()
        self.resets = 0
        if not from_start:
            try:
                self.pos = os.path.getsize(path)
                self.sig = self._head()
            except OSError:
                pass

    def _head(self):
        try:
            with open(self.path, 'rb') as fh:
                return fh.read(256)
        except OSError:
            return None

    def _decode(self, data):
        if self.enc is None:
            if data.startswith((b'\xff\xfe', b'\xfe\xff')):
                self.enc = 'utf-16'
            else:
                self.enc = 'auto'
        if self.enc == 'utf-16':
            if len(data) % 2:
                data = data[:-1]
            return data.decode('utf-16-le', 'replace').lstrip('﻿')
        if data.startswith(b'\xef\xbb\xbf'):
            data = data[3:]
        return decode(data)

    def read(self, max_bytes=8 << 20):
        """-> (reset: bool, lines: list[str]). reset=True when the file was truncated or rewritten since the last read."""
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return False, []
        reset = False
        if size < self.pos:
            reset = True
        elif self.sig is not None and size >= len(self.sig):
            head = self._head()
            if head is not None and head[:len(self.sig)] != self.sig:
                reset = True
        if reset:
            self.pos, self.partial, self.sig, self.enc = 0, '', None, None
            self.resets += 1
        if size == self.pos:
            return reset, []
        try:
            with open(self.path, 'rb') as fh:
                fh.seek(self.pos)
                data = fh.read(max_bytes)
        except OSError:
            return reset, []
        if self.pos == 0:
            self.sig = data[:256]
        if self.enc == 'utf-16' and len(data) % 2:
            data = data[:-1]
        self.pos += len(data)
        self.last_growth = time.time()
        text = self.partial + self._decode(data)
        lines = text.split('\n')
        self.partial = lines.pop()
        return reset, [l.rstrip('\r') for l in lines]

    def flush(self):
        """The rest of an unterminated last line (call when the session ends)."""
        p, self.partial = self.partial, ''
        return [p] if p.strip() else []


class MultiTail:
    """Follows a changing set of logs. `discover()` returns {source_name: path}; it is called every few seconds."""

    def __init__(self, discover, from_start=True, rescan_s=3.0):
        self.discover = discover
        self.from_start = from_start
        self.rescan_s = rescan_s
        self.files = {}
        self._last_scan = 0

    def scan(self, force=False):
        if not force and time.time() - self._last_scan < self.rescan_s:
            return []
        self._last_scan = time.time()
        added = []
        try:
            found = self.discover() or {}
        except Exception:
            found = {}
        for name, path in found.items():
            cur = self.files.get(name)
            if cur is None or os.path.normcase(cur.path) != os.path.normcase(path):
                # a log that appears after start is read from its beginning
                self.files[name] = FileFollower(path, from_start=self.from_start or cur is not None or self._last_scan > 0)
                added.append(name)
        return added

    def read(self):
        """-> list of (source, line) and a set of sources that were reset (rewritten) since the last call."""
        self.scan()
        out, resets = [], set()
        for name, f in list(self.files.items()):
            reset, lines = f.read()
            if reset:
                resets.add(name)
            out.extend((name, l) for l in lines)
        return out, resets

    def flush(self):
        out = []
        for name, f in self.files.items():
            out.extend((name, l) for l in f.flush())
        return out

    def idle_s(self):
        if not self.files:
            return None
        return time.time() - max(f.last_growth for f in self.files.values())

    def paths(self):
        return {n: f.path for n, f in self.files.items()}


# ------------------------------------------------------------------ raw colouring (for --tail and the raw view)
DEFAULT_COLOURS = [
    ('red', re.compile(r'(^|[\s\[])(error|fatal|exception|crash|failed)\b', re.I)),
    ('yel', re.compile(r'(^|[\s\[])(warning|warn)\b', re.I)),
    ('dim', re.compile(r'\[debug\]|\bdebug\b', re.I)),
]


def colour_for(line, rules=None):
    for name, rx in rules or DEFAULT_COLOURS:
        if rx.search(line):
            return name
    return None
