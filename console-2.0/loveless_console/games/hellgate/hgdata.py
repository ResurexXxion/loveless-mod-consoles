"""Hellgate: London game data, read-only, from the installed packs (Data\\*.idx + .dat).

Packs (worked out from the game exe's own pack code at 0x4b3f0, build 4756ba, 2026-11-26):
- .idx is encrypted with a keystream in 128-byte blocks. For block start B the 32 dwords are
  v0 = (B + 0x29a) * 0x10dcd + 0xf4559d5, v[i] = v[i-1] * 0x10dcd + 0xf4559d5 (mod 2^32); plain = cipher - key (mod 256).
- Index v4: 'nigh' magic, version, file count; 'spgh' string block (count, size, NUL-separated strings);
  'spgh' + (u16 length, u32 hash) per string; 'spgh' + 80-byte entries, each between 'oigh' markers:
  dwords 3-4 dat offset, 5 size, 6 compressed size (0 = stored, else zlib), 8 dir string, 9 file string,
  10-11 FILETIME. Where packs hold the same path, the newest FileTime wins (the game's rule).
- Revival Launcher writes an empty base index (0 files) beside a mod's _125 pack; that is fine.

Cooked excel tables (.txt.cooked): 'cxeh' header (28 bytes), 'cxeh' + string-block size + strings,
'cxeh' + row count + fixed-size rows. Each row starts with a 16-byte header. Column offsets used here were matched
against known values (stat codes in saves, Revival's text exports, the game's waypoint code) and include that header.

Everything degrades to raw codes when a table cannot be read.
"""
import glob, os, struct, zlib


class DataError(Exception):
    pass


# ------------------------------------------------------------------ packs
def _keystream(block):
    v = ((block + 0x29a) * 0x10dcd + 0xf4559d5) & 0xffffffff
    out = [v]
    for _ in range(31):
        v = (v * 0x10dcd + 0xf4559d5) & 0xffffffff
        out.append(v)
    return struct.pack('<32I', *out)


def decrypt(buf):
    out = bytearray(len(buf))
    for B in range(0, len(buf), 0x80):
        k = _keystream(B)
        n = min(0x80, len(buf) - B)
        out[B:B + n] = bytes((buf[B + j] - k[j]) & 0xff for j in range(n))
    return bytes(out)


def encrypt(buf):
    """The inverse of decrypt (used by the tests to build packs)."""
    out = bytearray(len(buf))
    for B in range(0, len(buf), 0x80):
        k = _keystream(B)
        n = min(0x80, len(buf) - B)
        out[B:B + n] = bytes((buf[B + j] + k[j]) & 0xff for j in range(n))
    return bytes(out)


def read_index(idx_path):
    with open(idx_path, 'rb') as fh:
        d = decrypt(fh.read())
    if len(d) < 28:
        raise DataError('%s: too short' % idx_path)
    magic, ver, fcount, smagic, scount, ssize = struct.unpack_from('<IIIIII', d, 0)
    if magic != 0x6867696e or smagic != 0x68677073:
        raise DataError('%s: not a v4 index' % os.path.basename(idx_path))
    strs = [s.decode('latin-1') for s in d[24:24 + ssize].split(b'\0')]
    o = 24 + ssize
    if d[o:o + 4] != b'spgh':
        raise DataError('%s: string hash block missing' % os.path.basename(idx_path))
    o += 4 + 6 * scount
    if d[o:o + 4] != b'spgh':
        raise DataError('%s: entry block missing' % os.path.basename(idx_path))
    o += 4
    files = []
    for k in range(fcount):
        w = struct.unpack_from('<20I', d, o + k * 80)
        if w[0] != 0x6867696f:
            raise DataError('%s: bad entry %d' % (os.path.basename(idx_path), k))
        files.append({'path': strs[w[8]] + strs[w[9]], 'offset': w[3] | (w[4] << 32), 'size': w[5], 'csize': w[6],
                      'filetime': w[10] | (w[11] << 32), 'pack': idx_path})
    return files


def pack_files(data_dir):
    """{lower-case game path: entry} across every Data\\*.idx (newest FileTime wins)."""
    best = {}
    for idx in sorted(glob.glob(os.path.join(data_dir, '*.idx'))):
        try:
            entries = read_index(idx)
        except (DataError, OSError, struct.error):
            continue
        for f in entries:
            key = f['path'].lower()
            if key not in best or f['filetime'] >= best[key]['filetime']:
                best[key] = f
    return best


def read_file(entry):
    with open(entry['pack'][:-4] + '.dat', 'rb') as fh:
        fh.seek(entry['offset'])
        raw = fh.read(entry['csize'] or entry['size'])
    return zlib.decompress(raw) if entry['csize'] else raw


