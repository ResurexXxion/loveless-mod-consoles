"""Save guard: copies saves when they change, keeps the last N per save, and warns when a save suddenly shrinks.

A pack describes its saves with SaveSet(s). Each set is a folder plus how to group files into one "save"
(a save can be several files: .scop + .scoc + .dds, or a .wld + .twld pair, or a whole slot folder).
"""
import os, re, time, shutil

from .archive import copy

SAFE = re.compile(r'[<>:"/\\|?*]')


class SaveSet:
    def __init__(self, name, folder, pattern=r'.*', group=None, is_auto=None, folders_are_saves=False, min_bytes=0,
                 min_interval_s=0):
        """
        folder:  where the saves are (may be None: then the set is skipped)
        pattern: regex a file name must match to count
        group:   callable(filename) -> save name (default: name without extension)
        is_auto: callable(save_name) -> True for autosaves/quicksaves (skipped unless backup_autosaves)
        folders_are_saves: each sub-folder is one save (FS25 savegame1..N, Bannerlord, etc.)
        min_bytes: a save smaller than this is flagged as truncated
        min_interval_s: copy a save at most this often (for games that rewrite one big save every few minutes)
        """
        self.name = name
        self.folder = folder
        self.rx = re.compile(pattern, re.I)
        self.group = group or (lambda f: f.rsplit('.', 1)[0])
        self.is_auto = is_auto or (lambda n: bool(re.search(r'auto|quick', n, re.I)))
        self.folders_are_saves = folders_are_saves
        self.min_bytes = min_bytes
        self.min_interval_s = min_interval_s

    def scan(self):
        """-> {save_name: {'files': [...], 'mtime': t, 'size': n}}"""
        out = {}
        d = self.folder
        if not d or not os.path.isdir(d):
            return out
        try:
            entries = os.listdir(d)
        except OSError:
            return out
        for f in entries:
            p = os.path.join(d, f)
            if self.folders_are_saves:
                if not os.path.isdir(p) or not self.rx.search(f):
                    continue
                g = out.setdefault(f, {'files': [], 'mtime': 0, 'size': 0, 'folder': p})
                for root, _, files in os.walk(p):
                    for x in files:
                        fp = os.path.join(root, x)
                        try:
                            st = os.stat(fp)
                        except OSError:
                            continue
                        g['files'].append(fp)
                        g['mtime'] = max(g['mtime'], st.st_mtime)
                        g['size'] += st.st_size
                continue
            if not self.rx.search(f) or not os.path.isfile(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            g = out.setdefault(self.group(f), {'files': [], 'mtime': 0, 'size': 0})
            g['files'].append(p)
            g['mtime'] = max(g['mtime'], st.st_mtime)
            g['size'] += st.st_size
        return out


class NestedSaveSet(SaveSet):
    """Saves kept one folder down, one sub-folder per character or profile (Mass Effect: Save\\ME1\\<character>\\*.pcsav,
    KCD2: saves\\<profile>\\*.whs). Every file is its own save, named "<sub-folder>/<file>", so writing one save copies
    that file only (not the whole sub-folder)."""

    def scan(self):
        out = {}
        d = self.folder
        if not d or not os.path.isdir(d):
            return out
        try:
            subs = os.listdir(d)
        except OSError:
            return out
        for c in subs:
            cd = os.path.join(d, c)
            if not os.path.isdir(cd):
                continue
            try:
                files = os.listdir(cd)
            except OSError:
                continue
            for f in files:
                if not self.rx.search(f):
                    continue
                p = os.path.join(cd, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if not os.path.isfile(p):
                    continue
                out['%s/%s' % (c, f)] = {'files': [p], 'mtime': st.st_mtime, 'size': st.st_size}
        return out


class SaveGuard:
    def __init__(self, sets, backup_dir, keep=10, backup_autosaves=False, enabled=True):
        self.sets = [s for s in sets if s.folder]
        self.backup_dir = backup_dir
        self.keep = keep
        self.backup_autosaves = backup_autosaves
        self.enabled = enabled
        self.seen = {}
        self.last_backup = {}
        self.events = []
        for s in self.sets:
            for name, g in s.scan().items():
                self.seen[(s.name, name)] = (round(g['mtime']), g['size'])

    def poll(self, settle_s=3):
        """-> list of dicts: {set, save, backup, auto, size, warning}"""
        out = []
        for s in self.sets:
            for name, g in s.scan().items():
                key = (s.name, name)
                sig = (round(g['mtime']), g['size'])
                old = self.seen.get(key)
                if old == sig:
                    continue
                if time.time() - g['mtime'] < settle_s:
                    continue          # still being written
                self.seen[key] = sig
                auto = s.is_auto(name)
                warn = None
                if old and old[1] and g['size'] < old[1] * 0.5:
                    warn = 'shrank from %d to %d bytes (more than half). Older copies are in the backup folder' % (old[1], g['size'])
                elif s.min_bytes and g['size'] < s.min_bytes:
                    warn = 'only %d bytes: looks truncated' % g['size']
                dst = None
                if self.enabled and (not auto or self.backup_autosaves) and \
                        time.time() - self.last_backup.get(key, 0) >= s.min_interval_s:
                    dst = self.backup(s, name, g)
                    if dst:
                        self.last_backup[key] = time.time()
                ev = {'time': time.strftime('%H:%M:%S'), 'set': s.name, 'save': name, 'backup': dst, 'auto': auto,
                      'size': g['size'], 'warning': warn}
                self.events.append(ev)
                out.append(ev)
        return out

    def backup(self, s, name, g=None):
        g = g or s.scan().get(name)
        if not g:
            return None
        base = os.path.join(self.backup_dir, SAFE.sub('_', s.name), SAFE.sub('_', name))
        dst = os.path.join(base, time.strftime('%Y-%m-%d_%H%M%S', time.localtime(g['mtime'])))
        if os.path.isdir(dst):
            return dst
        root = g.get('folder') or s.folder
        for f in g['files']:
            rel = os.path.relpath(f, root) if g.get('folder') else os.path.basename(f)
            copy(f, os.path.join(dst, rel))
        try:
            vers = sorted(os.listdir(base))
            for old in vers[:-self.keep] if len(vers) > self.keep else []:
                shutil.rmtree(os.path.join(base, old), ignore_errors=True)
        except OSError:
            pass
        return dst

    def backup_all(self, include_auto=False):
        done = []
        for s in self.sets:
            for name, g in s.scan().items():
                if s.is_auto(name) and not include_auto:
                    continue
                d = self.backup(s, name, g)
                if d:
                    done.append(d)
        return done
