r"""Keybind clashes for Sons of the Forest (read-only).

Game keys: the default bindings in SonsOfTheForest_Data\resources.assets (Unity InputActionAsset, serialised InputBinding
records: name, id, path, interactions, processors, groups, action, flags). Rebinds made in the game's Controls menu are not read.
Mod keys: every setting in UserData\*.cfg (and one folder down) whose value is a key. Three spellings are in use and all map
to the Input System control name: RedLoader ("f4", "numpadEnter", "<Keyboard>/v"), Unity KeyCode (Nebula: "BackQuote",
"RightControl", "Keypad0") and mp3player's own ("Add", "Apostrophe").
CONTEXT lists mod keys that only act in one situation (a menu, a vehicle, a radio nearby); a clash where at most one side is
always-on is reported as "shared", not CLASH. Those situations come from setting names and mod pages: inferred, not tested."""
import fnmatch, json, mmap, os, re, struct

ASSET = os.path.join('SonsOfTheForest_Data', 'resources.assets')
PARSER = 2                               # bump when parse_game_binds changes, so the cache is rebuilt

_KEYS = ([chr(c) for c in range(97, 123)] + ['digit%d' % i for i in range(10)] + ['f%d' % i for i in range(1, 13)]
         + ['numpad%d' % i for i in range(10)]
         + 'numpadPlus numpadMinus numpadMultiply numpadDivide numpadEnter numpadPeriod numpadEquals space enter tab backquote '
           'quote semicolon comma period slash backslash leftBracket rightBracket minus equals upArrow downArrow leftArrow '
           'rightArrow leftShift rightShift leftCtrl rightCtrl leftAlt rightAlt leftMeta rightMeta contextMenu escape backspace '
           'pageDown pageUp home end insert delete capsLock numLock printScreen scrollLock pause'.split())
_MOUSE = ('leftButton', 'rightButton', 'middleButton', 'forwardButton', 'backButton')
CANON = {k.lower(): k for k in _KEYS}
CANON.update({'mouse:' + m.lower(): 'mouse:' + m for m in _MOUSE})
ALIAS = {'apostrophe': 'quote', 'leftcontrol': 'leftCtrl', 'rightcontrol': 'rightCtrl', 'return': 'enter', 'add': 'numpadPlus',
         'subtract': 'numpadMinus', 'multiply': 'numpadMultiply', 'divide': 'numpadDivide', 'decimal': 'numpadPeriod',
         'keypadplus': 'numpadPlus', 'keypadminus': 'numpadMinus', 'keypadmultiply': 'numpadMultiply', 'keypaddivide': 'numpadDivide',
         'keypadenter': 'numpadEnter', 'keypadperiod': 'numpadPeriod', 'keypadequals': 'numpadEquals', 'leftwindows': 'leftMeta',
         'rightwindows': 'rightMeta', 'leftcommand': 'leftMeta', 'rightcommand': 'rightMeta', 'altgr': 'rightAlt',
         'mouse0': 'mouse:leftButton', 'mouse1': 'mouse:rightButton', 'mouse2': 'mouse:middleButton',
         'mouse3': 'mouse:backButton', 'mouse4': 'mouse:forwardButton'}
ALIAS.update({'keypad%d' % i: 'numpad%d' % i for i in range(10)})
ALIAS.update({'alpha%d' % i: 'digit%d' % i for i in range(10)})
ALIAS.update({str(i): 'digit%d' % i for i in range(10)})
# Legacy UnityEngine.Input names (GunDamage and other mods that call Input.GetKeyDown(string)): "right shift", "[2]", "page down".
ALIAS.update({'[%d]' % i: 'numpad%d' % i for i in range(10)})
ALIAS.update({'[+]': 'numpadPlus', '[-]': 'numpadMinus', '[*]': 'numpadMultiply', '[/]': 'numpadDivide', '[.]': 'numpadPeriod',
              'right shift': 'rightShift', 'left shift': 'leftShift', 'right ctrl': 'rightCtrl', 'left ctrl': 'leftCtrl',
              'right alt': 'rightAlt', 'left alt': 'leftAlt', 'right cmd': 'rightMeta', 'left cmd': 'leftMeta',
              'page up': 'pageUp', 'page down': 'pageDown', 'up': 'upArrow', 'down': 'downArrow', 'left': 'leftArrow',
              'right': 'rightArrow', 'caps lock': 'capsLock', 'numlock': 'numLock', 'scroll lock': 'scrollLock'})
