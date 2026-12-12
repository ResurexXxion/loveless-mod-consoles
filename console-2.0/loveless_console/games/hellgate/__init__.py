r"""Hellgate: London, single player (the 2007 DVD release with the SP 1.2 and MP 2.0 patches), modded with the Revival
launcher (Unofficial Revival 4.4, Lost London, Nagahaku ...).

Follows the game's own day logs in Documents\My Games\Hellgate\Logs, reads its crash dumps (Error\minidump_*.dmp), backs up
the .hg1 character saves, and checks the install before a run: patches, which mod paks are in Data (and two total
conversions at once), the Revival launcher's last install, the DX9/DX10 choice in launcher.ini and the screen settings.
Read-only toward the game, its data and its saves.

Built 2026-11-24 from a real install's logs and its 69 crash dumps (Revival 4.4, x64): 59 were the same DX10 crash, written
two seconds after the character left the world.
"""
import os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import human_size, read_text
from .rules import RULES
from .analyzer import HellgateAnalyzer, day_of

STEAM_APPID = '939520'           # the 2018 Steam re-release (a different build: the Revival launcher does not target it)
SP12 = 'sp_hellgate_1.10.180.3416_1.18074.70.4256'
MP20 = 'mp_hellgate_1.10.180.3416_1.0.86.4580'
TCV4_SP = 'sp_hellgate_1.10.180.3416_1.0.86.4580'
EXES = ['hellgate_sp_dx9_x64.exe', 'hellgate_sp_dx10_x64.exe', 'hellgate_sp_dx9_x86.exe', 'hellgate_sp_dx10_x86.exe']
SKIP_LOGS = ('NODIRECT',)       # repeats ERR's missing files
QUIT_CRASH = 0x360c4             # hellgate_sp_dx10_x64.exe (SP 1.2 build): 59 of 69 real dumps, right after leaving the world
# The same instruction in the DX9 exe (SP 1.2 build): a shutdown loop that frees a hash table's buckets reads a bucket
# pointer that holds string data (seen 2026-11-24: rbx=0x006e004500000007, UTF-16 'E','n'). Renderer-independent.
QUIT_CRASHES = {'hellgate_sp_dx10_x64.exe': QUIT_CRASH, 'hellgate_sp_dx9_x64.exe': 0x36174}


def is_quit_crash(exe, offset):
    # offset None (the crash address is in no module) must not match an exe that is not listed (also None)
    return offset is not None and QUIT_CRASHES.get((exe or '').lower()) == offset


# hellgate_sp_dx9_x64.exe (SP 1.2) has a 64-bit pointer bug in its UI code: a 32-bit `mov` cuts the pointer a UI message
# carries in half, so once the game's memory passes 4 GB a handler reads the wrong address and the game crashes, usually
# 5 to 30 minutes in. Known crash sites (offsets in the exe) and the builds the console can name, by sha256.
PTR_CRASHES = {0x1771e3: 'UI message dispatcher', 0x3783e6: 'UIStatesDisplayOnPaint'}
DX9_X64_BUILDS = {
    'b724e2bf921508e43f1c6d40232f9dc9e269b382b30cec4a5f6a9d37d1b135ff': ('original', 'the original SP 1.2 build'),
    'bbfcbd5d941b5c06f10e2dea0b33ad3f30f250dcd300ae5ecf5b58d4169fbd91':
        ('ptrfix3', 'SP 1.2 with the 3-fix pointer patch (fixes +0x1771e3, not +0x3783e6)'),
    'ac81d2f16da4ebe5340c6833bbb8e00215762eca54c3a94d87dbe159721e1df9':
        ('ptrfix4', 'SP 1.2 with the 4-fix pointer patch (fixes +0x1771e3 and +0x3783e6)'),
}


def is_ptr_crash(exe, offset):
    return (exe or '').lower() == 'hellgate_sp_dx9_x64.exe' and offset in PTR_CRASHES


def exe_build(path, cache=None):
    """-> (kind, label, sha256) for hellgate_sp_dx9_x64.exe, or None if it is missing. cache: dict kept between calls
    ({path: [size, mtime, sha]}), so the 10 MB file is hashed only when it changes."""
    import hashlib
    try:
        st = os.stat(path)
    except OSError:
        return None
    c = (cache or {}).get(path)
    if c and c[0] == st.st_size and c[1] == int(st.st_mtime):
        sha = c[2]
    else:
        h = hashlib.sha256()
        with open(path, 'rb') as fh:
            for b in iter(lambda: fh.read(1 << 20), b''):
                h.update(b)
        sha = h.hexdigest()
        if cache is not None:
            cache[path] = [st.st_size, int(st.st_mtime), sha]
    kind, label = DX9_X64_BUILDS.get(sha, ('unknown', 'a build this console does not know (%s, sha256 %s...)' % (
        human_size(st.st_size), sha[:12])))
    return kind, label, sha

# Total-conversion paks (sp_hellgate_1337_<id>): what each id is. The Revival launcher reverts the others when one installs.
TC = {'4.4.0': 'Unofficial Revival 4.4', '5.0.0': 'Lost London 5.x', '1.5.0': 'Revival 1.5 / Nagahaku 3.0'}
ADDON = {'1234_1.0': 'NagaOptionals'}

CANDIDATES = [r'C:\Games\Hellgate London', r'C:\Program Files (x86)\Flagship Studios\Hellgate London',
              r'C:\Program Files\Flagship Studios\Hellgate London',
              r'D:\Games\Hellgate London']
REG_KEYS = [r'SOFTWARE\WOW6432Node\Flagship Studios\Hellgate London', r'SOFTWARE\Flagship Studios\Hellgate London',
            r'SOFTWARE\WOW6432Node\EA Games\Hellgate London', r'SOFTWARE\EA Games\Hellgate London']


