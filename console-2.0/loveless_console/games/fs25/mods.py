"""FS25 mods folder scanner, savegame reader, pre-flight checks, memory budget and modpack plan progress.

Ported from FS25 Console 1.x (fs25con/mods.py). Read-only: never writes into the game, the mods folder or a savegame;
the scan cache lives in the console's own data folder.
"""
import os, re, time, zipfile, json
import xml.etree.ElementTree as ET

from loveless_console.core.util import decode, human_size
from . import rules as kb

VALID_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
TEX_EXT = ('.dds', '.png')
GEO_EXT = ('.i3d.shapes',)
MAPDATA_EXT = ('.grle', '.gdm', '.obj')   # density/terrain layers inside maps
SOUND_EXT = ('.ogg', '.wav')
CACHE_VERSION = 1


def ver_key(v):
    parts = [int(x) for x in re.findall(r'\d+', v or '')][:4]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts)


class ModInfo:
    FIELDS = ('name', 'is_zip', 'size', 'mtime', 'valid_name', 'has_moddesc', 'nested_dir', 'desc_version', 'version', 'title',
              'author', 'multiplayer', 'deps', 'store_items', 'scripts', 'is_map', 'map_ids', 'tex', 'geo', 'mapdata', 'sound',
              'lua', 'files', 'error', 'nested_zips')

    def __init__(self, path):
        self.path = path
        base = os.path.basename(path)
        self.is_zip = base.lower().endswith('.zip')
        self.name = base[:-4] if self.is_zip else base
        self.size = 0
        self.mtime = 0
        self.valid_name = bool(VALID_NAME.match(self.name))
        self.has_moddesc = False
        self.nested_dir = None      # 'FS25_X/modDesc.xml' inside the zip instead of at the root
        self.nested_zips = []
        self.desc_version = None
        self.version = ''
        self.title = ''
        self.author = ''
        self.multiplayer = None
        self.deps = []
        self.store_items = 0
        self.scripts = 0
        self.is_map = False
        self.map_ids = []
        self.tex = 0
        self.geo = 0
        self.mapdata = 0
        self.sound = 0
        self.lua = 0
        self.files = 0
        self.error = ''

    @property
    def kind(self):
        if self.is_map:
            return 'map'
        if self.store_items and (self.tex + self.geo) > 2 * 1024 ** 2:
            return 'content'
        if self.scripts or self.lua:
            return 'script'
        return 'content' if self.store_items else 'other'

    @property
    def vram_bytes(self):
        """Upper estimate of video memory if everything in the mod were in the world at once: textures + mesh data
        (+ terrain/density layers for maps). Scripts ~0."""
        v = self.tex + self.geo
        if self.is_map:
            v += self.mapdata
        return v

    def to_dict(self):
        d = {k: getattr(self, k) for k in self.FIELDS}
        d['nested_zips'] = self.nested_zips[:5]
        d['kind'] = self.kind
        d['vram_bytes'] = self.vram_bytes
        return d


def _parse_moddesc(mi, data):
    try:
        root = ET.fromstring(decode(data).encode('utf-8'))
    except ET.ParseError as e:
        mi.error = 'modDesc.xml is not valid XML (%s)' % e
        return
    mi.has_moddesc = True
    try:
        mi.desc_version = int(root.get('descVersion') or 0) or None
    except ValueError:
        mi.desc_version = None
    mi.version = (root.findtext('version') or '').strip()
    t = root.find('title')
    if t is not None:
        mi.title = ((t.findtext('en') or t.findtext('de') or (t.text or '')) or '').strip()
    mi.author = (root.findtext('author') or '').strip()
    mp = root.find('multiplayer')
    if mp is not None:
        mi.multiplayer = (mp.get('supported') or '').lower() == 'true'
    for d in root.iter('dependency'):
        if d.text and d.text.strip():
            mi.deps.append(d.text.strip())
    for _ in root.iter('storeItem'):
        mi.store_items += 1
    for _ in root.iter('sourceFile'):
        mi.scripts += 1
    for tag in ('specializations', 'vehicleTypes', 'placeableTypes'):
        el = root.find(tag)
        if el is not None and len(el):
            mi.scripts += 1
    maps = root.find('maps')
    if maps is not None:
        for m in maps.findall('map'):
            mi.is_map = True
            mi.map_ids.append(m.get('id') or '')


