"""Subnautica (Steam, Windows), BepInEx 5 (Tobey's pack) + Nautilus, mods managed by Vortex (hardlink deploy).

Follows BepInEx\\LogOutput.log (overwritten at each launch), times the start to the main menu and the save load to the
world, names the mod behind each error (plugin logger, the plugin starting at the time, or the code on the stack), and
says which step a frozen save load stopped at. The pre-flight reads Vortex's deployment manifest (two versions of one mod,
a patch whose DLL replaced the real mod's, files Vortex deployed that are gone, DLLs Vortex does not know about), checks
every plugin DLL against the game, Nautilus and the library mods it calls (a library update that removed a type is caught
before it hangs a load), counts how much of each Epic Structure Loader file resolves, and checks the save slots.
Read-only toward the game folder, Vortex's staging folder and the saves.
"""
import json, os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import human_size, fmt_dur
from .rules import RULES
from .analyzer import SnAnalyzer
from . import vortex, dllcheck

APPID = '264710'
USER_SUB = ('Unknown Worlds', 'Subnautica')
EXE = 'Subnautica.exe'
LEGACY = re.compile(r'^(smlhelper|qmodinstaller|qmodmanager)\b', re.I)
SPAWN_FAIL = re.compile(r'Failed to get prefab name for (.+?); process for Coordinated Spawn')
IN_WORLD = re.compile(r"'SceneMain' took ")

# Known problems on this install's game build (83031) and Nautilus pre.56, from the 2026-11-22 audit and the hang that
# morning: (Nexus id or None, name regex or None, versions or None = any, level, what, fix)
KNOWN_BAD = [
    ('1522', None, None, 'error', 'Unofficial Decorations Mod Nautilus Patch: its 2.0.3 DLL replaces DecorationsMod 2.1.0 '
     'and fails to start ("Decorations mod initialization failed")', 'Disable it in Vortex; DecorationsMod 2.1.0 is the Nautilus build.'),
    ('1793', None, None, 'error', 'AlterraMiniFridge: built for the old Nautilus (MissingFieldException RecipeData.Ingredients)',
     'Disable it.'),
    ('1212', None, None, 'error', 'TrueBaseColorizer: built for the old Nautilus (same MissingFieldException)', 'Disable it.'),
    ('1485', None, None, 'error', 'BaselightSwitch (2023): needs the Atlas sprite type the 2025 game patch removed', 'Disable it.'),
    ('158', None, None, 'warn', 'Subnautica MiniMap 2.0: throws InvalidCastException every frame it tries', 'Disable it.'),
    ('517', None, None, 'warn', 'FreeLook: its Harmony target no longer exists (Null method)', 'Disable it.'),
    ('1322', None, None, 'warn', 'SeamothEnhancement Sonar: NullReference in SonarScreenFXController (tested on 71137 only)',
     'Disable it, or test once with its hologram map off.'),
    (None, r'^HealthModuleMod', None, 'error', 'HealthModuleMod: needs Nautilus.Utility.IOUtilities, which Nautilus pre.56 removed',
     'Disable it until it is rebuilt.'),
    (None, r'^SuitLib\b', ('2.1.0',), 'error', 'SuitLib 2.1.0 with Prototype Sub: Prototype Sub needs SuitLib.ModdedGloves, '
     'which 2.1.0 removed, and the save load freezes after "PrototypeSubMod read its save data" (seen 2026-11-22)',
     'In Vortex use the version button on SuitLib, pick 1.1.8, then Deploy.'),
]


