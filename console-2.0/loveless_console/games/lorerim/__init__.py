"""Skyrim Special Edition with the LoreRim Wabbajack list, run through Mod Organizer 2.

Read-only toward the LoreRim (MO2) folder and the game. Follows skse64.log, EngineFixes.log and any Crash Logger report
written during the run; the pre-flight repeats the 2026-12-01 audit (plugin limit, masters, your [NoDelete] mods against
the list: record and cell conflicts, deleted navmeshes, Oldrim plugins, file overrides, Requiem patch coverage, SKSE
plugins that never load, aspect-ratio mods, Bruma / Interesting NPCs add-on order).
"""
import os, re, json, glob, string, time

from loveless_console.core.pack import GamePack
from loveless_console.core.saves import SaveSet
from loveless_console.core.paths import crash_dump_dir
from loveless_console.core.util import IS_WIN
from loveless_console.games.gamma import read_mo2_ini
from .rules import RULES
from .analyzer import SkyrimAnalyzer

EXE = 'SkyrimSE.exe'


def _drives():
    if not IS_WIN:
        return []
    return ['%s:\\' % d for d in string.ascii_uppercase if os.path.isdir('%s:\\' % d)]


def documents_dir():
    """Windows Documents (may be redirected to OneDrive)."""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders')
        v = os.path.expandvars(winreg.QueryValueEx(k, 'Personal')[0])
        if os.path.isdir(v):
            return v
    except Exception:
        pass
    return os.path.join(os.path.expanduser('~'), 'Documents')


