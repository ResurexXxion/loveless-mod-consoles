"""Mod Organizer 2 view: mod list, separators, meta.ini, and the virtual file system (who wins each file)."""
import os, re, time, json
from loveless_console.core.util import read_text
from . import xrdb


class Mod:
    __slots__ = ('name', 'enabled', 'priority', 'separator', 'is_separator', 'path', 'meta', 'user', 'files', 'hidden',
                 'missing')

    def __init__(self, name, enabled, priority):
        self.name = name; self.enabled = enabled; self.priority = priority
        self.separator = ''; self.is_separator = name.endswith('_separator')
        self.path = ''; self.meta = {}; self.user = False; self.files = None; self.hidden = []; self.missing = False


def read_modlist(path):
    """modlist.txt: first line after the comment = HIGHEST priority. Returns mods highest-first."""
    mods = []
    try:
        lines = read_text(path).splitlines()
    except OSError:
        return mods
    for line in lines:
        line = line.rstrip()
        if not line or line.startswith('#') or line[0] not in '+-*':
            continue
        mods.append(Mod(line[1:], line[0] in '+*', len(mods)))
    # MO2 shows the list lowest-priority-first; a separator heads the mods *below* it in that view,
    # which in modlist.txt order are the lines ABOVE the separator up to the previous separator.
    cur = ''
    for m in reversed(mods):
        if m.is_separator:
            cur = m.name[:-len('_separator')]
        else:
            m.separator = cur
    return mods


def read_meta(mod_dir):
    meta = {}
    p = os.path.join(mod_dir, 'meta.ini')
    try:
        for line in read_text(p).splitlines():
            if '=' in line and not line.startswith('['):
                k, v = line.split('=', 1)
                if k in ('version', 'newestVersion', 'modid', 'url', 'installationFile', 'gameName', 'comments', 'notes'):
                    meta[k] = v.strip()
    except OSError:
        pass
    return meta


# Bump when the archive reader changes so old caches are rebuilt (v2: LZHUF MAX_FREQ fix).
BASE_INDEX_VERSION = 2


def walk_mod(root):
    """Return (files, hidden). files: {relpath_lower: (relpath, size, mtime)}; hidden: [relpath_without_.mohidden]."""
    files = {}; hidden = []
    stack = ['']
    while stack:
        rel = stack.pop()
        full = os.path.join(root, rel.replace('\\', os.sep)) if rel else root
        try:
            it = os.scandir(full)
        except OSError:
            continue
        with it:
            for e in it:
                r = (rel + '\\' + e.name) if rel else e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(r)
                        continue
                    if rel == '' and e.name.lower() in ('meta.ini', 'readme.txt', 'readme.md') or r.lower().startswith('fomod\\'):
                        continue
                    if e.name.lower().endswith('.mohidden'):
                        hidden.append(r[:-len('.mohidden')])
                        continue
                    st = e.stat()
                    files[r.lower()] = (r, st.st_size, st.st_mtime)
                except OSError:
                    continue
    return files, hidden


