"""Vortex's deployment manifests for Subnautica, read-only.

Vortex writes one manifest per mod type: `vortex.deployment.<type>.json` in the folder it deploys to (the game folder for
the BepInEx pack, `BepInEx\\plugins` for plugins) and, in newer versions, `vortex.deployment.<type>.msgpack` in the
staging folder. Each entry is one deployed file and the staging folder of the mod it came from (`source`). Only the mod
that wins a file conflict is listed for that file, so two mods sharing a folder show up as two sources in one folder.

Staging folder names carry the Nexus id and version in one of two shapes:
  `Nautilus 1262 1.0.0-pre.56 2026-10-26T00-33Z Q8lTyK8cS`  (name, id, version, download time, random tag)
  `Archon-2509-1-4-3-1762876416`                            (name, id, version with dashes, unix time)
A `+2` suffix marks a second install of the same download.
"""
import json, os, re, struct

NEW = re.compile(r'^(?P<name>.+?) (?P<id>\d{1,6}) (?P<ver>\S+) \d{4}-\d\d-\d\dT\d\d-\d\dZ \S+?(?P<plus>\+\d+)?$')
OLD = re.compile(r'^(?P<name>.+?)-(?P<id>\d{1,6})-(?P<ver>[\w.]+(?:-[\w.]+)*?)-(?P<ts>1\d{9})(?P<plus>\+\d+)?$')


def parse_source(src):
    """'Nautilus 1262 1.0.0-pre.56 2026-...' -> {'name': 'Nautilus', 'id': '1262', 'version': '1.0.0-pre.56', 'plus': ''}.
    Names without an id (a hand-made archive, 'Terraforming_v145') keep the whole name and no id."""
    s = src or ''
    m = NEW.match(s)
    if m:
        return {'name': m.group('name').strip(), 'id': m.group('id'), 'version': m.group('ver'), 'plus': m.group('plus') or ''}
    m = OLD.match(s)
    if m:
        return {'name': m.group('name').strip(), 'id': m.group('id'), 'version': m.group('ver').replace('-', '.'),
                'plus': m.group('plus') or ''}
    return {'name': s, 'id': '', 'version': '', 'plus': ''}


def nice(src):
    p = parse_source(src)
    return ('%s %s' % (p['name'], p['version'])).strip()


# ---------------------------------------------------------------------------- a small MessagePack reader
def unpackb(b):
    """Enough of MessagePack for Vortex's manifests (maps, arrays, strings, numbers, bool, nil, bin)."""
    pos = [0]

    def rd(n):
        s = b[pos[0]:pos[0] + n]
        if len(s) < n:
            raise ValueError('msgpack: truncated')
        pos[0] += n
        return s

    def obj():
        c = rd(1)[0]
        if c <= 0x7f:
            return c
        if c >= 0xe0:
            return c - 0x100
        if 0x80 <= c <= 0x8f:
            return mp(c & 0x0f)
        if 0x90 <= c <= 0x9f:
            return [obj() for _ in range(c & 0x0f)]
        if 0xa0 <= c <= 0xbf:
            return rd(c & 0x1f).decode('utf-8', 'replace')
        if c == 0xc0:
            return None
        if c == 0xc2:
            return False
        if c == 0xc3:
            return True
        if c in (0xc4, 0xc5, 0xc6):
            n = struct.unpack('>' + 'BHI'[c - 0xc4], rd((1, 2, 4)[c - 0xc4]))[0]
            return rd(n)
        if c == 0xca:
            return struct.unpack('>f', rd(4))[0]
        if c == 0xcb:
            return struct.unpack('>d', rd(8))[0]
        if 0xcc <= c <= 0xcf:
            return struct.unpack('>' + 'BHIQ'[c - 0xcc], rd(1 << (c - 0xcc)))[0]
        if 0xd0 <= c <= 0xd3:
            return struct.unpack('>' + 'bhiq'[c - 0xd0], rd(1 << (c - 0xd0)))[0]
        if c in (0xd9, 0xda, 0xdb):
            n = struct.unpack('>' + 'BHI'[c - 0xd9], rd((1, 2, 4)[c - 0xd9]))[0]
            return rd(n).decode('utf-8', 'replace')
        if c in (0xdc, 0xdd):
            n = struct.unpack('>' + 'HI'[c - 0xdc], rd((2, 4)[c - 0xdc]))[0]
            return [obj() for _ in range(n)]
        if c in (0xde, 0xdf):
            n = struct.unpack('>' + 'HI'[c - 0xde], rd((2, 4)[c - 0xde]))[0]
            return mp(n)
        if c in (0xd4, 0xd5, 0xd6, 0xd7, 0xd8):        # fixext: skip
            rd(1 + (1, 2, 4, 8, 16)[c - 0xd4])
            return None
        if c in (0xc7, 0xc8, 0xc9):                    # ext: skip
            n = struct.unpack('>' + 'BHI'[c - 0xc7], rd((1, 2, 4)[c - 0xc7]))[0]
            rd(1 + n)
            return None
        raise ValueError('msgpack: byte 0x%02x not supported' % c)

    def mp(n):
        out = {}
        for _ in range(n):
            k = obj()
            out[k if isinstance(k, (str, int)) else str(k)] = obj()
        return out

    return obj()


