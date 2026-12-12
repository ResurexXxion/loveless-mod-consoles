"""Reading two known Kenshi crashes further, from the registers and the memory a crash dump keeps.

Both were worked out on 2026-10-21/22 from the developer's dumps (Kenshi 1.0.65, crashDump1.0.65_x64.zip) by reading the game code
around the fault; the offsets are for that build, so the readers only act on those exact addresses.

* kenshi_x64.exe+0x622A8A: building a character's "death items". Each entry becomes an item; an entry that points at a record
  which is missing or is not an item gives no item, and the game writes into it anyway. R13+0x40 holds the character's data
  record (name as a std::string at +0x28, record type at +0x50); R12 is the position of the bad entry in the merged list.
  Seen: "Settler's Dog" (gastronom's "15-test.mod", a building, listed as a death item).
* kenshi_x64.exe+0x69B94: writing a town's saved state, in its "trade goods" table, an entry with no item. R13 is the town
  (name std::string at +0x18), RDI points at the text "trade goods". The town is only where the save stopped: the empty
  entry comes from the global "all trade goods" list (seen: a mod that removes entries from it).
"""
import struct

DEATH_ITEMS = 0x622A8A
TOWN_STATE = 0x69B94
REC_TYPES = {1: 'Character', 76: 'AnimalCharacter'}


def _u64(b, o):
    return struct.unpack_from('<Q', b, o)[0]


def _std_string(dump, head, off):
    """An MSVC std::string at head[off:]: text inline when capacity < 16, else behind a pointer. -> (text or None, length)."""
    n, cap = _u64(head, off + 0x10), _u64(head, off + 0x18)
    if not 0 < n < 200:
        return None, n
    if cap < 16:
        return head[off: off + min(n, 15)].decode('utf-8', 'replace'), n
    p = dump.mem(_u64(head, off), n)
    return (p.decode('utf-8', 'replace') if p is not None else None), n


def _is_game(dump):
    return (dump.info.get('module') or '').lower().startswith('kenshi_x64')


def death_items(dump):
    if not _is_game(dump) or dump.info.get('offset') != DEATH_ITEMS:
        return []
    out = ['Known Kenshi crash: building a character\'s "death items" list, one entry of which is missing or is not an item.']
    r13, r12 = dump.reg('r13'), dump.reg('r12')
    p = dump.mem(r13 + 0x40, 8) if r13 is not None else None
    head = dump.mem(_u64(p, 0), 0x60) if p is not None else None
    if head is None:
        out.append('The character record was not kept in the dump, so it cannot be named.')
        return out
    kind = struct.unpack_from('<i', head, 0x50)[0]
    tn = REC_TYPES.get(kind, 'record type %d' % kind)
    name, n = _std_string(dump, head, 0x28)
    if name:
        out.append('Character being built: "%s" (%s).' % (name, tn))
    else:
        out.append('Character being built: a %s whose name is %d characters long (the text was not kept).' % (tn, n))
    if r12 is not None:
        out.append('Its death-items list has a bad entry at position %d of the merged list. Look at the mods that edit this '
                   'character\'s death items for an entry that points at something that is not an item.' % ((r12 & 0xFFFF) + 1))
    return out


def town_state(dump):
    if not _is_game(dump) or dump.info.get('offset') != TOWN_STATE:
        return []
    out = ['Known Kenshi crash: saving a town\'s state, its "trade goods" table holds an entry with no item.']
    rdi, r13 = dump.reg('rdi'), dump.reg('r13')
    k = dump.mem(rdi, 11) if rdi is not None else None
    if k != b'trade goods':
        out.append('(The "trade goods" text was not kept in the dump, so this match is weaker.)')
    head = dump.mem(r13, 0x40) if r13 is not None else None
    name = _std_string(dump, head, 0x18)[0] if head is not None else None
    out.append(('First town it reached: "%s".' % name) if name else 'The town was not kept in the dump.')
    out.append('The town is only where the save stopped: every town gets the empty entry from the global "all trade goods" list, '
               'so look at the mods that edit that list (one that removes entries is the first suspect), not at this town\'s mod.')
    return out


READERS = (death_items, town_state)
