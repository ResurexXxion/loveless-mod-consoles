"""Mass Effect Legendary Edition (Steam, Windows), modded with ME3Tweaks Mod Manager (M3).

Follows the ASI loader's logs (ME1 has the most: the DLC autoloader and texture override log every step), looks inside the
game process to tell a modded launch from a vanilla one, guards the saves of all three games, and remembers the modded
setup (ASIs, DLC mods, Coalesced, the exe) from the last good run so a change can be named when something breaks.
Read-only toward the game folder, the saves and M3.
"""
import os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import NestedSaveSet
from loveless_console.core import paths as P, sysinfo
from loveless_console.core.util import IS_WIN, human_size
from .rules import RULES, AREAS
from .analyzer import MeAnalyzer

APPID = '1328670'
GAMES = ('ME1', 'ME2', 'ME3')
EXE = {'ME1': 'MassEffect1.exe', 'ME2': 'MassEffect2.exe', 'ME3': 'MassEffect3.exe'}
GPU_DRIVERS = re.compile(r'^(nvwgf2umx|nvlddmkm|nvd3dum|nvapi64|nvoglv64|atidxx64|amdxx64|atiumd|igd10iumd64|igd12umd64)', re.I)


PcsavSet = NestedSaveSet        # kept under its old name for the tests and anything that imports it

STALE_SLACK_S = 120
_FIRST_TS = re.compile(r'^\s*(\d{1,2}):(\d{2}):(\d{2})')
_run_start_cache = {}


def run_start(path):
    """When the run in the ASI loader's log began (epoch s): its first time of day, on the latest day that is not
    after the file's last write. None if the log is missing or has no time."""
    if not path:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime, st.st_size)
    if key in _run_start_cache:
        return _run_start_cache[key]
    tod = None
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for _ in range(20):
                m = _FIRST_TS.match(fh.readline())
                if m:
                    tod = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
                    break
    except OSError:
        pass
    res = None
    if tod is not None:
        lt = time.localtime(st.st_mtime)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        res = midnight + tod
        if res > st.st_mtime + 60:
            res -= 86400            # the run began before midnight and the log was last written after it
    _run_start_cache.clear()
    _run_start_cache[key] = res
    return res


