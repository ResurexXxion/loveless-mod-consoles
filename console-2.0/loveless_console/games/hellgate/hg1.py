"""Hellgate: London single-player save (.hg1): read and edit a character's stats.

The format comes from Reanimator r1135's open source (Revival Team: hellgate/UnitObject.cs, UnitObjectStats.cs,
CharacterFile.cs, common/BitBuffer.cs). A save is a 16-byte 'RGMH' header, then the character unit at byte 0x2028 as an
LSB-first bit stream. Items are nested units in the same stream. In a save (stat context 0, "codes") every stat carries its
own bit widths, so nothing here needs the game's data tables.

Stat values are stored as raw + offset where a stat has one ('level' is stored +8: a level-3 character holds 11).
values(), value() and set() work in real values; stat() returns the raw number.

Edits:
- A stat the save already has is rewritten in place, inside its own bit width: nothing else in the file moves.
- Stats with parameters (waypoints, faction scores, quest states) are only ever edited in place. One the save lacks
  is refused, not inserted.
- A stat the save lacks (the game leaves out stats that are 0, e.g. unspent skill points) is appended to the character's
  stat list. Everything after it moves by the same number of bits, so the unit's bit count and every absolute bit offset
  in the stream (the hotkey bookmark, each unit's item-end offset and the end-flag offset) are moved too, and the whole
  file is parsed again and checked before it is written.
"""
import struct

UNIT_OFFSET = 0x2028
MAGIC = 0x484D4752
FLAG_OBJECT, FLAG_ITEM, FLAG_HOTKEYS = 0x67616C46, 0x2B523460, 0x91103A74

# stat codes (STATS table "code"; the same in the base game, Nagahaku, Lost London and Revival tables)
STATS = {
    'level': 0x3030, 'experience': 0x3632, 'experience_prev': 0x3732, 'experience_next': 0x3832,
    'gold': 0x3532, 'stat_points': 0x3932, 'skill_points': 0x7534,
    'strength': 0x5530, 'accuracy': 0x4730, 'stamina': 0x4b30, 'willpower': 0x4d30,
}
# value bit widths and upper limits from the STATS table (valbits; maxSet where the table sets one). Only these stats
# may be inserted when missing; all of them have offset 0. 'level' is never inserted (every character has it).
STAT_BITS = {'gold': 24, 'stat_points': 10, 'skill_points': 12, 'strength': 10, 'accuracy': 10, 'stamina': 10,
             'willpower': 10, 'experience': 32, 'experience_prev': 32, 'experience_next': 32}
STAT_MAX = {'gold': 9999999}
LABELS = {'gold': 'Palladium', 'stat_points': 'Stat points', 'skill_points': 'Skill points', 'strength': 'Strength',
          'accuracy': 'Accuracy', 'stamina': 'Stamina', 'willpower': 'Willpower', 'level': 'Level',
          'experience': 'Experience'}

# stats with parameters (codes from the STATS table)
WAYPOINT_FLAGS = 0x5034      # params (word = waypoint bit // 32, difficulty code); value = 32 waypoint bits
FACTION_SCORE = 0x3536       # params (faction code); value = score (standings run 0..2500)
QUEST_STATUS = 0x4635        # params (quest code, difficulty code); value = quest_status code
ITEM_QUALITY = 0x7832
FACTION_MAX = 2500


class ParseError(Exception):
    pass


class Bits:
    """The unit's bit stream as a Python int (bit i of the stream = bit i of the int)."""

    def __init__(self, data):
        self.n = len(data) * 8
        self.v = int.from_bytes(data, 'little')
        self.pos = 0

    def read(self, n):
        if n <= 0:
            return 0
        if self.pos + n > self.n:
            raise ParseError('read past the end of the save (bit %d)' % self.pos)
        x = (self.v >> self.pos) & ((1 << n) - 1)
        self.pos += n
        return x


