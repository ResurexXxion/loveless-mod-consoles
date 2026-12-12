r"""Sons of the Forest (Steam, Windows) with RedLoader mods.

Build 20228174 (Patch 16 Hotfix 3, 2025-10-03, the latest), Unity 2022.2.16f1 IL2CPP, RedLoader 0.8.6 (Doorstop proxy
version.dll + _Redloader\). Follows two logs that share the PC clock:
  _Redloader\Latest.log   RedLoader start-up, interop generation, every mod it loads and every mod exception
  LocalLow\Endnight\SonsOfTheForest\Player.log   Unity's own log (overwritten each launch; the run before is Player-prev.log)
Saves are folders under Saves\<SteamID64>\SinglePlayer|Multiplayer\<save id>; the save guard copies each one as it is written.
The pre-flight reads every mod's manifest (Mods\<Name>\manifest.json) and checks the loader, dependencies, duplicates, mods
built for BepInEx, DLLs dropped without a folder, and settings the game was given. Read-only toward the game folder.
"""
import json, os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import human_size
from .rules import RULES
from .analyzer import SotfAnalyzer
from . import mods as M
from . import keys as K

APPID = '1326470'
EXE = 'SonsOfTheForest.exe'
USER_SUB = ('Endnight', 'SonsOfTheForest')


