"""Known-good baseline: "what changed since it last worked".

A pack's fingerprint() returns a plain dict:
    {'items':    {name: version-or-signature, ...},   # mods, plugins, DLLs, ASIs
     'order':    [name, ...],                         # load order, if the game has one
     'settings': {key: value, ...},                   # config values worth tracking
     'files':    {label: signature, ...},             # game exe/build id, key config files
     'game':     'version string'}
diff() turns two fingerprints into readable lines.
"""
import time

from .util import load_json, save_json


def diff(old, new):
    """-> list of (kind, text). kinds: game, added, removed, updated, order, setting, file"""
    out = []
    if not old:
        return out
    if old.get('game') and new.get('game') and old['game'] != new['game']:
        out.append(('game', 'game updated: %s -> %s (mods that hook the game code break first)' % (old['game'], new['game'])))
    oi, ni = old.get('items', {}), new.get('items', {})
    for n in sorted(set(ni) - set(oi)):
        out.append(('added', 'added/enabled: %s' % n))
    for n in sorted(set(oi) - set(ni)):
        out.append(('removed', 'removed/disabled: %s' % n))
    for n in sorted(set(oi) & set(ni)):
        if oi[n] != ni[n]:
            out.append(('updated', 'changed: %s %s -> %s' % (n, _short(oi[n]), _short(ni[n]))))
    oo = [x for x in old.get('order', []) if x in ni]
    no = [x for x in new.get('order', []) if x in oi]
    if oo and no and oo != no:
        moved = [x for i, x in enumerate(no) if i >= len(oo) or oo[i] != x]
        out.append(('order', 'load order changed (%d moved), first: %s' % (len(moved), ', '.join(moved[:3]))))
    os_, ns = old.get('settings', {}), new.get('settings', {})
    for k in sorted(set(os_) | set(ns)):
        if os_.get(k) != ns.get(k):
            out.append(('setting', '%s: %s -> %s' % (k, _short(os_.get(k)), _short(ns.get(k)))))
    of, nf = old.get('files', {}), new.get('files', {})
    for k in sorted(set(of) | set(nf)):
        if of.get(k) != nf.get(k):
            out.append(('file', '%s %s' % (k, 'appeared' if k not in of else 'is gone' if k not in nf else 'changed')))
    return out


def _short(v):
    s = '-' if v is None else str(v)
    return s if len(s) <= 40 else s[:37] + '...'


class Baseline:
    def __init__(self, path):
        self.path = path

    def last_good(self):
        return load_json(self.path, None)

    def bless(self, fp, reason='manual'):
        fp = dict(fp)
        fp['when'] = time.strftime('%Y-%m-%d %H:%M:%S')
        fp['reason'] = reason
        save_json(self.path, fp)
        return fp

    def changes(self, fp_now):
        old = self.last_good()
        return old, diff(old, fp_now) if old else []
