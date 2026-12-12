"""LTX config tree as the engine builds it: #include, inheritance and DLTX (mod_<file>_*.ltx with ![sec], !![sec], @[sec], !key, >key)."""
import re, fnmatch, os

_SEC = re.compile(r'^\s*(!!|!|@)?\[([^\]]+)\]\s*(?::\s*(.*))?$')
_INC = re.compile(r'^\s*#include\s+"([^"]+)"', re.I)


class Section:
    __slots__ = ('name', 'parents', 'keys', 'src', 'mods')

    def __init__(self, name, src):
        self.name = name; self.parents = []; self.keys = {}; self.src = src; self.mods = []


class LtxTree:
    def __init__(self, vfs, root='gamedata\\configs\\system.ltx', progress=None):
        self.vfs = vfs
        self.sections = {}
        self.issues = []       # dicts: kind, file, detail, line
        self.files_loaded = []
        self._stack = set()
        self._progress = progress
        self._dirs = {}
        self.load(root)

    # ---------- helpers ----------
    def _dir_files(self, d):
        d = d.lower()
        if d not in self._dirs:
            self._dirs[d] = [p for p in self.vfs.list_dir(d, '.ltx') if '\\' not in p[len(d) + 1:]]
        return self._dirs[d]

    def _expand(self, base_dir, pattern):
        pat = (base_dir + '\\' + pattern.replace('/', '\\')).lower()
        pat = os.path.normpath(pat).replace('/', '\\') if '..' in pat else pat
        if '*' in pat or '?' in pat:
            d = pat.rsplit('\\', 1)[0]
            return sorted(p for p in self._dir_files(d) if fnmatch.fnmatch(p, pat))
        return [pat] if self.vfs.exists(pat) else []

    # ---------- loading ----------
    def load(self, rel, from_file=None, line=None):
        rel = rel.lower()
        if rel in self._stack:
            return
        try:
            text = self.vfs.read(rel)
        except FileNotFoundError:
            self.issues.append({'kind': 'missing_include', 'file': from_file or rel, 'line': line, 'detail': rel})
            return
        except Exception as e:
            self.issues.append({'kind': 'unreadable', 'file': rel, 'line': None, 'detail': str(e)})
            return
        self._stack.add(rel)
        self.files_loaded.append(rel)
        if self._progress and len(self.files_loaded) % 200 == 0:
            self._progress('reading configs (%d files)' % len(self.files_loaded))
        self._parse(rel, text, dltx=False)
        # DLTX companions: mod_<basename>_*.ltx next to this file
        d, b = rel.rsplit('\\', 1)
        bn = b[:-4]
        if not bn.startswith('mod_'):
            for p in self._dir_files(d):
                f = p.rsplit('\\', 1)[1]
                if f.startswith('mod_' + bn + '_'):
                    try:
                        self._stack.add(p)
                        self.files_loaded.append(p)
                        self._parse(p, self.vfs.read(p), dltx=True)
                    except Exception as e:
                        self.issues.append({'kind': 'unreadable', 'file': p, 'line': None, 'detail': str(e)})
                    finally:
                        self._stack.discard(p)
        self._stack.discard(rel)

    def _parse(self, rel, text, dltx):
        d = rel.rsplit('\\', 1)[0]
        cur = None
        for ln, raw in enumerate(text.splitlines(), 1):
            line = raw.split(';', 1)[0].split('//', 1)[0].rstrip() if not raw.lstrip().startswith('#include') else raw.strip()
            if not line.strip():
                continue
            m = _INC.match(line)
            if m:
                targets = self._expand(d, m.group(1))
                if not targets and '*' not in m.group(1):
                    self.issues.append({'kind': 'missing_include', 'file': rel, 'line': ln, 'detail': m.group(1)})
                for t in targets:
                    self.load(t, rel, ln)
                continue
            m = _SEC.match(line)
            if m:
                op, name, parents = m.group(1) or '', m.group(2).strip(), m.group(3)
                key = name.lower()
                if op == '!!':
                    self.sections.pop(key, None); cur = None; continue
                existing = self.sections.get(key)
                if op == '!':
                    if existing is None:
                        self.issues.append({'kind': 'dltx_missing_target', 'file': rel, 'line': ln, 'detail': name})
                        existing = self.sections[key] = Section(name, rel)
                    existing.mods.append(rel)
                    cur = existing
                elif op == '@':
                    if existing is None:
                        existing = self.sections[key] = Section(name, rel)
                    else:
                        existing.mods.append(rel)
                    cur = existing
                else:
                    if existing is not None:
                        self.issues.append({'kind': 'duplicate_section', 'file': rel, 'line': ln, 'detail': name,
                                            'other': existing.src})
                    cur = self.sections[key] = Section(name, rel)
                if parents is not None and parents.strip():
                    plist = [''.join(c for c in p if c.isprintable()).strip() for p in parents.split(',')]
                    plist = [p for p in plist if p]
                    # DLTX: in an override ('!' / '@') the parent list is added to the existing one,
                    # and '!name' in a parent list removes that parent instead of inheriting from it.
                    base = list(cur.parents) if op in ('!', '@') else []
                    for p in plist:
                        if p.startswith('!'):
                            base = [q for q in base if q.lower() != p[1:].strip().lower()]
                        elif p.lower() not in [q.lower() for q in base]:
                            base.append(p)
                    cur.parents = base
                continue
            if cur is None:
                continue
            if '=' in line:
                k, v = line.split('=', 1)
                k = k.strip(); v = v.strip()
            else:
                k, v = line.strip(), ''
            if not k:
                continue
            if k.startswith('!'):
                cur.keys.pop(k[1:].lower(), None); continue
            if k.startswith('>'):
                kk = k[1:].lower()
                old = cur.keys.get(kk, ('', rel))[0]
                cur.keys[kk] = ((old + ',' + v) if old else v, rel); continue
            if k.startswith('<'):
                kk = k[1:].lower()
                old = cur.keys.get(kk, ('', rel))[0]
                rem = {x.strip().lower() for x in v.split(',')}
                cur.keys[kk] = (','.join(x for x in old.split(',') if x.strip().lower() not in rem), rel); continue
            cur.keys[k.lower()] = (v, rel)

    # ---------- queries ----------
    def get(self, sec, key, _depth=0):
        s = self.sections.get(sec.lower())
        if s is None or _depth > 30:
            return None
        if key in s.keys:
            return s.keys[key]
        for p in reversed(s.parents):
            r = self.get(p, key, _depth + 1)
            if r is not None:
                return r
        return None

    def has_key(self, sec, key):
        return self.get(sec, key) is not None

    def missing_parents(self):
        out = []
        for s in self.sections.values():
            for p in s.parents:
                if p.lower() not in self.sections:
                    out.append((s, p))
        return out