# A game binding on the generic modifier also covers both sides.
GENERIC = {'alt': ('leftAlt', 'rightAlt'), 'ctrl': ('leftCtrl', 'rightCtrl'), 'shift': ('leftShift', 'rightShift'),
           'meta': ('leftMeta', 'rightMeta')}
NEVER = {'escape'}                       # every menu closes on Esc; not a clash
KEYNAME = re.compile(r'(key|bind|hotkey|button)', re.I)
NOT_KEY = re.compile(r'(modifier|_active$|^use_|^enable|^logging|nudge|^show|switchkeys$|controller_)', re.I)

# Game actions that don't matter for a single-player clash: debug/console keys and multiplayer-only actions.
# ClearLogs sits with HistoryBack/HistoryForward/AutoComplete in the console's action map: it clears the console log.
DEBUG_ACTIONS = {'Console', 'HistoryBack', 'HistoryForward', 'AutoComplete', 'ClearLogs'}
MP_ACTIONS = {'PushToTalk', 'VoiceChat', 'PlayerList'}

# (glob on "file.cfg:section:setting", lowercase; None = always on). First match wins.
CONTEXT = [
    ('terrainbrush.cfg:*:toggle_brush_key', None),
    ('terrainbrush.cfg:*', 'with the terrain brush on'),
    ('_redloader.cfg:ingamebanking:*', 'looking at a bank (Banking)'),
    ('_redloader.cfg:ingameshops:*', 'looking at a shop or in its menu (Shops)'),
    ('_redloader.cfg:ingamesign:*', 'looking at a sign (Signs)'),
    ('_redloader.cfg:helimod:board_hotkey', 'next to the helicopter'),
    ('simpleelevator.cfg:*', 'at an elevator'),
    ('stonegate.cfg:*', 'placing a stone gate'),
    ('bettergolfcarts.cfg:*', 'driving a golf cart'),
    ('allterraingolfcart.cfg:*', 'driving a golf cart'),
    ('mp3player.cfg:*', 'within 10 m of a playing radio'),
    ('plantertweaks.cfg:*', 'looking at a planter'),
    ('nebulasnapselector.cfg:*', 'in build mode'),
    ('nebulamenu.cfg:vehicles:knightvboostkey', 'riding the Knight V'),
    ('nebulamenu.cfg:vehicles:flipkey', 'next to a tipped golf cart or Knight V'),
    ('nebulamenu.cfg:backpack:*', 'with the backpack open'),
    ('nebulamenu.cfg:logs:*', 'carrying logs'),
    ('scopeworks.cfg:*', 'aiming a scoped weapon'),
    ('sorter.cfg:*', 'in a storage container'),
    ('logsledautopickup.cfg:*', 'on the log sled'),
    ('nightvisiongogglescustomizer.cfg:*:*exposure*', 'wearing the goggles'),
]


def norm(value):
    """A config value -> canonical control name ('f4', 'numpadEnter', 'mouse:middleButton'), or None if it isn't a key."""
    v = (value or '').strip().strip('"').strip("'").strip()
    if not v:
        return None
    m = re.match(r'^<(Keyboard|Mouse|Gamepad)>/(.+)$', v, re.I)
    if m:
        dev, v = m.group(1).lower(), m.group(2)
        if dev == 'gamepad':
            return None
        if dev == 'mouse':
            return CANON.get('mouse:' + v.lower())
    low = v.lower()
    return ALIAS.get(low) or CANON.get(low)


def context_of(label):
    l = label.lower()
    for pat, note in CONTEXT:
        if fnmatch.fnmatch(l, pat):
            return note
    return None


# ---------------------------------------------------------------- game bindings (resources.assets)
def _str_at(buf, pos):
    """Unity serialised string at pos: int32 length, bytes, pad to 4. -> (text, next pos) or (None, pos)."""
    if pos + 4 > len(buf):
        return None, pos
    n = struct.unpack_from('<i', buf, pos)[0]
    if n < 0 or n > 512 or pos + 4 + n > len(buf):
        return None, pos
    s = bytes(buf[pos + 4:pos + 4 + n])
    try:
        t = s.decode('utf-8')
    except UnicodeDecodeError:
        return None, pos
    return t, pos + 4 + ((n + 3) & ~3)