class Pack(GamePack):
    id = 'masseffect'
    name = 'Mass Effect Legendary Edition'
    short = 'Mass Effect LE'
    version = '2.0.0'
    status = 'done'           # ran on the developer's PC: 1h 57m clean ME1 session 2026-12-08 after the 2026-12-07 fixes; no open bugs (the developer, 2026-12-11)
    tied_to = 'ME3Tweaks Mod Manager installs (ASI loader, DLC mods)'
    steam_appid = APPID
    process_names = ['MassEffect1.exe', 'MassEffect2.exe', 'MassEffect3.exe']
    extra_app_names = ('MassEffectLauncher.exe', 'ME3TweaksModManager.exe')
    keys = {'P': ('places: where you went (from texture names)', 'places'),
            'A': ('ASI plugins and their hooks', 'asis'),
            'M': ('DLC mods: mount order, mounted, textures', 'mods'),
            'T': ('textures replaced, by mod', 'textures')}
    DEFAULT_SETTINGS = {
        'game': '',               # ME1 / ME2 / ME3 to follow when none is running (empty: the last one played)
        'online_ignore': {},      # O: {"<nexus id>": "why"} for a page whose version never matches the installed one
        'nexus_ids': {},          # O: {"DLC_MOD_folder": nexus id} for mods whose moddesc names no Nexus page
        'texture_slack_s': 1800,  # a DLC mod installed this long after MEM's texture map counts as "after the textures"
    }
    rules = RULES
    Analyzer = MeAnalyzer
    session_from_process = True
    min_ingame_s = 600

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._pid = None
        self._looked = False

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        root = o('game_dir') or self._find_root()
        saves = o('save_dir') or os.path.join(P.documents_dir(), 'BioWare', 'Mass Effect Legendary Edition', 'Save')
        self.paths = {'game_dir': root or '', 'save_dir': saves}
        return bool(root)

    @staticmethod
    def _is_root(d):
        return bool(d) and os.path.isdir(os.path.join(d, 'Game', 'ME1', 'BioGame'))

    def _find_root(self):
        d = P.find_steam_game(APPID, ('Mass Effect Legendary Edition',))
        if d and self._is_root(d):
            return d
        if d and os.path.isdir(os.path.join(d, 'ME1', 'BioGame')):
            return os.path.dirname(d)
        return None

    def p(self, key):
        if not self.paths:
            self.detect()
        return super().p(key)

    def game(self, proc=None):
        """Which game to follow: the one running (watch_process tells), else the setting, else the last one played, else ME1."""
        if proc:
            m = re.search(r'MassEffect([123])', proc.get('name') or '', re.I)
            if m:
                g = 'ME' + m.group(1)
                st = self.ctx.load_state()
                if st.get('last_game') != g:
                    st['last_game'] = g
                    self.ctx.save_state(st)
                self._game = g
                return g
        if getattr(self, '_game', None):
            return self._game
        g = (self.ctx.settings.get('game') or '').upper()
        if g in GAMES:
            return g
        g = self.ctx.load_state().get('last_game')
        return g if g in GAMES else 'ME1'

    def gdir(self, g=None, *rest):
        root = self.p('game_dir')
        return os.path.join(root, 'Game', g or self.game(), *rest) if root else ''

    def win64(self, g=None):
        return self.gdir(g, 'Binaries', 'Win64')

    def dlc_dir(self, g=None):
        return self.gdir(g, 'BioGame', 'DLC')

    # ------------------------------------------------------------------ logs
    def logs(self):
        d = os.path.join(self.win64(), 'Logs') if self.p('game_dir') else ''
        out = {}
        try:
            names = sorted(os.listdir(d)) if d else []
        except OSError:
            names = []
        for n in names:
            if not n.lower().endswith('.log'):
                continue
            out[self._src(n)] = os.path.join(d, n)
        # The ASI loader rewrites its log first; the autoloader and texture logs are rewritten a moment later. Until
        # then they still hold an earlier run (2026-11-26: a run 10h 13m long and a stale "Mods ready ... 0 ASI(s)").
        # A log not written since this run started is left out until the game writes it again.
        start = run_start(out.get('proxy'))
        if start is not None:
            for src in [s for s in out if s != 'proxy']:
                try:
                    if os.path.getmtime(out[src]) < start - STALE_SLACK_S:
                        del out[src]
                except OSError:
                    pass
        return out

    @staticmethod
    def _src(name):
        n = os.path.basename(name).lower()
        if 'bink2w64' in n or 'proxy' in n:
            return 'proxy'
        if 'autoload' in n:
            return 'autoload'
        if 'textureoverride' in n:
            return 'texture'
        return re.sub(r'\.log$', '', n)

    def source_for(self, path):
        return self._src(path)

    def mod_names(self, g=None):
        """{DLC_MOD folder: name} from LoadOrder.Txt (M3 writes it each launch) and the M3 install records."""
        out = {}
        d = self.dlc_dir(g)
        lo = os.path.join(d, 'LoadOrder.Txt') if d else ''
        try:
            with open(lo, encoding='utf-8-sig', errors='replace') as fh:
                for l in fh:
                    m = re.match(r'^\s*(\d+):\s*(\S+)\s*\((.*)\)\s*$', l)
                    if m:
                        out[m.group(2)] = m.group(3)
        except OSError:
            pass
        if not out:
            for name, meta in self._dlc_mods(g).items():
                if meta.get('name'):
                    out[name] = meta['name']
        return out

    def level_names(self):
        """data\\levels.txt: CODE=Name lines (STA=the Citadel, or STA20=Citadel Tower) to name or rename places."""
        out = {}
        try:
            with open(self.ctx.file('levels.txt'), encoding='utf-8-sig', errors='replace') as fh:
                for l in fh:
                    m = re.match(r'^\s*([A-Za-z]{3}(?:\d{2})?)\s*=\s*(.+?)\s*$', l)
                    if m:
                        out[m.group(1).upper()] = m.group(2)
        except OSError:
            pass
        return out

    def analyzer(self, known=None, ignore=None, expected=None):
        from loveless_console.core.history import History
        try:
            prev = [r.get('boot_s') for r in History(self.ctx.file('history.json')).runs()[-10:] if r.get('boot_s')]
        except Exception:
            prev = []
        self._an = MeAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, mod_names=self.mod_names(),
                              level_names=self.level_names(), prev_boots=prev)
        self._an.game = self.game() if self.p('game_dir') else ''
        self._looked = False
        return self._an

    def mods_loaded(self, analyzer):
        if analyzer is None:
            return None
        return len(set(analyzer.mounted)) or None

    def game_version(self, analyzer=None):
        sm = P.steam_app_manifest(APPID)
        return ('Steam build %s' % sm['buildid']) if sm.get('buildid') else None

    # ------------------------------------------------------------------ the process
    def watch_process(self, proc, age_s, analyzer):
        evs = []
        if proc is None:
            self._pid = None
            return evs
        if proc['pid'] != self._pid:
            self._pid = proc['pid']
            self._looked = False
            g = self.game(proc)
            if analyzer is not None:
                if getattr(analyzer, 'since', None) is None:
                    analyzer.rebase(time.time() - (age_s or 0))
                analyzer.game = g
        if IS_WIN and not self._looked and (age_s or 0) >= 20 and analyzer is not None:
            self._looked = True
            mods = sysinfo.process_modules(proc['pid'])
            if mods:
                evs += analyzer.modules_seen({os.path.basename(m).lower() for m in mods})
        return evs

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        root = self.p('save_dir')
        if not root:
            return []
        return [PcsavSet(g, os.path.join(root, g), r'\.pcsav$', is_auto=lambda n: False, min_bytes=1024) for g in GAMES]

    dump_families = [
        ('ME-asi', lambda d: (d.get('module') or '').lower().endswith('.asi'), 'Crash inside an ASI plugin',
         'The faulting code is in an ASI (a code mod ME3Tweaks Mod Manager installed): the first suspect.',
         'Update it in M3 (Tools > ASI Mod Manager), or remove it and see if the crash stops.'),
        ('ME-proxy', lambda d: (d.get('module') or '').lower().startswith('bink2w64'), 'Crash inside the ASI loader (bink2w64)',
         'The faulting code is in the ASI loader proxy or the real Bink video DLL it forwards to.',
         'In M3: restore the game from its backup, then reinstall the mods (that reinstalls the loader).'),
        ('ME-engine', lambda d: (d.get('module') or '').lower().startswith('masseffect'), 'Crash inside the game engine',
         'The engine itself was fed bad data: a mod package or texture, a broken save, or a mod script. The faulting module '
         'alone cannot name the mod.',
         'Press P for where you were and T for the textures last replaced; if it repeats at the same place, the mods that '
         'change that place are the suspects.'),
    ]
    dump_notes = [(('le1', 'le2', 'le3', 'autotoc'), 'An ASI plugin is on the crashing thread.'),
                  (('bink2w64',), 'The ASI loader (bink2w64) is on the crashing thread.')]

    def snapshot_files(self):
        out = {}
        for g in GAMES:
            cfg = self.gdir(g, 'BioGame', 'Config', 'GamerSettings.ini')
            if cfg and os.path.isfile(cfg):
                out['%s GamerSettings.ini' % g] = cfg
        lo = os.path.join(self.dlc_dir(), 'LoadOrder.Txt') if self.p('game_dir') else ''
        if lo:
            out['LoadOrder.Txt'] = lo
        return out

    def _asis(self, g=None):
        d = os.path.join(self.win64(g), 'ASI') if self.p('game_dir') else ''
        return {f: os.path.join(d, f) for f in _ls(d) if f.lower().endswith('.asi')}

    def mem_map(self, g=None):
        """MEM's texture map for this game (written at each texture install), or None when textures are not installed."""
        g = g or self.game()
        base = self.p('mem_dir') or os.path.join(os.environ.get('LOCALAPPDATA', ''), 'MassEffectModder')
        p = os.path.join(base, 'mele%smap.bin' % g[-1])
        return p if os.path.isfile(p) else None

    def _dlc_mods(self, g=None, deep=False):
        """{DLC_MOD folder: {'name', 'ver', 'autoload', 'mount', 'print'}}"""
        d = self.dlc_dir(g)
        out = {}
        for n in _ls(d):
            p = os.path.join(d, n)
            if not n.upper().startswith('DLC_MOD_') or not os.path.isdir(p):
                continue
            meta = {'name': '', 'ver': '', 'autoload': os.path.isfile(os.path.join(p, 'AutoLoad.ini')), 'mount': None}
            try:
                with open(os.path.join(p, '_metacmm.txt'), encoding='utf-8-sig', errors='replace') as fh:
                    ls = fh.read().splitlines()
                meta['name'] = ls[0].strip() if ls else ''
                meta['ver'] = ls[1].strip() if len(ls) > 1 else ''
                meta['m3'] = True
                meta['installed'] = os.path.getmtime(os.path.join(p, '_metacmm.txt'))   # M3 writes it at each install
            except OSError:
                meta['m3'] = False
                meta['installed'] = None
            if meta['autoload']:
                try:
                    with open(os.path.join(p, 'AutoLoad.ini'), encoding='utf-8-sig', errors='replace') as fh:
                        mm = re.search(r'^\s*ModMount\s*=\s*(\d+)', fh.read(), re.I | re.M)
                    meta['mount'] = int(mm.group(1)) if mm else None
                except OSError:
                    pass
            if deep:
                meta['print'] = _dir_print(p)
            out[n] = meta
        return out

    def fingerprint(self):
        if not self.p('game_dir'):
            return None
        g = self.game()
        w = self.win64(g)
        items, files, settings = {}, {}, {}
        for f, p in self._asis(g).items():
            items['ASI ' + f] = human_size(_size(p))
        for n, meta in self._dlc_mods(g, deep=True).items():
            # an M3 install record names the version; files|bytes catches a hand edit or a texture reinstall as well
            items[n] = ('%s %s' % (meta['ver'], meta['print'])).strip() if meta['ver'] else meta['print']
        files[EXE[g]] = _sig(os.path.join(w, EXE[g]))
        for f in ('bink2w64.dll', 'bink2w64_original.dll'):
            files[f] = human_size(_size(os.path.join(w, f))) if os.path.isfile(os.path.join(w, f)) else '(missing)'
        cc = self.gdir(g, 'BioGame', 'CookedPCConsole')
        for f in _ls(cc):
            if re.match(r'^Coalesced.*\.bin$', f, re.I):
                files[f] = _sig(os.path.join(cc, f))
        toc = os.path.join(cc, 'PCConsoleTOC.bin')
        if os.path.isfile(toc):
            files['PCConsoleTOC.bin'] = human_size(_size(toc))
        settings['game'] = g
        order = [n for n, _ in sorted(((n, m['mount']) for n, m in self._dlc_mods(g).items() if m['mount'] is not None),
                                      key=lambda kv: kv[1])]
        sm = P.steam_app_manifest(APPID)
        return {'game': '%s, Steam build %s' % (g, sm.get('buildid') or '?'), 'items': items, 'order': order,
                'settings': settings, 'files': files}

    M3_DIRS = (r'C:\ME3Tweaks Mod Manager\ME3TweaksModManager', r'C:\Program Files\ME3TweaksModManager')

    def m3_version(self):
        for d in ([self.p('m3_dir')] if self.p('m3_dir') else []) + list(self.M3_DIRS):
            exe = os.path.join(d or '', 'ME3TweaksModManager.exe')
            if d and os.path.isfile(exe):
                return sysinfo.file_version(exe) or None
        return None

    def online_mods(self):
        from .online import read_meta
        extra = {k.lower(): v for k, v in (self.ctx.settings.get('nexus_ids') or {}).items()}
        out = {}
        for g in GAMES:
            d = self.dlc_dir(g) if self.p('game_dir') else ''
            for n in _ls(d):
                if n.upper().startswith('DLC_MOD_'):
                    m = read_meta(os.path.join(d, n))
                    if m and not m['nexus'] and n.lower() in extra:
                        m['nexus'] = int(extra[n.lower()])
                    if m:
                        out['%s %s' % (g, n)] = m
        return out

    def online_check(self):
        from .online import Online
        res = Online(self.ctx).check(self.online_mods(), self.m3_version())
        look = [r for r in res['rows'] if r['status'] != 'up to date']
        out = ['%d M3-installed DLC mods checked against Nexus (cached %sh), %d need a look' % (
            len(res['rows']), self.ctx.settings.get('online_cache_hours', 12), len(look))]
        for r in look:
            out.append('%-40s %-10s %-10s %s' % (r['name'][:40], r['installed'] or '-', r['latest'] or '-', r['status']))
        for f in res['findings']:
            out.append('%s %s' % (f['level'].upper(), f['title']))
            for it in f.get('items') or []:
                out.append('    - ' + it)
            if f.get('fix'):
                out.append('    -> ' + f['fix'])
        return out

    def _texture_age(self, g, mods):
        """MEM textures go on last: a content mod put on after them has no installed textures in its packages, and M3
        takes no texture install until the game is restored (2026-12-07: LE1 Enhanced Inventory 0.4.5 applied on top)."""
        mp = self.mem_map(g)
        if not mp:
            return []
        t = os.path.getmtime(mp)
        F = [Finding('info', 'Textures installed with MEM on %s' % _date_t(t))]
        slack = float(self.ctx.settings.get('texture_slack_s', 1800))     # a group run installs its mods just before MEM
        late = sorted((n for n, m in mods.items() if m.get('installed') and m['installed'] > t + slack),
                      key=lambda n: mods[n]['installed'])
        if late:
            F.append(Finding('warn', '%d DLC mod(s) installed or updated after the textures' % len(late),
                             'Their packages carry no installed textures (anything they add looks vanilla), and ME3Tweaks Mod '
                             'Manager will not install textures again until the game is restored. Code-only and texture-free '
                             'mods are fine to play with.',
                             'Back up your saves, then put these into the next M3 group run with restore-before-install '
                             '(it reinstalls everything and redoes the textures).',
                             items=['%s %s (%s)' % (mods[n]['name'] or n, mods[n]['ver'], _date_t(mods[n]['installed']))
                                    for n in late]))
        return F

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F, exp = [], {}
        root = self.p('game_dir')
        if not root:
            F.append(Finding('error', 'Mass Effect Legendary Edition not found',
                             'No Steam library has it (app %s).' % APPID,
                             'Set "game_dir" under "paths" in settings.json (the folder that has Game\\ME1).'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        g = self.game()
        w = self.win64(g)
        say('game files')
        exe = os.path.join(w, EXE[g])
        sm = P.steam_app_manifest(APPID)
        upd = ''
        if sm.get('LastUpdated'):
            try:
                upd = time.strftime('%Y-%m-%d', time.localtime(int(sm['LastUpdated'])))
            except ValueError:
                pass
        if os.path.isfile(exe):
            F.append(Finding('info', '%s: %s%s%s' % (g, EXE[g], (', Steam build %s' % sm['buildid']) if sm.get('buildid') else '',
                                                      (' (updated %s)' % upd) if upd else '')))
        else:
            F.append(Finding('error', '%s not found' % EXE[g], w, 'Verify the game files in Steam.'))
        if sm.get('AutoUpdateBehavior') not in (None, '1'):
            F.append(Finding('info', 'Steam may update the game by itself',
                             'A game update replaces the exe, and the ASI loader and ASIs can stop working until M3 updates them.',
                             'Steam > the game > Properties > Updates: "Only update this game when I launch it".'))
        say('ASI loader')
        asis = self._asis(g)
        proxy, orig = os.path.join(w, 'bink2w64.dll'), os.path.join(w, 'bink2w64_original.dll')
        if os.path.isfile(proxy) and os.path.isfile(orig):
            F.append(Finding('info', 'ASI loader installed (bink2w64.dll %s + bink2w64_original.dll %s)' % (
                human_size(_size(proxy)), human_size(_size(orig)))))
        elif asis:
            F.append(Finding('error', 'The ASI loader is missing, so none of the %d ASI(s) will load' % len(asis),
                             'bink2w64.dll / bink2w64_original.dll are not both there (a game update or a file check restored them).',
                             'ME3Tweaks Mod Manager: Tools > ASI Mod Manager installs the loader again.'))
        dupes = {}
        for f in asis:
            stem = re.sub(r'-v\d+$', '', re.sub(r'\.asi$', '', f, flags=re.I), flags=re.I).lower()
            dupes.setdefault(stem, []).append(f)
        dup = [', '.join(v) for v in dupes.values() if len(v) > 1]
        if dup:
            F.append(Finding('error', 'The same ASI is installed twice (two versions)',
                             'Both load and hook the same game code; the game can crash at start or behave oddly.',
                             'Keep the newest: M3 > Tools > ASI Mod Manager, or delete the older .asi.', items=dup))
        say('DLC mods')
        mods = self._dlc_mods(g)
        if g == 'ME1' and mods and not any(f.lower().startswith('le1autoloadenabler') for f in asis):
            F.append(Finding('error', 'LE1 Autoload Enabler is not installed: none of the %d DLC mods will load' % len(mods),
                             'Mass Effect 1 needs this ASI to load DLC_MOD folders.',
                             'M3 installs it with any LE1 mod; Tools > ASI Mod Manager > LE1 Autoload Enabler.'))
        if asis:
            F.append(Finding('info', '%d ASI(s): %s' % (len(asis), ', '.join(sorted(asis)))))
        no_m3 = sorted(n for n, m in mods.items() if not m['m3'])
        F.append(Finding('info', '%d DLC mod folder(s) in %s%s' % (len(mods), g, '' if no_m3 else
                                                                     ' (%d without an M3 install record)' % len(no_m3))))
        if no_m3:
            F.append(Finding('warn', 'DLC mods not installed by ME3Tweaks Mod Manager',
                             'They have no _metacmm.txt, so M3 does not track them: copied by hand, or left over from an earlier install.',
                             'Reinstall them with M3, or remove the folder if the mod is no longer wanted.', items=no_m3))
        if g == 'ME1':
            no_auto = sorted(n for n, m in mods.items() if not m['autoload'])
            if no_auto:
                F.append(Finding('warn', 'DLC mods without AutoLoad.ini (the autoloader skips them)', items=no_auto,
                                 fix='Reinstall them with ME3Tweaks Mod Manager.'))
            by = {}
            for n, m in mods.items():
                if m['mount'] is not None:
                    by.setdefault(m['mount'], []).append(n)
            shared = ['%d: %s' % (k, ', '.join(sorted(v))) for k, v in sorted(by.items()) if len(v) > 1]
            if shared:
                F.append(Finding('warn', 'DLC mods that share a mount priority', items=shared,
                                 detail='Where two of them replace the same file, which one wins is down to chance.',
                                 fix='Usually harmless; if one of the pair looks wrong in game, tell its author.'))
            lo = os.path.join(self.dlc_dir(g), 'LoadOrder.Txt')
            if os.path.isfile(lo):
                F.append(Finding('info', 'LoadOrder.Txt written %s (rewritten at each modded launch)' % _date(lo, True)))
        say('textures')
        F += self._texture_age(g, mods)
        week = [n for n, m in mods.items() if m.get('installed') and m['installed'] > time.time() - 7 * 86400]
        if week:
            F.append(Finding('info', 'DLC mods installed or updated in the last week (%d)' % len(week),
                             items=['%s %s (%s)' % (mods[n]['name'] or n, mods[n]['ver'], _date_t(mods[n]['installed']))
                                    for n in sorted(week, key=lambda n: -mods[n]['installed'])]))
        for other in GAMES:
            if other == g or not os.path.isdir(self.gdir(other)):
                continue
            n = len(self._dlc_mods(other))
            a = len(self._asis(other))
            if n or a:
                F.append(Finding('info', '%s: %d DLC mod(s), %d ASI(s)' % (other, n, a)))
        if self.ctx.settings.get('online_checks'):
            say('online: Nexus and M3')
            from .online import Online
            res = Online(self.ctx, say).check(self.online_mods(), self.m3_version())
            for f in res['findings']:
                F.append(Finding(f['level'], f['title'], f['detail'], f['fix'], f['items']))
        say('config')
        cc = self.gdir(g, 'BioGame', 'CookedPCConsole')
        coal = [f for f in _ls(cc) if re.match(r'^Coalesced.*\.bin$', f, re.I)]
        if coal:
            F.append(Finding('info', 'Coalesced: %s' % ', '.join('%s %s' % (f, _sig(os.path.join(cc, f))) for f in coal),
                             'Trainer / config tools that replace this file clash with M3 installs.'))
        gs = self.gdir(g, 'BioGame', 'Config', 'GamerSettings.ini')
        if os.path.isfile(gs):
            try:
                with open(gs, encoding='utf-8-sig', errors='replace') as fh:
                    keys = [l.strip() for l in fh if re.match(r'(?i)^\s*(resx|resy|fullscreen|usevsync|vsync|maxfps|framerate|windowed)', l)]
            except OSError:
                keys = []
            if keys:
                F.append(Finding('info', 'GamerSettings.ini: ' + '  '.join(keys)))
        say('saves')
        sroot = self.p('save_dir')
        sd = os.path.join(sroot or '', g)
        if sroot and os.path.isdir(sd):
            chars = [c for c in _ls(sd) if os.path.isdir(os.path.join(sd, c))]
            n = sum(len([f for f in _ls(os.path.join(sd, c)) if f.lower().endswith('.pcsav')]) for c in chars)
            F.append(Finding('info', '%s saves: %d in %d character folder(s)' % (g, n, len(chars))))
            small = []
            for c in chars:
                for f in _ls(os.path.join(sd, c)):
                    if f.lower().endswith('.pcsav') and _size(os.path.join(sd, c, f)) < 1024:
                        small.append('%s/%s' % (c, f))
            if small:
                F.append(Finding('error', 'Save file(s) under 1 KB (truncated)', items=small[:20],
                                 fix='Do not load them. Copies are in the save-backups folder if the console was running when they were written.'))
        else:
            F.append(Finding('warn', 'Save folder not found', sd, 'Set "save_dir" under "paths" in settings.json.'))
        from loveless_console.core.sysinfo import disk_free
        for label, p in (('game drive', root), ('save drive', sroot)):
            try:
                free = disk_free(p) if p else None
            except Exception:
                free = None
            if free is not None and free < 10 * 1024 ** 3:
                F.append(Finding('warn', 'Only %.1f GB free on the %s' % (free / 1024 ** 3, label),
                                 fix='Free some space: M3 and texture installs need room, and a full disk truncates saves.'))
        return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1), 'dlc_mods': len(mods), 'asis': len(asis)})

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        verdict = pm['run']['verdict']
        if an.attach_t is not None and an.autoload_seen and an.alldone_t is None and verdict != 'clean':
            out.append('It ended during the mod boot (%s; %d of %d DLC mods mounted). Boot crashes come from a broken DLC_MOD '
                       'folder, an ASI that does not match this game build, or a game update; k compares the setup with the '
                       'last good run.' % (an.labels.get(an.phase, an.phase), len(set(an.mounted)), len(an.mounts)))
        if an.attach_t is not None and not an.detaching and an.alldone_t is not None and verdict != 'clean':
            out.append('The ASI loader never started its shutdown, so the game process ended abruptly (a crash, or closed by '
                       'force).')
        if an.area and verdict != 'clean':
            obj, via = an.last_tex
            out.append('You were in %s. The last texture replaced was %s (via %s); if it crashes at the same place again, '
                       'the mods that change that place are the suspects.' % (an.where_text(), obj or '?', an.mod_label(via) or '?'))
        if an.modded is False:
            out.append('This was a vanilla launch (no ASI loader inside the game).')
        if pm.get('dumps'):
            out.append('ASIs are DLL code, so a dump names them when one is on the crashing thread; DLC mods are data and never '
                       'appear in a dump.')
        if verdict != 'clean' and an.saves:
            out.append('Saves written this session are in the save-backups folder (o opens the data folder).')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('Following', self.game() if self.p('game_dir') else '-'),
                ('Logs', os.path.join(self.win64(), 'Logs') if self.p('game_dir') else '-'),
                ('DLC mods', self.dlc_dir() or '-'), ('Saves', self.p('save_dir'))]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]

    def scrub_words(self):
        root = self.p('save_dir')
        words = set()
        for g in GAMES:
            for c in _ls(os.path.join(root or '', g)):
                if not os.path.isdir(os.path.join(root, g, c)):
                    continue
                m = re.match(r'^([A-Za-z][A-Za-z ]{2,})\d*$', c)
                if m:
                    words.add(m.group(1).strip())
        return tuple(sorted(words))

    # ------------------------------------------------------------------ pack keys
    def _show(self, ui, sid):
        sec = ui.mon.an.section(sid)
        ui.show_section(sec or {'title': sid, 'lines': ['nothing yet']})

    def action_places(self, ui):
        self._show(ui, 'places')

    def action_asis(self, ui):
        self._show(ui, 'asis')

    def action_mods(self, ui):
        self._show(ui, 'mods')
        an = ui.mon.an
        if an.mounts:
            return
        mods = self._dlc_mods()
        ui.head('DLC mod folders on disk (%s, %d)' % (self.game(), len(mods)))
        mp = self.mem_map()
        tex_t = os.path.getmtime(mp) if mp else None
        for n, m in sorted(mods.items(), key=lambda kv: (kv[1]['mount'] is None, kv[1]['mount'] or 0, kv[0].lower())):
            when = m.get('installed')
            tag = ''
            if when and tex_t and when > tex_t + 1800:
                tag = '  after textures'
            elif when and when > time.time() - 7 * 86400:
                tag = '  new this week'
            ui.out('  %6s  %-36s %s %s%s%s' % (m['mount'] if m['mount'] is not None else '-', n[:36], m['name'][:40], m['ver'],
                                              ('  ' + _date_t(when)) if when else '', tag))

    def action_textures(self, ui):
        self._show(ui, 'textures')


def _date_t(t):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(t))


def _ls(d):
    try:
        return sorted(os.listdir(d)) if d else []
    except OSError:
        return []


def _size(p):
    try:
        return os.path.getsize(p)
    except (OSError, TypeError):
        return 0


def _sig(p):
    try:
        st = os.stat(p)
    except (OSError, TypeError):
        return '(missing)'
    return '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))


def _date(p, secs=False):
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S' if secs else '%Y-%m-%d', time.localtime(os.path.getmtime(p)))
    except OSError:
        return '?'


def _dir_print(d):
    n, b = 0, 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                b += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return '%d files|%s' % (n, human_size(b))