def _stat(b, version, out):
    st = {'start': b.pos, 'code': b.read(16)}
    nparams = b.read(2)
    pbits = [0, 0, 0, 0]
    for i in range(nparams):
        if not b.read(1):
            continue
        pbits[i] = b.read(6)
        f = b.read(2)
        if f & 1:
            b.read(3)
        if f & 2:
            b.read(1)
        if not b.read(1):
            b.read(16)
    st['vbits'] = b.read(6)
    vf = b.read(3)
    st['shift'] = b.read(4) if vf & 1 else 0
    st['offset'] = b.read(12) if vf & 2 else 0
    if vf & 4:
        b.read(1)
    if b.read(2) == 0:
        b.read(16)
    count = b.read(8 if version <= 7 else 10) if b.read(1) else 1
    st['pbits'] = pbits
    st['values'] = []
    for _ in range(count):
        ps = [b.read(n) for n in pbits]
        st['values'].append({'params': ps, 'bitpos': b.pos, 'raw': b.read(st['vbits'])})
    out.append(st)


def _stats(b, top=True):
    blk = {'version': b.read(16), 'context': b.read(3), 'stats': []}
    if blk['version'] != 0x0A or blk['context'] != 0:
        raise ParseError('unexpected stats header (version 0x%X, context %d)' % (blk['version'], blk['context']))
    sel = []
    for _ in range(b.read(6)):
        b.read(16)
        for _ in range(b.read(16)):
            _stat(b, blk['version'], sel)
    blk['count_pos'] = b.pos
    for _ in range(b.read(16)):
        _stat(b, blk['version'], blk['stats'])
    blk['insert_pos'] = b.pos              # end of the main stat list: a new stat goes here
    if top:
        for _ in range(b.read(8)):
            b.read(16)                     # Reanimator reads 5 bits here but writes 16; the saves have 16
            _stats(b, top=False)
    return blk


