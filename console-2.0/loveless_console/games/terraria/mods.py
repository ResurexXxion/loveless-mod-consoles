"""tModLoader mods on disk: .tmod headers, enabled.json, the build tML picks per Workshop item, keybinds, pinned configs,
and the opt-in Workshop check. Everything here only reads.
"""
import os, re, io, json, glob, struct, time, zlib, hashlib

from loveless_console.core.util import load_json, read_text


# ------------------------------------------------------------------ .tmod files
def _read7(f):
    n = shift = 0
    while True:
        b = f.read(1)
        if not b:
            raise EOFError('truncated string')
        b = b[0]
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            break
        shift += 7
        if shift > 28:
            raise ValueError('bad string length')
    return f.read(n).decode('utf-8', 'replace')


def read_tmod(path, info=False):
    """-> {'name','ver','tml','path','refs','weak','disp'} from a .tmod header, or None.

    With info=True the Info entry is read too (dependencies and display name)."""
    try:
        with open(path, 'rb') as f:
            if f.read(4) != b'TMOD':
                return None
            tml = _read7(f)
            f.read(20 + 256 + 4)          # hash, signature, data length
            name, ver = _read7(f), _read7(f)
            r = {'name': name, 'ver': ver, 'tml': tml, 'path': path, 'refs': [], 'weak': [], 'disp': ''}
            if not info:
                return r
            n = struct.unpack('<i', f.read(4))[0]
            entries = []
            for _ in range(min(n, 200000)):
                fn = _read7(f)
                ln, cl = struct.unpack('<ii', f.read(8))
                entries.append((fn, ln, cl))
            off = f.tell()
            for fn, ln, cl in entries:
                if fn == 'Info':
                    f.seek(off)
                    raw = f.read(cl)
                    if cl != ln:
                        raw = zlib.decompress(raw, -15)
                    _parse_info(io.BytesIO(raw), r)
                    break
                off += cl
            return r
    except (OSError, EOFError, ValueError, struct.error, zlib.error):
        return None


def _parse_info(b, r):
    lists = {'dllReferences', 'modReferences', 'weakReferences', 'sortAfter', 'sortBefore'}
    strings = {'author', 'version', 'displayName', 'homepage', 'description', 'eacPath', 'buildVersion', 'languageVersion',
               'translationMod'}
    flags = {'noCompile', 'hideCode', 'hideResources', 'includeSource', 'includePDB', 'beta', 'playableOnPreview'}
    end = len(b.getvalue())
    while b.tell() < end:
        tag = _read7(b)
        if tag == '':
            break
        if tag in lists:
            items = []
            while True:
                x = _read7(b)
                if x == '':
                    break
                items.append(x)
            if tag == 'modReferences':
                r['refs'] = items
            elif tag == 'weakReferences':
                r['weak'] = items
        elif tag == 'side':
            b.read(1)
        elif tag in strings:
            v = _read7(b)
            if tag == 'displayName':
                r['disp'] = v
        elif tag.startswith('!') or tag in flags:
            pass
        else:
            break


def ver_key(v):
    p = [int(x) for x in re.split(r'[^\d]+', v or '') if x][:4]
    return tuple(p + [0] * (4 - len(p)))


def tml_version(tml_dir, client_log=None):
    """The running tML version (e.g. 2026.09.3.1) from the start of client.log, or ''."""
    if client_log and os.path.isfile(client_log):
        try:
            with open(client_log, encoding='utf-8', errors='replace') as fh:
                for _ in range(40):
                    l = fh.readline()
                    m = re.search(r'Starting tModLoader \w+ [\d.]+\+([\d.]+)', l)
                    if m:
                        return m.group(1)
        except OSError:
            pass
    return ''


