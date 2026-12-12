"""S.T.A.L.K.E.R. Anomaly with the G.A.M.M.A. mod pack, run through Mod Organizer 2.

Everything is read-only toward the GAMMA (MO2) folder and the Anomaly folder.
"""
import os, re, json, string, time

from loveless_console.core.pack import GamePack
from loveless_console.core.saves import SaveSet
from loveless_console.core.paths import crash_dump_dir
from loveless_console.core.util import IS_WIN, read_text, load_json
from .rules import RULES
from .analyzer import XRayAnalyzer, Resolver

PROCESS_NAMES = ['AnomalyDX11AVX.exe', 'AnomalyDX11.exe', 'AnomalyDX10AVX.exe', 'AnomalyDX10.exe',
                 'AnomalyDX9AVX.exe', 'AnomalyDX9.exe', 'AnomalyDX8AVX.exe', 'AnomalyDX8.exe']
AUTO_RE = re.compile(r'(autosave|quicksave|_autosave|^auto_)', re.I)


def read_mo2_ini(path):
    out = {}
    try:
        sec = ''
        for line in read_text(path).splitlines():
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                sec = line[1:-1]
                continue
            if '=' in line:
                k, v = line.split('=', 1)
                m = re.match(r'@ByteArray\((.*)\)$', v)
                if m:
                    v = m.group(1)
                v = v.replace('\\\\', '\\')
                if sec == 'General':
                    out[k] = v
                elif sec == 'customExecutables':
                    out.setdefault('executables', {})[k] = v
    except OSError:
        pass
    return out


def _drives():
    if not IS_WIN:
        return []
    return ['%s:\\' % d for d in string.ascii_uppercase if os.path.isdir('%s:\\' % d)]


class GammaPaths:
    """The folder layout the pre-flight and MO2 reader expect (ported unchanged from the GAMMA console)."""

    def __init__(self, pack):
        ctx = pack.ctx
        self.settings = ctx.settings
        self.data_dir = ctx.data_dir
        self.cache_dir = ctx.cache_dir
        self.load_state, self.save_state = ctx.load_state, ctx.save_state
        p = pack.paths
        self.gamma_root = p.get('gamma_root') or ''
        self.anomaly_root = p.get('anomaly_root') or ''
        self.profile = p.get('profile') or 'G.A.M.M.A'
        self.mo2_ini = os.path.join(self.gamma_root, 'ModOrganizer.ini')
        self.mods_dir = os.path.join(self.gamma_root, 'mods')
        self.overwrite_dir = os.path.join(self.gamma_root, 'overwrite')
        self.profile_dir = os.path.join(self.gamma_root, 'profiles', self.profile)
        self.modlist = os.path.join(self.profile_dir, 'modlist.txt')
        self.installer_dir = os.path.join(self.gamma_root, ".Grok's Modpack Installer")
        self.appdata = os.path.join(self.anomaly_root, 'appdata')
        self.logs_dir = os.path.join(self.appdata, 'logs')
        self.saves_dir = os.path.join(self.appdata, 'savedgames')
        self.user_ltx = os.path.join(self.appdata, 'user.ltx')


