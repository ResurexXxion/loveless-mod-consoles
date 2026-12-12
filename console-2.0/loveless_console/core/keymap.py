"""One keymap for every game.

Lowercase letters and symbols mean the same thing in every console. A game pack may only add CAPITAL letters
that are not listed here (for example FS25's P = modpack plan), so muscle memory carries from game to game.
"""

# key: (label, action name). The UI looks the action up on itself, then on the pack.
CORE = {
    '?': ('this help', 'help'),
    'q': ('quit', 'quit'),
    's': ('session summary', 'summary'),
    't': ('load timeline', 'timeline'),
    'e': ('recent problems, with what to do', 'recent'),
    'n': ('only NEW problems', 'recent_new'),
    'x': ('problems grouped by mod', 'by_mod'),
    'k': ('pre-flight results', 'preflight'),
    'K': ('run the pre-flight again', 'preflight_rerun'),
    'u': ('what changed since the last good run', 'changes'),
    'b': ('remember this setup as good', 'bless'),
    'd': ('run history', 'history'),
    'm': ('crash dumps', 'dumps'),
    'h': ('Windows events (hardware, driver, crashes)', 'events'),
    'g': ('GPU / RAM / disk now', 'hardware'),
    'j': ('keybind clashes', 'keybinds'),
    'w': ('write the HTML report and open it', 'report'),
    'S': ('share for help: a report with your name and paths removed', 'share'),
    'a': ('copy the logs into the session now', 'snapshot'),
    'B': ('back up all saves now', 'backup_saves'),
    'V': ('video memory ledger', 'vram'),
    'O': ('online update check', 'online'),
    'L': ('launch the game', 'launch'),
    'y': ('Gamer / Dev view', 'toggle_view'),
    'l': ('cycle the level filter', 'cycle_level'),
    'v': ('show / hide routine lines', 'toggle_noise'),
    'r': ('raw log lines on / off', 'toggle_raw'),
    'p': ('pause', 'pause'),
    'c': ('clear the screen', 'clear'),
    'f': ('include filter (regex)', 'filter_include'),
    'z': ('exclude filter (regex)', 'filter_exclude'),
    'o': ('open the data folder', 'open_data'),
    'i': ('paths and setup info', 'info'),
}

ORDER = ['s', 't', 'e', 'n', 'x', 'k', 'K', 'u', 'b', 'd', 'm', 'h', 'g', 'j', 'w', 'S', 'a', 'B', 'V', 'O', 'L',
         'y', 'l', 'v', 'r', 'p', 'c', 'f', 'z', 'o', 'i', '?', 'q']


def merge(pack_keys):
    """Core keys + a pack's extra keys. A pack key that collides with a core key is refused loudly at import time."""
    out = dict(CORE)
    for k, v in (pack_keys or {}).items():
        if k in CORE:
            raise ValueError('game pack key %r collides with the standard keymap (%s)' % (k, CORE[k][0]))
        if not (len(k) == 1 and k.isupper()):
            raise ValueError('game pack keys must be single capital letters, got %r' % k)
        out[k] = v
    return out


def help_text(keys, available=None, cols=2, width=50):
    """Keys laid out in columns. `available` (a set of action names) hides keys this game can't use."""
    items = []
    order = ORDER + sorted(k for k in keys if k not in ORDER)
    for k in order:
        if k not in keys:
            continue
        label, action = keys[k]
        if available is not None and action not in available:
            continue
        items.append('%s  %s' % (k, label))
    rows = (len(items) + cols - 1) // cols
    lines = []
    for r in range(rows):
        cells = [items[c * rows + r] for c in range(cols) if c * rows + r < len(items)]
        lines.append('  ' + ''.join(x[:width - 1].ljust(width) for x in cells).rstrip())
    return '\n'.join(lines)
