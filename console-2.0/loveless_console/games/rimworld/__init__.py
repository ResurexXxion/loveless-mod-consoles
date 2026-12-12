r"""RimWorld (Steam, Windows), mods from the Workshop arranged with RimSort (or the game's own mod list).

RimWorld 1.7 (2026-12, Waylith engine, .NET 10): RimWorld.exe, Logs\Player.log, LocalLow\...\Crashes, Prepatcher built in,
Load Them Last restarts the game once. 1.6 (Unity): RimWorldWin64.exe, Player.log in the user folder, Prepatcher mod.

Follows Player.log (overwritten at each launch), times the load to the main menu (the Loading Progress mod writes its timing
file when the menu appears), names the mod behind each error, catches the Prepatcher abort the moment it happens, and backs
up manual saves as they are written. The pre-flight checks the active mod list against what is installed and reads every
active mod's DLLs (.NET 5+ builds that make Prepatcher abort, calls into game code that no longer exists, the code
namespaces used to name mods in stack traces). Read-only toward the game, the Workshop folder and the Config folder.
"""
import json, os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import human_size, fmt_dur
from .rules import RULES
from .analyzer import RwAnalyzer
from . import modlist

APPID = '294100'
USER_SUB = ('Ludeon Studios', 'RimWorld by Ludeon Studios')
HELP = {
    'not_installed': ('error', 'Active in the mod list but not installed', 'Switch it off in RimSort (or subscribe again).'),
    'missing_dep': ('error', 'Missing dependencies', 'Subscribe to and switch on the dependency, or switch the mod off.'),
    'incompatible': ('error', 'Mods their authors mark as incompatible, both ON', 'Keep one of each pair.'),
    'duplicate': ('error', 'The same packageId installed twice', 'Unsubscribe one copy (RimSort shows both).'),
    'netcore': ('error', 'Mod DLLs built for .NET 5+: Prepatcher aborts and the game closes during loading (RimWorld 1.6)',
                'Switch these mods OFF until their authors rebuild them for RimWorld 1.6.'),
    'obsolete': ('error', 'Mods the game now has built in', 'Switch them OFF (Prepatcher on 1.7: its old Harmony breaks patching).'),
    'harmony_order': ('error', 'An old 0Harmony.dll loads before the Harmony mod',
                      'The first copy loaded wins: Harmony and many mods\' patches fail. Switch the mod off or move it below Harmony.'),
    'same_job': ('error', 'The same library ON twice', 'Keep one.'),
    'unity_reject': ('error', 'Mod DLLs RimWorld 1.7 will refuse to load (a class built on Unity code 1.7 does not have)',
                     'Switch the mod OFF until it is updated for 1.7: its buttons, windows or Defs end up with no code behind them, '
                     'which can break the whole interface.'),
    'unity_api': ('warn', 'Mod DLLs that use Unity code RimWorld 1.7 does not have',
                  'The DLL loads, but that feature throws errors when it runs; watch for them in the console.'),
    'api': ('warn', 'Mod DLLs that call game code which no longer exists',
            'They throw errors when that feature runs; watch for them in the console. Look for an update for this game version.'),
    'no_ver': ('warn', 'Mods that do not list this game version (RimSort\'s yellow)',
               'Most still work: right after a game update most of the list is here (the 1.7 developers expect 1.6 mods to run).'),
    'dep_builtin': ('info', 'Dependencies the game now has built in (RimSort may still flag them)', ''),
    'dep_alias': ('info', 'Dependencies met by another copy of the same library (RimSort may still flag them)', ''),
    'no_ver_ok': ('info', 'Mods without the version tag, on the No-Version-Warning list (reported working)', ''),
    'superseded': ('info', 'Mods with a newer version on the Workshop (RimSort\'s Use-This-Instead list)', 'Consider switching.'),
    'leftover': ('info', 'Leftover Workshop folders without About.xml (unsubscribed mods; RimWorld ignores them)', 'Safe to delete.'),
}
ORDER = ('harmony_order', 'obsolete', 'unity_reject', 'netcore', 'not_installed', 'duplicate', 'same_job', 'missing_dep', 'incompatible', 'api', 'unity_api',
         'no_ver', 'superseded', 'dep_builtin', 'dep_alias', 'no_ver_ok', 'leftover')


