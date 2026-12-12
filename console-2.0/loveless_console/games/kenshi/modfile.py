"""Kenshi .mod / .base reader and a load-order merge that follows the game's own loader.

File layout (types 16 and 17; Steam mods are one or the other): int type, [17: uint header length, the rest of the header is
skipped by it], int version, str author, str description, str dependencies, str references, [17: more header], int flags,
int record count, records. A record: uint size (or 0), int record type, int id, str name, str string id, uint flags (bit 0
MODIFIED, bit 1 RENAMED; type-16 files use 0x80000001 modified / 0x80000002 new / 0x80000003), then seven key/value tables
(bool u8, float, int, vec3, vec4, string, filename), reference lists (str list, int n, n x (str target, 3 ints; all three
int.MaxValue = removed)) and placed instances (str id, str target, 3 + 4 floats, int n, n x str).

Merge rules of the game (MeitouClient's format notes, docs/formats/fcs-mod.md, facts only; checked on the developer's install: 141
of the 142 "modified by X does not exist" warnings of a real 1,384-mod run predicted mod by mod): files load in mods.cfg
order after the base files; any record creates its id if it is not there yet, modified or not; the first definition's
record type is kept; a "REMOVED" bool deletes the record (a later record with that id starts it afresh); a modified record
whose id is not there yet logs "Item X (id) modified by M does not exist"; references merge by (list, target) and are
removed only when all three values are int.MaxValue; references to ids that do not exist stay in the list.
Read-only. Strings are read as UTF-8 (the game uses the ANSI code page; only names are shown).
"""
import re, struct

_I = struct.Struct('<i')
_F = struct.Struct('<f')
MAXI = 2147483647
BASE_FILES = ('gamedata.base', 'Newwworld.mod', 'Dialogue.mod', 'rebirth.mod')

# record types (the editor's itemType numbers) the checks name
TYPES = {0: 'Building', 1: 'Character', 4: 'Item', 18: 'Dialogue', 19: 'Dialogue line', 49: 'Vendor list', 52: 'Squad',
         62: 'Building function', 73: 'Dialogue package'}
ALL_TRADE_GOODS = '1013-gamedata.base'      # the global list every town's trade goods are built from


class ModError(Exception):
    pass


class _R:
    __slots__ = ('b', 'o')

    def __init__(self, b):
        self.b, self.o = b, 0

    def i(self):
        v = _I.unpack_from(self.b, self.o)[0]
        self.o += 4
        return v

    def f(self):
        self.o += 4

    def s(self):
        n = self.i()
        if n < 0 or self.o + n > len(self.b):
            raise ModError('bad string length %d at byte %d' % (n, self.o - 4))
        v = self.b[self.o:self.o + n]
        self.o += n
        return v.decode('utf-8', 'replace')

    def skip_s(self):
        n = self.i()
        if n < 0 or self.o + n > len(self.b):
            raise ModError('bad string length %d at byte %d' % (n, self.o - 4))
        self.o += n


def read_mod(path, files=False):
    """-> (header dict, [record dicts]). A record: type, name, sid, modified (bool), removed (bool), refs {list: [(target,
    removed)]}, and with files=True also files [file names its filename fields point at]. Other field values are skipped
    (not needed by the checks). Raises ModError on a damaged file."""
    with open(path, 'rb') as fh:
        b = fh.read()
    r = _R(b)
    try:
        t = r.i()
        if t not in (16, 17):
            raise ModError('file type %d (not 16 or 17)' % t)
        hsize = r.i() if t == 17 else None
        start = r.o
        ver = r.i()
        author = r.s()
        r.skip_s()
        deps = r.s()
        refs = r.s()
        if hsize is not None:
            r.o = start + hsize
        r.i()                                  # flags
        n = r.i()
        recs = []
        for _ in range(n):
            r.i()
            rtype = r.i()
            r.i()
            name = r.s()
            sid = r.s()
            flags = r.i()
            modified = (flags == -2147483647) if t == 16 else bool(flags & 1)
            removed = False
            for _k in range(r.i()):           # bools
                k = r.s()
                v = b[r.o]
                r.o += 1
                if v and k == 'REMOVED':
                    removed = True
            for size in (4, 4, 12, 16):       # float, int, vec3, vec4
                for _k in range(r.i()):
                    r.skip_s()
                    r.o += size
            for _k in range(r.i() * 2):       # strings
                r.skip_s()
            fnames = []
            for _k in range(r.i()):           # filenames: key, value
                r.skip_s()
                if files:
                    v = r.s()
                    if v:
                        fnames.append(v)
                else:
                    r.skip_s()
            lists = {}
            for _c in range(r.i()):
                cat = r.s()
                lst = []
                for _j in range(r.i()):
                    tgt = r.s()
                    v0, v1, v2 = struct.unpack_from('<3i', b, r.o)
                    r.o += 12
                    lst.append((tgt, v0 == MAXI and v1 == MAXI and v2 == MAXI))
                lists[cat] = lst
            for _j in range(r.i()):
                r.skip_s()
                r.skip_s()
                r.o += 28
                for _k in range(r.i()):
                    r.skip_s()
            rec = {'type': rtype, 'name': name, 'sid': sid, 'modified': modified, 'removed': removed, 'refs': lists}
            if files:
                rec['files'] = fnames
            recs.append(rec)
    except (struct.error, IndexError) as e:
        raise ModError('cut short at byte %d (%s)' % (r.o, e))
    if r.o > len(b):
        raise ModError('cut short at byte %d' % r.o)
    sp = lambda s: [x.strip() for x in s.split(',') if x.strip()]
    hdr = {'type': t, 'version': ver, 'author': author, 'deps': sp(deps), 'refs': sp(refs),
           'trailing': len(b) - r.o}
    return hdr, recs