def _ls(d):
    try:
        return sorted(os.listdir(d)) if d else []
    except OSError:
        return []


def is_root(d):
    """A Hellgate folder has Data\\hellgate000.idx and an SP_x64 or SP_x86 folder."""
    return bool(d) and os.path.isfile(os.path.join(d, 'Data', 'hellgate000.idx')) and \
        any(os.path.isdir(os.path.join(d, s)) for s in ('SP_x64', 'SP_x86'))


def paks(data_dir):
    """Data\\*.idx -> [{'name', 'kind', 'label', 'size', 'mtime'}] (size of the .dat beside it)."""
    out = []
    for f in _ls(data_dir):
        if not f.lower().endswith('.idx'):
            continue
        name = f[:-4]
        dat = os.path.join(data_dir, name + '.dat')
        try:
            st = os.stat(dat)
            size, mtime = st.st_size, st.st_mtime
        except OSError:
            size, mtime = None, None
        kind, label = classify(name)
        out.append({'name': name, 'kind': kind, 'label': label, 'size': size, 'mtime': mtime})
    return out


def classify(name):
    """A pak name -> (kind, label). kind: base | patch | tc | tc-extra | addon | loose | other."""
    n = name.lower()
    if re.match(r'^hellgate(_\w+?)?\d{3}$', n):
        return 'base', 'Base game'
    if re.match(r'^x_hellgate(_\w+?)?\d{3}$', n):
        return 'base', 'Empty placeholder written by MP patch 2.0'
    if n == SP12:
        return 'patch', 'SP patch 1.2'
    if n == MP20:
        return 'patch', 'MP patch 2.0 (Test Center v4)'
    if n.startswith(('sp_hellgate_localized_', 'mp_hellgate_localized_')):
        return 'patch', 'Patch text'
    if n == TCV4_SP:
        return 'tc-extra', 'MP 2.0 content extracted for single player (made by the Revival launcher)'
    m = re.match(r'^sp_hellgate_1337_(\d+\.\d+\.\d+)(_\d+)?$', n)
    if m:
        lab = TC.get(m.group(1), 'Total conversion %s' % m.group(1))
        return ('tc-extra', lab + ' (extra pak)') if m.group(2) else ('tc', lab)
    if n == 'sp_hellgate_1337':
        return 'loose', 'A pak with no version (hand-copied, e.g. a cheat mod): it replaces the same slot as the big mods'
    m = re.match(r'^sp_hellgate_(\d+_[\d.]+)$', n)
    if m:
        return 'addon', ADDON.get(m.group(1), 'Add-on mod %s' % m.group(1))
    return 'other', name


def read_ini(path):
    out = {}
    try:
        for l in read_text(path).splitlines():
            if '=' in l:
                k, v = l.split('=', 1)
                out[k.strip().lower()] = v.strip()
    except (OSError, TypeError):
        pass
    return out


def read_settings(path):
    """settings.xml -> {'dx9': {...}, 'dx10': {...}} with the screen values the console reports."""
    try:
        txt = read_text(path)
    except (OSError, TypeError):
        return {}
    out = {}
    for key, tag in (('dx9', 'GraphicsState'), ('dx10', 'GraphicsState10')):
        m = re.search(r'<%s>(.*?)</%s>' % (tag, tag), txt, re.S)
        if not m:
            continue
        v = dict(re.findall(r'<(\w+)>([^<]*)</\1>', m.group(1)))
        f = re.search(r'<GraphicsFeatures%s>(.*?)</GraphicsFeatures%s>' % (tag[13:], tag[13:]), txt, re.S)
        feats = dict(re.findall(r'<(\w+)>([^<]*)</\1>', f.group(1))) if f else {}
        try:
            hz = round(int(v.get('nScreenRefreshHzNumerator', 0)) / max(1, int(v.get('nScreenRefreshHzDenominator', 1))))
        except ValueError:
            hz = None
        out[key] = {'width': v.get('nFrameBufferWidth'), 'height': v.get('nFrameBufferHeight'), 'hz': hz,
                    'windowed': v.get('bWindowed') == '1', 'vsync': v.get('bFlipWaitVerticalRetrace') == '1',
                    'msaa': feats.get('MSAA'), 'shaders': feats.get('SHDR')}
    return out


def dump_exe(info):
    return (info.get('module') or '').lower()