# ------------------------------------------------------------------ cooked tables
class Table:
    def __init__(self, data):
        if data[:4] != b'cxeh' or data[28:32] != b'cxeh':
            raise DataError('not a cooked table')
        ssz = struct.unpack_from('<I', data, 32)[0]
        self.strings = data[36:36 + ssz]
        o = 36 + ssz
        if data[o:o + 4] != b'cxeh':
            raise DataError('row block missing')
        self.count = struct.unpack_from('<I', data, o + 4)[0]
        start = o + 8
        end = data.find(b'cxeh', start)
        if self.count == 0 or end < 0:
            raise DataError('no rows')
        self.rowsize = (end - start) // self.count
        self.rows = [data[start + i * self.rowsize:start + (i + 1) * self.rowsize] for i in range(self.count)]

    def i32(self, row, off):
        return struct.unpack_from('<i', self.rows[row], off)[0]

    def inline(self, row, off=16, n=64):
        return self.rows[row][off:off + n].split(b'\0')[0].decode('latin-1')

    def string(self, off):
        if not 0 <= off < len(self.strings):
            return ''
        end = self.strings.find(b'\0', off)
        return self.strings[off:end if end >= 0 else None].decode('latin-1')


# table path -> (name getter, code offset) for tables that only need code -> name
_SIMPLE = {
    'stats': ('data_common\\excel\\stats.txt.cooked', 'inline', 80),
    'difficulty': ('data\\excel\\difficulty.txt.cooked', 'inline', 80),
    'faction': ('data\\excel\\faction.txt.cooked', 'inline', 80),
    'quest': ('data\\excel\\quest.txt.cooked', 'inline', 80),
    'quest_status': ('data_common\\excel\\quest_status.txt.cooked', 'inline', 80),
    'levels': ('data\\excel\\levels.txt.cooked', 'inline', 144),
    'itemquality': ('data\\excel\\itemquality.txt.cooked', 'inline', 80),
    'items': ('data\\excel\\items.txt.cooked', 'strptr', 1484),
}
LEVEL_WAYPOINT_OFF = 0x158          # levels row: waypoint column (-1 = not a waypoint); the exe builds its list from it
PLAYERLEVEL_GROUP_OFF, PLAYERLEVEL_LEVEL_OFF, PLAYERLEVEL_XP_OFF, PLAYERLEVEL_STATPTS_OFF = 16, 20, 24, 48
STANDING_MIN_OFF, STANDING_MAX_OFF = 92, 96
PLAYER_CODE_OFF, PLAYER_MAXLEVEL_OFF = 1484, 1608   # players rows (unit data, like items): code, maxLevel


class GameData:
    """Lazy lookups. Every getter returns {} / [] when the table is missing, so callers fall back to raw codes."""

    def __init__(self, game_dir):
        self.data_dir = os.path.join(game_dir or '', 'Data')
        self._files = None
        self._cache = {}

    def _table(self, path):
        if path in self._cache:
            return self._cache[path]
        t = None
        try:
            if self._files is None:
                self._files = pack_files(self.data_dir)
            e = self._files.get(path.lower())
            if e:
                t = Table(read_file(e))
        except (DataError, OSError, zlib.error, struct.error):
            t = None
        self._cache[path] = t
        return t

    def names(self, which):
        """{code: name} for one of the _SIMPLE tables."""
        key = 'names:' + which
        if key in self._cache:
            return self._cache[key]
        path, how, code_off = _SIMPLE[which]
        t = self._table(path)
        out = {}
        if t:
            for i in range(t.count):
                try:
                    code = t.i32(i, code_off)
                    name = t.inline(i) if how == 'inline' else t.string(t.i32(i, 16))
                except struct.error:
                    continue
                if name and code not in out:
                    out[code] = name
        self._cache[key] = out
        return out

    def waypoints(self):
        """[(bit, level code, level name)]: levels with a waypoint, in table order (= the game's bit order)."""
        t = self._table(_SIMPLE['levels'][0])
        out = []
        if t:
            for i in range(t.count):
                if t.i32(i, LEVEL_WAYPOINT_OFF) != -1:
                    out.append((len(out), t.i32(i, _SIMPLE['levels'][2]), t.inline(i)))
        return out

    def player_levels(self):
        """{level: (xp needed, stat points gained at that level)} for player levels (all groups share one curve)."""
        t = self._table('data\\excel\\playerlevels.txt.cooked')
        groups = {}
        if t:
            for i in range(t.count):
                g = t.i32(i, PLAYERLEVEL_GROUP_OFF)
                groups.setdefault(g, {})[t.i32(i, PLAYERLEVEL_LEVEL_OFF)] = (t.i32(i, PLAYERLEVEL_XP_OFF),
                                                                            t.i32(i, PLAYERLEVEL_STATPTS_OFF))
        curves = list(groups.values())
        if not curves:
            return {}
        if any({k: v[0] for k, v in c.items()} != {k: v[0] for k, v in curves[0].items()} for c in curves[1:]):
            raise DataError('the player level groups have different experience curves')
        return curves[0]

    def max_level(self, player_code):
        """The class's maxLevel from the players table (Revival: 55; vanilla 50), or None when unknown."""
        t = self._table('data\\excel\\players.txt.cooked')
        if t:
            for i in range(t.count):
                if t.i32(i, PLAYER_CODE_OFF) == player_code:
                    v = t.i32(i, PLAYER_MAXLEVEL_OFF)
                    return v if v > 0 else None
        return None

    def standings(self):
        """[(name, min score, max score)] ascending."""
        t = self._table('data\\excel\\faction_standing.txt.cooked')
        if not t:
            return []
        return sorted(((t.inline(i), t.i32(i, STANDING_MIN_OFF), t.i32(i, STANDING_MAX_OFF)) for i in range(t.count)),
                      key=lambda r: r[1])