def installed_mods(workshop_dir, user_dir, tml='', info=False):
    """{name: header} for every mod tML could load: per Workshop item the newest build not newer than the running
    tML (version folders like 2024.10), plus local mods in Mods\\ (they win)."""
    mods = {}
    tk = None
    if tml:
        p = tml.split('.')
        if len(p) >= 2:
            tk = ver_key(p[0] + '.' + p[1])
    if workshop_dir and os.path.isdir(workshop_dir):
        for item in os.listdir(workshop_dir):
            d = os.path.join(workshop_dir, item)
            if not os.path.isdir(d):
                continue
            cands = [((0, 0, 0, 0), f) for f in glob.glob(os.path.join(d, '*.tmod'))]
            for sd in os.listdir(d):
                if not re.fullmatch(r'\d{4}\.\d+', sd):
                    continue
                k = ver_key(sd)
                if tk and k > tk:
                    continue
                cands += [(k, f) for f in glob.glob(os.path.join(d, sd, '*.tmod'))]
            if not cands:
                continue
            k, best = max(cands)
            h = read_tmod(best, info)
            if not h:
                continue
            h.update({'from': 'Workshop', 'id': item, 'built': os.path.basename(os.path.dirname(best)) if k != (0, 0, 0, 0) else '?',
                      'mtime': _newest_mtime(d)})
            old = mods.get(h['name'])
            if old is None or ver_key(h['ver']) > ver_key(old['ver']):
                mods[h['name']] = h
    local = os.path.join(user_dir or '', 'Mods')
    if user_dir and os.path.isdir(local):
        for f in glob.glob(os.path.join(local, '*.tmod')):
            h = read_tmod(f, info)
            if h:
                h.update({'from': 'local', 'id': '', 'built': 'local', 'mtime': os.path.getmtime(f)})
                mods[h['name']] = h
    return mods


def _newest_mtime(d):
    t = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                t = max(t, os.path.getmtime(os.path.join(root, f)))
            except OSError:
                pass
    return t


def read_enabled(user_dir):
    """-> list of enabled mod names, or None when enabled.json is missing or unreadable."""
    p = os.path.join(user_dir or '', 'Mods', 'enabled.json')
    try:
        v = json.loads(read_text(p))
        return [str(x) for x in v] if isinstance(v, list) else None
    except (OSError, ValueError):
        return None


def config_sigs(user_dir):
    """Content hashes of the files a player edits (tML rewrites them on exit, so file times mean nothing)."""
    out = {}
    if not user_dir:
        return out
    files = [('ModConfigs\\' + os.path.basename(f), f) for f in glob.glob(os.path.join(user_dir, 'ModConfigs', '*.json'))]
    ip = os.path.join(user_dir, 'input profiles.json')
    if os.path.isfile(ip):
        files.append(('input profiles.json (keybinds)', ip))
    for k, p in files:
        try:
            with open(p, 'rb') as fh:
                out[k] = hashlib.sha256(fh.read()).hexdigest()[:16]
        except OSError:
            pass
    return out


def norm_display(n):
    """A mod's display name without tML chat tags: [c/ff0000:Text] -> Text, [i:123] -> ''."""
    x = re.sub(r'\[c/[0-9A-Fa-f]{6}:([^\]]*)\]', r'\1', n or '')
    return re.sub(r'\[i(/[^:\]]*)?:[^\]]*\]', '', x).strip()


def norm_name(n):
    return re.sub(r'[^\w]|_', '', norm_display(n).lower())


# ------------------------------------------------------------------ keybinds
def keybinds(user_dir):
    """-> (profile, [(action, key, is_mod)]) from "input profiles.json" ("Mod/Name" actions are mod keys), or None.

    Keys a player never touched in Controls may be missing from the file, so this sees what the file holds."""
    p = os.path.join(user_dir or '', 'input profiles.json')
    o = load_json(p, None)
    if not isinstance(o, dict):
        return None
    sel = str(o.get('Selected Profile') or '')
    if sel not in o:
        sel = 'Custom'
    prof = o.get(sel) or {}
    mk = prof.get('Mouse And Keyboard') or {}
    binds = []
    for action, keys in mk.items():
        for k in (keys if isinstance(keys, list) else [keys]):
            if k:
                binds.append((action, str(k), '/' in action))
    cfg = load_json(os.path.join(user_dir, 'config.json'), None)
    if isinstance(cfg, dict) and cfg.get('KeyFavoriteModifier'):
        binds.append(('FavoriteModifier (Settings)', str(cfg['KeyFavoriteModifier']), False))
    return sel, binds


