"""Checks that belong to one player's setup rather than to FS25 in general.

- fill types: the game takes at most 1023 (with Production Revamp; 511 without). The last archived session log says how many
  each mod loaded and which ones were refused; mods removed since free their share. An estimate, labelled as one.
- height types: the tip-heap types the newest savegame registered, against the map's limit ("height_type_cap" in settings).
- an audit folder ("audit_dir" in settings): mods an audit removed that are back in the mods folder (a ModHub download
  brings them back), and patched mods whose file no longer matches the patch (a ModHub update overwrote it).
"""
import glob
import hashlib
import json
import os
import re

RX_LOADED = re.compile(r'Info: Loaded (\d+) fill types from mod: (\S+)')
RX_REFUSED = re.compile(r"Error: FillTypeManager\.addFillType too many fill types\. Only (\d+) fill types are supported\. "
                        r"Ignoring '([^']+)'")
RX_AVAILABLE = re.compile(r'Available mod: .*\) (\S+)\s*$')
RX_HEIGHT = re.compile(r'<tipTypeMapping\b')


def latest_session_log(sessions_dir):
    """Newest archived session log that got as far as loading mods -> (path, session folder name) or (None, None)."""
    if not sessions_dir or not os.path.isdir(sessions_dir):
        return None, None
    for d in sorted(os.listdir(sessions_dir), reverse=True):
        for p in sorted(glob.glob(os.path.join(sessions_dir, d, 'logs', '*log*.txt'))):
            try:
                with open(p, encoding='utf-8', errors='replace') as fh:
                    if any('Load mod:' in line for line in fh):
                        return p, d
            except OSError:
                continue
    return None, None