class Pack(GamePack):
    id = 'lorerim'
    name = 'Skyrim Special Edition: LoreRim'
    short = 'LoreRim'
    version = '2.0.0'
    status = 'beta'           # built 2026-12-01 against the real install's files and logs; not yet run live through a session
    tied_to = 'the LoreRim Wabbajack list, run through its own Mod Organizer 2'
    steam_appid = 489830
    process_names = [EXE]
    extra_app_names = ('ModOrganizer.exe', 'skse64_loader.exe')
    DEFAULT_SETTINGS = {
        'user_mod_patterns': [r'^\[NoDelete\]'],      # mods YOU added (Wabbajack keeps only these on an update)
        'keep_sessions': 40,
        'keep_save_backups': 6,
        'archive_interval_s': 15,
        'min_ingame_s': 900,
    }
    rules = RULES
    min_ingame_s = 900

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._owners = None
        self.pf = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        root = self.ctx.path_override('lorerim_root')
        if not root:
            for d in _drives():
                for c in ('LoreRim', os.path.join('Games', 'LoreRim'), 'Lorerim'):
                    if os.path.isfile(os.path.join(d, c, 'ModOrganizer.ini')):
                        root = os.path.join(d, c)
                        break
                if root:
                    break
        ini = read_mo2_ini(os.path.join(root, 'ModOrganizer.ini')) if root else {}
        profile = self.ctx.path_override('profile') or ini.get('selected_profile') or 'Default'
        game = self.ctx.path_override('game_dir') or ini.get('gamePath') or (os.path.join(root, 'Stock Game') if root else '')
        prof_dir = os.path.join(root, 'profiles', profile) if root else ''
        mygames = os.path.join(documents_dir(), 'My Games', 'Skyrim Special Edition')
        local_saves = self._profile_flag(prof_dir, 'LocalSaves')
        local_ini = self._profile_flag(prof_dir, 'LocalSettings')
        meta = sorted(glob.glob(os.path.join(_wabbajack_dirs(), '*', 'downloaded_mod_lists', '*LoreRim*.metadata')),
                      key=os.path.getmtime)
        self.paths = {
            'lorerim_root': root or '', 'profile': profile, 'game_dir': game or '', 'profile_dir': prof_dir,
            'modlist': os.path.join(prof_dir, 'modlist.txt'), 'mods_dir': os.path.join(root, 'mods') if root else '',
            'overwrite': os.path.join(root, 'overwrite') if root else '',
            'data_dir': os.path.join(game, 'Data') if game else '', 'ccc': os.path.join(game, 'Skyrim.ccc') if game else '',
            'skse_dir': os.path.join(mygames, 'SKSE'), 'skse_log': os.path.join(mygames, 'SKSE', 'skse64.log'),
            'saves': os.path.join(prof_dir, 'saves') if local_saves else os.path.join(mygames, 'Saves'),
            'skyrimprefs': os.path.join(prof_dir if local_ini else mygames, 'skyrimprefs.ini'),
            'skyrim_ini': os.path.join(prof_dir if local_ini else mygames, 'skyrim.ini'),
            'wabbajack_meta': meta[-1] if meta else '',
        }
        return bool(root and os.path.isfile(self.paths['modlist']))

    @staticmethod
    def _profile_flag(prof_dir, key):
        try:
            with open(os.path.join(prof_dir, 'settings.ini'), encoding='utf-8', errors='replace') as fh:
                return bool(re.search(r'^%s\s*=\s*true' % key, fh.read(), re.M | re.I))
        except OSError:
            return False

    # ------------------------------------------------------------------ logs
    def logs(self):
        d = self.p('skse_dir')
        out = {}
        skse = os.path.join(d, 'skse64.log')
        if os.path.isfile(skse):
            out['skse'] = skse
        ef = os.path.join(d, 'EngineFixes.log')
        if os.path.isfile(ef):
            out['enginefixes'] = ef
        crash = self.latest_crash()
        if crash and os.path.isfile(skse) and os.path.getmtime(crash) >= os.path.getmtime(skse) - 5:
            out['crash'] = crash          # only a report written during the current run
        return out

    def latest_crash(self):
        files = glob.glob(os.path.join(self.p('skse_dir') or '', 'crash-*.log'))
        return max(files, key=os.path.getmtime) if files else None

    def source_for(self, path):
        n = os.path.basename(path).lower()
        if 'crash' in n:
            return 'crash'
        if 'enginefixes' in n:
            return 'enginefixes'
        return 'skse'

    def owners(self):
        """{'dll': {dll: mod}, 'plugin': {plugin: mod}} from the MO2 folders (winner = highest priority)."""
        if self._owners is not None:
            return self._owners
        from loveless_console.games.gamma.mo2 import read_modlist
        dll, plug = {}, {}
        mods_dir = self.p('mods_dir')
        for m in reversed([m for m in read_modlist(self.p('modlist')) if m.enabled and not m.is_separator]):
            base = os.path.join(mods_dir, m.name)
            for sub in ('SKSE\\Plugins', 'skse\\plugins', 'SKSE\\plugins'):
                d = os.path.join(base, sub)
                if os.path.isdir(d):
                    for f in os.listdir(d):
                        if f.lower().endswith('.dll'):
                            dll[f.lower()] = m.name
                    break
            try:
                for f in os.listdir(base):
                    if f.lower().endswith(('.esp', '.esm', '.esl')):
                        plug[f.lower()] = m.name
            except OSError:
                pass
        self._owners = {'dll': dll, 'plugin': plug}
        return self._owners

    def analyzer(self, known=None, ignore=None, expected=None):
        try:
            owners = self.owners()
        except Exception:
            owners = {}
        pats = self.ctx.settings.get('user_mod_patterns') or [r'^\[NoDelete\]']
        self._an = SkyrimAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, owners=owners,
                                  user_re='|'.join('(?:%s)' % x for x in pats))
        return self._an

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        return [SaveSet('saves', self.p('saves'), r'\.(ess|skse)$', min_bytes=200000,
                        is_auto=lambda n: bool(re.search(r'^(auto|quick)save', n, re.I)))]

    def dump_dirs(self):
        return [self.p('skse_dir'), os.path.join(self.p('lorerim_root') or '', 'crashDumps'), crash_dump_dir()]

    def dump_filter(self, filename):
        f = filename.lower()
        return f.startswith(('skyrimse', 'crash-')) or (f.startswith('modorganizer') and f.endswith('.dmp'))

    def snapshot_files(self):
        pd = self.p('profile_dir')
        return {'modlist.txt': self.p('modlist'), 'plugins.txt': os.path.join(pd, 'plugins.txt'),
                'loadorder.txt': os.path.join(pd, 'loadorder.txt'), 'skyrimprefs.ini': self.p('skyrimprefs'),
                'skyrim.ini': self.p('skyrim_ini')}

    def game_version(self, analyzer=None):
        an = analyzer if analyzer is not None else self._an
        v = (getattr(an, 'header', None) or {}).get('game')
        if not v:
            try:
                from loveless_console.core.sysinfo import file_version
                v = file_version(os.path.join(self.p('game_dir'), EXE))
            except Exception:
                v = None
        return v

    def fingerprint(self):
        from loveless_console.games.gamma.mo2 import read_modlist, read_meta
        if not os.path.isfile(self.p('modlist')):
            return None
        items, order = {}, []
        for m in read_modlist(self.p('modlist')):
            if m.is_separator or not m.enabled:
                continue
            order.append(m.name)
            if m.name.startswith('[NoDelete]') or m.name.startswith('LoreRim'):
                meta = read_meta(os.path.join(self.p('mods_dir'), m.name))
                items[m.name] = '%s %s' % (meta.get('version', '-') or '-', meta.get('installationFile', '-') or '-')
        plugins = [l.strip() for l in _read(os.path.join(self.p('profile_dir'), 'loadorder.txt')) if l.strip() and not l.startswith('#')]
        files = {}
        for k in ('skyrimprefs', 'skyrim_ini'):
            try:
                files[k] = int(os.path.getmtime(self.p(k)))
            except OSError:
                pass
        return {'game': self.game_version(), 'items': items, 'order': order + ['--plugins--'] + plugins, 'settings': {}, 'files': files}

    # ------------------------------------------------------------------ optional features
    def preflight(self, progress=None):
        from .checks import Preflight
        self.pf = Preflight(self.paths, progress, self.ctx.settings).run()
        return self.pf.result()

    def online_check(self):
        import urllib.request
        url = 'https://raw.githubusercontent.com/biggie-boss/modlists/main/modlists.json'
        req = urllib.request.Request(url, headers={'User-Agent': 'loveless-mod-console'})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode('utf-8'))
        lst = data if isinstance(data, list) else data.get('modlists', [])
        entry = next((x for x in lst if 'lorerim' in (x.get('title', '') + x.get('machineURL', '')).lower()), None)
        mine = ''
        try:
            mine = json.load(open(self.p('wabbajack_meta'), encoding='utf-8')).get('version', '')
        except Exception:
            pass
        if not entry:
            return ['LoreRim not found in %s' % url]
        out = ['LoreRim latest: %s (%s); installed: %s' % (entry.get('version'), (entry.get('dateUpdated') or '')[:10], mine or '?')]
        if mine and entry.get('version') != mine:
            out.append('An update is out. Update with Wabbajack; only [NoDelete] mods survive. Read the release notes first: '
                       'LoreRim updates often need a new game.')
        return out

    def launch_target(self):
        mo = os.path.join(self.p('lorerim_root') or '', 'ModOrganizer.exe')
        return mo if os.path.isfile(mo) else None

    def reading(self, pm):
        fat = (pm.get('analysis') or {}).get('fatal') or {}
        out = []
        if fat.get('suspect'):
            out.append("First mod DLL in the crash's call stack: %s. It is part of LoreRim, so don't disable it: if the "
                       "same crash repeats, post the crash log in the LoreRim Discord support channel." % fat['suspect'])
        if fat.get('plugins'):
            out.append('Plugins next to the crash (often just where you were, not the cause): %s.' % ', '.join(fat['plugins'][:5]))
        return out

    def launch_check(self):
        return None

    def mods_loaded(self, analyzer):
        if self.pf is not None:
            return self.pf.stats.get('mods_enabled')
        return None

    def scrub_words(self):
        return ()

    def info_lines(self):
        rows = [('LoreRim (MO2)', self.p('lorerim_root')), ('Profile', self.p('profile')), ('Game', self.p('game_dir')),
                ('SKSE logs', self.p('skse_dir')), ('Saves', self.p('saves')), ('Wabbajack', self.p('wabbajack_meta'))]
        return ['%-14s %s' % (k, v or '-') for k, v in rows]


def _read(path):
    try:
        with open(path, encoding='utf-8-sig', errors='replace') as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _wabbajack_dirs():
    for d in _drives() or ['C:\\']:
        p = os.path.join(d, 'Wabbajack')
        if os.path.isdir(p):
            return p
    return os.path.join('C:\\', 'Wabbajack')