def _name_before(buf, end):
    """The binding name ends at `end` (start of the id's length field). Search back for a consistent length prefix."""
    for n in range(0, 41):
        start = end - ((n + 3) & ~3) - 4
        if start < 0:
            break
        if struct.unpack_from('<i', buf, start)[0] == n:
            t, nxt = _str_at(buf, start)
            if t is not None and nxt == end and (not t or t.isprintable()):
                return t
    return ''


def parse_game_binds(buf):
    """bytes-like -> {control: [[action, kind], ...]}; kind: 'game', 'debug', 'mp', 'modifier' (part of a key combo)."""
    out = {}
    for m in re.finditer(rb'<(Keyboard|Mouse)>/([A-Za-z0-9]+)', buf):
        p = m.start()
        path = m.group(0)
        if p < 44 or struct.unpack_from('<i', buf, p - 4)[0] != len(path):
            continue                                   # a bare list of key names, not a binding record
        fields, pos = [], p - 4
        t, pos = _str_at(buf, pos)                     # path itself
        for _ in range(4):                             # interactions, processors, groups, action
            t, pos = _str_at(buf, pos)
            if t is None:
                break
            fields.append(t)
        if len(fields) < 4 or not fields[3] or not fields[3].isprintable():
            continue
        action = fields[3]
        flags = struct.unpack_from('<i', buf, pos)[0] if pos + 4 <= len(buf) else 0
        idlen = p - 4 - 40                             # the id is a 36-char GUID string: 4 + 36 bytes before the path
        name = _name_before(buf, idlen) if idlen > 0 and struct.unpack_from('<i', buf, idlen)[0] == 36 else ''
        dev, key = m.group(1).decode().lower(), m.group(2).decode()
        ctl = ('mouse:' + key) if dev == 'mouse' else (key if key.lower() in GENERIC else (norm(key) or key))
        if action.startswith('Debug') or action in DEBUG_ACTIONS:
            kind = 'debug'
        elif action in MP_ACTIONS:
            kind = 'mp'
        elif (flags & 8) and name.lower() in ('modifier', 'modifier1', 'modifier2'):
            kind = 'modifier'
        else:
            kind = 'game'
        for c in GENERIC.get(ctl.lower(), (ctl,)):
            ent = [action, kind]
            if ent not in out.setdefault(c, []):
                out[c].append(ent)
    return out


def game_binds(game, cache_file=None):
    """{control: [[action, kind]]} from the install, cached by the asset file's size + mtime. None if unreadable."""
    path = os.path.join(game or '', ASSET)
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = '%d:%d:%d' % (PARSER, st.st_size, int(st.st_mtime))
    if cache_file:
        try:
            with open(cache_file, encoding='utf-8') as fh:
                c = json.load(fh)
            if c.get('stamp') == stamp:
                return c['binds']
        except (OSError, ValueError, KeyError):
            pass
    with open(path, 'rb') as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        binds = parse_game_binds(mm)
    if cache_file:
        try:
            with open(cache_file, 'w', encoding='utf-8') as fh:
                json.dump({'stamp': stamp, 'binds': binds}, fh)
        except OSError:
            pass
    return binds


# ---------------------------------------------------------------- mod bindings (UserData)
def registered_names(redloader_log):
    """Setting names RedLoader reported as keybinds ("Registered keybind: name::<Keyboard>/x") in the last launch."""
    try:
        with open(redloader_log, encoding='utf-8', errors='replace') as fh:
            return {m.group(1).lower() for m in re.finditer(r'Registered keybind: ([^:\s]+)::', fh.read())}
    except OSError:
        return set()