def _tally(mi, name, size):
    n = name.lower()
    mi.files += 1
    if n.endswith(GEO_EXT):
        mi.geo += size
    elif n.endswith(TEX_EXT):
        mi.tex += size
    elif n.endswith(MAPDATA_EXT):
        mi.mapdata += size
    elif n.endswith(SOUND_EXT):
        mi.sound += size
    elif n.endswith('.lua'):
        mi.lua += 1


def scan_mod(path):
    mi = ModInfo(path)
    try:
        st = os.stat(path)
        mi.mtime = st.st_mtime
        if mi.is_zip:
            mi.size = st.st_size
            with zipfile.ZipFile(path) as z:
                desc = None
                for info in z.infolist():
                    nm = info.filename.replace('\\', '/')
                    if nm.endswith('/'):
                        continue
                    _tally(mi, nm, info.file_size)
                    low = nm.lower()
                    if low == 'moddesc.xml':
                        desc = info
                    elif low.endswith('/moddesc.xml') and low.count('/') == 1 and mi.nested_dir is None:
                        mi.nested_dir = nm
                    elif low.endswith('.zip'):
                        mi.nested_zips.append(nm)
                if desc is not None:
                    _parse_moddesc(mi, z.read(desc))
                elif mi.nested_dir:
                    _parse_moddesc(mi, z.read(mi.nested_dir))
                    mi.has_moddesc = False
        else:
            total = 0
            for root, _, files in os.walk(path):
                for f in files:
                    p = os.path.join(root, f)
                    try:
                        sz = os.path.getsize(p)
                    except OSError:
                        sz = 0
                    total += sz
                    _tally(mi, os.path.relpath(p, path).replace('\\', '/'), sz)
            mi.size = total
            dp = os.path.join(path, 'modDesc.xml')
            if os.path.isfile(dp):
                with open(dp, 'rb') as fh:
                    _parse_moddesc(mi, fh.read())
    except zipfile.BadZipFile:
        mi.error = 'not a valid zip (broken or unfinished download)'
    except Exception as e:
        mi.error = '%s: %s' % (type(e).__name__, e)
    return mi


def scan_mods(mods_dir, cache_path=None, progress=None):
    """-> [ModInfo]. A cache keyed by (name, size, mtime) makes a 100-mod folder rescan in a second."""
    cache = {}
    if cache_path and os.path.exists(cache_path):
        try:
            with open(cache_path, encoding='utf-8') as fh:
                c = json.load(fh)
            cache = c.get('mods', {}) if isinstance(c, dict) and c.get('v') == CACHE_VERSION else {}
        except Exception:
            cache = {}
    out, newcache = [], {}
    try:
        entries = sorted(os.listdir(mods_dir), key=str.lower) if mods_dir else []
    except OSError:
        return []
    for i, f in enumerate(entries):
        p = os.path.join(mods_dir, f)
        if not (f.lower().endswith('.zip') and os.path.isfile(p)) and not os.path.isdir(p):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        key = '%s|%d|%d' % (f, st.st_size if os.path.isfile(p) else 0, int(st.st_mtime))
        if progress:
            progress('scanning mods %d/%d' % (i + 1, len(entries)))
        if key in cache and os.path.isfile(p):
            mi = ModInfo(p)
            for k, v in cache[key].items():
                if k in ModInfo.FIELDS:
                    setattr(mi, k, v)
        else:
            mi = scan_mod(p)
        newcache[key] = mi.to_dict()
        out.append(mi)
    if cache_path:
        try:
            with open(cache_path, 'w', encoding='utf-8') as fh:
                json.dump({'v': CACHE_VERSION, 'mods': newcache}, fh)
        except OSError:
            pass
    return out


# ------------------------------------------------------------------ savegames
def savegame_dirs(profile_dir):
    out = []
    try:
        for f in os.listdir(profile_dir or ''):
            p = os.path.join(profile_dir, f)
            if re.match(r'^savegame\d+$', f) and os.path.isfile(os.path.join(p, 'careerSavegame.xml')):
                out.append(p)
    except OSError:
        pass
    return sorted(out, key=lambda p: int(re.sub(r'\D', '', os.path.basename(p)) or 0))