class Pack(GamePack):
    id = 'subnautica'
    name = 'Subnautica'
    short = 'Subnautica'
    version = '2.0.0'
    status = 'beta'
    tied_to = 'BepInEx + Nautilus mods managed by Vortex'
    steam_appid = APPID
    process_names = [EXE]
    extra_app_names = ('Vortex.exe',)
    keys = {'M': ('mods: what Vortex deployed, doubles, overwrites, recent updates', 'mods'),
            'N': ('Nautilus clashes: items, recipes and entries two mods both register', 'clashes'),
            'W': ('world structures (Epic Structure Loader): how much of each file loads', 'structures'),
            'A': ('save slots and backups', 'slots'),
            'F': ('find a file in BepInEx\\plugins and the mod it came from', 'findfile'),
            'D': ('plugin DLL check of the last pre-flight', 'dllcheck')}
    DEFAULT_SETTINGS = {'dll_checks': True}       # the pre-flight reads every plugin DLL (seconds, not minutes)
    rules = RULES
    Analyzer = SnAnalyzer
    min_ingame_s = 600

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._scan = None
        self._man = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        game = o('game_dir') or self._find_game()
        user = o('user_dir') or P.locallow(*USER_SUB)
        staging = o('staging') or (vortex.staging_from(game) if game else None) or P.appdata('Vortex', 'subnautica', 'mods')
        self.paths = {'game_dir': game or '', 'user_dir': user,
                      'bepinex': os.path.join(game, 'BepInEx') if game else '',
                      'plugins': os.path.join(game, 'BepInEx', 'plugins') if game else '',
                      'save_dir': os.path.join(game, 'SNAppData', 'SavedGames') if game else '',
                      'backup_dir': os.path.join(game, 'SNAppData', 'SavedGamesBackup') if game else '',
                      'staging': staging or '',
                      'crash_root': P.temp_dir(*USER_SUB, 'Crashes')}
        return bool(game)

    @staticmethod
    def _find_game():
        d = P.find_steam_game(APPID, ('Subnautica',))
        return d if d and os.path.isfile(os.path.join(d, EXE)) else None

    def p(self, key):
        if not self.paths:
            self.detect()
        return self.ctx.path_override(key) or self.paths.get(key)

    def logs(self):
        f = os.path.join(self.p('bepinex') or '', 'LogOutput.log')
        if self.p('bepinex') and os.path.isfile(f):
            return {'bepinex': f}
        u = os.path.join(self.p('user_dir') or '', 'Player.log')     # no BepInEx: the game's own log
        return {'player': u} if os.path.isfile(u) else {}

    def source_for(self, path):
        return 'player' if os.path.basename(path).lower().startswith('player') else 'bepinex'

    # ------------------------------------------------------------------ the last pre-flight
    def scan(self):
        if self._scan is None:
            try:
                with open(self.ctx.file('modscan.json'), encoding='utf-8') as fh:
                    self._scan = json.load(fh)
            except (OSError, ValueError):
                self._scan = {}
        return self._scan

    def nsmap(self):
        return self.scan().get('nsmap') or {}

    def structmap(self):
        """classId -> [structure files] (the ids the last log could not place)."""
        sm = self.scan().get('structures') or {}
        files = sm.get('files') or []
        return {cid: [files[i] for i in ix] for cid, ix in (sm.get('ids') or {}).items()}

    def manifest(self):
        if self._man is None:
            self._man = vortex.manifest(self.p('game_dir'), self.p('staging'), 'bepinex-plugin') or {}
        return self._man

    def analyzer(self, known=None, ignore=None, expected=None):
        from loveless_console.core.history import History
        try:
            prev = [r.get('load_s') for r in History(self.ctx.file('history.json')).runs()[-10:] if r.get('load_s')]
        except Exception:
            prev = []
        self._an = SnAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, env=self, prev_loads=prev)
        return self._an

    def mods_loaded(self, analyzer):
        return len(getattr(analyzer, 'plugins', ()) or ()) or None

    def game_version(self, analyzer=None):
        an = analyzer or self._an
        if an is not None and getattr(an, 'game_ver', ''):
            return an.game_ver
        b = self._buildid()
        return ('Steam build %s' % b) if b else None

    @staticmethod
    def _buildid():
        try:
            return P.steam_app_manifest(APPID).get('buildid')
        except Exception:
            return None

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        d = self.p('save_dir')
        # one folder per slot (slot0000...); the game rewrites the slot on each save, so copy it at most once a minute
        return [SaveSet('slots', d, r'^slot\d+', folders_are_saves=True, min_interval_s=60,
                        is_auto=lambda n: False)] if d else []

    def _crash_dirs(self, since=None):
        root = self.p('crash_root')
        out = []
        for n in _ls(root):
            d = os.path.join(root, n)
            try:
                t = os.path.getmtime(d)
            except OSError:
                continue
            if os.path.isdir(d) and (since is None or t >= since):
                out.append((t, d))
        return [d for _, d in sorted(out)[-10:]]

    def dump_dirs(self):
        return [P.crash_dump_dir()] + self._crash_dirs()

    def dump_filter(self, filename):
        f = filename.lower()
        return f == 'crash.dmp' or f.startswith('subnautica')

    dump_families = [
        ('SN-mono', lambda d: (d.get('module') or '').lower().startswith('mono-2.0'), 'Crash inside Mono (the C# runtime)',
         'Mod code or a Harmony patch did something the runtime could not survive, or memory ran out.',
         'Look at the last errors before the crash (x lists them by mod).'),
        ('SN-unity', lambda d: (d.get('module') or '').lower().startswith('unityplayer'), 'Crash inside the Unity engine',
         'Graphics, memory or a mod\'s asset bundle (big structure files and texture mods load a lot).',
         'Check the memory figures; if it repeats, switch the last mod you added off.'),
    ]
    dump_notes = [(('0harmony',), 'Harmony (the patching library every code mod uses) is on the crashing thread.'),
                  (('nautilus',), 'Nautilus (the modding library) is on the crashing thread.')]

    def snapshot_files(self):
        out = {}
        for label, rel in (('BepInEx.cfg', ('BepInEx', 'config', 'BepInEx.cfg')), ('doorstop_config.ini', ('doorstop_config.ini',))):
            p = os.path.join(self.p('game_dir') or '', *rel)
            if os.path.isfile(p):
                out[label] = p
        return out

    def fingerprint(self):
        """Every mod Vortex deployed (its staging folder name carries the version), the Steam build, Assembly-CSharp."""
        man = self.manifest()
        if not man:
            return None
        items = {}
        for s in sorted({f.get('source') or '?' for f in man.get('files') or []}):
            p = vortex.parse_source(s)
            key = '%s%s' % (p['name'], (' [%s]' % p['id']) if p['id'] else '')
            v = (p['version'] or 'unversioned') + p['plus']
            items[key] = (items[key] + ' + ' + v) if key in items else v
        files = {}
        asm = os.path.join(self.p('game_dir') or '', 'Subnautica_Data', 'Managed', 'Assembly-CSharp.dll')
        if os.path.isfile(asm):
            st = os.stat(asm)
            files['Assembly-CSharp.dll'] = '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))
        return {'game': 'Subnautica build %s' % (self._buildid() or '?'), 'items': items, 'order': list(items),
                'settings': {}, 'files': files}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F, exp = [], {}
        game = self.p('game_dir')

        def done(**stats):
            stats['seconds'] = round(time.time() - t0, 1)
            return preflight_result(F, exp, stats)

        if not game:
            F.append(Finding('error', 'Subnautica not found', 'No Steam library has it (app %s).' % APPID,
                             'Set "game_dir" under "paths" in settings.json (the folder with Subnautica.exe).'))
            return done()
        prev = self.scan() or {}
        self._man = None
        sc = {'generated': time.strftime('%Y-%m-%d %H:%M'), 'game_dir': game}
        F += self._check_loader(game)
        # ---- Vortex
        say('reading the Vortex manifest')
        man = self.manifest()
        plugins = self.p('plugins')
        a = vortex.analyse(man, plugins) if man else {'sources': {}, 'twover': [], 'overwrite': [], 'missing': []}
        sc['mods'] = len(a['sources'])
        if not man:
            F.append(Finding('warn', 'No Vortex deployment manifest found', 'Looked in BepInEx\\plugins and %s.' % (self.p('staging') or '?'),
                             'If Vortex manages the game, set "staging" under "paths" in settings.json.'))
        else:
            when = man.get('deploymentTime')
            F.append(Finding('info', 'Vortex: %d mods deployed into BepInEx\\plugins, %d files%s' % (
                len(a['sources']), len(man.get('files') or []),
                (', last deploy %s' % _when(when / 1000.0)) if when else '')))
        for t in a['twover']:
            vers = ['%s%s' % (vortex.parse_source(s)['version'], vortex.parse_source(s)['plus']) for s in t['sources']]
            F.append(Finding('warn', '%s is deployed in %d versions (%s)' % (t['name'], len(vers), ', '.join(vers)),
                             'Files of both are in BepInEx\\plugins; the older one can load first.',
                             'In Vortex disable the older entry and Deploy.',
                             items=['%s: %s' % (vortex.nice(s), ', '.join(t['files'][s])) for s in t['sources']], id='twover'))
        for o in a['overwrite']:
            w, m = vortex.nice(o['winner']), vortex.nice(o['main'])
            F.append(Finding('error', '%s replaces %s\'s DLL in %s' % (w, m, o['folder']),
                             'Both deploy into the same folder and Vortex lets %s win, so %s runs the other mod\'s code.' % (w, m),
                             'If the patch is older than the mod, disable it in Vortex and Deploy.', items=o['dlls'], id='overwrite'))
        if a['missing']:
            F.append(Finding('warn', '%d file(s) Vortex deployed are missing from BepInEx\\plugins' % len(a['missing']),
                             fix='Deploy again in Vortex (or check the antivirus quarantine for DLLs).', items=a['missing'][:40],
                             id='missing'))
        if man:
            unman = self._unmanaged(man)
            if unman:
                F.append(Finding('info', '%d plugin DLL(s) Vortex does not manage (copied by hand)' % len(unman),
                                 'Vortex cannot update, disable or roll them back.', 'Fine if you put them there on purpose.',
                                 items=unman[:40], id='unmanaged'))
        # ---- known problems on this build
        winners = {vortex.nice(o['winner']) for o in a['overwrite']}       # already reported, with the cause
        for level, what, fix, srcs in self._known_bad(a['sources']):
            if set(srcs) <= winners:
                continue
            F.append(Finding(level, what, ', '.join(srcs), fix, id='known'))
            for s in srcs:
                exp['mod:' + s.rsplit(' ', 1)[0].lower()] = 'pre-flight: known problem on this build'
        legacy = [f for f in _ls(plugins) if LEGACY.match(f)] + _ls(os.path.join(game, 'QMods'))
        if legacy:
            F.append(Finding('error', 'Old mod loaders on a Nautilus install',
                             'SMLHelper and QModManager do not work with Nautilus on the current game.',
                             'Disable them in Vortex; move what is in QMods out.', items=legacy, id='legacy'))
        # ---- DLLs
        if self.ctx.settings.get('dll_checks', True) and plugins and os.path.isdir(plugins):
            owners = _owner_map(man, plugins)
            d = dllcheck.scan(game, plugins, say, owner_of=lambda p: owners.get(_key(p)) or dllcheck._top(plugins, p))
            sc['nsmap'] = d['nsmap']
            sc['dll'] = {k: d[k] for k in ('dlls', 'missing_types', 'missing_members', 'missing_asms', 'unreadable', 'game_index')}
            F += self._dll_findings(d, exp)
        # ---- structures and saves
        say('reading the structure files')
        st = self._structures()
        if st:
            sc['structures'] = st['map']
            F.append(self._structure_finding(st))
        F += self._slot_findings()
        # ---- the game
        b = self._buildid()
        sc['buildid'] = b
        if b and prev.get('buildid') and b != prev['buildid']:
            F.append(Finding('error', 'Steam updated Subnautica (build %s -> %s)' % (prev['buildid'], b),
                             'Code mods break first after a game patch.', 'Launch once, then run the pre-flight again (k).'))
        from loveless_console.core.sysinfo import disk_free
        try:
            free = disk_free(game)
        except Exception:
            free = None
        if free is not None and free < 10 * 1024 ** 3:
            F.append(Finding('warn', 'Only %.1f GB free on the game drive' % (free / 1024 ** 3),
                             fix='Free some space: saves and their backups need room.'))
        try:
            with open(self.ctx.file('modscan.json'), 'w', encoding='utf-8') as fh:
                json.dump(sc, fh, indent=1)
        except OSError:
            pass
        self._scan = sc
        if self._an is not None:
            self._an.reattribute()
        return done(mods=sc['mods'], dlls=(sc.get('dll') or {}).get('dlls', 0))

    @staticmethod
    def _check_loader(game):
        F = []
        if not os.path.isfile(os.path.join(game, 'BepInEx', 'core', 'BepInEx.dll')):
            F.append(Finding('error', 'BepInEx is not installed', 'No BepInEx\\core\\BepInEx.dll in the game folder.',
                             'Install Tobey\'s BepInEx Pack in Vortex and Deploy.'))
            return F
        if not os.path.isfile(os.path.join(game, 'winhttp.dll')):
            F.append(Finding('error', 'winhttp.dll (BepInEx\'s doorstop) is missing', 'Without it no mod loads.',
                             'Deploy again in Vortex (the BepInEx pack puts it in the game folder).'))
        try:
            with open(os.path.join(game, 'doorstop_config.ini'), encoding='utf-8', errors='replace') as fh:
                if re.search(r'^\s*enabled\s*=\s*false', fh.read(), re.I | re.M):
                    F.append(Finding('error', 'Doorstop is switched off (doorstop_config.ini: enabled = false)',
                                     fix='Set it to true, or redeploy the BepInEx pack.'))
        except OSError:
            pass
        return F

    def _unmanaged(self, man):
        plugins = self.p('plugins')
        known = {(f.get('relPath') or '').replace('/', '\\').lower() for f in man.get('files') or []}
        out = []
        for root, _, files in os.walk(plugins or ''):
            for f in files:
                if f.lower().endswith('.dll'):
                    rel = os.path.relpath(os.path.join(root, f), plugins).replace('/', '\\')
                    if rel.lower() not in known:
                        out.append(rel)
        return sorted(out)

    @staticmethod
    def _known_bad(sources):
        out = []
        names = {s: vortex.parse_source(s) for s in sources}
        proto = any(re.match(r'prototype ?sub', p['name'], re.I) for p in names.values())
        for mid, rx, vers, level, what, fix in KNOWN_BAD:
            if rx and rx.startswith('^SuitLib') and not proto:
                continue
            hit = {vortex.nice(s) for s, p in names.items() if (not mid or p['id'] == mid)
                   and (not rx or re.search(rx, p['name'], re.I)) and (not vers or p['version'] in vers)}
            if hit:
                out.append((level, what, fix, sorted(hit)))
        return out

    @staticmethod
    def _dll_findings(d, exp):
        F = []
        if d['dlls'] and not d['game_index']:
            F.append(Finding('warn', 'Could not read the game\'s Assembly-CSharp.dll, so plugins were not checked against it'))
        by = {}
        for x in d['missing_types'] + d['missing_members']:
            by.setdefault(x['mod'], []).append(x)
        lib = [m for m, xs in by.items() if all(x['asm'] not in dllcheck.GAME_ASMS for x in xs)]
        game = [m for m in by if m not in lib]
        if game:
            F.append(Finding('error', 'Plugins that call game code which is not there (%d)' % len(game),
                             'Built for an older game or Nautilus; they throw TypeLoad/MissingMethod errors when that code runs.',
                             'Look for an update; until then disable them in Vortex. D lists each reference.',
                             items=['%s: %s' % (m, _brief(by[m])) for m in sorted(game)], id='dll.game'))
        if lib:
            F.append(Finding('error', 'Plugins that call a library mod\'s code which is not there (%d)' % len(lib),
                             'A library (Nautilus, SuitLib, ECCLibrary...) changed and dropped something they use. If that '
                             'code runs while a save loads, the load can freeze.',
                             'Roll the library back to the version they were built for (Vortex version button), or disable them.',
                             items=['%s: %s' % (m, _brief(by[m])) for m in sorted(lib)], id='dll.lib'))
        for m in by:
            exp['mod:' + m.lower()] = 'pre-flight: calls code that is not there'
        miss = {}
        for x in d['missing_asms']:
            miss.setdefault(x['asm'], set()).add(x['mod'])
        if miss:
            F.append(Finding('warn', 'Plugins that need a DLL that is not installed (%d)' % len(miss),
                             fix='Install the mod that provides it, or disable the plugin.',
                             items=['%s, needed by %s' % (a, ', '.join(sorted(ms))) for a, ms in sorted(miss.items())], id='dll.asm'))
        if d['unreadable']:
            F.append(Finding('warn', 'Files named .dll in plugins that are not DLLs (%d)' % len(d['unreadable']),
                             fix='Reinstall that mod in Vortex.', items=d['unreadable'][:20]))
        F.append(Finding('info', '%d plugin DLLs checked against the game, Nautilus and the library mods' % d['dlls']))
        return F

    # ------------------------------------------------------------------ structures
    def _structures(self):
        sdir = os.path.join(self.p('plugins') or '', 'EpicStructureLoader', 'Structures')
        files = [f for f in _ls(sdir) if f.lower().endswith('.structure')]
        if not files:
            return None
        fails = self._spawn_fails()
        rows, ids = [], {}
        for i, f in enumerate(files):
            try:
                with open(os.path.join(sdir, f), encoding='utf-8-sig') as fh:
                    ents = json.load(fh).get('Entities') or []
            except (OSError, ValueError, AttributeError):
                rows.append({'file': f[:-10], 'entities': 0, 'missing': 0, 'missing_pct': 0, 'unreadable': True})
                continue
            miss = 0
            for e in ents:
                cid = e.get('classId') if isinstance(e, dict) else None
                if fails and cid in fails:
                    miss += 1
                    lst = ids.setdefault(cid, [])
                    if i not in lst:
                        lst.append(i)
            rows.append({'file': f[:-10], 'entities': len(ents), 'missing': miss,
                         'missing_pct': int(round(100.0 * miss / len(ents))) if ents else 0})
        rows.sort(key=lambda r: (-r['missing_pct'], r['file']))
        return {'rows': rows, 'entities': sum(r['entities'] for r in rows), 'missing': sum(r['missing'] for r in rows),
                'known': fails is not None, 'map': {'files': [f[:-10] for f in files], 'ids': ids}}

    @staticmethod
    def _structure_finding(st):
        if not st['known']:
            return Finding('info', 'World structures: %d file(s), %d props (the last log did not reach the world, so what '
                           'loads is not known yet)' % (len(st['rows']), st['entities']), id='structures')
        bad = [r for r in st['rows'] if r['missing_pct'] >= 80]
        return Finding('warn' if bad else 'info', 'World structures: %d file(s), %d of %d props did not load last session (%d%%)' % (
            len(st['rows']), st['missing'], st['entities'], round(100.0 * st['missing'] / max(1, st['entities']))),
            'Epic Structure Loader places props from mods that are not installed; those pieces are missing in the world.',
            ('W shows each file. Files 80-100% missing add little; back up the save before moving any out.' if bad else ''),
            items=['%-34s %3d%% missing of %d' % (r['file'], r['missing_pct'], r['entities']) for r in st['rows']
                   if r['missing_pct']][:25], id='structures')

    def _spawn_fails(self):
        """Prop ids the last LogOutput.log could not place, or None when that log never reached the world."""
        out, world = set(), False
        try:
            with open(os.path.join(self.p('bepinex') or '', 'LogOutput.log'), encoding='utf-8', errors='replace') as fh:
                for line in fh:
                    m = SPAWN_FAIL.search(line)
                    if m:
                        out.add(m.group(1))
                    elif not world and IN_WORLD.search(line):
                        world = True
        except OSError:
            return None
        return out if (out or world) else None

    # ------------------------------------------------------------------ saves
    def slots(self):
        """[{name, files, size, mtime, has_info, info}] for each SavedGames slot."""
        d = self.p('save_dir')
        out = []
        for n in _ls(d):
            p = os.path.join(d, n)
            if not os.path.isdir(p) or not re.match(r'^slot\d+', n, re.I):
                continue
            size = mtime = files = 0
            for root, _, fs in os.walk(p):
                for x in fs:
                    try:
                        st = os.stat(os.path.join(root, x))
                    except OSError:
                        continue
                    files += 1
                    size += st.st_size
                    mtime = max(mtime, st.st_mtime)
            gi = os.path.join(p, 'gameinfo.json')
            info = {}
            if os.path.isfile(gi):
                try:
                    with open(gi, encoding='utf-8-sig') as fh:
                        info = json.load(fh)
                except (OSError, ValueError):
                    info = {}
            out.append({'name': n, 'files': files, 'size': size, 'mtime': mtime, 'has_info': os.path.isfile(gi),
                        'info': info if isinstance(info, dict) else {}})
        return out

    def backups(self):
        bk = self.p('backup_dir')
        return [(n, _mtime(os.path.join(bk, n))) for n in _ls(bk) if os.path.isdir(os.path.join(bk, n))]

    def _slot_findings(self):
        slots = self.slots()
        bad = [s for s in slots if not s['has_info']]
        good = [s for s in slots if s['has_info']]
        bks = self.backups()
        F = []
        if bad:
            F.append(Finding('error' if not good else 'warn',
                             '%d save slot(s) without gameinfo.json%s' % (len(bad), ' (no loadable save at all)' if not good else ''),
                             'Only mod side-files are in them (Vehicle Framework, AVS), so the game cannot list or load them.'
                             + (' Earlier copies are in SNAppData\\SavedGamesBackup (%d, newest %s).' % (
                                 len(bks), _when(max(t for _, t in bks))) if bks else ''),
                             'A shows each slot. Restore a backup copy into SavedGames before starting a new game over it.',
                             items=['%s: %d files, %s, last written %s' % (s['name'], s['files'], human_size(s['size']),
                                                                         _when(s['mtime'])) for s in bad], id='slots'))
        if good:
            F.append(Finding('info', '%d save slot(s): %s' % (len(good), ', '.join(
                '%s (%s)' % (s['name'], _when(s['mtime'])) for s in good[:6]))))
        return F

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        verdict = pm['run']['verdict']
        crash_line = _grep_first(os.path.join(self.p('user_dir') or '', 'Player.log'),
                                 ('Crash!!!', 'Received signal SIGSEGV', 'Native Crash Reporting'))
        if crash_line and verdict != 'clean':
            out.append('Player.log has a crash report ("%s"); the lines above it there show what ran last.' % crash_line[:160])
        for d in self._crash_dirs(since=(time.time() - (pm['run'].get('length_s') or 0) - 120) if verdict != 'clean' else time.time() + 1)[-1:]:
            out.append('Unity wrote a crash report: %s' % d)
        if an.phase == 'loadsave' and verdict != 'clean':
            s = 'The save load stopped after: %s.' % (an.last_step or '?')
            co = [g for g in an.groups.values() if g.rule == 'sn.coroutine']
            if co:
                g = co[-1]
                s += ' Earlier, a loading routine of %s broke (%s); a mod waiting on it hangs the load. Fix that first.' % (
                    g.mod or '?', (g.refs or [g.title])[0])
            else:
                s += ' The step after it is the one that hung; errors from that mod earlier in the session (x) are the lead.'
            out.append(s)
        if an.failed:
            out.append('%d plugin(s) threw while starting: %s. Their features are missing this session.' % (
                len(an.failed), ', '.join(sorted(an.failed)[:8])))
        if verdict != 'clean' and an.reached('ingame'):
            out.append('It got into the world, so the load itself was fine; whatever ended it happened in play.')
        if an.slots_bad:
            out.append('Save slots without game data: %s (A shows them; earlier saves may be in SavedGamesBackup).' % ', '.join(an.slots_bad))
        if not self.nsmap():
            out.append('Run the pre-flight (k) once: it maps every plugin\'s code to its Vortex mod, so errors name the mod.')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('LogOutput.log', os.path.join(self.p('bepinex') or '', 'LogOutput.log')),
                ('Player.log', os.path.join(self.p('user_dir') or '', 'Player.log')), ('Plugins', self.p('plugins')),
                ('Saves', self.p('save_dir')), ('Save backups', self.p('backup_dir')), ('Vortex staging', self.p('staging')),
                ('Manifest', self.manifest().get('from')), ('Crash reports', self.p('crash_root'))]
        return ['%-15s %s' % (k, v or '-') for k, v in rows]

    # ------------------------------------------------------------------ pack keys
    def action_mods(self, ui):
        self._man = None
        man = self.manifest()
        if not man:
            ui.out('  no Vortex deployment manifest found (i shows where the console looked)')
            return
        a = vortex.analyse(man, None)
        ui.head('Vortex deployed %d mods into BepInEx\\plugins' % len(a['sources']))
        stg = self.p('staging') or ''
        rows = sorted(((_mtime(os.path.join(stg, s)), s) for s in a['sources']), reverse=True)
        recent = [(t, s) for t, s in rows if t and t >= time.time() - 7 * 86400]
        ui.out('  installed or updated in Vortex in the last 7 days: %d' % len(recent))
        for t, s in recent[:30]:
            ui.out('    %s  %s' % (time.strftime('%m-%d %H:%M', time.localtime(t)), vortex.nice(s)[:90]))
        for t in a['twover']:
            ui.out(ui.c('yel', '  two versions deployed: ') + ', '.join(vortex.nice(s) for s in t['sources']))
        for o in a['overwrite']:
            ui.out(ui.c('red', '  overwrite: ') + '%s replaces %s in %s' % (vortex.nice(o['winner']), vortex.nice(o['main']), o['folder']))
        an = ui.mon.an
        if getattr(an, 'plugins', None):
            ui.out('  this session BepInEx started %d plugins%s' % (len(an.plugins), (', %d threw' % len(an.failed)) if an.failed else ''))
        ui.out('  u lists what changed since the last good run; k runs the full pre-flight.')

    def action_clashes(self, ui):
        gs = [g for g in ui.mon.an.groups.values() if g.rule in ('n.enumdup', 'n.techdata', 'n.overwrite', 'g.equipdup', 'n.combo')]
        ui.head('Nautilus clashes this session (%d)' % len(gs))
        if not gs:
            ui.out('  none yet (they show while the plugins start)')
        for g in sorted(gs, key=lambda g: (g.rule, g.title)):
            ui.out('  %-66s %s' % (g.title[:66], ('x%d' % g.count) if g.count > 1 else ''))
            for r in g.refs[:6]:
                ui.out('      ' + r[:110])
        ui.out('  The mod that registers last wins; it only matters if you miss the other mod\'s item or recipe.')

    def action_structures(self, ui):
        st = self._structures()
        if not st:
            ui.out('  no Epic Structure Loader files in plugins\\EpicStructureLoader\\Structures')
            return
        ui.head('World structures: %d files, %d props%s' % (len(st['rows']), st['entities'], (
            ', %d did not load last session' % st['missing']) if st['known'] else ' (the last log did not reach the world)'))
        for r in st['rows']:
            ui.out('  %-34s %6d props  %3d%% missing %s' % (r['file'][:34], r['entities'], r['missing_pct'],
                                                         ui.c('yel', '#' * (r['missing_pct'] // 10))))
        ui.out('  A file mostly missing places props from a mod you do not have. Back up the save before moving one out.')

    def action_slots(self, ui):
        slots = self.slots()
        ui.head('Save slots in SNAppData\\SavedGames (%d)' % len(slots))
        for s in slots:
            i = s['info']
            if s['has_info']:
                what = ', '.join(x for x in (str(i.get('gameMode', '')), ('played %s' % fmt_dur(i['gameTime'])) if isinstance(
                    i.get('gameTime'), (int, float)) else '') if x) or 'game data present'
            else:
                what = ui.c('red', 'no gameinfo.json: the game cannot load it')
            ui.out('  %-10s %s  %8s  %s' % (s['name'], _when(s['mtime']), human_size(s['size']), what))
        bks = self.backups()
        if bks:
            ui.out('  SavedGamesBackup: %s' % ', '.join('%s (%s)' % (n, _when(t)) for n, t in bks[:8]))
        ui.out('  The console copies a slot each time the game saves it (b backs up all now; o opens the data folder).')

    def action_findfile(self, ui):
        pat = ui.keys.line('  file name or pattern (regex) to find in BepInEx\\plugins: ').strip()
        if not pat:
            return
        try:
            rx = re.compile(pat, re.I)
        except re.error as e:
            ui.out('  bad regex: %s' % e)
            return
        ui.head('Files matching "%s"' % pat)
        rows = self.find_files(rx)
        for rel, s in rows[:200]:
            ui.out('  %-70s %s' % (rel[:70], vortex.nice(s) if s else ui.c('dim', '(not from Vortex)')))
        if len(rows) > 200:
            ui.out('  ... %d more' % (len(rows) - 200))
        if not rows:
            ui.out('  nothing')

    def find_files(self, rx):
        src = {(f.get('relPath') or '').replace('/', '\\').lower(): f.get('source') for f in self.manifest().get('files') or []}
        plugins = self.p('plugins') or ''
        out = []
        for root, _, files in os.walk(plugins):
            for f in files:
                rel = os.path.relpath(os.path.join(root, f), plugins).replace('/', '\\')
                if rx.search(rel):
                    out.append((rel, src.get(rel.lower())))
        return sorted(out)

    def action_dllcheck(self, ui):
        d = self.scan().get('dll')
        if not d:
            ui.out('  no DLL check yet: k runs the pre-flight')
            return
        ui.head('Plugin DLL check of %s: %d DLLs' % (self.scan().get('generated', '?'), d['dlls']))
        by = {}
        for x in d['missing_types'] + d['missing_members']:
            by.setdefault(x['mod'], []).append(x)
        if not by and not d['missing_asms']:
            ui.out('  every reference resolves')
        for m in sorted(by):
            ui.out('  ' + ui.c('red', m))
            for x in by[m][:8]:
                ui.out('      %-26s %s' % (x['asm'][:26], x['what'][:110]))
            if len(by[m]) > 8:
                ui.out('      ... %d more' % (len(by[m]) - 8))
        for x in d['missing_asms'][:20]:
            ui.out('  %s needs %s %s (not installed)' % (x['mod'], x['asm'], x['ver']))


def _key(p):
    return os.path.normcase(os.path.abspath(p))


def _owner_map(man, plugins):
    out = {}
    for f in (man or {}).get('files') or []:
        rel = (f.get('relPath') or '').replace('\\', '/')
        if rel.lower().endswith('.dll'):
            out[_key(os.path.join(plugins, *rel.split('/')))] = vortex.parse_source(f.get('source'))['name']
    return out


def _brief(xs):
    ts = [x['what'] for x in xs]
    return '%s%s' % ('; '.join(t.split(' ')[0] for t in ts[:3]), (' and %d more' % (len(ts) - 3)) if len(ts) > 3 else '')


def _grep_first(path, needles):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                if any(n in line for n in needles):
                    return line.strip()
    except OSError:
        pass
    return None


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except (OSError, TypeError):
        return 0


def _when(t):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(t)) if t else '?'


def _ls(d):
    try:
        return sorted(os.listdir(d)) if d else []
    except OSError:
        return []