def key_clashes(binds, ignore=()):
    """-> [(level, key, [actions])]: warn when two mod actions share a key, info when a mod shares one with vanilla."""
    by_key = {}
    for action, key, is_mod in binds:
        by_key.setdefault(key, []).append((action, is_mod))
    out = []
    ign = set(ignore or ())
    for key, acts in sorted(by_key.items()):
        names = sorted({a for a, _ in acts})
        mods = len({a for a, m in acts if m})
        if len(names) < 2 or not mods or key in ign or '+'.join(names) in ign:
            continue
        out.append(('warn' if mods >= 2 else 'info', key, names))
    return out


# ------------------------------------------------------------------ pinned config values
def check_pins(user_dir, pins):
    """settings.json "pins": {"FancyLighting_LightingConfig.json": {"UseHiDefFeatures": true}} -> drift lines."""
    out = []
    for fname, want in (pins or {}).items():
        if not isinstance(want, dict) or not fname.lower().endswith('.json'):
            continue
        p = os.path.join(user_dir or '', 'ModConfigs', fname)
        if not os.path.isfile(p):
            out.append('pinned config file is missing: ModConfigs\\%s (the mod is off, or its config was reset)' % fname)
            continue
        cur = load_json(p, None)
        if not isinstance(cur, dict):
            out.append('pinned config file could not be read: %s' % fname)
            continue
        for k, v in want.items():
            now = cur.get(k, '(not set: the mod uses its default)')
            if json.dumps(now, sort_keys=True) != json.dumps(v, sort_keys=True):
                out.append('config drifted from your pin: %s %s = %s (pinned %s)' % (fname, k, json.dumps(now)[:60], json.dumps(v)[:60]))
    return out


# ------------------------------------------------------------------ Workshop check (opt-in, public API, no key)
def workshop_details(ids, timeout=25):
    import urllib.request, urllib.parse
    out = {}
    ids = list(ids)
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        body = {'itemcount': str(len(chunk))}
        for j, x in enumerate(chunk):
            body['publishedfileids[%d]' % j] = x
        req = urllib.request.Request('https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/',
                                     data=urllib.parse.urlencode(body).encode(), headers={'User-Agent': 'loveless-mod-console'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8'))
        for d in (data.get('response') or {}).get('publishedfiledetails') or []:
            out[str(d.get('publishedfileid'))] = d
    return out


def workshop_findings(mods, enabled, details=None):
    """-> [(level, text)]: items gone from the Workshop, updates waiting, enabled mods not updated in 18+ months."""
    by_id = {m['id']: m for m in mods.values() if m.get('id')}
    if not by_id:
        return [('info', 'no Workshop mods found')]
    det = details if details is not None else workshop_details(by_id)
    out, waiting, gone, stale = [], 0, 0, []
    en = set(enabled or ())
    for i, m in sorted(by_id.items(), key=lambda kv: kv[1]['name'].lower()):
        d = det.get(i)
        if not d:
            continue
        on = m['name'] in en
        if int(d.get('result', 0)) != 1 or int(d.get('banned', 0) or 0):
            gone += 1
            out.append(('warn' if on else 'info', '%s (Workshop %s) is no longer public on the Workshop%s' % (
                m['name'], i, '. It still works from your copy, but it will get no fixes; look for a replacement.' if on else ' (not enabled).')))
            continue
        upd = float(d.get('time_updated') or 0)
        if m.get('mtime') and upd > m['mtime'] + 1800:
            waiting += 1
            if on:
                out.append(('info', 'update waiting on the Workshop: %s %s (Workshop %s, your copy %s). Steam downloads it when '
                                    'tModLoader starts.' % (m['name'], m['ver'], time.strftime('%b %d', time.localtime(upd)),
                                                            time.strftime('%b %d', time.localtime(m['mtime'])))))
        if on and upd and upd < time.time() - 548 * 86400:
            stale.append('%s (%s)' % (m['name'], time.strftime('%Y-%m', time.localtime(upd))))
    out.append(('info', 'Workshop check: %d items, %d with an update waiting, %d no longer public' % (len(det), waiting, gone)))
    if stale:
        out.append(('info', 'enabled mods with no Workshop update in 18+ months: ' + ', '.join(stale)))
    return out