def read_savegame(d, installed_names=(), items=True):
    """careerSavegame.xml (+ vehicles.xml and placeables.xml when items) -> summary dict."""
    out = {'slot': os.path.basename(d), 'path': d, 'name': '', 'map': '', 'map_title': '', 'mods': [], 'save_date': '',
           'money': None, 'vehicles': 0, 'placeables': 0, 'mod_vehicles': {}, 'mod_placeables': {}, 'size': 0, 'mtime': 0}
    cp = os.path.join(d, 'careerSavegame.xml')
    try:
        out['mtime'] = os.path.getmtime(cp)
        root = ET.parse(cp).getroot()
        st = root.find('settings')
        if st is not None:
            out['name'] = st.findtext('savegameName') or ''
            out['map'] = st.findtext('mapId') or ''
            out['map_title'] = st.findtext('mapTitle') or ''
            out['save_date'] = st.findtext('saveDate') or st.findtext('saveDateFormatted') or ''
        stats = root.find('statistics')
        if stats is not None and stats.findtext('money'):
            try:
                out['money'] = float(stats.findtext('money'))
            except ValueError:
                pass
        for m in root.iter('mod'):
            out['mods'].append({'name': m.get('modName') or '', 'title': m.get('title') or '', 'version': m.get('version') or '',
                                'required': (m.get('required') or '').lower() == 'true'})
    except Exception as e:
        out['error'] = str(e)
    if not items:
        return out
    names = set(installed_names) | {m['name'] for m in out['mods']}
    for fn, key, cnt in (('vehicles.xml', 'mod_vehicles', 'vehicles'), ('placeables.xml', 'mod_placeables', 'placeables')):
        p = os.path.join(d, fn)
        if not os.path.isfile(p):
            continue
        try:
            for _, el in ET.iterparse(p):
                if el.tag in ('vehicle', 'placeable') and el.get('filename'):
                    out[cnt] += 1
                    m = _mod_from_filename(el.get('filename'), names)
                    if m:
                        out[key].setdefault(m, set()).add(el.get('filename'))
                    el.clear()
        except Exception:
            pass
    for key in ('mod_vehicles', 'mod_placeables'):
        out[key] = {k: sorted(v) for k, v in out[key].items()}
    try:
        out['size'] = sum(os.path.getsize(os.path.join(d, f)) for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    except OSError:
        pass
    return out


def _mod_from_filename(fn, names):
    f = fn.replace('\\', '/')
    m = re.match(r'^\$moddir\$([^/]+)/', f) or re.search(r'(?:^|/)mods/([^/]+)/', f)
    if m:
        return m.group(1)
    head = f.split('/')[0]
    if head in names:
        return head
    return None


# ------------------------------------------------------------------ pre-flight
def finding(level, cat, title, items=None, detail='', fix=''):
    return {'level': level, 'cat': cat, 'title': title, 'items': list(items or []), 'detail': detail, 'fix': fix}


def base_name(n):
    s = re.sub(r'\s*\(\d+\)$', '', n)
    s = re.sub(r'(?i)[ _-]*(?:copy|kopie)\d*$', '', s)
    s = re.sub(r'(?i)[ _-]+v?\d+(?:[._]\d+){1,3}$', '', s)
    s = re.sub(r'(?i)[_-]\d+$', '', s)
    return s.lower()


def preflight(mods, savegames, game_moddesc=None, card_gb=None, settings_find=None, online=None):
    """-> [finding dict]. game_moddesc: the game's ModDesc Version from log.txt (116 on 1.25.1.0)."""
    F = []
    names = {m.name for m in mods}
    bad = [m for m in mods if m.error]
    if bad:
        F.append(finding('error', 'files', '%d mod file(s) can\'t be read' % len(bad), ['%s: %s' % (m.name, m.error) for m in bad],
                         'The game skips these.', 'Delete and re-download them.'))
    inv = [m for m in mods if not m.valid_name]
    if inv:
        F.append(finding('error', 'files', '%d mod(s) the game will ignore because of the file name' % len(inv), [m.name for m in inv],
                         'Only letters, digits and _ are allowed, and no leading digit. "(1)" copies come from downloading twice.',
                         'Delete the copies, or rename to the original name.'))
    nested = [m for m in mods if m.is_zip and not m.has_moddesc and m.nested_dir]
    if nested:
        F.append(finding('error', 'files', 'Mod zipped inside a folder (modDesc.xml not at the top of the zip)',
                         ['%s  (found %s)' % (m.name, m.nested_dir) for m in nested], 'The game won\'t see these mods.',
                         'Unzip, then zip the contents of the inner folder (or download the ModHub zip again).'))
    nz = [m for m in mods if m.nested_zips and not m.has_moddesc]
    if nz:
        F.append(finding('error', 'files', 'Zip of zips (a mod pack that has to be unpacked first)',
                         ['%s: %s' % (m.name, ', '.join(m.nested_zips[:4])) for m in nz], '',
                         'Extract the inner zips into the mods folder and delete the outer one.'))
    nodesc = [m for m in mods if not m.has_moddesc and not m.error and not m.nested_dir and not m.nested_zips]
    if nodesc:
        F.append(finding('error', 'files', 'No modDesc.xml (not a mod)', [m.name for m in nodesc], '', 'Remove it from the mods folder.'))
    fs22 = [m for m in mods if m.name.upper().startswith(('FS22_', 'FS19_', 'LS22_')) or (m.desc_version and m.desc_version < 90)]
    if fs22:
        F.append(finding('error', 'version', '%d mod(s) made for an older game (FS22 or earlier)' % len(fs22),
                         ['%s (descVersion %s)' % (m.name, m.desc_version) for m in fs22],
                         'FS25 rejects or breaks old mods. Leftovers from an FS22 folder are common.',
                         'Remove them; get the FS25 version from ModHub if there is one.'))
    if game_moddesc:
        try:
            gm = int(game_moddesc)
        except ValueError:
            gm = None
        newer = [m for m in mods if gm and m.desc_version and m.desc_version > gm]
        if newer:
            F.append(finding('error', 'version', 'Mods that need a newer game patch than yours',
                             ['%s (descVersion %d > game %s)' % (m.name, m.desc_version, game_moddesc) for m in newer], '',
                             'Update the game in Steam.'))
    groups = {}
    for m in mods:
        # same base file name AND same title: "FS25_X (1)" is a copy, but FS25_BigBud_series_1/_2/_3 or
        # FS25_Claas_Axion_800/_900 are different machines whose names only differ in a trailing number
        groups.setdefault((base_name(m.name), (m.title or '').strip().lower()), []).append(m)
    dup = [g for g in groups.values() if len(g) > 1]
    if dup:
        F.append(finding('error', 'duplicates', '%d mod(s) installed more than once' % len(dup),
                         [' + '.join('%s%s (v%s)' % (m.name, '' if m.is_zip else ' [folder]', m.version or '?') for m in g) for g in dup],
                         'Two copies of the same mod: the game loads one, savegames may point at the other.',
                         'Keep the newest zip, delete the rest.'))
    titles = {}
    for m in mods:
        if m.title and not m.is_map:
            titles.setdefault(m.title.strip().lower(), []).append(m)
    same_title = [g for g in titles.values() if len(g) > 1 and len({base_name(x.name) for x in g}) > 1]
    if same_title:
        F.append(finding('warn', 'duplicates', 'Different files with the same mod title',
                         [' + '.join('%s (v%s)' % (m.name, m.version) for m in g) for g in same_title],
                         'Often a renamed re-upload of the same mod.', 'Check and keep one.'))
    folders = [m for m in mods if not m.is_zip and m.has_moddesc]
    if folders:
        F.append(finding('info', 'files', '%d unzipped mod folder(s)' % len(folders), [m.name for m in folders],
                         'The game loads them, but multiplayer doesn\'t, and they are easy to duplicate by accident.'))
    miss = ['%s needs %s' % (m.name, d) for m in mods for d in m.deps if d not in names]
    if miss:
        F.append(finding('error', 'dependencies', 'Required mods missing', miss, '',
                         'Install the named mods (ModHub links them on the mod page).'))
    maps = [m for m in mods if m.is_map]
    if len(maps) > 1:
        F.append(finding('info', 'maps', '%d maps installed' % len(maps), ['%s (%s)' % (m.name, human_size(m.size)) for m in maps],
                         'Only the map of the savegame you load uses memory; the others just sit in the folder.'))
    for kind, text, who in kb.match_rules(mods):
        lvl = {'conflict': 'error', 'needs': 'error', 'duplicate': 'warn', 'overlap': 'warn', 'warn': 'warn'}.get(kind, 'info')
        if kind == 'warn' and 'Texture' in text and card_gb and card_gb > 11:
            lvl = 'info'
        F.append(finding(lvl, 'conflicts', '%s: %s' % ({'info': 'Note', 'warn': 'Watch out'}.get(kind, kind.capitalize()), ', '.join(who)),
                         [], text))
    left = [m for m in mods if m.name in kb.LEFT_OUT]
    if left:
        F.append(finding('warn', 'plan', 'Mods left out on purpose are back in the mods folder',
                         ['%s: %s' % (m.name, kb.LEFT_OUT[m.name]) for m in left],
                         'The plan or the 2026-12-03 audit removed these (a ModHub download or update can bring one back).',
                         'Move them out again unless you changed your mind.'))
    vers = {m.name: m.version for m in mods}
    for sg in savegames:
        # pdlc_ = official DLC, not in the mods folder
        missing = [x['name'] for x in sg['mods'] if x['name'] and x['name'] not in names and not x['name'].startswith('pdlc_')]
        if missing:
            F.append(finding('warn', 'savegames', '%s "%s" uses %d mod(s) that are not installed' % (sg['slot'], sg['name'], len(missing)),
                             missing, 'The game warns when loading; items from those mods are removed from the save.'))
        diff = ['%s: save %s, installed %s' % (x['name'], x['version'], vers[x['name']]) for x in sg['mods']
                if x['name'] in vers and x['version'] and vers[x['name']] and x['version'] != vers[x['name']]]
        if diff:
            F.append(finding('info', 'savegames', '%s: %d mod(s) updated since it was last saved' % (sg['slot'], len(diff)), diff,
                             'Usually fine; if a save breaks after an update, this is the list to look at.'))
    for lvl, text in (settings_find or []):
        F.append(finding(lvl, 'graphics', text))
    for f in (online or {}).get('findings', []):
        F.append(f)
    return F


def stats(mods, seconds=None):
    return {'mods': len(mods), 'zips': sum(1 for m in mods if m.is_zip), 'maps': sum(1 for m in mods if m.is_map),
            'scripts': sum(1 for m in mods if m.kind == 'script'), 'content': sum(1 for m in mods if m.kind == 'content'),
            'size': human_size(sum(m.size for m in mods)), 'seconds': seconds}


# ------------------------------------------------------------------ budget estimate and plan
def budget(mods, savegame=None):
    """Estimate of the video memory the mods add, worst case and 'in this savegame'. All numbers are estimates."""
    rows = []
    sg_v = (savegame or {}).get('mod_vehicles', {})
    sg_p = (savegame or {}).get('mod_placeables', {})
    sg_map = (savegame or {}).get('map', '')
    active = {x['name'] for x in (savegame or {}).get('mods', [])}
    for m in mods:
        worst = m.vram_bytes
        used = 0
        n_items = len(sg_v.get(m.name, [])) + len(sg_p.get(m.name, []))
        if m.is_map:
            used = worst if (not savegame or any(i and i in sg_map for i in m.map_ids) or m.name in sg_map or m.name in active) else 0
        elif n_items:
            share = min(1.0, n_items / float(max(1, m.store_items)))
            used = int(worst * max(share, 0.25))
        rows.append({'name': m.name, 'title': m.title, 'kind': m.kind, 'worst': worst, 'in_save': used, 'items_in_save': n_items,
                     'active': (m.name in active) if savegame else None})
    rows.sort(key=lambda r: -r['worst'])
    return {'rows': rows, 'worst_total': sum(r['worst'] for r in rows),
            'in_save_total': sum(r['in_save'] for r in rows) if savegame else None}


def plan_status(mods):
    have = {m.name: m for m in mods}
    out = []
    retired = getattr(kb, 'PLAN_RETIRED', {})
    for batch, stem, title, mid, ver, rel, size, kind in kb.PLAN:
        m = have.get(stem)
        if m is None:     # renamed files: match by title
            m = next((x for x in mods if x.title and x.title.lower() == title.lower()), None)
        out.append({'batch': batch, 'stem': stem, 'title': title, 'modhub_id': mid, 'plan_version': ver, 'size_mb': size, 'kind': kind,
                    'installed': bool(m), 'installed_name': m.name if m else '', 'installed_version': m.version if m else '',
                    'older': bool(m and ver and m.version and ver_key(m.version) < ver_key(ver)),
                    'retired': retired.get(stem, '')})
    batches = {}
    for r in out:
        if r['retired']:
            continue
        b = batches.setdefault(r['batch'], {'have': 0, 'total': 0})
        b['total'] += 1
        b['have'] += 1 if r['installed'] else 0
    current = 0
    for b in sorted(batches):
        if batches[b]['have']:
            current = b
    planned = {r['installed_name'] for r in out}
    extras = [m.name for m in mods if m.name not in planned and m.name not in kb.LEFT_OUT]
    full = len(extras) >= getattr(kb, 'PLAN_FULL_SET_EXTRAS', 200)
    return {'rows': out, 'batches': batches, 'current': current, 'extras': extras, 'full_set': full, 'mods': len(mods)}