class Pack(GamePack):
    id = 'rimworld'
    name = 'RimWorld'
    short = 'RimWorld'
    version = '2.0.0'
    status = 'beta'
    tied_to = 'Workshop mods arranged with RimSort'
    steam_appid = APPID
    process_names = ['RimWorld.exe', 'RimWorldWin64.exe']       # 1.7 (Waylith), 1.6 (Unity)
    extra_app_names = ('RimSort.exe',)
    keys = {'M': ('mods: active, installed, updated on the Workshop lately', 'mods'),
            'T': ('load times (Loading Progress and earlier runs)', 'loadtimes'),
            'D': ('mod list and DLL findings of the last pre-flight', 'modcheck')}
    DEFAULT_SETTINGS = {'dll_checks': True}       # the pre-flight reads every active mod's DLLs (20-40 s with 1,500 mods)
    rules = RULES
    Analyzer = RwAnalyzer
    min_ingame_s = 900

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._scan = None
        self._pid = None
        self._t0 = None
        self._lp_sig = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        game = o('game_dir') or self._find_game()
        user = o('user_dir') or P.locallow(*USER_SUB)
        ws = o('workshop_dir') or P.workshop_dir(APPID) or ''
        self.paths = {'game_dir': game or '', 'user_dir': user, 'cfg_dir': os.path.join(user, 'Config'),
                      'save_dir': os.path.join(user, 'Saves'), 'workshop_dir': ws,
                      'acf': os.path.join(os.path.dirname(os.path.dirname(ws)), 'appworkshop_%s.acf' % APPID) if ws else '',
                      'rimsort_dbs': o('rimsort_dbs') or P.local_appdata('RimSort', 'dbs'),
                      'crash_root': os.path.join(user, 'Crashes'),            # 1.7: Waylith.CrashHandler
                      'crash_root_old': P.temp_dir(*USER_SUB, 'Crashes')}       # 1.6: Unity
        return bool(game) or bool(self._log_path(user))

    @staticmethod
    def _log_path(user):
        """1.7 writes Logs\\Player.log (the run before is Logs\\Player-prev.log); 1.6 wrote Player.log in the user folder."""
        if not user:
            return ''
        new, old = os.path.join(user, 'Logs', 'Player.log'), os.path.join(user, 'Player.log')
        if os.path.isdir(os.path.join(user, 'Logs')) or not os.path.isfile(old):
            return new
        return old

    @staticmethod
    def _find_game():
        d = P.find_steam_game(APPID, ('RimWorld',))
        return d if d and os.path.isfile(os.path.join(d, 'Version.txt')) else None

    def p(self, key):
        if not self.paths:
            self.detect()
        return self.ctx.path_override(key) or self.paths.get(key)

    def logs(self):
        f = self._log_path(self.p('user_dir'))
        return {'player': f} if f and os.path.isfile(f) else {}

    def source_for(self, path):
        return 'player'

    # ------------------------------------------------------------------ the last pre-flight's mod scan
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

    def names(self):
        return self.scan().get('names') or {}

    def analyzer(self, known=None, ignore=None, expected=None):
        from loveless_console.core.history import History
        try:
            prev = [r.get('load_s') for r in History(self.ctx.file('history.json')).runs()[-10:] if r.get('load_s')]
        except Exception:
            prev = []
        self._an = RwAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, env=self, prev_loads=prev)
        return self._an

    def mods_loaded(self, analyzer):
        return self.scan().get('active') or None

    def game_version(self, analyzer=None):
        an = analyzer or self._an
        if an is not None and getattr(an, 'game_ver', ''):
            return an.game_ver
        return modlist.game_version(self.p('game_dir')) or None

    # ------------------------------------------------------------------ the process: main menu from Loading Progress
    def _lp(self):
        f = os.path.join(self.p('cfg_dir') or '', modlist.LP_FILE)
        try:
            st = os.stat(f)
        except OSError:
            return None, None
        return (st.st_size, st.st_mtime), st.st_mtime

    def watch_process(self, proc, age_s, analyzer):
        if proc is None:
            self._pid = None
            return []
        if proc['pid'] != self._pid:
            self._pid = proc['pid']
            self._t0 = time.time() - (age_s or 0)
            self._lp_sig = self._lp()[0]
            return []
        sig, mtime = self._lp()
        if sig is None or sig == self._lp_sig:
            return []
        self._lp_sig = sig
        if analyzer is None or mtime < (self._t0 or 0) or getattr(analyzer, 'menu_at', 1) is not None:
            return []
        times = modlist.loading_times(self.p('cfg_dir'))
        return analyzer.menu_reached(time.time() - self._t0, times[-1] if times else None)

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        d = self.p('save_dir')
        # autosaves (Autosave-1..5) are skipped unless backup_autosaves is on; RimSort can back up the folder at launch too
        return [SaveSet('saves', d, r'\.rws$', min_bytes=2048)] if d else []

    def _crash_dirs(self, since=None):
        out = []
        for root in (self.p('crash_root'), self.p('crash_root_old')):
            for n in _ls(root):
                d = os.path.join(root, n)
                # Waylith touches Crashes\.pending at every launch; it only matters when something is in it
                if n == '.pending' and not _ls(d):
                    continue
                try:
                    t = os.path.getmtime(d)
                except OSError:
                    continue
                if os.path.isdir(d) and (since is None or t >= since):
                    out.append((t, d))
        return [d for _, d in sorted(out)[-10:]]

    def dump_dirs(self):
        # Unity writes Crashes\Crash_<date>\crash.dmp (+ error.log); Windows' LocalDumps go to CrashDumps
        return [P.crash_dump_dir()] + self._crash_dirs()

    def dump_filter(self, filename):
        f = filename.lower()
        return f.endswith('.dmp') and (f == 'crash.dmp' or f.startswith('rimworld') or 'crash' in f)

    dump_families = [
        ('RW-mono', lambda d: (d.get('module') or '').lower().startswith('mono-2.0'), 'Crash inside Mono (the C# runtime)',
         "Mod code (or a Harmony patch) did something the runtime could not survive, or memory ran out. The dump alone rarely "
         'names the mod.', 'Look at the last errors before the crash (x lists them by mod), and at the memory figures.'),
        ('RW-unity', lambda d: (d.get('module') or '').lower().startswith('unityplayer'), 'Crash inside the Unity engine',
         'Graphics, textures or memory: big texture packs, a GPU driver problem, or the game running out of memory.',
         'Check the GPU and memory figures; if it repeats after a texture change, run RimSort\'s texture optimizer again.'),
    ]
    dump_families.append(
        ('RW-clr', lambda d: (d.get('module') or '').lower().startswith(('coreclr', 'clrjit', 'waylith')),
         'Crash inside the .NET runtime or the Waylith engine (RimWorld 1.7)',
         'Mod code (or a Harmony patch) did something the runtime could not survive, a graphics/driver fault, or memory ran out.',
         'Look at the last errors before the crash (x lists them by mod), and at the GPU and memory figures.'))
    dump_notes = [(('0harmony',), 'Harmony (the patching library every code mod uses) is on the crashing thread.')]

    def snapshot_files(self):
        out = {}
        for f in ('ModsConfig.xml', 'Prefs.xml'):
            p = os.path.join(self.p('cfg_dir') or '', f)
            if os.path.isfile(p):
                out[f] = p
        return out

    def fingerprint(self):
        """Each active Workshop mod with the time Steam last updated it (from appworkshop_294100.acf)."""
        cfg = self.p('cfg_dir')
        active = modlist.active_mods(cfg)
        if not active:
            return None
        sc = self.scan()
        fp = sc.get('fingerprint') or {}
        acf = modlist.workshop_times(self.p('acf'))
        items = {}
        for pid in active:
            if pid not in fp:
                items[pid] = 'active'
                continue
            pfid, _, name = fp[pid]
            t = int(acf.get(pfid, {}).get('timeupdated', 0) or 0)
            items['%s (%s)' % (name, pfid)] = 'updated %s' % (time.strftime('%Y-%m-%d %H:%M', time.localtime(t)) if t else '?')
        files = {}
        asm = modlist.game_asm(self.p('game_dir'))
        if asm:
            st = os.stat(asm)
            files['Assembly-CSharp.dll'] = '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))
        return {'game': 'RimWorld %s' % (modlist.game_version(self.p('game_dir')) or '?'), 'items': items, 'order': active,
                'settings': {}, 'files': files}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F, exp = [], {}
        game = self.p('game_dir')
        if not game:
            F.append(Finding('error', 'RimWorld not found', 'No Steam library has it (app %s).' % APPID,
                             'Set "game_dir" under "paths" in settings.json (the folder with Version.txt).'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        if not os.path.isfile(os.path.join(self.p('cfg_dir') or '', 'ModsConfig.xml')):
            F.append(Finding('error', 'ModsConfig.xml not found', self.p('cfg_dir'),
                             'Start RimWorld once, or set "user_dir" under "paths" in settings.json.'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        sc = modlist.preflight_scan({k: self.p(k) for k in ('game_dir', 'workshop_dir', 'cfg_dir', 'acf', 'rimsort_dbs')}, say,
                                    dll_checks=self.ctx.settings.get('dll_checks', True))
        try:
            with open(self.ctx.file('modscan.json'), 'w', encoding='utf-8') as fh:
                json.dump(sc, fh, indent=1)
        except OSError:
            pass
        self._scan = sc
        F.append(Finding('info', 'RimWorld %s: %d mods ON, %d installed but OFF%s' % (
            sc['game_version'] or '?', sc['active'], sc['inactive_installed'],
            ('; %d mod DLLs read' % sc['dlls']) if sc.get('dlls') else '')))
        if self.ctx.settings.get('dll_checks', True) and not sc.get('game_index'):
            F.append(Finding('warn', 'Could not read the game\'s Assembly-CSharp.dll, so mod DLLs were not checked against it'))
        by = {}
        for i in sc['issues']:
            by.setdefault(i['id'], []).append(i)
        for iid in sorted(by, key=lambda k: ORDER.index(k) if k in ORDER else 99):
            level, title, fix = HELP.get(iid, ('warn', iid, ''))
            items = ['%s%s: %s' % (i['mod'], (' [%s]' % i['pfid']) if i.get('pfid') and iid != 'leftover' else '', i['text'])
                     for i in by[iid]]
            F.append(Finding(level, '%s (%d)' % (title, len(items)), fix=fix, items=items, id=iid))
            if iid in ('api', 'netcore', 'harmony_order', 'obsolete', 'unity_reject', 'unity_api'):
                for i in by[iid]:
                    exp['mod:' + i['mod'].lower()] = 'pre-flight: ' + {
                        'netcore': 'built for .NET 5+', 'api': 'calls game code that no longer exists',
                        'harmony_order': 'ships an old 0Harmony that loads first', 'obsolete': 'built into this game version',
                        'unity_reject': 'DLL refused on 1.7 (Unity base class missing)',
                        'unity_api': 'uses Unity code 1.7 does not have'}[iid]
        lt = sc.get('loading_times') or []
        if lt:
            F.append(Finding('info', 'Loading Progress: last load %s%s' % (fmt_dur(lt[-1]), (' (earlier: %s)' % ', '.join(
                fmt_dur(x) for x in lt[-6:-1])) if len(lt) > 1 else '')))
        saves = [f for f in _ls(self.p('save_dir')) if f.lower().endswith('.rws')]
        small = [f for f in saves if _size(os.path.join(self.p('save_dir'), f)) < 2048]
        if small:
            F.append(Finding('error', 'Save file(s) under 2 KB (cut off)', items=small,
                             fix='Do not load them; copies are in the save-backups folder if the console was running.'))
        from loveless_console.core.sysinfo import disk_free
        try:
            free = disk_free(game)
        except Exception:
            free = None
        if free is not None and free < 10 * 1024 ** 3:
            F.append(Finding('warn', 'Only %.1f GB free on the game drive' % (free / 1024 ** 3),
                             fix='Free some space: saves and the texture cache need room.'))
        return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1), 'mods': sc['active'], 'dlls': sc.get('dlls', 0)})

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        verdict = pm['run']['verdict']
        pf = an.prepatch_fatal
        if pf:
            mod = pf['mod'] or ''
            if mod.startswith('code namespace '):
                mod = 'the mod whose code is in %s (the pre-flight, k, maps it to a mod name)' % mod[15:]
            out.append('Prepatcher aborted, so the game closed itself during loading. Switch off %s in RimSort and launch again. '
                       'The pre-flight (k) finds any other mod built the same way before you launch.' % (mod or 'the mod named in the error'))
        crash = self._crash_dirs(since=(time.time() - (pm['run'].get('length_s') or 0) - 120) if verdict != 'clean' else time.time() + 1)
        if an.harmony_old:
            out.append('An old 0Harmony (%s) loaded before the Harmony mod, so Harmony patches failed. The pre-flight (k) names the '
                       'mod that ships it ("old 0Harmony.dll loads before the Harmony mod"); switch it off.' % an.harmony_old)
        if an.restart and verdict == 'clean':
            out.append('This run ended with a planned restart (Load Them Last or a mod asked for it); the relaunch is the next run.')
        for d in crash[-1:]:
            el = os.path.join(d, 'error.log')
            if not os.path.isfile(el):
                el = next((os.path.join(d, f) for f in _ls(d) if f.lower().endswith(('.txt', '.log'))), el)
            try:
                with open(el, encoding='utf-8', errors='replace') as fh:
                    head = [l.strip() for l in fh.readlines()[:6] if l.strip()]
            except OSError:
                head = []
            out.append('The game wrote a crash report: %s%s' % (d, ('. %s begins: ' % os.path.basename(el) + ' | '.join(head)[:400]) if head else ''))
        if verdict != 'clean' and not pf and an.menu_at is None and not an.engine_crash and an.lines:
            out.append('It ended during loading (%s). If it was not closed by hand, look at the last errors before the end and at '
                       'the Windows events (h).' % an.labels.get(an.phase, an.phase))
        if an.menu_at is not None and verdict != 'clean':
            out.append('It got past the main menu, so the load itself was fine; whatever ended it happened in play.')
        if verdict != 'clean' and an.saves:
            out.append('Saves written this session are in the save-backups folder (o opens the data folder).')
        if not self.nsmap():
            out.append('Run the pre-flight (k) once: it maps every mod\'s code to its name, so errors can be traced to a mod.')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('Player.log', self._log_path(self.p('user_dir')) or '-'),
                ('Config', self.p('cfg_dir')), ('Saves', self.p('save_dir')), ('Workshop', self.p('workshop_dir')),
                ('Crash reports', self.p('crash_root')), ('Crashes (1.6)', self.p('crash_root_old'))]
        return ['%-14s %s' % (k, v or '-') for k, v in rows]

    # ------------------------------------------------------------------ pack keys
    def action_mods(self, ui):
        sc = self.scan()
        if not sc:
            ui.out('  no pre-flight result yet: k runs it (20-40 s with a big mod list)')
            return
        ui.head('Mods: %d ON, %d installed but OFF, game %s (pre-flight of %s)' % (
            sc['active'], sc['inactive_installed'], sc['game_version'], sc['generated']))
        acf = modlist.workshop_times(self.p('acf'))
        cut = time.time() - 7 * 86400
        rows = []
        for pid, (pfid, _, name) in (sc.get('fingerprint') or {}).items():
            t = int(acf.get(pfid, {}).get('timeupdated', 0) or 0)
            if t >= cut:
                rows.append((t, name, pfid))
        rows.sort(reverse=True)
        ui.out('  updated on the Workshop in the last 7 days: %d' % len(rows))
        for t, name, pfid in rows[:40]:
            ui.out('    %s  %-60s %s' % (time.strftime('%m-%d %H:%M', time.localtime(t)), name[:60], pfid))
        if len(rows) > 40:
            ui.out('    ... %d more' % (len(rows) - 40))
        ui.out('  u lists what changed since the last good run.')

    def action_loadtimes(self, ui):
        ui.head('Load times')
        lt = modlist.loading_times(self.p('cfg_dir'))
        if lt:
            ui.out('  Loading Progress: ' + ', '.join(fmt_dur(x) for x in lt[-10:]))
        an = ui.mon.an
        sec = an.section('load')
        for l in (sec or {}).get('lines', []):
            if 'load' in l:
                ui.out('  ' + l)
        try:
            runs = [r for r in ui.mon.history.runs() if r.get('load_s')][-10:]
        except Exception:
            runs = []
        for r in runs:
            ui.out('  %s  %s' % (r.get('start', r.get('when', ''))[:16] if isinstance(r.get('start', r.get('when')), str) else '',
                                 fmt_dur(r['load_s'])))
        if not lt and not runs:
            ui.out('  none recorded yet (Loading Progress writes the time when the main menu appears)')

    def action_modcheck(self, ui):
        sc = self.scan()
        if not sc:
            ui.out('  no pre-flight result yet: k runs it')
            return
        ui.head('Pre-flight of %s (%s s)' % (sc['generated'], sc['seconds']))
        by = {}
        for i in sc['issues']:
            by.setdefault(i['id'], []).append(i)
        if not by:
            ui.out('  all clear')
        for iid in sorted(by, key=lambda k: ORDER.index(k) if k in ORDER else 99):
            level, title, fix = HELP.get(iid, ('warn', iid, ''))
            ui.out('  %s (%d)%s' % (title, len(by[iid]), ('  - ' + fix) if fix else ''))
            for i in by[iid][:25]:
                ui.out('     %-44s %-11s %s' % (i['mod'][:44], i.get('pfid') or '', i['text'][:150]))
            if len(by[iid]) > 25:
                ui.out('     ... %d more' % (len(by[iid]) - 25))


def _ls(d):
    try:
        return sorted(os.listdir(d)) if d else []
    except OSError:
        return []


def _size(p):
    try:
        return os.path.getsize(p)
    except OSError:
        return 0