def mod_binds(userdata, registered=()):
    """-> [(label 'File.cfg [section] setting', control)]. Inactive HotkeyCommands slots (command_N_active = false) are skipped."""
    out = []
    if not userdata or not os.path.isdir(userdata):
        return out
    files = []
    for f in sorted(os.listdir(userdata)):
        p = os.path.join(userdata, f)
        if f.lower().endswith('.cfg') and os.path.isfile(p):
            files.append((f, p))
        elif os.path.isdir(p):
            files += [(f + '/' + g, os.path.join(p, g)) for g in sorted(os.listdir(p)) if g.lower().endswith('.cfg')]
    reg = {r.lower() for r in registered}
    for rel, p in files:
        try:
            with open(p, encoding='utf-8-sig', errors='replace') as fh:
                text = fh.read()
        except OSError:
            continue
        sec, vals, order = '', {}, []
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            m = re.match(r'^\[(.+)\]$', s)
            if m:
                sec = m.group(1)
                continue
            m = re.match(r'^([^=\s]+)\s*=\s*(.*)$', s)
            if m:
                vals[(sec, m.group(1))] = m.group(2).strip()
                order.append((sec, m.group(1)))
        for sec, name in order:
            raw = vals[(sec, name)]
            if NOT_KEY.search(name) or raw.lower() in ('true', 'false'):
                continue
            pathy = raw.strip('"').startswith(('<Keyboard>', '<Mouse>'))
            if not (KEYNAME.search(name) or name.lower() in reg or pathy):
                continue
            if re.fullmatch(r'-?\d+(\.\d+)?', raw) and name.lower() not in reg:
                continue                          # a number ("button_size = 1"), not the digit key
            if vals.get((sec, name + '_active'), '').lower() == 'false':
                continue
            c = norm(raw)
            if c and c not in NEVER:
                out.append(('%s [%s] %s' % (rel, sec, name) if sec else '%s %s' % (rel, name), c))
    return out


def _ckey(label):
    """'File.cfg [sec] name' -> 'file.cfg:sec:name' for CONTEXT globs."""
    m = re.match(r'^(\S+)(?: \[(.*)\])? (\S+)$', label)
    return ('%s:%s:%s' % (m.group(1), m.group(2) or '', m.group(3))).lower() if m else label.lower()


def find_clashes(mods, game, ignore=None):
    """mods: [(label, control)]; game: {control: [[action, kind]]}.
    -> [(level, control, [participant, ...])]; level 'warn' (CLASH: two always-on users) or 'info' (shared)."""
    ign = {i.lower() for i in (ignore or [])}
    by = {}
    for label, c in mods:
        by.setdefault(c, []).append(label)
    res = []
    for c in sorted(by, key=str.lower):
        labels = by[c]
        acts = (game or {}).get(c, [])
        gameplay = sorted({a for a, k in acts if k == 'game'})
        quiet = sorted({'%s (%s)' % (a, {'debug': 'debug key', 'mp': 'multiplayer', 'modifier': 'combo modifier'}[k])
                        for a, k in acts if k != 'game'})
        if len(labels) + (1 if gameplay else 0) < 2:
            continue
        if c.lower() in ign or any(l.lower() in ign for l in labels):
            continue
        # The game counts once: vanilla actions sharing a key with each other are the game's own design.
        always = [l for l in labels if context_of(_ckey(l)) is None] + (['game'] if gameplay else [])
        parts = ['%s%s' % (l, '' if context_of(_ckey(l)) is None else '  (only %s)' % context_of(_ckey(l))) for l in labels]
        parts += ['game: ' + a for a in gameplay] + ['game: ' + q for q in quiet]
        res.append(('warn' if len(always) >= 2 else 'info', c, parts))
    return res


def report(mods, game, ignore=None):
    """Lines for --keybinds / the console's keybind view."""
    out = []
    if game is None:
        out.append('(game bindings not read: SonsOfTheForest_Data\\resources.assets not found)')
    out.append('%d mod keys in UserData; %d game keys read (defaults, not rebinds made in Controls)'
               % (len(mods), len(game or {})))
    cl = find_clashes(mods, game, ignore)
    if not any(lv == 'warn' for lv, _, _ in cl):
        out.append('no key is used by two always-on actions')
    for lv, c, parts in sorted(cl, key=lambda x: (x[0] != 'warn', x[1].lower())):
        out.append('%s  %s' % ('CLASH ' if lv == 'warn' else 'shared', c))
        out += ['        ' + p for p in parts]
    side = []
    for label, c in mods:
        q = sorted({'%s (%s)' % (a, {'debug': 'debug key', 'mp': 'multiplayer'}[k]) for a, k in (game or {}).get(c, [])
                    if k in ('debug', 'mp')})
        if q and not any(k == 'game' for _, k in (game or {}).get(c, [])):
            side.append('  %-16s %s  AND  game: %s' % (c, label, ', '.join(q)))
    if side:
        out.append('mod keys on a multiplayer or debug game key (no clash in single player; check them for co-op):')
        out += sorted(side)
    out.append('"shared" = at most one side is always on; the others only act in the situation shown (inferred from the mod).')
    out.append('To silence one, add the key or the setting ("File.cfg [section] setting") to "key_clash_ignore" in settings.json.')
    return out