class Pack(GamePack):
    id = 'sotf'
    name = 'Sons of the Forest'
    short = 'Sons'
    version = '2.1.0'
    status = 'beta'             # built 2026-12-12 from the developer's first RedLoader launch; waiting for a play session
    tied_to = 'RedLoader 0.8.x mods (Nexus and sotf-mods.com)'
    steam_appid = APPID
    process_names = [EXE]
    keys = {'M': ('mods: what RedLoader loaded, versions, failures', 'mods'),
            'D': ('pre-flight mod check (manifests, dependencies, loader)', 'modcheck')}
    DEFAULT_SETTINGS = {}
    rules = RULES
    Analyzer = SotfAnalyzer
    min_ingame_s = 900

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._scan = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        game = o('game_dir') or P.find_steam_game(APPID, ('Sons Of The Forest',)) or ''
        if game and not os.path.isfile(os.path.join(game, EXE)):
            game = ''
        user = o('user_dir') or P.locallow(*USER_SUB)
        self.paths = {'game_dir': game, 'user_dir': user,
                      'redloader_dir': os.path.join(game, '_Redloader') if game else '',
                      'mods_dir': os.path.join(game, 'Mods') if game else '',
                      'libs_dir': os.path.join(game, 'Libs') if game else '',
                      'userdata_dir': os.path.join(game, 'UserData') if game else '',
                      'save_root': os.path.join(user, 'Saves'),
                      'settings': os.path.join(user, 'SonsGameSettings.cfg'),
                      'crash_root': P.temp_dir('Endnight', 'SonsOfTheForest', 'Crashes')}
        return bool(game)

    def p(self, key):
        if not self.paths:
            self.detect()
        return self.ctx.path_override(key) or self.paths.get(key)

    def logs(self):
        out = {}
        rl = os.path.join(self.p('redloader_dir') or '', 'Latest.log')
        if os.path.isfile(rl):
            out['redloader'] = rl
        pl = os.path.join(self.p('user_dir') or '', 'Player.log')
        if os.path.isfile(pl):
            out['player'] = pl
        return out

    def source_for(self, path):
        n = os.path.basename(path).lower()
        return 'player' if n.startswith('player') or n.endswith('__player.log') else 'redloader'

    def analyzer(self, known=None, ignore=None, expected=None):
        self._an = SotfAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, owners=self.owners())
        self._an.patch_owner = self.patch_owner
        return self._an

    def patch_owner(self, method):
        """Installed mods whose DLL contains this game method's name (a Harmony patch names its target). Inferred, cached."""
        cache = self.__dict__.setdefault('_patch_owner_cache', {})
        if method in cache:
            return cache[method]
        mods = self.p('mods_dir')
        names, own = [], self.owners()
        if mods and os.path.isdir(mods) and re.fullmatch(r'\w{4,}', method):
            needle = method.encode('ascii')
            for f in sorted(os.listdir(mods)):
                if not f.lower().endswith('.dll'):
                    continue
                try:
                    with open(os.path.join(mods, f), 'rb') as fh:
                        if needle in fh.read():
                            names.append(own.get(f[:-4].lower(), f[:-4]))
                except OSError:
                    pass
        cache[method] = names
        return names

    # ------------------------------------------------------------------ mods
    def scan(self):
        if self._scan is None:
            self._scan = M.scan(self.p('game_dir'))
        return self._scan

    def owners(self):
        """{dll base name lower: mod name} so stack traces and log tags name the mod."""
        sc = self.scan()
        return {k: v for k, v in (sc.get('owners') or {}).items()}

    def mods_loaded(self, analyzer):
        an = analyzer or self._an
        if an is not None and an.loaded:
            return len(an.loaded)
        return len(self.scan().get('mods') or []) or None

    def game_version(self, analyzer=None):
        an = analyzer or self._an
        v = getattr(an, 'game_ver', '') if an is not None else ''
        b = M.build_id(self.p('game_dir'))
        return ' '.join(x for x in (v, ('build %s' % b) if b else '') if x) or None

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        root = self.p('save_root')
        out = []
        for sid in _ls(root):
            for kind in ('SinglePlayer', 'Multiplayer'):
                d = os.path.join(root, sid, kind)
                if os.path.isdir(d):
                    out.append(SaveSet('%s-%s' % (kind.lower(), sid[-4:]), d, folders_are_saves=True, min_interval_s=60))
        return out

    def dump_dirs(self):
        return [P.crash_dump_dir()] + [os.path.join(self.p('crash_root'), n) for n in _ls(self.p('crash_root'))][-10:]

    def dump_filter(self, filename):
        f = filename.lower()
        return f.endswith('.dmp') and (f.startswith('sonsoftheforest') or f == 'crash.dmp')

    dump_families = [
        ('SOTF-gameassembly', lambda d: (d.get('module') or '').lower().startswith('gameassembly'),
         'Crash inside the game code (GameAssembly.dll)',
         'Game code hit something it could not handle; with mods, often a Harmony patch changing game behaviour.',
         'Look at the last mod exceptions in the console (x lists them by mod); remove the newest mod first.'),
        ('SOTF-unity', lambda d: (d.get('module') or '').lower().startswith('unityplayer'),
         'Crash inside the Unity engine', 'Graphics, memory or the GPU driver.',
         'Check the VRAM line and lower Textures/Shadows if it repeats in the same place.'),
        ('SOTF-coreclr', lambda d: (d.get('module') or '').lower().startswith(('coreclr', 'clrjit', 'hostfxr')),
         'Crash inside .NET 6 (RedLoader\'s runtime)', 'A mod (or RedLoader itself) broke the .NET runtime.',
         'Launch without mods (rename Mods for one run); if that works, add mods back two at a time.'),
    ]
    dump_notes = [(('0harmony',), 'Harmony (the patching library every RedLoader mod uses) is on the crashing thread.'),
                  (('dobby',), 'dobby.dll (RedLoader\'s native hook library) is on the crashing thread.')]

    def snapshot_files(self):
        out = {}
        s = self.p('settings')
        if s and os.path.isfile(s):
            out['SonsGameSettings.cfg'] = s
        cfg = os.path.join(self.p('userdata_dir') or '', '_Redloader.cfg')
        if os.path.isfile(cfg):
            out['_Redloader.cfg'] = cfg
        return out

    def fingerprint(self):
        sc = self.scan()
        if not sc.get('mods'):
            return None
        items = {'%s %s' % (m['id'], m.get('version') or '?'): m.get('dll') or '' for m in sc['mods']}
        files = {}
        for f in ('GameAssembly.dll', 'UnityPlayer.dll', 'version.dll'):
            p = os.path.join(self.p('game_dir') or '', f)
            if os.path.isfile(p):
                st = os.stat(p)
                files[f] = '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))
        return {'game': 'Sons of the Forest %s' % (self.game_version() or '?'), 'items': items,
                'order': sorted(items), 'settings': {}, 'files': files}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        F, exp = [], {}
        game = self.p('game_dir')
        if not game:
            F.append(Finding('error', 'Sons of the Forest not found', 'No Steam library has app %s.' % APPID,
                             'Set "game_dir" under "paths" in settings.json.'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        self._scan = sc = M.scan(game)
        for f in M.findings(sc, self.p('settings')):
            F.append(Finding(*f[:3], fix=f[3] if len(f) > 3 else '', items=f[4] if len(f) > 4 else None,
                             id=f[5] if len(f) > 5 else None))
        for m in sc.get('mods') or []:
            if m.get('bepinex'):
                exp['mod:' + m['id'].lower()] = 'pre-flight: built for BepInEx, RedLoader will not load it'
        try:
            cl = [c for c in self._key_clashes() if c[0] == 'warn']
        except Exception as e:                     # never let the key check break the pre-flight
            cl, F = [], F + [Finding('info', 'Keybind check skipped: %s' % e)]
        if cl:
            F.append(Finding('warn', 'Keys used by two always-on actions', 'Pressing the key does both.',
                             'Rebind one of them in its UserData\\*.cfg (game closed). --keybinds lists every shared key.',
                             items=['%s: %s' % (c, ' + '.join(p.split('  (only')[0] for p in parts)) for _, c, parts in cl],
                             id='keys'))
        try:
            with open(self.ctx.file('modscan.json'), 'w', encoding='utf-8') as fh:
                json.dump(sc, fh, indent=1)
        except OSError:
            pass
        return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1), 'mods': len(sc.get('mods') or [])})

    # ------------------------------------------------------------------ keybinds
    def _key_inputs(self):
        game = self.p('game_dir')
        reg = K.registered_names(os.path.join(self.p('redloader_dir') or '', 'Latest.log'))
        return K.mod_binds(self.p('userdata_dir'), reg), K.game_binds(game, self.ctx.file('game-binds.json'))

    def _key_clashes(self):
        mods, game = self._key_inputs()
        return K.find_clashes(mods, game, self.ctx.settings.get('key_clash_ignore'))

    def keybind_clashes(self):
        if not self.p('game_dir'):
            return ['Sons of the Forest not found']
        mods, game = self._key_inputs()
        return K.report(mods, game, self.ctx.settings.get('key_clash_ignore'))

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        verdict = pm['run']['verdict']
        if an.loader_ver is None and an.lines and 'redloader' not in an.sources:
            out.append('RedLoader did not start (no _Redloader\\Latest.log this run): version.dll or doorstop_config.ini is missing, '
                       'or a Windows update blocks it (RedLoader issue #48). Mods did not load.')
        if an.interop_s:
            out.append('RedLoader rebuilt its game interop files this launch (%d s). That happens on the first launch and after '
                       'a game or RedLoader update.' % an.interop_s)
        failed = [m for m, st in an.loaded.items() if st == 'failed']
        if failed:
            out.append('Mods that failed to load: %s. Check each one\'s page for a version that matches RedLoader %s.'
                       % (', '.join(failed), an.loader_ver or '?'))
        if verdict != 'clean' and an.mod_errors:
            top = sorted(an.mod_errors.items(), key=lambda kv: -kv[1])[:3]
            out.append('Mod exceptions this run: %s. The one nearest the end is the first suspect.'
                       % ', '.join('%s (%d)' % kv for kv in top))
        if an.menu_at is None and verdict != 'clean' and an.lines:
            out.append('It ended before the title screen. If it was not closed by hand, move the newest mods out of Mods\\ '
                       'and launch again.')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('RedLoader', self.p('redloader_dir')), ('Mods', self.p('mods_dir')),
                ('Player.log', os.path.join(self.p('user_dir') or '', 'Player.log')), ('Saves', self.p('save_root')),
                ('Settings', self.p('settings'))]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]

    # ------------------------------------------------------------------ pack keys
    def action_mods(self, ui):
        an = ui.mon.an if getattr(ui, 'mon', None) else self._an
        sc = self.scan()
        ui.head('Mods: %d installed (%d libraries)' % (len(sc.get('mods') or []), len(sc.get('libs') or [])))
        loaded = getattr(an, 'loaded', {}) or {}
        for m in sorted(sc.get('mods') or [], key=lambda m: m['id'].lower()):
            st = loaded.get(m['id']) or loaded.get(m.get('name') or '') or ('-' if loaded else '')
            ui.out('  %-28s %-9s %-8s %s' % (m['id'][:28], m.get('version') or '?', st, m.get('name') or ''))
        for x in sc.get('libs') or []:
            ui.out('  [lib] %-22s %s' % (x['id'][:22], x.get('version') or '?'))

    def action_modcheck(self, ui):
        sc = self.scan()
        ui.head('Pre-flight mod check')
        fs = M.findings(sc, self.p('settings'))
        for f in fs:
            ui.out('  [%s] %s' % (f[0], f[1]))
            for it in (f[4] if len(f) > 4 and f[4] else [])[:30]:
                ui.out('       ' + it)


def _ls(d):
    try:
        return sorted(os.listdir(d)) if d else []
    except OSError:
        return []
