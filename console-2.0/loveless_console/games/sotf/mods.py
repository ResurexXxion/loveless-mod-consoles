r"""RedLoader mod folder reader for Sons of the Forest (read-only).

RedLoader layout (0.8.x): Mods\<Dll>.dll + Mods\<Dll>\manifest.json (id, version, loaderVersion, dependencies, type, platform),
libraries in Libs\ the same way. A DLL without its manifest folder still loads as a mod but RedLoader cannot check it."""
import json, os, re

LOADER_FILES = ('version.dll', 'doorstop_config.ini', os.path.join('_Redloader', 'net6', 'RedLoader.dll'))
BEPINEX_MARK = re.compile(rb'BepInEx(\.Core|\.Unity\.IL2CPP|\.IL2CPP)?\x00')
# Dual-loader mods (Nebula Menu 1.2.1) name BepInEx types but load under RedLoader: a RedLoader/SonsSdk reference wins.
REDLOADER_MARK = re.compile(rb'(RedLoader|SonsSdk)\x00')


def _ver(s):
    return tuple(int(x) for x in re.findall(r'\d+', s or '')[:4]) or (0,)


def _read_json(p):
    try:
        with open(p, encoding='utf-8-sig') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def loader_version(game):
    j = _read_json(os.path.join(game or '', '_Redloader', 'info.json')) or {}
    return j.get('version')


def build_id(game):
    """Steam build id from the appmanifest next to steamapps\\common."""
    if not game:
        return None
    acf = os.path.join(os.path.dirname(os.path.dirname(game)), 'appmanifest_1326470.acf')
    try:
        with open(acf, encoding='utf-8', errors='replace') as fh:
            m = re.search(r'"buildid"\s+"(\d+)"', fh.read())
            return m.group(1) if m else None
    except OSError:
        return None


def _entries(folder, kind):
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out, []
    loose = []
    for n in sorted(names):
        p = os.path.join(folder, n)
        if not (n.lower().endswith('.dll') and os.path.isfile(p)):
            continue
        base = n[:-4]
        man = _read_json(os.path.join(folder, base, 'manifest.json'))
        try:
            with open(p, 'rb') as fh:
                head = fh.read(4 * 1024 * 1024)
                bep = bool(BEPINEX_MARK.search(head)) and not REDLOADER_MARK.search(head)
        except OSError:
            bep = False
        if man is None:
            loose.append(n)
            man = {}
        deps = man.get('dependencies') or []
        out.append({'id': man.get('id') or base, 'name': man.get('name') or '', 'version': man.get('version') or '',
                    'loader': man.get('loaderVersion') or '', 'game': man.get('gameVersion') or '',
                    'deps': [d if isinstance(d, str) else (d.get('id') or '') for d in deps],
                    'type': man.get('type') or kind, 'platform': man.get('platform') or '', 'dll': n,
                    'size': os.path.getsize(p), 'bepinex': bep, 'manifest': bool(man)})
    return out, loose


def scan(game):
    mods, loose = _entries(os.path.join(game or '', 'Mods'), 'Mod')
    libs, loose_l = _entries(os.path.join(game or '', 'Libs'), 'Library')
    owners = {}
    for m in mods + libs:
        owners[m['dll'][:-4].lower()] = m['name'] or m['id']
        owners[m['id'].lower()] = m['name'] or m['id']
    return {'loader': loader_version(game), 'build': build_id(game),
            'loader_files': {f: os.path.exists(os.path.join(game or '', f)) for f in LOADER_FILES},
            'mods': mods, 'libs': libs, 'loose': loose + loose_l, 'owners': owners,
            'bepinex_dir': os.path.isdir(os.path.join(game or '', 'BepInEx')),
            'melon_dir': os.path.isdir(os.path.join(game or '', 'MelonLoader'))}


