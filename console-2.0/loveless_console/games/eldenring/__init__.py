"""Elden Ring with The Convergence (me3 / Mod Engine 3), Steam, Windows.

Elden Ring writes no log of its own, so this pack follows what the mod setup writes (me3, the DLL mods, Seamless Co-op,
the Convergence launcher's crash log), looks inside the game process to tell a modded launch from a vanilla one, and
guards both saves: the Convergence save, and the vanilla ER0000.sl2 that a modded session must never write.
Read-only toward the game, the Convergence folder, Steam and the saves.
"""
import os, re, time, string

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P, sysinfo
from loveless_console.core.util import IS_WIN, human_size, load_json
from .rules import RULES, dll_name
from .analyzer import ErAnalyzer
from . import me3 as E

MB = 1 << 20
# modules a dump can name, and what that means here (tried before the core's crash families)
OVERLAYS = re.compile(r'gameoverlay|discord|rtss|rivatuner|obs|nvspcap|overlay', re.I)


class Pack(GamePack):
    id = 'eldenring'
    name = 'Elden Ring (Convergence)'
    short = 'Elden Ring'
    version = '2.0.0'
    status = 'done'           # ran on the developer's PC 2026-11-21 with the game (see the pack notes); no open bugs
    tied_to = 'The Convergence mod pack (me3 / Mod Engine 3)'
    steam_appid = E.APPID
    process_names = ['eldenring.exe']
    extra_app_names = ('me3.exe', 'ConvergenceLauncher.exe', 'start_protected_game.exe')
    keys = {'N': ('natives: profile vs inside the game', 'natives'),
            'W': ('saves and their backups', 'saves'),
            'T': ('settings (graphics, DLL mods, Seamless, Steam updates)', 'settings')}
    DEFAULT_SETTINGS = {
        'profile': '',            # me3 profile to check, e.g. "convergence.me3" (empty: the one me3 was last started with)
        'launch_script': '',      # what L starts, relative to the Convergence folder (empty: the Start_*.bat for the profile)
        'save_backup_minutes': 10,  # Convergence saves are copied at most this often while you play
        'me3_info': True,         # ask "me3.exe info" where me3 keeps its logs
    }
    rules = RULES
    Analyzer = ErAnalyzer
    session_from_process = True
    min_ingame_s = 600

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._prof = None
        self._me3_dirs = None
        self._me3_dirs_at = 0
        self._proc_pid = None
        self._since = None
        self._me3_pid = None
        self._me3_check_at = 0
        self._mods_told = False
        self._ver_cache = {}

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        root = o('mod_root') or self._find_mod_root()
        game = o('game_dir') or self._find_game_dir()
        if game and not os.path.isfile(os.path.join(game, 'eldenring.exe')) and os.path.isfile(os.path.join(game, 'Game', 'eldenring.exe')):
            game = os.path.join(game, 'Game')
        er = o('appdata_er') or P.appdata('EldenRing')
        self.paths = {'mod_root': root or '', 'game_dir': game or '', 'appdata_er': er,
                      'launcher_dir': o('launcher_dir') or P.appdata('ConvergenceLauncher'),
                      'me3_exe': os.path.join(root, 'me3', 'Windows', 'me3.exe') if root else ''}
        return bool(root or game)

    def p(self, key):
        if not self.paths:
            self.detect()
        return super().p(key)

    @staticmethod
    def _is_mod_root(d):
        return bool(d) and os.path.isdir(os.path.join(d, 'mod')) and os.path.isdir(os.path.join(d, 'me3'))

    def _find_mod_root(self):
        cands = []
        sj = load_json(P.appdata('ConvergenceLauncher', 'settings.json'), {}) or {}
        if isinstance(sj, dict) and sj.get('InstallationPath'):
            cands.append(sj['InstallationPath'])
        if IS_WIN:
            for L in string.ascii_uppercase[2:]:
                for rel in ('ConvergenceER', os.path.join('Games', 'ConvergenceER')):
                    cands.append('%s:\\%s' % (L, rel))
        return next((c for c in cands if self._is_mod_root(c)), '')

    @staticmethod
    def _find_game_dir():
        d = P.find_steam_game(E.APPID, ('ELDEN RING',))
        if d:
            g = os.path.join(d, 'Game')
            return g if os.path.isfile(os.path.join(g, 'eldenring.exe')) else d
        return ''

    def save_roots(self):
        o = self.ctx.path_override('save_dir')
        return [o] if o else E.save_roots(self.p('appdata_er'))

    # ------------------------------------------------------------------ the me3 profile
    def profile_path(self):
        root = self.p('mod_root')
        if not root:
            return ''
        d = os.path.join(root, 'me3')
        want = (self.ctx.settings.get('profile') or '').strip()
        cands = []
        if want:
            cands.append(want if os.path.isabs(want) else os.path.join(d, want))
        last = self.ctx.load_state().get('last_profile')
        if last:
            cands.append(last)
        ersc = os.path.isfile(os.path.join(root, 'SeamlessCoop', 'ersc.dll'))
        cands.append(os.path.join(d, 'convergence - seamless.me3' if ersc else 'convergence.me3'))
        for c in cands:
            if os.path.isfile(c):
                return c
        try:
            any_ = sorted(f for f in os.listdir(d) if f.lower().endswith('.me3'))
            return os.path.join(d, any_[0]) if any_ else ''
        except OSError:
            return ''

    def profile(self):
        p = self.profile_path()
        sig = (p, E.file_sig(p))
        if self._prof is None or self._prof[0] != sig:
            self._prof = (sig, E.Profile(p) if p else None)
        return self._prof[1]

    def native_names(self):
        pr = self.profile()
        return pr.native_names() if pr else []

    # ------------------------------------------------------------------ logs
    def me3_log_dirs(self):
        o = self.ctx.path_override('me3_logs')
        if o:
            return [o]
        if self._me3_dirs is not None and (self._me3_dirs or time.time() - self._me3_dirs_at < 30):
            return self._me3_dirs
        self._me3_dirs_at = time.time()
        out = []
        exe = self.p('me3_exe')
        if IS_WIN and exe and os.path.isfile(exe) and self.ctx.settings.get('me3_info', True):
            out += E.me3_info_log_dirs(sysinfo.run([exe, 'info'], timeout=10))
        for base in (P.local_appdata(), P.appdata()):
            for rel in ('garyttierney\\me3\\data\\logs', 'garyttierney\\me3\\logs', 'garyttierney\\me3\\data', 'me3\\logs', 'me3\\data\\logs'):
                out.append(os.path.join(base, *rel.split('\\')))
        root = self.p('mod_root')
        if root:
            out += [os.path.join(root, 'me3', 'logs'), os.path.join(root, 'me3', 'Windows', 'logs'), os.path.join(root, 'logs')]
        seen, dirs = set(), []
        for d in out:
            if d and os.path.isdir(d) and os.path.normcase(d) not in seen:
                seen.add(os.path.normcase(d))
                dirs.append(d)
        self._me3_dirs = dirs
        return dirs

    def _fresh(self, path, max_age_days=30):
        try:
            t = os.path.getmtime(path)
        except OSError:
            return False
        if self._since:
            return t >= self._since
        return time.time() - t < max_age_days * 86400

    def logs(self):
        out, used = {}, set()

        def add(name, path):
            if os.path.normcase(path) in used:
                return
            if name in out and os.path.getmtime(out[name]) >= os.path.getmtime(path):
                return
            used.discard(os.path.normcase(out.get(name, '')))
            out[name] = path
            used.add(os.path.normcase(path))

        # me3: the newest log, plus the others it wrote in the same folder around the same time
        me3 = []
        for d in self.me3_log_dirs():
            for sub in [d] + [os.path.join(d, x) for x in _subdirs(d)[:2]]:
                for f in E.newest_files(sub, r'\.log$', 4, 3):
                    me3.append((os.path.getmtime(f), f))
        me3.sort(reverse=True)
        if me3 and self._fresh(me3[0][1], 3):
            t0, f0 = me3[0]
            add('me3', f0)
            for t, f in me3[1:]:
                if os.path.dirname(f) == os.path.dirname(f0) and t0 - t < 600:
                    add('me3-' + _stem(f), f)
        root = self.p('mod_root')
        if root:
            dirs = [root, os.path.join(root, 'mod', 'dll'), os.path.join(root, 'mod', 'dll', 'logs'),
                    os.path.join(root, 'me3'), os.path.join(root, 'me3', 'Windows')]
            pr = self.profile()
            for n in (pr.natives if pr else []):
                dirs += [os.path.dirname(n), os.path.join(os.path.dirname(n), 'logs')]
            me3_dirs = {os.path.normcase(x) for x in self.me3_log_dirs()}
            seen = set()
            for d in dirs:
                if os.path.normcase(d) in seen or os.path.normcase(d) in me3_dirs:
                    continue
                seen.add(os.path.normcase(d))
                for f in E.newest_files(d, r'\.log$', 8, 30):
                    if self._fresh(f):
                        add(_stem(f), f)
            for f in E.newest_files(os.path.join(root, 'SeamlessCoop'), r'(\.log|log\.txt)$', 1, 30):
                if self._fresh(f):
                    add('ersc', f)
        for f in E.newest_files(os.path.join(self.p('launcher_dir') or '', 'logs'), r'^CrashLog.*\.log$', 1, 30):
            if self._fresh(f, 1):
                add('launcher', f)
        return out

    def source_for(self, path):
        n = os.path.basename(path).lower()
        if n.startswith('crashlog'):
            return 'launcher'
        if n.startswith('me3') or re.match(r'^\d{4}-\d\d-\d\d', n):
            return 'me3'
        if 'ersc' in n or 'seamless' in n:
            return 'ersc'
        return _stem(path)

    # ------------------------------------------------------------------ analysis
    def analyzer(self, known=None, ignore=None, expected=None):
        self._an = ErAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, profile=self.profile(),
                              since=self._since)
        return self._an

    def mods_loaded(self, analyzer):
        return len(analyzer.loaded) if analyzer is not None and analyzer.modded else None

    def exe_version(self):
        g = self.p('game_dir')
        exe = os.path.join(g, 'eldenring.exe') if g else ''
        sig = E.file_sig(exe)
        if not sig:
            return ''
        if sig not in self._ver_cache:
            self._ver_cache[sig] = sysinfo.file_version(exe)
        return self._ver_cache[sig]

    def game_version(self, analyzer=None):
        v = self.exe_version()
        if v:
            return '%s (%s)' % (v, E.patch_label(v))
        an = analyzer if analyzer is not None else self._an
        return getattr(an, 'game_ver_logged', '') or None

    def convergence_version(self):
        root = self.p('mod_root')
        try:
            with open(os.path.join(root, 'version.txt'), encoding='utf-8-sig', errors='replace') as fh:
                return fh.read().strip()
        except (OSError, TypeError):
            return ''

    # ------------------------------------------------------------------ the game process
    def watch_process(self, proc, age_s, analyzer):
        evs = []
        note = analyzer.note
        if proc is None:
            self._proc_pid = None
            if IS_WIN and time.time() - self._me3_check_at >= 5:
                self._me3_check_at = time.time()
                m3 = sysinfo.find_process(['me3.exe'])
                if m3 and m3['pid'] != self._me3_pid:
                    self._me3_pid = m3['pid']
                    evs.append(note('me3.exe started: Convergence launch requested', 'info', mark='→', always=True))
                    evs += self._profile_from_me3(m3['pid'], note)
            return evs
        if proc['pid'] != self._proc_pid:
            self._proc_pid = proc['pid']
            self._since = time.time() - (age_s or 0) - 120
            self._mods_told = False
            if analyzer is not None and getattr(analyzer, 'since', None) is None:
                analyzer.rebase(time.time() - (age_s or 0))
            if IS_WIN:
                if not sysinfo.find_process(['steam.exe']):
                    evs.append(note('Steam is not running. Elden Ring needs it; expect the launch to fail.', 'warn', always=True))
                if sysinfo.find_process(['start_protected_game.exe']):
                    evs.append(note('Easy Anti-Cheat is running: this is a Steam (vanilla, online) launch, not Convergence.',
                                    'warn', always=True))
        age = age_s or 0
        checks = getattr(analyzer, 'mod_checks', 0)
        if IS_WIN and ((checks == 0 and age >= 25) or (checks == 1 and age >= 90 and analyzer.missing)):
            mods = sysinfo.process_modules(proc['pid'])
            if not mods:
                if not self._mods_told:
                    self._mods_told = True
                    evs.append(note('could not list the DLLs inside the game (access denied?): modded or vanilla is not known',
                                    'info', mark='·'))
                analyzer.mod_checks = 2          # not allowed to look: do not keep trying
                return evs
            names = {os.path.basename(m).lower() for m in mods}
            win = (os.environ.get('WINDIR') or 'C:\\Windows').lower()
            game = (self.p('game_dir') or '').lower()
            nat = {n.lower() for n in self.native_names()}
            other = [m for m in mods if not m.lower().startswith(win) and not (game and m.lower().startswith(game))
                     and os.path.basename(m).lower() not in nat]
            pr = self.profile()
            evs += analyzer.modules_seen(names, self.native_names(), pr.name if pr else '?', other)
        return evs

    def _profile_from_me3(self, pid, note):
        cl = sysinfo.process_cmdline(pid)
        p = E.profile_from_cmdline(cl, self.p('mod_root'))
        if not p or not os.path.isfile(p):
            return []
        st = self.ctx.load_state()
        changed = os.path.normcase(st.get('last_profile') or '') != os.path.normcase(p)
        st['last_profile'] = p
        self.ctx.save_state(st)
        self._prof = None
        if self._an is not None:
            self._an.profile = self.profile()
        return [note('me3 is using profile %s' % os.path.basename(p), 'info', mark='·', always=changed)]

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        out = []
        mins = (self.ctx.settings.get('save_backup_minutes') or 0) * 60
        for i, root in enumerate(self.save_roots()):
            sfx = '' if i == 0 else ' #%d' % (i + 1)
            out.append(SaveSet('vanilla' + sfx, root, r'^ER\d{4}\.sl2$', group=lambda f: f, is_auto=lambda n: False))
            out.append(SaveSet('convergence' + sfx, root, r'^ER\d{4}\.(?!sl2$)\w+$', group=lambda f: f, is_auto=lambda n: False,
                               min_bytes=MB, min_interval_s=mins))
        return out

    def dump_dirs(self):
        return [P.crash_dump_dir(), self.p('game_dir')]

    def dump_filter(self, filename):
        return filename.lower().startswith('eldenring')

    @property
    def dump_families(self):
        nat = {n.lower() for n in self.native_names()}

        def mod(d):
            return (d.get('module') or '').lower()
        return [
            ('ER-me3', lambda d: mod(d) == 'me3_mod_host.dll', 'Crash inside me3 (the mod loader)',
             'The faulting code is in me3_mod_host.dll.',
             'Check the Convergence launcher for an update. If it repeats, report it with this session folder.'),
            ('ER-ersc', lambda d: mod(d) == 'ersc.dll', 'Crash inside Seamless Co-op (ersc.dll)',
             'The faulting code is in Seamless Co-op.', 'Check that its version matches Convergence and the game.'),
            ('ER-native', lambda d: mod(d) in nat, 'Crash inside a Convergence DLL mod',
             'The faulting code is in one of the profile\'s natives: the first suspect. A game update it does not support is '
             'the usual reason.', 'Press k for the game / Convergence pairing, and check the launcher for an update.'),
            ('ER-game', lambda d: mod(d).startswith('eldenring'), 'Crash inside the game code (eldenring.exe)',
             'With Convergence this usually means bad data reached the engine (params, a map or asset file, a save) or a DLL '
             'hook changed its code; the module alone cannot say which.',
             'The mod DLLs on the stack (below) are the suspects. If it repeats at the same place, note what you were doing.'),
            ('ER-overlay', lambda d: bool(OVERLAYS.search(mod(d))), 'Crash inside an overlay',
             'The faulting code belongs to an overlay (Steam, Discord, RTSS, OBS, ShadowPlay...).', 'Try with that overlay off.'),
        ]

    @property
    def dump_notes(self):
        nat = tuple(n.lower() for n in self.native_names())
        out = [(('me3_mod_host',), 'me3 (the mod loader) is on the crashing thread.'),
               (('ersc',), 'Seamless Co-op is on the crashing thread.')]
        if nat:
            out.append((nat, 'A Convergence DLL mod is on the crashing thread.'))
        return out

    def snapshot_files(self):
        root, out = self.p('mod_root'), {}
        pr = self.profile()
        if pr:
            out['profile'] = pr.path
        if root:
            for rel in ('version.txt', os.path.join('mod', 'dll', 'erd_tools.ini'), os.path.join('SeamlessCoop', 'ersc_settings.ini')):
                out[os.path.basename(rel)] = os.path.join(root, rel)
        out['GraphicsConfig.xml'] = os.path.join(self.p('appdata_er') or '', 'GraphicsConfig.xml')
        return out

    def fingerprint(self):
        root, game = self.p('mod_root'), self.p('game_dir')
        if not root and not game:
            return None
        sm = E.steam_manifest(game)
        ev = self.exe_version()
        items, files, settings = {}, {}, {}
        if root:
            items['Convergence'] = self.convergence_version() or '(no version.txt)'
            exe = self.p('me3_exe')
            items['me3'] = (sysinfo.file_version(exe) or _sig(exe)) if os.path.isfile(exe or '') else '(missing)'
            for label, rel in (('me3_mod_host.dll', os.path.join('me3', 'Windows', 'me3_mod_host.dll')),
                               ('regulation.bin', os.path.join('mod', 'regulation.bin')),
                               ('ersc.dll (Seamless Co-op)', os.path.join('SeamlessCoop', 'ersc.dll'))):
                s = _sig(os.path.join(root, rel))
                if s:
                    items[label] = s
            pr = self.profile()
            if pr:
                settings['me3 profile'] = pr.name
                files['me3 profile ' + pr.name] = E.text_hash(pr.path)
                for n in pr.natives:
                    items[os.path.basename(n)] = _sig(n) or '(missing)'
            for f in _files(os.path.join(root, 'mod', 'dll'), r'\.dll$'):
                items.setdefault(os.path.basename(f), _sig(f))
            for rel in (os.path.join('mod', 'dll'), 'SeamlessCoop'):
                for f in _files(os.path.join(root, rel), r'\.ini$'):
                    files[os.path.basename(f)] = E.text_hash(f)
        if game:
            files['eldenring.exe'] = _sig(os.path.join(game, 'eldenring.exe'))
            for f in _files(game, r'\.(dll|exe|ini)$'):
                if os.path.basename(f).lower() not in E.STOCK_GAME_FILES:
                    files['game folder: ' + os.path.basename(f)] = _sig(f)
        g = ev or '?'
        if sm['build']:
            g += ', Steam build ' + sm['build']
        return {'game': g, 'items': items, 'order': [], 'settings': settings, 'files': files}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F = []
        root, game = self.p('mod_root'), self.p('game_dir')
        say('game folder')
        ev = ''
        if not game:
            F.append(Finding('error', 'Elden Ring game folder not found', '',
                             'Set "game_dir" under "paths" in settings.json (the folder with eldenring.exe).'))
        else:
            exe = os.path.join(game, 'eldenring.exe')
            ev = self.exe_version()
            sm = E.steam_manifest(game)
            F.append(Finding('info', 'Elden Ring: eldenring.exe %s (%s)%s' % (ev or '?', E.patch_label(ev),
                             (', Steam build %s (updated %s)' % (sm['build'], sm['updated'])) if sm['build'] else ''), id='game'))
            if os.path.isfile(os.path.join(game, 'DLC.bdt')):
                F.append(Finding('info', 'Shadow of the Erdtree data present (DLC.bdt); Convergence requires it', id='dlc'))
            else:
                F.append(Finding('error', 'DLC.bdt missing: Shadow of the Erdtree is not installed, and Convergence requires it',
                                 fix='Install the DLC in Steam.', id='dlc'))
            spg = os.path.join(game, 'start_protected_game.exe')
            if os.path.isfile(spg) and os.path.isfile(exe):
                if os.path.getsize(spg) == os.path.getsize(exe):
                    F.append(Finding('warn', 'start_protected_game.exe is a copy of eldenring.exe (an anti-cheat bypass swap)',
                                     'Vanilla online play is off until Steam restores it. Convergence does not need this swap: '
                                     'me3 launches without Easy Anti-Cheat.',
                                     'Steam > Elden Ring > Properties > Installed Files > Verify integrity.', id='eac'))
            stray = [os.path.basename(f) for f in _files(game, r'\.(dll|exe|ini|toml|bat)$')
                     if os.path.basename(f).lower() not in E.STOCK_GAME_FILES and os.path.basename(f).lower() != 'convergencelauncher.exe']
            stray += [d + os.sep for d in E.LOADER_DIRS if os.path.isdir(os.path.join(game, d))]
            if stray:
                F.append(Finding('warn', 'Extra files in the game folder (left from another mod setup?)',
                                 'Loader DLLs such as dinput8.dll, dxgi.dll or winmm.dll inject into vanilla launches too.',
                                 'Move anything you do not recognise out of ELDEN RING\\Game, then verify the game files in Steam.',
                                 items=stray, id='stray'))
            if os.path.isfile(os.path.join(game, 'ConvergenceLauncher.exe')):
                F.append(Finding('info', 'ConvergenceLauncher.exe sits in the game folder. It works from there; moving it to the '
                                         'Convergence folder keeps the game folder vanilla.', id='launcher_in_game'))
            au = sm['auto_update']
            if au == '0':
                F.append(Finding('warn', 'Steam keeps Elden Ring always updated',
                                 'A game patch can switch DLL mods off until Convergence catches up.',
                                 'Steam > Elden Ring > Properties > Updates > "Only update this game when I launch it", and launch '
                                 'Convergence only through its .bat or launcher.', id='autoupdate'))
            elif au:
                F.append(Finding('info', 'Steam auto-update: %s' % E.AUTO_UPDATE.get(au, au), id='autoupdate'))
            if re.search(r'onedrive', game, re.I):
                F.append(Finding('error', 'The game folder is inside OneDrive', fix='Move the Steam library out of OneDrive.', id='od_game'))
        say('Convergence')
        if not root:
            F.append(Finding('error', 'Convergence folder not found', 'Looked in the launcher\'s settings and X:\\ConvergenceER.',
                             'Set "mod_root" under "paths" in settings.json (the folder with mod\\ and me3\\).'))
        else:
            cv = self.convergence_version()
            if not cv:
                F.append(Finding('error', 'Convergence version.txt missing', fix='Let the Convergence launcher verify or reinstall.', id='pairing'))
            else:
                pair = next((p for p in E.PAIRINGS if cv.startswith(p[0])), None)
                if pair and ev.startswith(pair[1]):
                    F.append(Finding('info', 'Convergence %s on game %s: the pairing that release was made for' % (cv, pair[2]), id='pairing'))
                elif pair and ev:
                    F.append(Finding('warn', 'Convergence %s was made for game %s, but eldenring.exe is %s (%s)' % (
                        cv, pair[2], ev, E.patch_label(ev)), fix='Check the Convergence launcher and Discord for an update '
                        'matching this game version before playing.', id='pairing'))
                else:
                    F.append(Finding('info', 'Convergence %s with eldenring.exe %s: no data on this pairing; check the launcher '
                                             'for updates' % (cv, ev or '?'), id='pairing'))
            if re.search(r'onedrive', root, re.I):
                F.append(Finding('error', 'The Convergence folder is inside OneDrive',
                                 fix='Disable OneDrive for that folder or move it (Start_Convergence.bat refuses OneDrive too).', id='od_mod'))
            if re.search(r'ELDEN RING[\\/]Game', root, re.I):
                F.append(Finding('error', 'Convergence is installed inside ELDEN RING\\Game',
                                 fix='Put it in its own folder on the same drive.', id='mod_in_game'))
            exe3 = self.p('me3_exe')
            if os.path.isfile(exe3):
                F.append(Finding('info', 'me3 %s (bundled by Convergence)' % (sysinfo.file_version(exe3) or ''), id='me3'))
            else:
                F.append(Finding('error', 'me3\\Windows\\me3.exe missing', fix='Let the Convergence launcher verify the install.', id='me3'))
            reg = os.path.join(root, 'mod', 'regulation.bin')
            if os.path.isfile(reg):
                F.append(Finding('info', 'mod\\regulation.bin %s, %s' % (human_size(os.path.getsize(reg)), _date(reg)),
                                 'Convergence owns regulation.bin: never add another mod that replaces it.', id='regulation'))
            else:
                F.append(Finding('error', 'mod\\regulation.bin missing', fix='Let the Convergence launcher verify the install.', id='regulation'))
            say('me3 profile')
            pr = self.profile()
            if pr and pr.ok:
                F.append(Finding('info', 'Active me3 profile: %s%s, %d natives, %d package(s)' % (
                    pr.name, ('  (save file %s)' % pr.savefile) if pr.savefile else '', len(pr.natives), len(pr.packages)),
                    items=pr.native_names(), id='profile'))
                miss = [os.path.basename(n) for n in pr.natives if not os.path.isfile(n)]
                if miss:
                    F.append(Finding('error', 'Natives listed in the profile but missing on disk',
                                     fix='An antivirus quarantine is the usual cause. Restore the files or let the launcher verify.',
                                     items=miss, id='natives_missing'))
                for pk in pr.packages:
                    if not os.path.isdir(pk):
                        F.append(Finding('error', 'Package folder missing: %s' % pk, fix='Let the launcher verify.', id='pkg:' + pk))
                off, on = [], []
                for n in pr.natives:
                    if not os.path.isfile(n):
                        continue
                    lt = _native_log_text(n)
                    if re.search(r'hooks not installed|unsupported executable', lt, re.I):
                        off.append(os.path.basename(n))
                    elif re.search(r'hooks installed', lt, re.I):
                        on.append(os.path.basename(n))
                if off:
                    F.append(Finding('warn', 'DLLs whose last log says their hooks were NOT installed on this game build',
                                     'Those features are inactive (no crash).', 'Nothing to do; wait for a Convergence update.',
                                     items=off, id='hooks_off'))
                if on:
                    F.append(Finding('info', 'DLLs whose last log says their hooks are installed on this game build', items=on, id='hooks_on'))
                others = [f for f in _files(os.path.join(root, 'me3'), r'\.me3$') if os.path.normcase(f) != os.path.normcase(pr.path)]
                if others:
                    F.append(Finding('info', 'Other me3 profiles in the me3 folder. The console follows the one me3 is started with.',
                                     items=[os.path.basename(f) for f in others], id='profiles'))
            else:
                F.append(Finding('error', 'No readable me3 profile (*.me3) in the me3 folder',
                                 fix='Let the Convergence launcher verify the install.', id='profile'))
            ersc = os.path.join(root, 'SeamlessCoop', 'ersc.dll')
            if os.path.isfile(ersc):
                ini = E.read_ini(os.path.join(root, 'SeamlessCoop', 'ersc_settings.ini'))
                F.append(Finding('info', 'Seamless Co-op installed (ersc.dll %s); saves go to ER0000.%s' % (
                    human_size(os.path.getsize(ersc)), E.ini_get(ini, 'save_file_extension') or '?'), id='ersc'))
                if not E.ini_get(ini, 'cooppassword'):
                    F.append(Finding('warn', 'Seamless Co-op password is empty',
                                     fix='Set cooppassword in SeamlessCoop\\ersc_settings.ini (both players the same).', id='ersc_pw'))
            if IS_WIN:
                sd = os.environ.get('SystemDrive', 'C:')
                wmp = any(os.path.isfile(os.path.join(sd + '\\', pf, 'Windows Media Player', 'wmplayer.exe'))
                          for pf in ('Program Files', 'Program Files (x86)'))
                if not wmp:
                    F.append(Finding('warn', 'Windows Media Player not found',
                                     'Start_Convergence.bat checks for it (the Custom Music Injector needs it) and stops with a message '
                                     'after launching the game.',
                                     'Settings > Apps > Optional features > add "Windows Media Player Legacy".', id='wmp'))
        say('launcher and dumps')
        ld = self.p('launcher_dir')
        cl = E.newest_files(os.path.join(ld or '', 'logs'), r'^CrashLog.*\.log$', 1)
        if cl:
            try:
                with open(cl[0], encoding='utf-8', errors='replace') as fh:
                    txt = fh.read()
            except OSError:
                txt = ''
            n = len(re.findall(r'(?m)^Exception:', txt))
            benign = len(re.findall(r'CancellationTokenSource has been disposed', txt))
            if n and n == benign:
                F.append(Finding('info', 'Launcher crash log %s: %d crash(es), all the known harmless crash on close' % (
                    os.path.basename(cl[0]), n), id='launcher_log'))
            elif n:
                F.append(Finding('warn', 'Launcher crash log %s: %d crash(es) other than the harmless close crash' % (
                    os.path.basename(cl[0]), n - benign), fix='Read it with --analyze; post it on the Convergence Discord if it repeats.',
                    id='launcher_log'))
        cd = P.crash_dump_dir()
        ld_dumps = [f for f in _files(cd, r'^ConvergenceLauncher.*\.dmp$')]
        if ld_dumps:
            F.append(Finding('info', '%d ConvergenceLauncher crash dump(s) in %%LOCALAPPDATA%%\\CrashDumps (%s), from the close crash. '
                                     'Safe to delete.' % (len(ld_dumps), human_size(sum(os.path.getsize(f) for f in ld_dumps))), id='launcher_dumps'))
        say('Steam, saves, settings')
        if IS_WIN and not sysinfo.find_process(['steam.exe']):
            F.append(Finding('warn', 'Steam is not running', 'Elden Ring needs it, even offline.',
                             'Start Steam and let it sign in before launching.', id='steam'))
        roots = self.save_roots()
        if not roots:
            F.append(Finding('info', 'No Elden Ring save folder yet (%APPDATA%\\EldenRing\\<Steam id>)', id='saves'))
        else:
            have = set()
            for r in roots:
                try:
                    have |= {f for f in os.listdir(r)}
                except OSError:
                    pass
            want = self.modded_save_names()
            for x in want:
                if x not in have:
                    F.append(Finding('info', '%s does not exist yet: no Convergence character has been saved with this profile' % x, id='save:' + x))
            if any(E.save_class(f) == 'vanilla' for f in have):
                F.append(Finding('info', 'Vanilla save found; the console copies it and warns if a modded session writes it', id='vanilla'))
        gc = E.graphics_config(self.p('appdata_er'))
        if not gc:
            F.append(Finding('info', 'GraphicsConfig.xml not written yet: the game has not saved graphics settings', id='graphics'))
        for label, path in (('the game drive', game), ('the console\'s data drive', self.ctx.data_dir)):
            free = sysinfo.disk_free(path) if path else None
            if free is not None and free < 10 * 1024 ** 3:
                F.append(Finding('warn', 'Free space on %s: %.1f GB' % (label, free / 1024 ** 3),
                                 fix='Free some space; saves, backups and the shader cache need room.', id='disk:' + label))
        if not self.me3_log_dirs():
            F.append(Finding('info', 'me3 log folder not found yet (it appears after the first launch through me3; the console '
                                     'keeps looking)', id='me3logs'))
        return preflight_result(F, {}, {'seconds': round(time.time() - t0, 1)})

    def modded_save_names(self):
        out = []
        pr = self.profile()
        if pr and pr.savefile:
            out.append(pr.savefile)
        root = self.p('mod_root')
        if root:
            ext = E.ini_get(E.read_ini(os.path.join(root, 'SeamlessCoop', 'ersc_settings.ini')), 'save_file_extension')
            if ext and os.path.isfile(os.path.join(root, 'SeamlessCoop', 'ersc.dll')):
                out.append('ER0000.' + ext)
        return out

    # ------------------------------------------------------------------ launching
    def launch_target(self):
        root = self.p('mod_root')
        if not root:
            return None
        want = (self.ctx.settings.get('launch_script') or '').strip()
        if want:
            p = want if os.path.isabs(want) else os.path.join(root, want)
            return p if os.path.isfile(p) else None
        last = self.ctx.load_state().get('last_launch')
        if last and os.path.isfile(last):
            return last
        pr = self.profile()
        bats = sorted(_files(root, r'^Start_.*\.bat$'))
        if pr:
            for b in bats:
                try:
                    with open(b, encoding='utf-8', errors='replace') as fh:
                        if pr.name.lower() in fh.read().lower():
                            return b
                except OSError:
                    pass
        p = os.path.join(root, 'Start_Convergence.bat')
        return p if os.path.isfile(p) else None

    def launch_cwd(self):
        return self.p('mod_root') or None

    def launch_choices(self):
        """Every Start_*.bat in the Convergence folder, labelled with the me3 profile it starts. A fixed launch_script
        setting skips the menu."""
        root = self.p('mod_root')
        if not root or (self.ctx.settings.get('launch_script') or '').strip():
            return []
        ersc = os.path.isfile(os.path.join(root, 'SeamlessCoop', 'ersc.dll'))
        out = []
        for b in sorted(_files(root, r'^Start_.*\.bat$'), key=lambda b: (os.path.basename(b).lower() != 'start_convergence.bat', b.lower())):
            try:
                with open(b, encoding='utf-8', errors='replace') as fh:
                    profs = re.findall(r'([\w\- ]+\.me3)\b', fh.read())
            except OSError:
                profs = []
            profs = list(dict.fromkeys(p.strip() for p in profs))
            pick = [p for p in profs if ('seamless' in p.lower()) == ersc] or profs
            out.append(('%-30s %s' % (os.path.basename(b), ('-> ' + pick[0]) if pick else ''), b))
        return out

    def remember_launch(self, target):
        st = self.ctx.load_state()
        st['last_launch'] = target
        self.ctx.save_state(st)

    def launch_check(self):
        if sysinfo.find_process(self.process_names):
            return ('Elden Ring is already running. Start_Convergence.bat closes it first, so anything since the last autosave is lost.')
        return None

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an, run, out = self._an, pm['run'], []
        if an is None:
            return out
        if an.vanilla_touched:
            out.append('Your vanilla save (%s) was written during this modded session. Do not take it online until checked; '
                       'the copy from before is in the save-backups folder.' % ', '.join(an.vanilla_touched))
        if an.modded and an.missing:
            out.append('Natives that never loaded: %s. Their features were off this run.' % ', '.join(an.missing))
        if an.modded is False and run['verdict'] != 'clean':
            out.append('This was a vanilla launch (me3 was not in the game), so no Convergence file or DLL was involved.')
        if run['verdict'] == 'clean':
            return out
        dur = run.get('duration') or 0
        try:                             # the wall clock wins: a log without times can make a long run look short
            wall = time.mktime(time.strptime(run['ended'], '%Y-%m-%d %H:%M:%S')) - time.mktime(time.strptime(run['start'], '%Y-%m-%d %H:%M:%S'))
            dur = max(dur, wall)
        except (KeyError, TypeError, ValueError):
            pass
        if dur and dur < 40 and run.get('exit_code') not in (None, 0):
            out.append('It ended within %d s of starting: a boot failure. Usual causes: Steam not running, a game update the '
                       'loader or a DLL refuses, a DLL blocked by antivirus. Press k.' % dur)
        elif an.modded and not an.saves:
            out.append('No Convergence save was written, so it ended at the title screen or while loading a character.')
        if run.get('not_responding_s') and an.saves and run.get('exit_code') in (1, 0x80000003):
            out.append('It stopped responding, then Windows ended it (exit %s), after %d save(s) this session. If you had chosen '
                       'Quit Game, this is the known shutdown hang with some DLL mods, not a crash: the game saved before it '
                       'started closing. If you were still playing, it was a real freeze.' % (
                           'BREAKPOINT 0x80000003' if run.get('exit_code') == 0x80000003 else '1', sum(an.saves.values())))
        elif run.get('not_responding_s'):
            out.append('The game had stopped responding (Windows "not responding") before the end: a hang, then closed. If you had '
                       'already chosen Quit Game, this is the shutdown hang some DLL mods cause, not a crash: the game saves before '
                       'it starts closing, and closing the me3 window (or waiting) ends the stuck process.')
        if run.get('exit_code') == 1 and not pm.get('dumps') and not any(e.get('hardware') for e in pm.get('events') or []):
            out.append('Exit code 1 with no crash evidence is also what Start_Convergence.bat leaves when it closes an old '
                       'eldenring.exe, or what a close from Task Manager leaves.')
        return out

    def info_lines(self):
        pr = self.profile()
        rows = [('Convergence', self.p('mod_root')), ('Game', self.p('game_dir')), ('Saves', '; '.join(self.save_roots())),
                ('me3 profile', pr.path if pr else ''), ('me3 logs', '; '.join(self.me3_log_dirs())),
                ('Launcher', self.p('launcher_dir')), ('L starts', self.launch_target() or '')]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]

    # ------------------------------------------------------------------ pack keys
    def action_natives(self, ui):
        pr = self.profile()
        an = ui.mon.an
        ui.head('Natives (DLL mods): profile vs inside the game')
        if not pr:
            ui.out('  no me3 profile read')
            return
        ui.out(ui.c('dim', '  profile: %s' % pr.path))
        running = bool(ui.mon.proc)
        for n in pr.natives:
            f = os.path.basename(n)
            if running and an.modded:
                state = 'LOADED' if f in an.loaded else 'not loaded'
            elif running and an.modded is False:
                state = 'game is vanilla'
            elif running:
                state = 'not checked yet'
            else:
                state = 'game not running'
            info = ('%s, %s' % (human_size(os.path.getsize(n)), _date(n))) if os.path.isfile(n) else 'MISSING ON DISK'
            line = '  %-36s %-16s %s' % (f[:36], state, info)
            ui.out(ui.c('yel', line) if state == 'not loaded' or info.startswith('MISSING') else line)
            if ui.dev and os.path.isfile(n):
                vs = E.dll_game_versions(n)
                if vs:
                    ui.out(ui.c('dim', '      game versions named inside: ' + ' '.join(vs)))
        if ui.dev and an.other_modules:
            ui.out('  other non-Windows modules inside the game:')
            for m in an.other_modules:
                ui.out(ui.c('dim', '    ' + m))
        if an.natives_logged:
            ui.out(ui.c('dim', '  DLLs named as loaded in the logs: ' + ', '.join(sorted(an.natives_logged))))

    def action_saves(self, ui):
        ui.head('Saves')
        roots = self.save_roots()
        if not roots:
            ui.out('  no save folder found')
            return
        for r in roots:
            for f in sorted(_files(r, r'.')):
                cls = E.save_class(os.path.basename(f))
                line = '  %-22s %-9s %9s   %s' % (os.path.basename(f), cls, human_size(os.path.getsize(f)), _date(f, True))
                ui.out(ui.c('cyn' if cls == 'vanilla' else 'grn' if cls == 'modded' else 'dim', line))
        ui.out(ui.c('dim', '  Convergence save names expected from the profile / Seamless: ' + (', '.join(self.modded_save_names()) or '?')))
        bd = ui.mon.ctx.save_backup_dir
        for s in sorted(os.listdir(bd)) if os.path.isdir(bd) else []:
            n = sum(len(os.listdir(os.path.join(bd, s, x))) for x in os.listdir(os.path.join(bd, s)) if os.path.isdir(os.path.join(bd, s, x)))
            ui.out('  backups (%s): %d copies in %s' % (s, n, os.path.join(bd, s)))
        ui.out(ui.c('dim', '  To restore: quit the game, copy the file(s) from a backup folder into the save folder, overwrite.'))

    def action_settings(self, ui):
        ui.head('Settings')
        gc = E.graphics_config(self.p('appdata_er'))
        if not gc:
            ui.out(ui.c('yel', '  GraphicsConfig.xml: not written yet (set graphics in the game once)'))
        else:
            ui.out('  GraphicsConfig.xml:')
            for k, v in gc.items():
                ui.out('    %-36s %s' % (k, v))
        root = self.p('mod_root')
        if root:
            et = E.read_ini(os.path.join(root, 'mod', 'dll', 'erd_tools.ini'))
            if et:
                ui.out('  Erd Tools (mod\\dll\\erd_tools.ini):')
                keys = ('enable_map_in_combat', 'enable_crafting_in_combat', 'pickup_materials', 'pickup_items', 'pickup_corpse_loot',
                        'pickup_lost_runes', 'boss_poise_meter', 'harvest_width_multiplier', 'map_scroll_multiplier',
                        'remove_weapon_stat_requirements', 'persistent_lantern', 'save_extension')
                for k in keys:
                    v = E.ini_get(et, k)
                    if v is not None:
                        ui.out('    %-36s %s' % (k, v))
                if ui.dev:
                    for k, v in et.items():
                        ui.out(ui.c('dim', '    %-36s %s' % (k, v)))
            for n in ('erdyes.ini', 'ertransmogrify.ini', 'er_torrent_skin_slots.ini'):
                ini = E.read_ini(os.path.join(root, 'mod', 'dll', n))
                if ini:
                    ks = [k for k in ini if not k.startswith('colors.') and k != 'slot'][:6]
                    ui.out(ui.c('dim', '  %s: %s' % (n, '  '.join('%s=%s' % (k.split('.')[-1], ini[k]) for k in ks))))
            es = E.read_ini(os.path.join(root, 'SeamlessCoop', 'ersc_settings.ini'))
            if es:
                inst = 'installed' if os.path.isfile(os.path.join(root, 'SeamlessCoop', 'ersc.dll')) else 'ini only, ersc.dll not installed'
                ks = [k for k in es if 'password' not in k.lower()][:9]
                ui.out(ui.c('dim', '  Seamless (%s): %s' % (inst, '  '.join('%s=%s' % (k.split('.')[-1], es[k]) for k in ks))))
        au = E.steam_manifest(self.p('game_dir'))['auto_update']
        line = '  Steam auto-update for Elden Ring: %s' % E.AUTO_UPDATE.get(au, '(not readable)')
        ui.out(ui.c('yel', line + ' (a patch can break DLL mods without warning)') if au == '0' else line)