class VFS:
    """What the game sees: overwrite > enabled mods (top of modlist.txt wins) > loose Anomaly files > .db archives."""

    def __init__(self, ctx, progress=None, include_disabled=True, base=True):
        self.ctx = ctx
        self.mods = read_modlist(ctx.modlist)
        self.by_name = {m.name: m for m in self.mods}
        pats = [re.compile(p, re.I) for p in ctx.settings.get('user_mod_patterns', [])]
        self.providers = {}   # rel_lower -> [mod names, highest first]; '<overwrite>', '<loose>', '<db:...>' tokens
        self.disabled_files = {}  # rel_lower -> [disabled mod names]
        self.relcase = {}
        self.base_archives = []
        self.errors = []
        t0 = time.time()
        enabled = [m for m in self.mods if m.enabled and not m.is_separator]
        todo = enabled + ([m for m in self.mods if not m.enabled and not m.is_separator] if include_disabled else [])
        for i, m in enumerate(todo):
            m.user = any(p.search(m.name) for p in pats)
            m.path = os.path.join(ctx.mods_dir, m.name)
            if not os.path.isdir(m.path):
                m.missing = True
                continue
            m.meta = read_meta(m.path)
            m.files, m.hidden = walk_mod(m.path)
            if progress and i % 25 == 0:
                progress('scanning mods %d/%d' % (i + 1, len(todo)))
        # overwrite
        ow_files, _ = walk_mod(ctx.overwrite_dir) if os.path.isdir(ctx.overwrite_dir) else ({}, [])
        self.overwrite_files = ow_files
        for rl, v in ow_files.items():
            self.providers.setdefault(rl, []).append('<overwrite>'); self.relcase[rl] = v[0]
        for m in enabled:
            if m.files is None:
                continue
            for rl, v in m.files.items():
                self.providers.setdefault(rl, []).append(m.name)
                self.relcase.setdefault(rl, v[0])
        if include_disabled:
            for m in self.mods:
                if not m.enabled and m.files:
                    for rl in m.files:
                        self.disabled_files.setdefault(rl, []).append(m.name)
        self.scan_seconds = time.time() - t0
        self.base = {}  # rel_lower -> archive path or '<loose>'
        if base:
            self._load_base(progress)

    # ----- base game (Anomaly\gamedata loose files + db archives) -----
    def _load_base(self, progress=None):
        cache_p = os.path.join(self.ctx.cache_dir, 'base_index.json')
        archives = xrdb.find_archives(self.ctx.anomaly_root)
        sig = [[a, os.path.getsize(a), int(os.path.getmtime(a))] for a in archives]
        loose_root = os.path.join(self.ctx.anomaly_root, 'gamedata')
        cached = None
        try:
            with open(cache_p, encoding='utf-8') as fh:
                cached = json.load(fh)
        except Exception:
            pass
        if cached and cached.get('v') == BASE_INDEX_VERSION and cached.get('sig') == sig:
            self.base = cached['files']
            self.errors.extend(cached.get('errors', []))
        else:
            files = {}
            n_err = len(self.errors)
            for i, a in enumerate(archives):
                if progress:
                    progress('reading game archive %d/%d %s' % (i + 1, len(archives), os.path.basename(a)))
                try:
                    db = xrdb.DbArchive(a)
                except Exception as e:
                    self.errors.append('could not read %s: %s' % (a, e)); continue
                pre = db.prefix()
                if not db.files:
                    self.errors.append('%s: file table is empty (archive not indexed)' % a)
                for name in db.files:
                    files[pre + name] = a
            self.base = files
            try:
                with open(cache_p, 'w', encoding='utf-8') as fh:
                    json.dump({'v': BASE_INDEX_VERSION, 'sig': sig, 'files': files,
                               'errors': self.errors[n_err:]}, fh)
            except OSError:
                pass
        self.base_archives = archives
        if os.path.isdir(loose_root):
            lf, _ = walk_mod(loose_root)
            for rl, v in lf.items():
                self.base['gamedata\\' + rl] = '<loose>'
                self.relcase.setdefault('gamedata\\' + rl, 'gamedata\\' + v[0])

    # ----- queries -----
    def exists(self, rel):
        rl = rel.lower().replace('/', '\\').lstrip('\\')
        return rl in self.providers or rl in self.base

    def winner(self, rel):
        rl = rel.lower().replace('/', '\\').lstrip('\\')
        p = self.providers.get(rl)
        if p:
            return p[0]
        if rl in self.base:
            return '<base>'
        return None

    def owners(self, rel):
        rl = rel.lower().replace('/', '\\').lstrip('\\')
        out = list(self.providers.get(rl, []))
        if rl in self.base:
            out.append('<base>')
        return out

    def file_path(self, rel):
        """Real path of the winning copy (None for archive-only files)."""
        rl = rel.lower().replace('/', '\\').lstrip('\\')
        w = self.winner(rl)
        if w is None or w == '<base>':
            if self.base.get(rl) == '<loose>':
                return os.path.join(self.ctx.anomaly_root, self.relcase.get(rl, rl).replace('\\', os.sep))
            return None
        if w == '<overwrite>':
            return os.path.join(self.ctx.overwrite_dir, self.overwrite_files[rl][0].replace('\\', os.sep))
        m = self.by_name[w]
        return os.path.join(m.path, m.files[rl][0].replace('\\', os.sep))

    def read(self, rel):
        """Text of the winning copy, from a mod folder, loose file or .db archive."""
        rl = rel.lower().replace('/', '\\').lstrip('\\')
        p = self.file_path(rl)
        if p:
            return read_text(p)
        arc = self.base.get(rl)
        if arc and arc != '<loose>':
            db = self._db(arc)
            sub = rl[len(db.prefix()):] if rl.startswith(db.prefix()) else rl
            data = db.read(sub)
            try:
                return data.decode('utf-8')
            except UnicodeDecodeError:
                return data.decode('cp1252', 'replace')
        raise FileNotFoundError(rel)

    _dbcache = {}

    def _db(self, path):
        db = VFS._dbcache.get(path)
        if db is None:
            db = VFS._dbcache[path] = xrdb.DbArchive(path)
        return db

    def list_dir(self, prefix, ext=None):
        """All virtual files below prefix (lower-case rel paths)."""
        pre = prefix.lower().rstrip('\\') + '\\'
        seen = set()
        for src in (self.providers, self.base):
            for rl in src:
                if rl.startswith(pre) and (ext is None or rl.endswith(ext)) and rl not in seen:
                    seen.add(rl)
        return sorted(seen)

    def mod_of_script(self, script_name):
        rl = 'gamedata\\scripts\\' + script_name.lower()
        if not rl.endswith('.script'):
            rl += '.script'
        return self.winner(rl)

    def enabled_mods(self):
        return [m for m in self.mods if m.enabled and not m.is_separator]