def _unit(b, offsets, depth=0):
    """Read one unit object. offsets collects (field_bit_pos, value) of every absolute bit offset in the stream."""
    u = {'start': b.pos, 'version': b.read(16), 'context': b.read(8)}
    if u['version'] not in (0xBF, 0xCD, 0xCF):
        raise ParseError('unit version 0x%X not supported' % u['version'])
    nbf = b.read(8)
    bf = b.read(32) if nbf == 1 else (b.read(32) | (b.read(32) << 32)) if nbf == 2 else 0
    t = lambda bit: bool(bf >> bit & 1)
    u['bitfield'] = bf
    if t(0x1D):
        u['bitcount_pos'] = b.pos
        u['bitcount'] = b.read(32)
    if t(0x00):
        u['flag'] = b.read(32)
        if u['flag'] not in (FLAG_OBJECT, FLAG_ITEM):
            raise ParseError('bad begin flag %08X at bit %d' % (u['flag'], b.pos - 32))
    if t(0x1C):
        b.read(96)
    if t(0x1F):
        for _ in range(max(b.read(4) - 8, 0)):
            b.read(32)
    if t(0x20):
        for _ in range(b.read(8)):
            b.read(16)
    u['bookmarks'] = []
    if t(0x1B):
        for _ in range(b.read(5)):
            b.read(16)
            p = b.pos
            v = b.read(32)
            u['bookmarks'].append((p, v))
            offsets.append((p, v))
    if t(0x05):
        b.read(32)
    u['type'] = b.read(4)
    u['code'] = b.read(16)
    if t(0x17) and u['version'] > 0xB2:
        b.read(64)
    if t(0x01) or t(0x03):
        if b.read(1):
            if t(0x02):
                b.read(32)
            b.read(40)
            b.read(64)
        else:
            b.read(32 + 9 * 32 + 10 + 64)
    if t(0x06) and not b.read(1):
        raise ParseError('unexpected unit flag (bit 06)')
    if t(0x09):
        b.read(8)
    if t(0x07):
        b.read(16)
    if t(0x08):
        n = b.read(8)
        u['name'] = bytes(b.read(8) for _ in range(n * 2)).decode('utf-16-le', 'replace')
    if t(0x0A):
        for _ in range(b.read(8)):
            b.read(16)
            if u['version'] >= 0xCF:
                b.read(64)                 # 0xCF saves (a later client) carry 64 more bits per state
    if u['context'] > 2 and u['context'] != 7:
        if b.read(1):
            b.read(4)
    b.read(1)                               # is dead
    if t(0x0D):
        u['stats'] = _stats(b)
    elif t(0x14):
        b.read(16)
        if t(0x1E):
            b.read(3)
    if b.read(1):                           # appearance
        for _ in range(b.read(3)):
            if t(0x0F):
                b.read(32)
            b.read(16)
            if t(0x22):
                b.read(8)
            if t(0x18):
                for _ in range(b.read(4 if u['version'] > 0xC0 else 3)):
                    b.read(32)
        b.read(16)
        if t(0x16):
            b.read(64)
        if t(0x23):
            b.read(16)
        if t(0x11):
            for _ in range(b.read(4)):
                b.read(16)
        for _ in range(b.read(3)):
            b.read(16)
        for _ in range(b.read(4)):
            b.read(8)
        if t(0x10):
            for _ in range(b.read(16)):
                b.read(16)
                if b.read(1):
                    b.read(2)
    u['items'] = []
    if t(0x12):
        p = b.pos
        u['item_end'] = (p, b.read(32))
        offsets.append(u['item_end'])
        for _ in range(b.read(10)):
            u['items'].append(_unit(b, offsets, depth + 1))
        if u['item_end'][1] != b.pos:
            raise ParseError('item block ends at bit %d, the save says %d' % (b.pos, u['item_end'][1]))
    if t(0x1A):
        u['hotkeys_pos'] = b.pos
        if b.read(32) != FLAG_HOTKEYS:
            raise ParseError('hotkey section not found at bit %d' % (b.pos - 32))
        p = b.pos
        u['end_offset'] = (p, b.read(32))
        offsets.append(u['end_offset'])
        for _ in range(b.read(6)):
            b.read(16)
            n = b.read(4)
            if n > 2:
                raise ParseError('unexpected hotkey layout')
            for _ in range(n):
                if b.read(1):
                    b.read(32)
            for _ in range(b.read(4)):
                if b.read(1):
                    b.read(32)
            b.read(32)
        if u['end_offset'][1] != b.pos:
            raise ParseError('end flag at bit %d, the save says %d' % (b.pos, u['end_offset'][1]))
    u['end_flag'] = b.read(32)
    if u['end_flag'] not in (u.get('flag'), FLAG_ITEM):
        raise ParseError('end flag %08X does not match (bit %d)' % (u['end_flag'], b.pos - 32))
    u['end'] = b.pos
    if 'bitcount' in u and u['bitcount'] != u['end'] - u['start']:
        raise ParseError('unit is %d bits, the save says %d' % (u['end'] - u['start'], u['bitcount']))
    return u