def read_fill_types(path):
    """-> {'loaded': {mod: n}, 'refused': [names], 'limit': int|None, 'available': set(mod names in that session)}"""
    loaded, refused, limit, avail = {}, [], None, set()
    with open(path, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            m = RX_LOADED.search(line)
            if m:
                loaded[m.group(2)] = loaded.get(m.group(2), 0) + int(m.group(1))
                continue
            m = RX_REFUSED.search(line)
            if m:
                limit = int(m.group(1))
                if m.group(2) not in refused:
                    refused.append(m.group(2))
                continue
            m = RX_AVAILABLE.search(line)
            if m:
                avail.add(m.group(1))
    return {'loaded': loaded, 'refused': refused, 'limit': limit, 'available': avail}


def fill_type_estimate(ft, installed):
    """What the last session's numbers mean for the mods folder as it is now."""
    installed = set(installed)
    removed = {k: v for k, v in ft['loaded'].items() if not k.startswith('pdlc_') and k not in installed}
    freed = sum(removed.values())
    added = sorted(installed - ft['available']) if ft['available'] else []
    refused = len(ft['refused'])
    return {'refused': refused, 'limit': ft['limit'], 'removed': removed, 'freed': freed, 'added': added,
            'spare': (freed - refused) if refused else None}


def fill_type_finding(ft, est, session, finding):
    top = sorted(((v, k) for k, v in ft['loaded'].items()), reverse=True)[:12]
    items = ['%s: %d' % (k, v) for v, k in top]
    if est['removed']:
        items = ['removed since: ' + ', '.join('%s (%d)' % kv for kv in sorted(est['removed'].items(), key=lambda kv: -kv[1]))] + items
    if est['added']:
        items.insert(0, '%d mod(s) added since that session; their fill types are not counted: %s' % (
            len(est['added']), ', '.join(est['added'][:8]) + (' ...' if len(est['added']) > 8 else '')))
    if not est['refused']:
        return finding('info', 'limits', 'Fill types: none refused in the last session (%s)' % session, items,
                       'The counts are the mods that log "Loaded N fill types"; the game\'s own types are not listed.')
    spare = est['spare']
    lvl = 'error' if spare <= 0 or est['added'] else 'info'
    head = ('Fill types (estimate): the last session (%s) hit the %s limit and refused %d; mods removed since free %d, '
            % (session, est['limit'] or '?', est['refused'], est['freed']))
    head += ('so about %d spare now' % spare) if spare > 0 else ('so it is still about %d over' % -spare)
    return finding(lvl, 'limits', head, items,
                   'A refused fill type takes everything that uses it with it; Realistic Livestock RM registers its male '
                   'breeds last, so those animals are dropped from the save. Refused last time: %s.' % ', '.join(ft['refused'][:10]),
                   'Play one session and read the log: no "too many fill types" line means it fits.' if spare > 0 else
                   'Remove a mod that adds many fill types (the list shows the biggest) before loading a real save.')


def height_finding(savegames, cap, finding):
    """savegames: dicts with 'path', 'slot', 'name', 'mtime' (newest first is not assumed)."""
    rows = []
    for sg in savegames:
        p = os.path.join(sg.get('path') or sg.get('dir') or '', 'densityMapHeight.xml')
        try:
            with open(p, encoding='utf-8', errors='replace') as fh:
                n = sum(1 for line in fh if RX_HEIGHT.search(line))
        except OSError:
            continue
        rows.append((sg.get('mtime', 0), sg.get('slot'), sg.get('name'), n))
    if not rows:
        return None
    rows.sort(reverse=True)
    _, slot, name, n = rows[0]
    items = ['%s "%s": %d' % (s, nm, k) for _, s, nm, k in rows]
    if not cap:
        return finding('info', 'limits', 'Height types: %d in %s "%s" (the last save)' % (n, slot, name), items,
                       'Set "height_type_cap" in settings.json to the map\'s limit to get a warning near it.')
    lvl = 'error' if n >= cap else ('warn' if n >= cap - 10 else 'info')
    return finding(lvl, 'limits', 'Height types: %d of %d in %s "%s" (the last save)' % (n, cap, slot, name), items,
                   'Tip-heap types beyond the map\'s limit are refused, and mods that need them switch off.',
                   'Remove mods that add heap types, or use a map with a bigger limit.' if lvl != 'info' else '')


def _sha256(path, cache):
    st = os.stat(path)
    key = '%s|%d|%d' % (os.path.basename(path), st.st_size, int(st.st_mtime))
    if key in cache:
        return cache[key]
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    cache[key] = h.hexdigest()
    return cache[key]


def audit_findings(audit_dir, mods_dir, installed, cache_path, finding):
    """prior_losers.txt names back in the mods folder; manifest.tsv 'patched' rows whose zip changed."""
    out = []
    if not audit_dir or not os.path.isdir(audit_dir):
        return out
    installed = set(installed)
    pl = os.path.join(audit_dir, 'prior_losers.txt')
    if os.path.isfile(pl):
        with open(pl, encoding='utf-8', errors='replace') as fh:
            losers = [x.strip() for x in fh if x.strip() and not x.startswith('#')]
        back = [x for x in losers if x in installed]
        if back:
            out.append(finding('warn', 'audit', '%d mod(s) the audit removed are back in the mods folder' % len(back), back,
                               'Usually a ModHub download or "update all" bringing back a duplicate or a losing copy. '
                               'Audit: %s' % audit_dir, 'Move them out again (the audit report says which copy was kept).'))
    man = os.path.join(audit_dir, 'manifest.tsv')
    if not os.path.isfile(man) or not mods_dir:
        return out
    try:
        with open(cache_path, encoding='utf-8') as fh:
            cache = json.load(fh)
    except (OSError, ValueError):
        cache = {}
    lost, upd = [], []
    with open(man, encoding='utf-8', errors='replace') as fh:
        for line in fh:
            f = line.rstrip('\n').split('\t')
            if len(f) < 6 or f[1] != 'patched':
                continue
            m = re.search(r'orig ([0-9a-f]{64}) new ([0-9a-f]{64})', f[5])
            z = os.path.join(mods_dir, f[0] + '.zip')
            if not m or not os.path.isfile(z):
                continue
            try:
                h = _sha256(z, cache)
            except OSError:
                continue
            if h == m.group(2):
                continue
            (lost if h == m.group(1) else upd).append('%s (%s fix: %s)' % (f[0], f[2], f[4][:90]))
    try:
        with open(cache_path, 'w', encoding='utf-8') as fh:
            json.dump(cache, fh)
    except OSError:
        pass
    if lost:
        out.append(finding('error', 'audit', 'Patched mods are back to the broken original', lost,
                           'The original file came back (re-downloaded), so the fix is gone.',
                           'Copy the patched zip in again (the manifest\'s undo column has both paths).'))
    if upd:
        out.append(finding('warn', 'audit', 'Patched mods were replaced by a newer version', upd,
                           'A ModHub update overwrote the patch. The author may have fixed it, or not.',
                           'Check the new version: the console\'s log rules show the same error again if it is still broken.'))
    return out