# ------------------------------------------------------------------ helpers
def _stem(path):
    """Log name -> source name: 'erdyes.log' -> 'erdyes', 'ermerchant_2026-11-19.log' -> 'ermerchant'."""
    n = os.path.basename(path).lower()
    n = re.sub(r'\.(log|txt)$', '', n)
    n = re.sub(r'[_\-. ]?\d{4}-\d\d-\d\d.*$', '', n) or n
    return n


def _subdirs(d):
    try:
        ds = [x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))]
        return sorted(ds, key=lambda x: -os.path.getmtime(os.path.join(d, x)))
    except OSError:
        return []


def _files(d, rx):
    try:
        return [os.path.join(d, f) for f in os.listdir(d) if re.search(rx, f, re.I) and os.path.isfile(os.path.join(d, f))]
    except (OSError, TypeError):
        return []


def _sig(p):
    try:
        st = os.stat(p)
    except (OSError, TypeError):
        return ''
    return '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))


def _date(p, secs=False):
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S' if secs else '%Y-%m-%d', time.localtime(os.path.getmtime(p)))
    except OSError:
        return '?'


def _native_log_text(dll):
    """The log a native DLL writes next to itself (erdyes.dll -> erdyes.log), when it is newer than the DLL."""
    base = os.path.splitext(dll)[0]
    for c in (base + '.log', os.path.join(os.path.dirname(dll), 'logs', os.path.basename(base) + '.log')):
        try:
            if os.path.getmtime(c) >= os.path.getmtime(dll):
                with open(c, encoding='utf-8', errors='replace') as fh:
                    return fh.read()
        except OSError:
            continue
    return ''
