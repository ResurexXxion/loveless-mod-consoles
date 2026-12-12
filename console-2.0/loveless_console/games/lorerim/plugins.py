"""Skyrim SE plugin (.esp/.esm/.esl) reading for the LoreRim pack: headers, masters, light/master flags, and a fast
record walk (headers only, nothing decompressed). Read-only."""
import os, struct, mmap, collections

BASE = ('skyrim.esm', 'update.esm', 'dawnguard.esm', 'hearthfires.esm', 'dragonborn.esm')
PLUGIN_EXT = ('.esp', '.esm', '.esl')
FL_MASTER, FL_DELETED, FL_LIGHT, FL_COMPRESSED = 0x1, 0x20, 0x200, 0x40000


class Header:
    __slots__ = ('path', 'flags', 'masters', 'hedr', 'form', 'records', 'light', 'master')

    def __init__(self, path, flags, masters, hedr, form, records):
        self.path, self.flags, self.masters, self.hedr, self.form, self.records = path, flags, masters, hedr, form, records
        low = path.lower()
        self.light = bool(flags & FL_LIGHT) or low.endswith('.esl')
        self.master = bool(flags & FL_MASTER) or low.endswith(('.esm', '.esl'))


def _subrecords(body):
    i = 0
    while i + 6 <= len(body):
        t = body[i:i + 4]
        ln = struct.unpack_from('<H', body, i + 4)[0]
        yield t, body[i + 6:i + 6 + ln]
        i += 6 + ln


def read_header(path):
    """-> Header, or None when the file is not a TES4 plugin."""
    with open(path, 'rb') as f:
        h = f.read(24)
        if len(h) < 24 or h[:4] != b'TES4':
            return None
        size, flags = struct.unpack_from('<II', h, 4)
        form = struct.unpack_from('<H', h, 20)[0]
        body = f.read(size)
    masters, hedr, recs = [], None, None
    for t, d in _subrecords(body):
        if t == b'MAST':
            masters.append(d.rstrip(b'\0').decode('cp1252', 'replace'))
        elif t == b'HEDR' and len(d) >= 12:
            hedr, recs = struct.unpack_from('<fI', d)
            hedr = round(hedr, 2)
    return Header(path, flags, masters, hedr, form, recs)


def walk_records(path):
    """Yield (type, flags, formid, record_form_version, cell_label_or_None) for every record; cell label = the FormID of the
    innermost cell-children group (types 6/8/9) the record sits in."""
    with open(path, 'rb') as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    try:
        size = struct.unpack_from('<I', mm, 4)[0]
        pos, end, stack = 24 + size, len(mm), []
        while pos + 24 <= end:
            while stack and pos >= stack[-1][1]:
                stack.pop()
            typ = bytes(mm[pos:pos + 4])
            if typ == b'GRUP':
                gsz, label, gt = struct.unpack_from('<IIi', mm, pos + 4)
                stack.append((gt, pos + gsz, label))
                pos += 24
                continue
            dsz, rfl, fid = struct.unpack_from('<III', mm, pos + 4)
            ver = struct.unpack_from('<H', mm, pos + 20)[0]
            cell = next((g[2] for g in reversed(stack) if g[0] in (6, 8, 9)), None)
            yield typ.decode('ascii', 'replace'), rfl, fid, ver, cell
            pos += 24 + dsz
    finally:
        mm.close()


def resolve(fid, masters_lower, self_name, light):
    """FormID -> (origin plugin lower-case, local id), is_new."""
    mi = fid >> 24
    if mi < len(masters_lower):
        return (masters_lower[mi], fid & 0xFFFFFF), False
    return (self_name.lower(), fid & (0xFFF if light else 0xFFFFFF)), True


def read_lines(path):
    try:
        with open(path, encoding='utf-8-sig', errors='replace') as fh:
            return [l.rstrip('\r\n') for l in fh]
    except OSError:
        return []