class Save:
    def __init__(self, data):
        if len(data) < UNIT_OFFSET + 8:
            raise ParseError('file too small for a Hellgate save')
        magic, ver = struct.unpack_from('<II', data, 0)
        if magic != MAGIC or ver != 1:
            raise ParseError('not a Hellgate save')
        self.head = bytes(data[:UNIT_OFFSET])
        self.bits = Bits(data[UNIT_OFFSET:])
        self.offsets = []
        self.unit = _unit(self.bits, self.offsets)
        if self.unit.get('type') != 1:
            raise ParseError('the save does not hold a player character')
        for p, v in self.unit['bookmarks']:
            if v != self.unit.get('hotkeys_pos'):
                raise ParseError('bookmark points at bit %d, hotkeys are at %d' % (v, self.unit.get('hotkeys_pos')))

    @property
    def name(self):
        return self.unit.get('name') or '?'

    def _single(self, code, stats=None):
        for st in (stats if stats is not None else self.unit['stats']['stats']):
            if st['code'] == code and len(st['values']) == 1 and not any(st['pbits']):
                return st
        return None

    def stat(self, key):
        """(raw value, bit width) of a single-value stat, or None when the save does not have it."""
        st = self._single(STATS[key] if isinstance(key, str) else key)
        return (st['values'][0]['raw'], st['vbits']) if st else None

    def value(self, key):
        """The real value of a single-value stat (raw minus the stat's offset); 0 when the save leaves it out."""
        st = self._single(STATS[key] if isinstance(key, str) else key)
        return st['values'][0]['raw'] - st['offset'] if st else 0

    def values(self):
        return {k: self.value(k) for k in STATS}

    def limit(self, key):
        st = self._single(STATS[key])
        bits, off = (st['vbits'], st['offset']) if st else (STAT_BITS[key], 0)
        return min((1 << bits) - 1 - off, STAT_MAX.get(key, 1 << 62))

    def set(self, key, value):
        value = int(value)
        if key not in STAT_BITS and key != 'level':
            raise ValueError('%s cannot be edited here' % key)
        st = self._single(STATS[key])
        low = 1 if key == 'level' else 0
        if value < low or value > self.limit(key):
            raise ValueError('%s must be %d to {:,}'.format(self.limit(key)) % (LABELS.get(key, key), low))
        if st:
            v = st['values'][0]
            raw = value + st['offset']
            self._put(v['bitpos'], st['vbits'], raw)
            v['raw'] = raw
            return
        if key not in STAT_BITS:
            raise ValueError('this save has no %s stat to change' % key)
        if value == 0:
            return
        self._insert_stat(STATS[key], STAT_BITS[key], value)

    # -------------------------------------------------------------- level
    def set_level(self, level, curve, grant_stat_points=False, max_level=None):
        """Set the character level and put experience at that level's threshold.

        curve = {level: (xp needed, stat points gained at that level)} from the playerlevels table.
        experience_prev = the level's threshold, experience_next = the next one (the game's own pattern in every save
        checked). grant_stat_points adds the stat points of each level gained (never takes any away).
        Returns the number of stat points added."""
        level = int(level)
        if self._single(STATS['level']) is None:
            raise ValueError('this save has no level stat')
        top = min(max(curve) if curve else 0, self.limit('level'), max_level or 1 << 30)
        if not curve or level not in curve or level > top:
            raise ValueError('level must be 1 to %d' % top)
        old = self.value('level')
        xp = curve[level][0]
        nxt = curve.get(level + 1, curve[level])[0]
        added = sum(curve[l][1] for l in range(old + 1, level + 1) if l in curve) if grant_stat_points else 0
        self.set('level', level)
        self.set('experience', xp)
        self.set('experience_prev', xp)
        self.set('experience_next', nxt)
        if added:
            self.set('stat_points', min(self.value('stat_points') + added, self.limit('stat_points')))
        return added

    # -------------------------------------------------------------- stats with parameters
    def entries(self, code):
        """[(params, real value)] of a stat with parameters ([] when the save does not have it)."""
        for st in self.unit['stats']['stats']:
            if st['code'] == code:
                return [(tuple(v['params']), v['raw'] - st['offset']) for v in st['values']]
        return []

    def set_entry(self, code, params, value):
        """Rewrite one parametrised value in place. Refuses an entry the save lacks or a value that does not fit."""
        params = tuple(params)
        for st in self.unit['stats']['stats']:
            if st['code'] != code:
                continue
            for v in st['values']:
                if tuple(v['params']) == params:
                    raw = int(value) + st['offset']
                    if raw < 0 or raw >= 1 << st['vbits']:
                        raise ValueError('value does not fit (0 to %d)' % ((1 << st['vbits']) - 1 - st['offset']))
                    self._put(v['bitpos'], st['vbits'], raw)
                    v['raw'] = raw
                    return
        raise ValueError('the save has no such entry; only entries it already has can be changed')

    def waypoints(self, difficulty):
        """Raw 32-bit waypoint mask (word 0) for a difficulty code, or None when the save has none for it."""
        for params, val in self.entries(WAYPOINT_FLAGS):
            if params[0] == 0 and params[1] == difficulty:
                return val
        return None

    def set_waypoints(self, difficulty, mask):
        self.set_entry(WAYPOINT_FLAGS, self._params_for(WAYPOINT_FLAGS, (0, difficulty)), mask)

    def factions(self):
        """[(faction code, score)]."""
        return [(p[0], v) for p, v in self.entries(FACTION_SCORE)]

    def set_faction(self, faction, score):
        score = int(score)
        if not 0 <= score <= FACTION_MAX:
            raise ValueError('faction score must be 0 to %d' % FACTION_MAX)
        self.set_entry(FACTION_SCORE, self._params_for(FACTION_SCORE, (faction,)), score)

    def quests(self):
        """[(quest code, difficulty code, status code)]."""
        return [(p[0], p[1], v) for p, v in self.entries(QUEST_STATUS)]

    def _params_for(self, code, prefix):
        for params, _ in self.entries(code):
            if params[:len(prefix)] == tuple(prefix):
                return params
        raise ValueError('the save has no such entry; only entries it already has can be changed')

    # -------------------------------------------------------------- items (read only)
    def items(self):
        """[(depth, unit type, code, level, quality code)] for every unit carried, nested units after their owner.
        Unit type 4 is an item, 2 a monster (pets)."""
        out = []

        def walk(units, depth):
            for u in units:
                stats = u.get('stats', {}).get('stats', [])
                lv = self._single(STATS['level'], stats)
                q = self._single(ITEM_QUALITY, stats)
                out.append((depth, u.get('type'), u.get('code'), lv['values'][0]['raw'] - lv['offset'] if lv else None,
                            q['values'][0]['raw'] if q else None))
                walk(u.get('items', []), depth + 1)
        walk(self.unit['items'], 0)
        return out

    # -------------------------------------------------------------- bit surgery
    def _put(self, pos, n, value):
        mask = ((1 << n) - 1) << pos
        self.bits.v = (self.bits.v & ~mask) | (value << pos)

    def _get(self, pos, n):
        return (self.bits.v >> pos) & ((1 << n) - 1)

    def _insert_stat(self, code, vbits, value):
        # code(16) params(2)=0 valbits(6) valflags(3)=0 table(2)=1 (none) multiple(1)=0 value(vbits)
        fields = [(code, 16), (0, 2), (vbits, 6), (0, 3), (1, 2), (0, 1), (value, vbits)]
        new, n = 0, 0
        for v, w in fields:
            new |= v << n
            n += w
        blk = self.unit['stats']
        at = blk['insert_pos']
        old = self.bits.v
        low = old & ((1 << at) - 1)
        self.bits.v = low | (new << at) | ((old >> at) << (at + n))
        self.bits.n += n
        # stat count (before the insert point, so it does not move)
        self._put(blk['count_pos'], 16, self._get(blk['count_pos'], 16) + 1)
        # the unit's total bit count
        self._put(self.unit['bitcount_pos'], 32, self.unit['bitcount'] + n)
        # every absolute offset that points past the insert point; fields past it moved too
        for p, v in self.offsets:
            if v >= at:
                self._put(p + n if p >= at else p, 32, v + n)
        self._reparse()

    def _reparse(self):
        nbytes = (self.bits.n + 7) // 8
        data = self.head + (self.bits.v & ((1 << self.bits.n) - 1)).to_bytes(nbytes, 'little')
        fresh = Save(data)                   # raises ParseError if anything is out of place
        self.__dict__.update(fresh.__dict__)

    def to_bytes(self):
        nbytes = (self.bits.n + 7) // 8
        return self.head + self.bits.v.to_bytes(nbytes, 'little')