def packb(o):
    """The writer the tests use to build a manifest (the console itself only reads)."""
    if o is None:
        return b'\xc0'
    if o is True:
        return b'\xc3'
    if o is False:
        return b'\xc2'
    if isinstance(o, int):
        if 0 <= o <= 0x7f:
            return bytes([o])
        return b'\xd3' + struct.pack('>q', o)
    if isinstance(o, float):
        return b'\xcb' + struct.pack('>d', o)
    if isinstance(o, str):
        e = o.encode('utf-8')
        return (bytes([0xa0 | len(e)]) if len(e) < 32 else b'\xdb' + struct.pack('>I', len(e))) + e
    if isinstance(o, (list, tuple)):
        return b'\xdd' + struct.pack('>I', len(o)) + b''.join(packb(x) for x in o)
    if isinstance(o, dict):
        return b'\xdf' + struct.pack('>I', len(o)) + b''.join(packb(k) + packb(v) for k, v in o.items())
    raise TypeError(type(o))


# ---------------------------------------------------------------------------- manifests
def _load(path):
    try:
        with open(path, 'rb') as fh:
            data = fh.read()
    except OSError:
        return None
    try:
        return unpackb(data) if path.lower().endswith('.msgpack') else json.loads(data.decode('utf-8-sig'))
    except (ValueError, UnicodeDecodeError, IndexError, struct.error):
        return None


def manifest(game_dir, staging, kind):
    """The newest manifest for one mod type ('bepinex-plugin', 'bepinex-5'), from the target folder (json) or the staging
    folder (msgpack), whichever Vortex wrote last. -> dict with 'files', 'deploymentTime', 'stagingPath', 'targetPath', 'from'."""
    cands = []
    if game_dir:
        for sub in ('', os.path.join('BepInEx', 'plugins'), os.path.join('BepInEx', 'patchers')):
            cands.append(os.path.join(game_dir, sub, 'vortex.deployment.%s.json' % kind))
    if staging:
        cands.append(os.path.join(staging, 'vortex.deployment.%s.msgpack' % kind))
        cands.append(os.path.join(staging, 'vortex.deployment.%s.json' % kind))
    best = None
    for c in cands:
        if not os.path.isfile(c):
            continue
        d = _load(c)
        if not isinstance(d, dict) or not isinstance(d.get('files'), list):
            continue
        t = d.get('deploymentTime') or 0
        if best is None or t > (best.get('deploymentTime') or 0):
            d['from'] = c
            best = d
    return best


def staging_from(game_dir):
    """The staging folder a deployment manifest in the game names, or None."""
    for kind in ('bepinex-plugin', 'bepinex-5'):
        for sub in ('', os.path.join('BepInEx', 'plugins')):
            d = _load(os.path.join(game_dir or '', sub, 'vortex.deployment.%s.json' % kind)) if game_dir else None
            if isinstance(d, dict) and d.get('stagingPath'):
                return d['stagingPath']
    return None


def analyse(man, target_dir):
    """Findings from one manifest: the same Nexus mod deployed in two versions, a mod whose DLL another mod replaced,
    manifest files missing on disk. -> dict of lists."""
    files = (man or {}).get('files') or []
    by_src, by_folder = {}, {}
    missing = []
    for f in files:
        rel = (f.get('relPath') or '').replace('/', '\\')
        src = f.get('source') or '?'
        by_src.setdefault(src, []).append(rel)
        top = rel.split('\\')[0] if '\\' in rel else ''
        if top:
            by_folder.setdefault(top.lower(), {}).setdefault(src, []).append(rel)
        if target_dir and not os.path.exists(os.path.join(target_dir, *rel.split('\\'))):
            missing.append(rel)
    by_id = {}
    for src in by_src:
        p = parse_source(src)
        if p['id']:
            by_id.setdefault(p['id'], []).append(src)
    twover = []
    for mid, srcs in by_id.items():
        vers = {parse_source(s)['version'] for s in srcs}
        if len(srcs) > 1 and (len(vers) > 1 or any(parse_source(s)['plus'] for s in srcs)):
            srcs = sorted(srcs, key=lambda s: len(by_src[s]))
            twover.append({'id': mid, 'name': parse_source(srcs[-1])['name'], 'sources': srcs,
                           'files': {s: by_src[s][:6] for s in srcs}})
    # Two different mods in one folder, where one of them has no DLL of its own at the folder's top level while the other
    # does: the other mod's DLL won the conflict and replaced the first mod's code (an "unofficial patch" over a newer
    # release). Shared author folders (Tobey\) are fine: each mod there keeps its own DLL.
    overwrite = []
    for folder, srcs in by_folder.items():
        ids = {parse_source(s)['id'] or s for s in srcs}
        if len(srcs) < 2 or len(ids) < 2:
            continue
        top = {s: [r for r in rels if r.count('\\') == 1 and r.lower().endswith('.dll')] for s, rels in srcs.items()}
        for s, rels in srcs.items():
            if top[s]:
                continue
            winners = [o for o in srcs if o != s and top[o] and parse_source(o)['id'] != parse_source(s)['id']]
            for w in winners:
                overwrite.append({'folder': rels[0].split('\\')[0], 'winner': w, 'main': s, 'dlls': top[w]})
    return {'sources': by_src, 'twover': twover, 'overwrite': overwrite, 'missing': missing}