def merge(files, progress=None, owners=None):
    """files: [(load position (0 = base), mod name, path)] in load order. -> dict:
       unreadable [(name, why)], orphans {mod: n}, orphan_examples [(mod, sid, name)],
       type_clashes [(sid, first mod, first type, first name, mod, type, name)],
       death_bad [(mod, owner name, target)], trade_removed [(mod, target)], trade_bad [(mod, target)],
       unresolved {mod: n}, records n.
    owners (a dict, filled when given) is for naming the mod behind a log line: 'names' {record name lower: {sid: [mod that
    made it, last mod that wrote it]}} and 'files' {file name lower: [mods whose filename fields point at it]}. Base files (position 0) are
    left out of both, so a base-game name or file maps to no mod."""
    if owners is not None:
        owners.setdefault('names', {})
        owners.setdefault('files', {})
    alive = {}           # sid -> (type, mod, name)
    first = {}           # sid -> (type, mod, name) of the first record ever (the type the game keeps)
    orphans, orphan_ex, clashes, unreadable = {}, [], [], []
    death_refs, trade_refs, all_refs = [], [], []
    nrec = 0
    for i, (pos, mod, path) in enumerate(files):
        if progress and i % 100 == 0:
            progress('%d / %d .mod files' % (i, len(files)))
        try:
            _h, recs = read_mod(path, files=owners is not None and pos > 0)
        except (OSError, ModError) as e:
            unreadable.append((mod, str(e)))
            continue
        for rec in recs:
            nrec += 1
            sid = rec['sid']
            if rec['modified'] and sid not in alive:
                orphans[mod] = orphans.get(mod, 0) + 1
                if len(orphan_ex) < 400:
                    orphan_ex.append((mod, sid, rec['name']))
            f = first.get(sid)
            if f is None:
                first[sid] = (rec['type'], mod, rec['name'])
            elif f[0] != rec['type'] and f[1] != mod:
                clashes.append((sid, f[1], f[0], f[2], mod, rec['type'], rec['name']))
            if sid not in alive:
                alive[sid] = (first[sid][0], mod, rec['name'])
            for cat, lst in rec['refs'].items():
                for tgt, rm in lst:
                    if cat == 'death items' and not rm:
                        death_refs.append((mod, rec['name'], tgt))
                    if sid == ALL_TRADE_GOODS and cat == 'items':
                        trade_refs.append((mod, tgt, rm))
                    if not rm:
                        all_refs.append((mod, tgt))
            if owners is not None:
                key = rec['name'].strip().lower()
                if pos == 0:
                    if key:
                        owners['names'].setdefault(key, {})[sid] = [None, None]
                elif key and not rec['removed']:
                    w = owners['names'].setdefault(key, {}).setdefault(sid, [mod, mod])
                    w[1] = mod
                    for f in rec.get('files') or ():
                        fl = re.split(r'[\\/]', f.strip())[-1].lower()
                        lst = owners['files'].setdefault(fl, []) if fl else None
                        if lst is not None and mod not in lst:
                            lst.append(mod)
            if rec['removed']:
                alive.pop(sid, None)
    # a death item or trade good that is gone, or is a building / building function (the October crash), is a crash risk
    death_bad = [(m, o, t) for m, o, t in death_refs if t not in alive or alive[t][0] in (0, 62)]
    trade_removed = [(m, t) for m, t, rm in trade_refs if rm]
    trade_bad = [(m, t) for m, t, rm in trade_refs if not rm and (t not in alive or alive[t][0] in (0, 62))]
    unresolved = {}
    for m, t in all_refs:
        if t not in alive:
            unresolved[m] = unresolved.get(m, 0) + 1
    return {'unreadable': unreadable, 'orphans': orphans, 'orphan_examples': orphan_ex, 'type_clashes': clashes,
            'death_bad': death_bad, 'trade_removed': trade_removed, 'trade_bad': trade_bad, 'unresolved': unresolved,
            'records': nrec, 'ids': len(alive)}


def type_name(t):
    return TYPES.get(t, 'type %d' % t)