class Pack(GamePack):
    id = 'hellgate'
    name = 'Hellgate: London'
    short = 'Hellgate'
    version = '2.0.0'
    status = 'beta'
    tied_to = 'Single player, SP 1.2 + MP 2.0 patches, mods from the Revival launcher'
    process_names = EXES
    keys = {'M': ('mods: the paks in Data, which mod each is, and the Revival launcher\'s last install', 'mods'),
            'E': ('edit a character: level, palladium, points, attributes, waypoints, factions; view quests and '
                  'inventory (game closed; backs up first)', 'edit')}
    rules = RULES
    Analyzer = HellgateAnalyzer
    min_ingame_s = 900
    # the 64-bit game has hung in play with no dump (2026-11-24): dump it when Windows says "not responding"
    DEFAULT_SETTINGS = {'revival_launcher': '', 'hang_dump': True}

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        game = o('game_dir') or self._find_game()
        user = o('user_dir') or P.first_existing(P.my_games_dir('Hellgate'), os.path.join(P.documents_dir(), 'Hellgate')) or \
            P.my_games_dir('Hellgate')
        rl = o('revival_launcher') or self.ctx.settings.get('revival_launcher') or self._find_launcher(game)
        self.paths = {'game_dir': game or '', 'user_dir': user, 'revival_launcher': rl or ''}
        return bool(game)

    def _find_game(self):
        try:
            import winreg
            roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
        except ImportError:
            roots = ()
        for k in REG_KEYS:
            for v in ('InstallDir', 'Install Dir', 'InstallPath', 'Path'):
                for root in roots:
                    d = P._reg_value(root, k, v)
                    if d and is_root(d):
                        return d
        for d in CANDIDATES:
            if is_root(d):
                return d
        d = P.find_steam_game(STEAM_APPID, ('HELLGATE London', 'Hellgate London', 'HELLGATE'))
        return d if is_root(d) else None

    @staticmethod
    def _find_launcher(game):
        for d in _ls(game):
            p = os.path.join(game, d)
            if d.lower().startswith('revival') and os.path.isfile(os.path.join(p, 'Launcher.exe')):
                return p
        return None

    def p(self, key):
        if not self.paths:
            self.detect()
        return self.ctx.path_override(key) or self.paths.get(key)

    def data_dir(self):
        return os.path.join(self.p('game_dir') or '', 'Data')

    def logs_dir(self):
        return os.path.join(self.p('user_dir') or '', 'Logs')

    # ------------------------------------------------------------------ logs
    def latest_day(self):
        """The newest YYYYMMDD among the log files."""
        days = {m.group(1) for f in _ls(self.logs_dir()) for m in [re.search(r'(\d{8})\.log$', f, re.I)] if m}
        return max(days) if days else None

    def logs(self):
        d = self.logs_dir()
        day = self.latest_day()
        if not day:
            return {}
        out = {}
        for f in _ls(d):
            m = re.match(r'^([A-Z_]+?)%s\.log$' % day, f, re.I)
            if not m or m.group(1).upper() in SKIP_LOGS:
                continue
            p = os.path.join(d, f)
            try:
                if os.path.getsize(p) == 0:
                    continue
            except OSError:
                continue
            out[m.group(1).upper()] = p
        return out

    def source_for(self, path):
        m = re.match(r'^([A-Z_]+?)\d{8}\.log$', os.path.basename(path), re.I)
        return m.group(1).upper() if m else 'ERR'

    def analyzer(self, known=None, ignore=None, expected=None):
        days = {src: day_of(p) for src, p in self.logs().items()}
        an = HellgateAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, days=days)
        self._an = an
        return an

    def game_version(self, analyzer=None):
        b = getattr(analyzer or self._an, 'build', None)
        return ('build %s' % b) if b else None

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        sp = os.path.join(self.p('user_dir') or '', 'Save', 'Singleplayer')
        return [SaveSet('characters', sp, pattern=r'\.hg1$', is_auto=lambda n: False, min_bytes=2048)]

    def dump_dirs(self):
        return [os.path.join(self.p('user_dir') or '', 'Error'), P.crash_dump_dir()]

    def dump_filter(self, filename):
        f = filename.lower()
        return f.startswith('minidump_') or f.startswith('hellgate_sp_')

    dump_families = [
        ('HG-quit', lambda d: is_quit_crash(dump_exe(d), d.get('offset')),
         'Hellgate: the known crash when the game shuts down after leaving the world',
         'Both the DX9 and DX10 x64 games crash at the same instruction while freeing a data table at shutdown, about 2-3 '
         'seconds after the log said "Game server detached", which is when the character is saved. It is a bug in the 2008 '
         'game (memory already freed or overwritten), not a mod conflict and not hardware. On the old installs it was 59 of 69 '
         'crashes.',
         'Nothing to fix in settings: the save is written before it. Check that the save time is before the crash '
         '(B keeps copies). Only worry if a crash comes while still in the world.'),
        ('HG-ptr', lambda d: is_ptr_crash(dump_exe(d), d.get('offset')),
         'Hellgate: the 64-bit pointer crash in the UI code',
         'The 64-bit DX9 game cuts a pointer that a UI message carries to 32 bits. Once the game has used more than 4 GB of '
         'memory, the cut pointer is wrong and the game crashes while you play (often 5 to 30 minutes in). It is a bug in '
         'the game, not a mod conflict and not hardware.',
         'k (pre-flight) names the installed exe. The 4-fix byte patch of hellgate_sp_dx9_x64.exe fixes both known sites; '
         'a crash at a new offset after it may be the same bug one function further on (a register that equals another minus '
         '0x1_00000000).'),
        ('HG-dx10', lambda d: dump_exe(d).startswith('hellgate_sp_dx10'),
         'Hellgate DX10 crash',
         'The DX10 renderer of Hellgate is the less stable one (Revival 4.4\'s notes: "frequently collapsing while playing on DX10").',
         'Try the DX9 game (launcher.ini dx10=0) before changing mods.'),
        ('HG-sound', lambda d: dump_exe(d).startswith('fmodex'),
         'Crash in the sound library (FMOD)',
         'The 2007 FMOD build crashed: usually the speaker setup or a sound device that changed while the game ran.',
         'In Options > Sound pick stereo or your real speaker count and turn hardware reverb off; keep headsets plugged in.'),
    ]
    dump_notes = [(('graphics-hook',), 'OBS (graphics-hook64.dll) was hooked into the game.'),
                  (('rtsshooks', 'rtss'), 'RivaTuner / Afterburner overlay was hooked into the game.')]

    def snapshot_files(self):
        u = self.p('user_dir') or ''
        out = {}
        for label, p in (('settings.xml', os.path.join(u, 'Settings', 'settings.xml')), ('launcher.ini', os.path.join(u, 'launcher.ini'))):
            if os.path.isfile(p):
                out[label] = p
        return out

    def fingerprint(self):
        if not self.p('game_dir'):
            return None
        items = {}
        for pk in paks(self.data_dir()):
            if pk['kind'] == 'base':
                continue
            items['%s (%s)' % (pk['name'], pk['label'])] = '%s %s' % (human_size(pk['size'] or 0),
                                                                     time.strftime('%Y-%m-%d %H:%M', time.localtime(pk['mtime'] or 0)))
        files = {}
        for sub in ('SP_x64', 'SP_x86'):
            for e in EXES + ['d3d9.dll', 'dxvk.conf']:
                p = os.path.join(self.p('game_dir'), sub, e)
                if os.path.isfile(p):
                    st = os.stat(p)
                    files['%s\\%s' % (sub, e)] = '%s %s' % (human_size(st.st_size), time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)))
        # which build of the DX9 exe (from the pre-flight's hash): swapping in a patched exe shows as a change
        if 'SP_x64\\hellgate_sp_dx9_x64.exe' in files:
            stt = self.ctx.load_state()
            try:
                b = exe_build(os.path.join(self.p('game_dir'), 'SP_x64', 'hellgate_sp_dx9_x64.exe'), stt.setdefault('exe_hash', {}))
                self.ctx.save_state(stt)
            except OSError:
                b = None
            if b:
                files['SP_x64\\hellgate_sp_dx9_x64.exe'] += ' (%s)' % b[0]
        ini = read_ini(os.path.join(self.p('user_dir') or '', 'launcher.ini'))
        st = read_settings(os.path.join(self.p('user_dir') or '', 'Settings', 'settings.xml'))
        mode = 'dx10' if ini.get('dx10') == '1' else 'dx9'
        s = st.get(mode) or {}
        settings = {'renderer': mode.upper() + (' via DXVK' if mode == 'dx9' and self.dxvk() else '')}
        if s:
            settings['screen'] = '%sx%s @ %s Hz %s' % (s['width'], s['height'], s['hz'], 'windowed' if s['windowed'] else 'fullscreen')
            settings['msaa'] = s.get('msaa') or '-'
        return {'game': 'Hellgate: London', 'items': items, 'order': sorted(items), 'settings': settings, 'files': files}

    def dxvk(self):
        """DXVK's d3d9.dll in SP_x64 (DX9 then runs on Vulkan): {'version', 'log', 'errors'} or None."""
        d = os.path.join(self.p('game_dir') or '', 'SP_x64')
        dll = os.path.join(d, 'd3d9.dll')
        if not os.path.isfile(dll):
            return None
        out = {'version': None, 'log': None, 'errors': []}
        log = os.path.join(d, 'hellgate_sp_dx9_x64_d3d9.log')
        try:
            with open(log, encoding='utf-8', errors='replace') as f:
                lines = f.read().splitlines()
            out['log'] = log
            for ln in lines:
                m = re.search(r'DXVK: (v[\w.\-]+)', ln)
                if m and not out['version']:
                    out['version'] = m.group(1)
                if ln.startswith('err:'):
                    out['errors'].append(ln[4:].strip())
        except OSError:
            pass
        return out

    # ------------------------------------------------------------------ pre-flight
    def dump_tally(self):
        """Old dumps in Error\\: {(exe, offset or None): count} read from the dump files (fast: header only)."""
        from loveless_console.core.dumps import Dump
        tally = {}
        d = os.path.join(self.p('user_dir') or '', 'Error')
        for f in _ls(d):
            if not f.lower().endswith('.dmp'):
                continue
            try:
                info = Dump(os.path.join(d, f)).info
            except Exception:
                continue
            k = (info.get('module') or '?', info.get('offset'))
            tally[k] = tally.get(k, 0) + 1
        return tally

    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F, exp = [], {}
        game, user = self.p('game_dir'), self.p('user_dir')
        if not game:
            F.append(Finding('error', 'Hellgate: London not found',
                             'Looked in the registry and in %s.' % ', '.join(CANDIDATES[:3]),
                             'Set "game_dir" under "paths" in settings.json (the folder with Data and SP_x64).'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        say('patches and mod paks')
        pk = paks(self.data_dir())
        names = {p['name'].lower() for p in pk}
        if SP12 not in names:
            F.append(Finding('error', 'SP patch 1.2 is not installed', 'Data has no %s.dat.' % SP12,
                             'Run Patch_NA_Europe_Germany_SP_1.2_1.18074.70.4256.exe, then start single player once.', id='sp12'))
        if MP20 not in names:
            F.append(Finding('warn', 'MP patch 2.0 is not installed', 'Revival 4.4 and Nagahaku need it (they take Test Center content from it).',
                             'Run Patch_NA_Europe_Germany_MP_2.0_(1.0.86.4580).exe, then start multiplayer once.', id='mp20'))
        for sub in ('SP_x64', 'SP_x86'):
            if os.path.isdir(os.path.join(game, sub)) and not any(os.path.isfile(os.path.join(game, sub, e)) for e in EXES):
                F.append(Finding('error', 'No single-player game in %s' % sub, 'The SP patch replaces these exes; they are missing.',
                                 'Re-run SP patch 1.2.', id='noexe'))
        tcs = [p for p in pk if p['kind'] == 'tc']
        if len(tcs) > 1:
            F.append(Finding('error', 'Two total-conversion mods installed at once',
                             'Each replaces the same data tables; which wins is not defined.',
                             'Reinstall the one you want through the Revival launcher (it reverts the others).',
                             items=['%s (%s)' % (p['label'], p['name']) for p in tcs], id='twotc'))
        elif tcs:
            F.append(Finding('info', 'Mod: %s' % tcs[0]['label'], '%s, installed %s' % (
                human_size(tcs[0]['size'] or 0), time.strftime('%Y-%m-%d %H:%M', time.localtime(tcs[0]['mtime'] or 0))), id='tc'))
        else:
            F.append(Finding('info', 'No total-conversion mod installed (vanilla data)', id='vanilla'))
        loose = [p for p in pk if p['kind'] == 'loose']
        if loose:
            F.append(Finding('warn', 'A hand-copied pak sits in the mod slot', loose[0]['label'],
                             'If a big mod is installed too, remove this pak (move it out of Data) or the two fight over the tables.',
                             items=[p['name'] for p in loose], id='loose'))
        for p in pk:
            if p['kind'] == 'addon':
                F.append(Finding('info', 'Add-on: %s' % p['label'], p['name'], id='addon:' + p['name']))
        say('Revival launcher')
        F += self._launcher_findings()
        say('renderer and screen')
        ini = read_ini(os.path.join(user or '', 'launcher.ini'))
        dx = self.dxvk()
        if dx and ini.get('dx10') != '1':
            if dx['errors']:
                F.append(Finding('warn', 'DXVK reported %d error(s) last run' % len(dx['errors']), dx['errors'][-1][:160],
                                 'If the game misbehaves, delete SP_x64\\d3d9.dll to go back to plain DX9.', items=dx['errors'][-5:],
                                 id='dxvk'))
            else:
                F.append(Finding('info', 'DX9 runs through DXVK %s (Vulkan)' % (dx['version'] or ''),
                                 'No DXVK log yet.' if not dx['log'] else 'Its last log has no errors.',
                                 'Delete SP_x64\\d3d9.dll to go back to plain DX9.', id='dxvk'))
        say('game exe')
        F += self._exe_findings()
        tally = self.dump_tally()
        dx10_dumps = sum(n for (exe, _), n in tally.items() if exe.lower().startswith('hellgate_sp_dx10'))
        quit_dumps = sum(n for (exe, off), n in tally.items() if is_quit_crash(exe, off))
        ptr_dumps = sum(n for (exe, off), n in tally.items() if is_ptr_crash(exe, off))
        if ini.get('dx10') == '1':
            F.append(Finding('warn', 'The game is set to DX10', 'launcher.ini: dx10=1. %s' % (
                ('%d of the %d crash dumps in Error\\ are DX10, %d of them the crash on leaving the world.' % (dx10_dumps, sum(tally.values()), quit_dumps))
                if tally else 'DX10 is the less stable renderer in Hellgate.'),
                'Set dx10=0 in Documents\\My Games\\Hellgate\\launcher.ini (or start SP_x64\\hellgate_sp_dx9_x64.exe).', id='dx10'))
        elif tally:
            F.append(Finding('info', '%d old crash dump(s) in Error\\' % sum(tally.values()),
                             '%d DX10; %d are the shutdown crash after leaving the world%s.' % (
                                 dx10_dumps, quit_dumps, ('; %d the 64-bit pointer crash while playing' % ptr_dumps) if ptr_dumps else ''),
                             id='olddumps'))
        st = read_settings(os.path.join(user or '', 'Settings', 'settings.xml'))
        s = st.get('dx10' if ini.get('dx10') == '1' else 'dx9')
        if s:
            F.append(Finding('info', 'Screen: %sx%s @ %s Hz, %s, MSAA %s' % (s['width'], s['height'], s['hz'],
                             'windowed' if s['windowed'] else 'fullscreen', s.get('msaa') or 'off'), id='screen'))
        elif user and not os.path.isfile(os.path.join(user, 'Settings', 'settings.xml')):
            F.append(Finding('info', 'No settings.xml yet', 'The game writes it at its first start.', id='nosettings'))
        sp = os.path.join(user or '', 'Save', 'Singleplayer')
        chars = [f[:-4] for f in _ls(sp) if f.lower().endswith('.hg1')]
        F.append(Finding('info', '%d character(s) in Save\\Singleplayer' % len(chars), items=chars, id='chars'))
        return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1), 'mods': len(tcs) + len([p for p in pk if p['kind'] == 'addon'])})

    def _exe_findings(self):
        p = os.path.join(self.p('game_dir') or '', 'SP_x64', 'hellgate_sp_dx9_x64.exe')
        st = self.ctx.load_state()
        cache = st.setdefault('exe_hash', {})
        try:
            b = exe_build(p, cache)
        except OSError as e:
            return [Finding('info', 'Could not read hellgate_sp_dx9_x64.exe', str(e), id='exe')]
        self.ctx.save_state(st)
        if not b:
            return []
        kind, label, sha = b
        undo = ' The original is kept as hellgate_sp_dx9_x64.exe.orig.' if os.path.isfile(p + '.orig') else ''
        if kind == 'original':
            return [Finding('info', 'DX9 game: %s' % label,
                            'It has the 64-bit pointer bug in its UI code (crashes at +0x1771e3 once memory passes 4 GB).',
                            id='exe')]
        if kind == 'ptrfix4':
            return [Finding('info', 'DX9 game: %s' % label, 'sha256 %s...%s' % (sha[:12], undo), id='exe')]
        if kind == 'ptrfix3':
            return [Finding('warn', 'DX9 game: %s' % label,
                            'This older patch moves the crash to +0x3783e6 (the same bug one function further on).' + undo,
                            'Install the 4-fix patch.', id='exe')]
        return [Finding('info', 'DX9 game: %s' % label,
                        'Crash sites and the shutdown crash are matched by offset, which a different build may move.' + undo,
                        id='exe')]

    def _launcher_findings(self):
        rl = self.p('revival_launcher')
        if not rl or not os.path.isdir(rl):
            return [Finding('info', 'Revival launcher not found', 'Mods are installed with it.',
                            'Set "revival_launcher" in settings.json to its folder to have its last install checked.', id='nolauncher')]
        out = []
        txt = ''
        try:
            txt = read_text(os.path.join(rl, 'output.txt'))
        except OSError:
            pass
        last = [l.strip() for l in txt.splitlines() if l.strip()][-1:] if txt else []
        if last:
            ok = 'generation complete' in last[0].lower()
            out.append(Finding('info' if ok else 'warn', 'Revival launcher, last install: %s' % last[0],
                               '' if ok else 'The last install did not finish.',
                               '' if ok else 'Run Utilities > Modifications - install again and let it finish.', id='rlout'))
        try:
            err = read_text(os.path.join(rl, 'errorLog.xml'))
        except OSError:
            err = ''
        if err:
            dates = re.findall(r'<Date>([^<]+)</Date>\s*<Time>([^<]+)</Time>', err)
            msgs = re.findall(r'<ExceptionMessage>([^<]+)</ExceptionMessage>', err)
            if dates:
                d, t = dates[-1]
                out.append(Finding('info', 'Revival launcher error log: %d error(s), the last on %s %s' % (len(dates), d, t),
                                   msgs[-1].strip().splitlines()[0] if msgs else '',
                                   'Only matters if it is newer than the last "generation complete".', id='rlerr'))
        return out

    # ------------------------------------------------------------------ launch
    def launch_choices(self):
        g = self.p('game_dir')
        out = []
        for label, rel in (('DX9 (64-bit), recommended', ('SP_x64', 'hellgate_sp_dx9_x64.exe')),
                           ('DX10 (64-bit)', ('SP_x64', 'hellgate_sp_dx10_x64.exe')),
                           ('The original launcher', ('Launcher.exe',))):
            p = os.path.join(g or '', *rel)
            if os.path.isfile(p):
                out.append((label, p))
        return out

    def launch_target(self):
        ch = self.launch_choices()
        return ch[0][1] if ch else None

    def launch_cwd(self):
        return self.p('game_dir') or None

    # ------------------------------------------------------------------ post-mortem
    def crash_is_harmless(self, an, run, dumps):
        """The quit crash a few seconds after the character left the world (and was saved) still makes a good run."""
        if dumps and all(d.get('family') == 'HG-quit' for d in dumps) and (
                an.after_leaving() is not None or (an.left and len(an.left) >= len(an.entered))):
            return 'the known quit crash after the save'
        return None

    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        gap = an.after_leaving()
        if gap is not None:
            out.append('It crashed %s s after the character left the world. The game saves at that moment, so the save is '
                       'most likely complete; this is the known quit crash, not lost progress.' % gap)
        if an.runs_dropped:
            out.append('Earlier runs from the same day were skipped (%d); only this run is counted.' % an.runs_dropped)
        if pm.get('run', {}).get('verdict') == 'crash' and not pm.get('run', {}).get('hang') and not pm.get('dumps') \
                and an.dump_written is None:
            out.append('The game wrote no crash line or dump. A hard stop with no dump has been a hardware problem on this PC '
                       'before: check h (Windows events) before blaming mods.')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('Documents', self.p('user_dir')), ('Logs', self.logs_dir()),
                ('Revival launcher', self.p('revival_launcher'))]
        return ['%-17s %s' % (k, v or '-') for k, v in rows]

    def scrub_words(self):
        sp = os.path.join(self.p('user_dir') or '', 'Save', 'Singleplayer')
        return tuple(f[:-4] for f in _ls(sp) if f.lower().endswith('.hg1'))

    def mods_loaded(self, analyzer):
        return len([p for p in paks(self.data_dir()) if p['kind'] in ('tc', 'addon', 'loose')]) if self.p('game_dir') else None

    # ------------------------------------------------------------------ pack keys
    EDITABLE = [('gold', 'Palladium'), ('stat_points', 'Stat points'), ('skill_points', 'Skill points'),
                ('strength', 'Strength'), ('accuracy', 'Accuracy'), ('stamina', 'Stamina'), ('willpower', 'Willpower')]

    def characters(self):
        """[(name, path, Save or None, error or None)] for every .hg1 in Save\\Singleplayer."""
        from . import hg1
        sp = os.path.join(self.p('user_dir') or '', 'Save', 'Singleplayer')
        out = []
        for f in sorted(_ls(sp), key=str.lower):
            if not f.lower().endswith('.hg1'):
                continue
            path = os.path.join(sp, f)
            try:
                with open(path, 'rb') as fh:
                    out.append((f[:-4], path, hg1.Save(fh.read()), None))
            except Exception as e:
                out.append((f[:-4], path, None, str(e)))
        return out

    def write_character(self, path, save, backup_root=None):
        """Back up the save, write the edited one through a temp file, read it back. -> backup path."""
        import shutil
        from . import hg1
        name = os.path.splitext(os.path.basename(path))[0]
        root = backup_root or os.path.join(self.ctx.save_backup_dir, 'characters')
        dest = os.path.join(root, name, time.strftime('%Y-%m-%d_%H%M%S') + '-before-edit')
        os.makedirs(dest, exist_ok=True)
        backup = os.path.join(dest, os.path.basename(path))
        shutil.copy2(path, backup)
        data = save.to_bytes()
        hg1.Save(data)                                   # refuse to write anything that does not read back
        tmp = path + '.lc-tmp'
        with open(tmp, 'wb') as fh:
            fh.write(data)
        with open(tmp, 'rb') as fh:
            if fh.read() != data:
                raise IOError('the temp file did not read back the same')
        os.replace(tmp, path)
        return backup

    def action_edit(self, ui):
        from loveless_console.core import sysinfo
        ui.head('Edit a character')
        if sysinfo.find_process(self.process_names):
            ui.out('  Hellgate is running. Close it first: the game rewrites the save when the character leaves the world.')
            return
        chars = self.characters()
        if not chars:
            ui.out('  No characters in %s' % os.path.join(self.p('user_dir') or '?', 'Save', 'Singleplayer'))
            return
        for i, (name, _, sv, err) in enumerate(chars):
            if sv is None:
                ui.out('  %d. %-16s cannot be read: %s' % (i + 1, name, err))
            else:
                v = sv.values()
                ui.out('  %d. %-16s level %-3s palladium %-9s stat points %-4s skill points %s' % (
                    i + 1, name, v['level'], '{:,}'.format(v['gold']), v['stat_points'], v['skill_points']))
        ans = ui.keys.line('  Character number (Enter = cancel): ').strip()
        if not ans.isdigit() or not 1 <= int(ans) <= len(chars) or chars[int(ans) - 1][2] is None:
            ui.out('  Cancelled.')
            return
        name, path, sv, _ = chars[int(ans) - 1]
        from .hgdata import GameData
        gd = GameData(self.p('game_dir'))
        start = sv.values()
        notes = []                                       # one line per edit outside the plain stats
        menu = [('Palladium, points, attributes', self._edit_stats), ('Level', self._edit_level),
                ('Waypoints', self._edit_waypoints), ('Faction standing', self._edit_factions),
                ('Quests (view)', self._view_quests), ('Inventory (view)', self._view_items)]
        while True:
            v = sv.values()
            ui.out('')
            ui.out('  %s: level %d, palladium %s' % (sv.name, v['level'], '{:,}'.format(v['gold'])))
            for i, (label, _) in enumerate(menu):
                ui.out('  %d. %s' % (i + 1, label))
            ans = ui.keys.line('  Which (1-%d), Enter = done: ' % len(menu)).strip()
            if not ans:
                break
            if ans.isdigit() and 1 <= int(ans) <= len(menu):
                menu[int(ans) - 1][1](ui, sv, gd, notes)
        end = sv.values()
        labels = [(k, l) for k, l in self.EDITABLE] + [('level', 'Level'), ('experience', 'Experience')]
        changed = [(label, start[k], end[k]) for k, label in labels if start[k] != end[k]]
        if not changed and not notes:
            ui.out('  Nothing changed.')
            return
        for label, a, b in changed:
            ui.out('  %-13s %s -> %s' % (label, '{:,}'.format(a), '{:,}'.format(b)))
        for n in notes:
            ui.out('  ' + n)
        if ui.keys.line('  Write these to %s? (y/n) ' % os.path.basename(path)).strip().lower()[:1] != 'y':
            ui.out('  Not written.')
            return
        try:
            backup = self.write_character(path, sv)
        except Exception as e:
            ui.out('  Not written: %s' % e)
            return
        ui.out('  Saved. The original is in %s' % backup)
        ui.out('  Load the character in game to see it. To undo, copy that file back over the save with the game closed.')

    # ------------------------------------------------------------------ character editor pages
    def _edit_stats(self, ui, sv, gd, notes):
        while True:
            v = sv.values()
            ui.out('')
            for i, (key, label) in enumerate(self.EDITABLE):
                ui.out('  %d. %-13s %12s   (max %s)' % (i + 1, label, '{:,}'.format(v[key]), '{:,}'.format(sv.limit(key))))
            ans = ui.keys.line('  Change which (1-%d), Enter = back: ' % len(self.EDITABLE)).strip()
            if not ans:
                return
            if not ans.isdigit() or not 1 <= int(ans) <= len(self.EDITABLE):
                continue
            key, label = self.EDITABLE[int(ans) - 1]
            amt = ui.keys.line('  %s: +N adds, -N takes away, N sets (now %s): ' % (label, '{:,}'.format(v[key]))).strip()
            amt = amt.replace(',', '').replace(' ', '')
            try:
                new = v[key] + int(amt) if amt[:1] in '+-' and len(amt) > 1 else int(amt)
                new = max(0, min(new, sv.limit(key))) if amt[:1] in '+-' else new
                sv.set(key, new)
            except ValueError as e:
                ui.out('  Not changed: %s' % (e if 'must be' in str(e) else 'type a number like +5000, -200 or 1000'))

    def _edit_level(self, ui, sv, gd, notes):
        try:
            curve = gd.player_levels()
        except Exception as e:
            ui.out('  The level table could not be read: %s' % e)
            return
        if not curve:
            ui.out('  The level table could not be read from the game\'s Data folder, so the level cannot be set safely.')
            return
        cap = gd.max_level(sv.unit.get('code'))
        top = min(max(curve), sv.limit('level'), cap or 1 << 30)
        v = sv.values()
        ui.out('  Level %d, experience {:,}. Levels 1 to %d%s.'.format(v['experience']) % (
            v['level'], top, '' if cap else ' (the class level cap could not be read: the top of this range is untested)'))
        ans = ui.keys.line('  New level (Enter = back): ').strip()
        if not ans:
            return
        try:
            new = int(ans)
            grant = new > v['level'] and ui.keys.line(
                '  Also add the stat points those %d level(s) give (%d)? (y/n) ' % (
                    new - v['level'], sum(curve[l][1] for l in range(v['level'] + 1, new + 1) if l in curve))
            ).strip().lower()[:1] == 'y'
            if not 1 <= new <= top:
                raise ValueError('level must be 1 to %d' % top)
            added = sv.set_level(new, curve, grant, max_level=cap)
        except ValueError as e:
            ui.out('  Not changed: %s' % e)
            return
        if added:
            notes.append('Stat points +%d for the levels gained' % added)
        ui.out('  Level %d, experience set to {:,} (the start of that level).'.format(curve[new][0]) % new)
        ui.out('  Skill points are not added: give them with option 1 if you want them.')

    def _difficulties(self, gd):
        names = gd.names('difficulty') or {16705: 'Normal', 16961: 'Nightmare'}
        return sorted(names.items())

    def _edit_waypoints(self, ui, sv, gd, notes):
        wps = gd.waypoints()
        if not wps:
            ui.out('  The levels table could not be read from the game\'s Data folder, so waypoint names are unknown.')
            return
        full = (1 << len(wps)) - 1
        rows = []
        for code, dname in self._difficulties(gd):
            mask = sv.waypoints(code)
            if mask is None:
                ui.out('  %-10s no waypoint record in this save (play that difficulty once first)' % dname)
                continue
            have = [n for b, _, n in wps if mask >> b & 1]
            ui.out('  %-10s %d of %d: %s' % (dname, len(have), len(wps), ', '.join(have) or '-'))
            rows.append((code, dname, mask))
        missing = [(c, d, m) for c, d, m in rows if m & full != full]
        if not missing:
            return
        if ui.keys.line('  Unlock all %d waypoints for %s? (y/n) ' % (
                len(wps), ', '.join(d for _, d, _ in missing))).strip().lower()[:1] != 'y':
            return
        for code, dname, mask in missing:
            try:
                sv.set_waypoints(code, mask | full)
            except ValueError as e:
                ui.out('  %s not changed: %s' % (dname, e))
                continue
            notes.append('Waypoints %s: all %d unlocked' % (dname, len(wps)))
        ui.out('  Done. Not tried in game yet: the game runs more checks when you travel, so check that a far station '
               'actually works.')

    def _standing(self, gd, score):
        for name, lo, hi in gd.standings():
            if lo <= score <= hi:
                return name
        return ''

    def _edit_factions(self, ui, sv, gd, notes):
        names = gd.names('faction')
        while True:
            fl = sv.factions()
            if not fl:
                ui.out('  This save has no faction scores yet.')
                return
            ui.out('')
            for i, (code, score) in enumerate(fl):
                ui.out('  %2d. %-24s %5d  %s' % (i + 1, names.get(code, 'faction %d' % code), score, self._standing(gd, score)))
            st = gd.standings()
            if st:
                ui.out('      ' + ', '.join('%s %d' % (n, lo) for n, lo, _ in st))
            ans = ui.keys.line('  Change which (1-%d), a = all to Ally (2000), Enter = back: ' % len(fl)).strip().lower()
            if not ans:
                return
            try:
                if ans == 'a':
                    for code, score in fl:
                        if score < 2000:
                            sv.set_faction(code, 2000)
                    notes.append('Faction standing: all raised to at least 2000 (Ally)')
                elif ans.isdigit() and 1 <= int(ans) <= len(fl):
                    code, score = fl[int(ans) - 1]
                    from . import hg1
                    new = int(ui.keys.line('  New score 0-%d (now %d): ' % (hg1.FACTION_MAX, score)).strip())
                    sv.set_faction(code, new)
                    notes.append('Faction %s: %d -> %d' % (names.get(code, code), score, new))
            except ValueError as e:
                ui.out('  Not changed: %s' % (e if 'must be' in str(e) else 'type a number'))

    def _view_quests(self, ui, sv, gd, notes):
        qn, sn, dn = gd.names('quest'), gd.names('quest_status'), dict(self._difficulties(gd))
        ql = sv.quests()
        if not ql:
            ui.out('  No quest records in this save.')
            return
        by = {}
        for q, d, s in ql:
            by.setdefault((dn.get(d, d), sn.get(s, s)), []).append(qn.get(q, 'quest %d' % q))
        for (d, s), qs in sorted(by.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
            ui.out('  %s, %s (%d): %s' % (d, s, len(qs), ', '.join(sorted(qs))))
        ui.out('  (View only: quest progress has several linked records per quest, so it is not edited here.)')

    def _view_items(self, ui, sv, gd, notes):
        names, qual = gd.names('items'), gd.names('itemquality')
        items = sv.items()
        if not items:
            ui.out('  Nothing carried.')
            return
        for depth, typ, code, lvl, q in items:
            what = names.get(code, 'item %d' % code) if typ == 4 else ('pet/minion %d' % code if typ == 2 else
                                                                       'unit type %s code %d' % (typ, code))
            ui.out('  %s%-34s %-10s %s' % ('  ' * depth, what[:34], qual.get(q, '') if q is not None else '',
                                           ('level %d' % lvl) if lvl is not None else ''))
        ui.out('  %d units in the save (items, plus pets and minions). Names are the game\'s internal names. '
               'View only.' % len(items))

    def action_mods(self, ui):
        pk = paks(self.data_dir())
        ui.head('Paks in %s' % self.data_dir())
        if not pk:
            ui.out('  none found (is game_dir right? press i)')
            return
        for p in pk:
            if p['kind'] == 'base':
                continue
            ui.out('  %-9s %-52s %9s  %s' % (p['kind'], p['label'][:52], human_size(p['size'] or 0),
                                              time.strftime('%Y-%m-%d', time.localtime(p['mtime'] or 0))))
        for f in self._launcher_findings():
            ui.out('  ' + f['title'] + ((' - ' + f['detail']) if f.get('detail') else ''))