class Pack(GamePack):
    id = 'gamma'
    name = 'S.T.A.L.K.E.R. Anomaly: G.A.M.M.A.'
    short = 'GAMMA'
    version = '2.0.0'
    status = 'done'           # ran on a real GAMMA install 2026-11-20: clean session, saves, VRAM, attribution all worked
    tied_to = 'the G.A.M.M.A. mod pack, installed with its launcher and run through Mod Organizer 2'
    process_names = PROCESS_NAMES
    extra_app_names = ('ModOrganizer.exe',)
    DEFAULT_SETTINGS = {
        'user_mod_patterns': [r'^\[NoDelete\]'],    # regexes for mods YOU added (vs GAMMA's own list)
        'keep_sessions': 60,
        'keep_save_backups': 6,
        'archive_interval_s': 5,
        'gpu_poll_s': 15,
    }
    rules = RULES
    Analyzer = XRayAnalyzer

    def __init__(self, ctx):
        super().__init__(ctx)
        self.resolver = Resolver()
        self.vfs = None
        self._an = None
        self._g = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        root = self.ctx.path_override('gamma_root')
        if not root:
            for d in _drives():
                for c in ('GAMMA', os.path.join('Games', 'GAMMA'), 'G.A.M.M.A'):
                    if os.path.isfile(os.path.join(d, c, 'ModOrganizer.ini')):
                        root = os.path.join(d, c)
                        break
                if root:
                    break
        ini = read_mo2_ini(os.path.join(root, 'ModOrganizer.ini')) if root else {}
        anomaly = self.ctx.path_override('anomaly_root') or ini.get('gamePath')
        if not anomaly:
            anomaly = next((os.path.join(d, 'Anomaly') for d in _drives() if os.path.isdir(os.path.join(d, 'Anomaly', 'bin'))), '')
        self.paths = {'gamma_root': root or '', 'anomaly_root': anomaly or '',
                      'profile': self.ctx.path_override('profile') or ini.get('selected_profile') or 'G.A.M.M.A'}
        self._g = GammaPaths(self)
        self.paths.update({'logs': self._g.logs_dir, 'saves': self._g.saves_dir, 'modlist': self._g.modlist})
        self.paths['game_dir'] = anomaly or ''
        return bool(root and os.path.isfile(self._g.modlist))

    @property
    def g(self):
        if self._g is None:
            self.detect()
        return self._g

    def logs(self):
        d, best = self.g.logs_dir, None
        try:
            for f in os.listdir(d):
                fl = f.lower()
                if fl.startswith('xray_') and fl.endswith('.log'):
                    p = os.path.join(d, f)
                    m = os.path.getmtime(p)
                    if best is None or m > best[0]:
                        best = (m, p)
        except OSError:
            pass
        return {'xray': best[1]} if best else {}

    def source_for(self, path):
        return 'xray'

    def analyzer(self, known=None, ignore=None, expected=None):
        self._an = XRayAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, resolver=self.resolver)
        return self._an

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        return [SaveSet('savedgames', self.g.saves_dir, r'\.(scop|scoc|dds)$', is_auto=lambda n: bool(AUTO_RE.search(n)))]

    def dump_dirs(self):
        return [self.g.logs_dir, self.g.appdata, crash_dump_dir()]

    def dump_filter(self, filename):
        f = filename.lower()
        return f.endswith('.mdmp') or f.startswith(('anomaly', 'xray'))

    def snapshot_files(self):
        out = {'user.ltx': self.g.user_ltx, 'modlist.txt': self.g.modlist}
        if self.vfs is not None:
            out['axr_options.ltx'] = self.vfs.file_path('gamedata\\configs\\axr_options.ltx')
        return out

    def game_version(self, analyzer=None):
        st = self.ctx.load_state()
        an = analyzer if analyzer is not None else self._an
        v = (getattr(an, 'header', None) or {}).get('engine_version')
        if v and st.get('last_engine_version') != v:
            st['last_engine_version'] = v
            self.ctx.save_state(st)
        return v or st.get('last_engine_version')

    def fingerprint(self):
        """Enabled mods (version / newest file time), load order, user.ltx values, MCM settings file time."""
        from .mo2 import read_modlist, read_meta
        from .checks import read_user_ltx
        g = self.g
        if not os.path.isfile(g.modlist):
            return None
        mods = self.vfs.mods if self.vfs is not None else read_modlist(g.modlist)
        items, order = {}, []
        for m in mods:
            if m.is_separator or not m.enabled:
                continue
            meta = m.meta or read_meta(os.path.join(g.mods_dir, m.name))
            if m.files:
                newest = max((v[2] for v in m.files.values()), default=0)
            else:
                try:
                    newest = os.path.getmtime(os.path.join(g.mods_dir, m.name))
                except OSError:
                    newest = 0
            items[m.name] = '%s %s %s' % (meta.get('version', '') or '-', meta.get('installationFile', '') or '-',
                                          time.strftime('%Y-%m-%d %H:%M', time.localtime(newest)) if newest else '-')
            order.append(m.name)
        try:
            settings = read_user_ltx(g.user_ltx)
        except Exception:
            settings = {}
        files = {}
        if self.vfs is not None:
            p = self.vfs.file_path('gamedata\\configs\\axr_options.ltx')
            if p and os.path.isfile(p):
                files['MCM settings (axr_options.ltx)'] = int(os.path.getmtime(p))
        return {'game': self.game_version(), 'items': items, 'order': order, 'settings': settings, 'files': files}

    # ------------------------------------------------------------------ optional features
    def preflight(self, progress=None):
        from .checks import Preflight
        pf = Preflight(self.g, progress, dev=bool(self.ctx.settings.get('mode') == 'dev'))
        pf.run()
        self.vfs = pf.vfs
        self.resolver = pf.resolver
        if self._an is not None:
            self._an.resolver = pf.resolver
        st = self.ctx.load_state()
        st['hidden_files'] = getattr(pf, '_hidden_now', st.get('hidden_files', []))
        self.ctx.save_state(st)
        return pf.summary()

    def keybind_clashes(self):
        from .checks import mcm_binds, engine_binds, find_clashes
        from .mo2 import VFS
        vfs = self.vfs or VFS(self.g, include_disabled=False, base=False)
        axr = vfs.file_path('gamedata\\configs\\axr_options.ltx')
        binds = mcm_binds(read_text(axr)) if axr and os.path.isfile(axr) else []
        cl = find_clashes(binds, engine_binds(self.g.user_ltx), self.ctx.settings.get('mode') == 'dev')
        out = ['%s  %s' % ({'warn': 'CLASH', 'info': 'shared', 'dev': 'engine'}.get(l, l), t) for l, t in cl]
        if not binds:
            out.append('(no MCM keybinds found: axr_options.ltx was not found in the mods or overwrite)')
        return out

    def online_check(self):
        import urllib.request
        st = self.ctx.load_state()
        ver = st.get('last_engine_version')
        req = urllib.request.Request('https://api.github.com/repos/themrdemonized/xray-monolith/releases/latest',
                                     headers={'User-Agent': 'loveless-mod-console', 'Accept': 'application/vnd.github+json'})
        with urllib.request.urlopen(req, timeout=8) as r:
            tag = json.loads(r.read().decode('utf-8')).get('tag_name', '')
        out = ['Modded Exes (engine) latest release: %s; your last session ran %s' % (tag or '?', ver or 'unknown')]
        out.append('GAMMA ships its own engine build and its launcher may put it back; only update it if a GAMMA guide says so.')
        return out

    def mods_loaded(self, analyzer):
        if self.vfs is not None:
            return len(self.vfs.enabled_mods())
        return None

    def info_lines(self):
        g = self.g
        rows = [('GAMMA (MO2)', g.gamma_root), ('Anomaly', g.anomaly_root), ('Profile', g.profile), ('Mod list', g.modlist),
                ('Saves', g.saves_dir), ('user.ltx', g.user_ltx)]
        if self._an is not None:
            h = self._an.header
            rows += [('Engine', h.get('engine', '?')), ('Launch args', h.get('cmdline', '?'))]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]