# Pairs that patch the same thing (from the 2026-12-12 setup guide): both ON is a conflict.
ONE_OF = [('ItemCarryAmount', 'LogCarryAmountRenew', 'TrainMoreCarryMore'),
          ('TrajectoryBow', 'BowTrajectory'),
          ('ZipLineExtender', 'InfiniteZipline'),
          ('BetterFlashlights', 'LessUselessFlashlights', 'Flashlight'),  # Less Useless Flashlights' manifest id is 'Flashlight'
          ('AllowBuildInCaves', 'EnableBuildingInCaves'),
          ('AxelModMenu', 'FrankyModMenu', 'NebulaMenu', 'AdminMenu'),
          # from the 2026-12-12 all-the-mods review. The installed side of each pair is checked against the real Mods folder;
          # the other side is a Nexus/sotf-mods mod not installed, its id inferred from the DLL name (unverified).
          ('StackMod', 'CustomStacks'),
          ('NoMorePickupYoYo', 'NoFullPickup'),
          ('SnapPointSelectorMod', 'NebulaSnapSelector'),
          ('SonsHotbar', 'HotkeyGUI', 'DynamicHotbar'),
          ('UnstuckKelvin', 'UnstuckBuddy', 'com.rw18.RW18_unstuckKelvin'),
          ('RegenMod', 'ImmersiveHealthRegen')]


def findings(sc, settings_path=None):
    """-> [(level, title, detail, fix, items, id)]"""
    F = []
    lf = sc.get('loader_files') or {}
    missing = [f for f, ok in lf.items() if not ok]
    if missing:
        F.append(('error', 'RedLoader is not (fully) installed', '', 'Unzip Redloader.zip into the game folder again.', missing, 'loader'))
    lv = sc.get('loader')
    mods, libs = sc.get('mods') or [], sc.get('libs') or []
    F.append(('info', 'RedLoader %s, build %s: %d mods, %d libraries' % (lv or '?', sc.get('build') or '?', len(mods), len(libs))))
    if sc.get('bepinex_dir') or sc.get('melon_dir'):
        F.append(('error', 'Another mod loader folder is in the game folder', '',
                  'Use one loader only: RedLoader. Move BepInEx\\ / MelonLoader\\ out (and their winhttp.dll/version.dll).',
                  [d for d, ok in (('BepInEx', sc.get('bepinex_dir')), ('MelonLoader', sc.get('melon_dir'))) if ok], 'loaders'))
    bep = [m['dll'] for m in mods + libs if m['bepinex']]
    if bep:
        F.append(('error', 'Mods built for BepInEx (RedLoader will not load them)', '', 'Get the RedLoader build of each mod.', bep, 'bepinex'))
    ids = {}
    for m in mods + libs:
        ids.setdefault(m['id'].lower(), []).append(m['dll'])
    dup = ['%s: %s' % (k, ', '.join(v)) for k, v in ids.items() if len(v) > 1]
    if dup:
        F.append(('error', 'The same mod installed twice', '', 'Keep the newest DLL.', dup, 'duplicate'))
    have = set(ids)
    md = ['%s needs %s' % (m['id'], d) for m in mods for d in m['deps'] if d and d.lower() not in have]
    if md:
        F.append(('error', 'Missing dependencies', '', 'Install the dependency (same site as the mod).', md, 'deps'))
    if lv:
        newer = ['%s wants RedLoader %s' % (m['id'], m['loader']) for m in mods + libs if m['loader'] and _ver(m['loader']) > _ver(lv)]
        if newer:
            F.append(('error', 'Mods that need a newer RedLoader than %s' % lv, '', 'Update RedLoader or use an older mod version.', newer, 'loader_ver'))
    clash = []
    present = {m['id'].lower() for m in mods}
    for group in ONE_OF:
        on = [g for g in group if g.lower() in present]
        if len(on) > 1:
            clash.append(' + '.join(on))
    if clash:
        F.append(('warn', 'Mods that do the same job are both ON', '', 'Keep one of each group.', clash, 'one_of'))
    if sc.get('loose'):
        F.append(('warn', 'DLLs without a manifest folder', 'RedLoader loads them but cannot check versions or dependencies.',
                  'Re-extract the mod zip so Mods\\<Name>\\manifest.json exists.', sc['loose'], 'loose'))
    if settings_path and os.path.isfile(settings_path):
        j = _read_json(settings_path)
        if j is None or not isinstance(j.get('_settings'), list):
            F.append(('error', 'SonsGameSettings.cfg is not valid JSON', settings_path,
                      'Restore SonsGameSettings.cfg.orig or delete the file (the game rebuilds defaults).', None, 'settings'))
    return F