class LoadOrder:
    """MO2 profile view of plugins: which mod provides each plugin, what is active, in which order."""

    def __init__(self, mods, mods_dir, data_dir, profile_dir, ccc=None):
        """mods: gamma.mo2.Mod list, highest priority first (read_modlist)."""
        self.owner = {}                  # plugin lower -> (mod name, full path); highest-priority provider wins
        for m in reversed([m for m in mods if m.enabled and not m.is_separator]):
            d = os.path.join(mods_dir, m.name)
            try:
                for fn in os.listdir(d):
                    if fn.lower().endswith(PLUGIN_EXT):
                        self.owner[fn.lower()] = (m.name, os.path.join(d, fn))
            except OSError:
                pass
        try:
            for fn in os.listdir(data_dir):
                if fn.lower().endswith(PLUGIN_EXT) and fn.lower() not in self.owner:
                    self.owner[fn.lower()] = ('<game Data>', os.path.join(data_dir, fn))
        except OSError:
            pass
        pl = [l.strip() for l in read_lines(os.path.join(profile_dir, 'plugins.txt')) if l.strip() and not l.startswith('#')]
        self.active = {l[1:].lower() for l in pl if l.startswith('*')} | set(BASE)
        self.inactive = [l for l in pl if not l.startswith('*')]
        for l in read_lines(ccc) if ccc else []:
            if l.strip().lower() in self.owner:
                self.active.add(l.strip().lower())
        lo = [l.strip() for l in read_lines(os.path.join(profile_dir, 'loadorder.txt')) if l.strip() and not l.startswith('#')]
        self.order = [p for p in lo if p.lower() in self.active]
        self.missing = [p for p in self.order if p.lower() not in self.owner]
        self.order = [p for p in self.order if p.lower() in self.owner]
        self.pos = {p.lower(): i for i, p in enumerate(self.order)}
        self._hdr = {}

    def header(self, plugin):
        k = plugin.lower()
        if k not in self._hdr:
            try:
                self._hdr[k] = read_header(self.owner[k][1])
            except (OSError, KeyError, struct.error):
                self._hdr[k] = None
        return self._hdr[k]

    def mod_of(self, plugin):
        return (self.owner.get(plugin.lower()) or ('?', ''))[0]

    def counts(self):
        full = light = 0
        for p in self.order:
            h = self.header(p)
            if h is None:
                continue
            if h.light:
                light += 1
            else:
                full += 1
        return full, light

    def master_problems(self):
        """-> (missing [(plugin, master)], late [(plugin, master)])"""
        missing, late = [], []
        for p in self.order:
            h = self.header(p)
            if h is None:
                continue
            for ms in h.masters:
                k = ms.lower()
                if k not in self.pos:
                    missing.append((p, ms))
                elif self.pos[k] > self.pos[p.lower()]:
                    late.append((p, ms))
        return missing, late

    def overrides(self, plugins_of_interest):
        """Record overrides: for each plugin of interest, who else overrides the same records and who wins.
        -> {plugin: {'overrides': n, 'wins': Counter(type), 'loses_to': {winner: Counter(type)}, 'deleted_wins': [(type, key)]}}"""
        want = {p.lower() for p in plugins_of_interest}
        recs = {}
        mine = collections.defaultdict(list)
        deleted = {}
        for idx, p in enumerate(self.order):
            h = self.header(p)
            if h is None:
                continue
            ml = [m.lower() for m in h.masters]
            try:
                for typ, rfl, fid, ver, cell in walk_records(self.owner[p.lower()][1]):
                    key, new = resolve(fid, ml, p, h.light)
                    if new:
                        continue
                    recs.setdefault(key, []).append((idx, p, typ))
                    if p.lower() in want:
                        mine[p].append((key, typ))
                        if rfl & FL_DELETED and typ in ('REFR', 'ACHR', 'NAVM', 'PGRE', 'PHZD'):
                            deleted[(p, key)] = typ
            except (OSError, struct.error):
                continue
        out = {}
        for p, keys in mine.items():
            wins, lose, dw = collections.Counter(), {}, []
            for key, typ in keys:
                winner = max(recs[key])[1]
                if winner == p:
                    wins[typ] += 1
                    if (p, key) in deleted:
                        dw.append((typ, '%s:%06X' % (key[0], key[1])))
                else:
                    lose.setdefault(winner, collections.Counter())[typ] += 1
            out[p] = {'overrides': len(keys), 'wins': wins, 'loses_to': lose, 'deleted_wins': dw}
        return out
