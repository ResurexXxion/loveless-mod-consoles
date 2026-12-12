"""Kingdom Come: Deliverance II (Steam, Windows), mods in <game>\\Mods with mod_order.txt (Vortex, or by hand), KCSE.

Follows kcd.log and every log beside it (launcher, KCSE, the plugin and ASI logs, logs mods write in their own folders),
checks the order the game enabled against mod_order.txt and the folders on disk, compares the mods a save was made with
against the ones enabled now, notices a game patch (the plugins and ASIs break first), and reads the mods' .pak files for
overlaps, file search and the console commands mods add. Read-only toward the game folder, the Mods folder, the saves and
Vortex.
"""
import os, re, time, zipfile, fnmatch

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import NestedSaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import IS_WIN, human_size
from .rules import RULES
from .analyzer import Kcd2Analyzer

APPID = '1771300'
PRIMARY = ('kcd.log', 'kcd_launcher.log', 'kcse.log', 'questnative.log')
MODID_OK = re.compile(r'^[a-z_]+$')
CMD_RX = re.compile(r'''AddCCommand\s*\(\s*["']([^"']+)["']\s*,\s*["']([^"']*)["']\s*(?:,\s*["']([^"']*)["'])?''', re.I)


def _ci(d, name):
    """The child of d called name, matched without case (the game and Vortex mix cases)."""
    if not d:
        return None
    p = os.path.join(d, name)
    if os.path.exists(p):
        return p
    try:
        for n in os.listdir(d):
            if n.lower() == name.lower():
                return os.path.join(d, n)
    except OSError:
        pass
    return None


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


def _stamp(p):
    try:
        st = os.stat(p)
    except (OSError, TypeError):
        return None
    return {'size': st.st_size, 'time': time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(st.st_mtime))}


def read_order(path):
    """mod_order.txt -> (entries, info). The game matches entries case-sensitively; info notes what trips it up."""
    info = {'bom': False, 'crlf': False, 'dups': [], 'blank': 0, 'spaces': [], 'path': path, 'exists': False}
    order = []
    try:
        with open(path, 'rb') as fh:
            b = fh.read()
    except (OSError, TypeError):
        return order, info
    info['exists'] = True
    if b.startswith(b'\xef\xbb\xbf'):
        info['bom'] = True
        b = b[3:]
    text = b.decode('utf-8', 'replace')
    info['crlf'] = '\r\n' in text
    seen = set()
    for raw in text.split('\n'):
        l = raw.rstrip('\r')
        if not l.strip():
            info['blank'] += 1
            continue
        if l != l.strip():
            info['spaces'].append(l)
        n = l.strip()
        if n in seen:
            info['dups'].append(n)
            continue
        seen.add(n)
        order.append(n)
    return order, info


def read_manifest(d):
    folder = os.path.basename(d)
    mi = {'folder': folder, 'id': '', 'name': '', 'ver': '', 'author': '', 'supports': [], 'has_manifest': False, 'paks': 0,
          'plugins': [], 'dir': d}
    mf = _ci(d, 'mod.manifest')
    if mf:
        mi['has_manifest'] = True
        try:
            with open(mf, encoding='utf-8-sig', errors='replace') as fh:
                x = fh.read()
            for tag, key in (('modid', 'id'), ('name', 'name'), ('version', 'ver'), ('author', 'author')):
                m = re.search(r'(?is)<%s\b[^>]*>\s*(.*?)\s*</%s>' % (tag, tag), x)
                if m:
                    mi[key] = m.group(1).strip()
            mi['supports'] = [m.group(1) for m in re.finditer(r'(?is)<(?:kcd_version|game_version|version_id)\b[^>]*>\s*([^<]+?)\s*</', x)]
        except OSError:
            pass
    dd = _ci(d, 'Data')
    if dd:
        mi['paks'] = len([f for f in _ls(dd) if f.lower().endswith('.pak')])
    kp = _ci(_ci(d, 'KCSE'), 'Plugins')
    if kp:
        mi['plugins'] = [f for f in _ls(kp) if f.lower().endswith('.dll')]
    return mi


def ver_match(game_ver, pattern):
    """A manifest's supported version ('1.5.*', '1.*.*', '1.5.6') against the game version, like the game does."""
    return not pattern or fnmatch.fnmatchcase(game_ver, pattern.strip())


def overlap_kind(path):
    if re.search(r'(^|/)table__[^/]+\.xml$', path):
        return 'merge'          # the game patches tables entry by entry ("Table x is patched by ..."): not a conflict
    if path.endswith('.lua'):
        return 'lua'
    if re.search(r'\.(dds|png|tga|jpe?g)$', path):
        return 'tex'
    if re.search(r'\.(xml|cfg|json|txt|tbl)$', path):
        return 'data'
    return 'other'


class Pack(GamePack):
    id = 'kcd2'
    name = 'Kingdom Come: Deliverance II'
    short = 'KCD2'
    version = '2.0.0'
    status = 'beta'
    tied_to = 'mods in the game\'s Mods folder (Vortex or by hand), KCSE plugins'
    steam_appid = APPID
    process_names = ['KingdomCome.exe']
    extra_app_names = ('Vortex.exe',)
    keys = {'M': ('mods and load order (and the last save\'s mods)', 'mods'),
            'U': ('pak overlaps: the same file in two mods', 'overlaps'),
            'F': ('find a file inside the mods', 'findfile'),
            'C': ('console commands the mods add', 'ccommands'),
            'P': ('KCSE plugins and ASIs', 'plugins')}
    commands = {'overlaps': 'files that more than one mod provides (the later mod in mod_order.txt wins)',
                'ccommands': 'console commands the installed mods register (from their Lua)'}
    DEFAULT_SETTINGS = {
        'merge_patch': 'zzz_merge_patch',   # a hand-built merge mod that must load last ('' = none)
    }
    rules = RULES
    Analyzer = Kcd2Analyzer
    min_ingame_s = 900

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._pid = None
        self._t0 = None
        self._man = None
        self._man_t = 0
        self._modlog = None
        self._modlog_t = 0
        self._pak = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        root = o('game_dir') or self._find_root()
        mods = o('mods_dir') or (_ci(root, 'Mods') or os.path.join(root, 'Mods') if root else '')
        bin_dir, exe = '', ''
        b = _ci(root, 'Bin')
        for sd in _ls(b):
            e = _ci(os.path.join(b, sd), 'KingdomCome.exe')
            if e:
                bin_dir, exe = os.path.join(b, sd), e
                break
        saves = o('save_dir') or ''
        if not saves:
            sg = os.path.join(os.path.expanduser('~'), 'Saved Games')
            saves = _ci(sg, 'kingdomcome2') or os.path.join(sg, 'kingdomcome2')
        self.paths = {'game_dir': root or '', 'mods_dir': mods, 'bin_dir': bin_dir, 'exe': exe, 'save_dir': saves,
                      'staging': o('staging') or self._find_staging(root, mods)}
        return bool(root)

    @staticmethod
    def _is_root(d):
        if not d or not os.path.isdir(d):
            return False
        b = _ci(d, 'Bin')
        return any(_ci(os.path.join(b, sd), 'KingdomCome.exe') for sd in _ls(b)) if b else False

    def _find_root(self):
        d = P.find_steam_game(APPID, ('KingdomComeDeliverance2',))
        return d if self._is_root(d) else None

    @staticmethod
    def _find_staging(root, mods):
        d = os.path.join(P.documents_dir(), 'KCD2 Mods')
        if os.path.isdir(d):
            return d
        import json
        for j in (_ci(mods, 'vortex.deployment.kingdomcomedeliverance2-mod.json'),
                  _ci(root, 'vortex.deployment.kingdomcomedeliverance2-root.json')):
            try:
                with open(j, encoding='utf-8-sig') as fh:
                    sp = json.load(fh).get('stagingPath')
                if sp and os.path.isdir(sp):
                    return sp
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        return ''

    def p(self, key):
        if not self.paths:
            self.detect()
        return super().p(key)

    # ------------------------------------------------------------------ logs
    def _kcd_start(self):
        """When the current kcd.log was started (its 'Log Started at' line), or None."""
        kl = _ci(self.p('game_dir'), 'kcd.log')
        try:
            with open(kl, encoding='utf-8', errors='replace') as fh:
                for _ in range(12):
                    m = re.search(r'Log Started at (\d{4}-\d\d-\d\d)\s+(\d\d:\d\d:\d\d)', fh.readline())
                    if m:
                        return time.mktime(time.strptime('%s %s' % m.groups(), '%Y-%m-%d %H:%M:%S'))
        except (OSError, TypeError, ValueError):
            pass
        return None

    def logs(self):
        root = self.p('game_dir')
        if not root:
            return {}
        dirs = [(root, False), (_ci(_ci(root, 'KCSE'), 'logs'), False)]
        bd = self.p('bin_dir')
        if bd:
            dirs += [(bd, False), (_ci(bd, 'KCD2DS_Tools'), False)]
        md = self.p('mods_dir')
        if md and os.path.isdir(md):
            if self._modlog is None or time.time() - self._modlog_t > 20:
                self._modlog_t = time.time()
                found = []
                for n in _ls(md):
                    d = os.path.join(md, n)
                    if os.path.isdir(d):
                        found.append((d, n))
                        ld = _ci(d, 'logs')
                        if ld and os.path.isdir(ld):
                            found.append((ld, n))
                self._modlog = found
            dirs += [(d, n) for d, n in self._modlog]
        ref = self._kcd_start()
        out = {}
        for d, owner in dirs:
            for f in _ls(d):
                fl = f.lower()
                if not fl.endswith('.log'):
                    continue
                p = os.path.join(d, f)
                # logs a mod or plugin left from an earlier session: only follow them once this run writes them
                if fl not in PRIMARY and ref is not None:
                    try:
                        if os.path.getmtime(p) < ref - 300:
                            continue
                    except OSError:
                        continue
                src = self._src(f)
                if src in out and os.path.normcase(out[src]) != os.path.normcase(p):
                    src = '%s/%s' % ((owner or 'game').lower(), src)
                out.setdefault(src, p)
        return out

    @staticmethod
    def _src(name):
        n = os.path.basename(name).lower()
        return re.sub(r'\.(log|txt)$', '', n)

    def source_for(self, path):
        n = os.path.basename(path).lower()
        n = re.sub(r'^.*__', '', n)            # session copies are saved as "<source>__<file>"
        return self._src(n)

    # ------------------------------------------------------------------ the analyzer's view of the install
    def order(self):
        md = self.p('mods_dir')
        return read_order(_ci(md, 'mod_order.txt') or os.path.join(md or '', 'mod_order.txt'))

    def manifests(self, fresh=False):
        """{folder lower: manifest info} for every folder in Mods (cached for 30 s: a Vortex deploy changes it)."""
        if self._man is None or fresh or time.time() - self._man_t > 30:
            md = self.p('mods_dir')
            idx = {}
            for n in _ls(md):
                d = os.path.join(md, n)
                if os.path.isdir(d):
                    idx[n.lower()] = read_manifest(d)
            self._man, self._man_t = idx, time.time()
        return self._man

    def hint(self, k):
        man = self.manifests()
        mi = man.get(k.lower())
        if mi:
            if mi['folder'] != k:
                return 'A folder "%s" exists: mod_order.txt is case-sensitive, fix the spelling.' % mi['folder']
            if mi['id'] and mi['id'] != k:
                return 'The folder exists but its manifest modid is "%s".' % mi['id']
            return 'The folder exists; check that it holds a valid mod.manifest.'
        for mi in man.values():
            if mi['id'] and mi['id'].lower() == k.lower():
                return 'Folder "%s" has modid "%s".' % (mi['folder'], mi['id'])
        return 'No folder or manifest with that name is in Mods (a removed mod still listed, or a Vortex deploy pending).'

    def _whgame(self):
        bd = self.p('bin_dir')
        return _stamp(_ci(bd, 'WHGame.dll')) if bd else None

    def on_version(self, game_ver, ext_ver, build):
        """Live, once the log names the game version: was the game patched since the last run? Remembers this run's."""
        st = self.ctx.load_state()
        prev = st.get('kcd2_build') or {}
        now = {'ext': ext_ver, 'game': game_ver, 'build': build, 'whgame': self._whgame(),
               'seen': time.strftime('%Y-%m-%d %H:%M:%S')}
        out = []
        if prev.get('ext') and ext_ver and prev['ext'] != ext_ver:
            out.append('build %s -> %s' % (prev['ext'], ext_ver))
        a, b = prev.get('whgame'), now['whgame']
        if a and b and (a['size'] != b['size'] or a['time'] != b['time']):
            out.append('WHGame.dll changed (%s %s -> %s %s)' % (human_size(a['size']), a['time'], human_size(b['size']), b['time']))
        st['kcd2_build'] = now
        self.ctx.save_state(st)
        return ['; '.join(out)] if out else []

    def _plugins_on_disk(self):
        dlls = []
        for mi in self.manifests().values():
            dlls += [(mi['folder'], f) for f in mi['plugins']]
        kp = _ci(_ci(self.p('game_dir'), 'KCSE'), 'Plugins')
        dlls += [('(KCSE\\Plugins)', f) for f in _ls(kp) if f.lower().endswith('.dll')]
        bd = self.p('bin_dir')
        asi = [f for f in _ls(bd) if f.lower().endswith('.asi')]
        return dlls, asi

    def plugin_problems(self, found, asi_loaded, enabled):
        """At 'KCSE Ready': what is on disk vs what KCSE found and loaded."""
        if not self.p('game_dir'):
            return []
        dlls, asi = self._plugins_on_disk()
        fci = {x.lower() for x in found}
        aci = {x.lower() for x in asi_loaded}
        out = ['ASI on disk but not loaded by KCSE: ' + a for a in asi if a.lower() not in aci]
        out += ['plugin DLL on disk but KCSE did not list it: %s (%s)' % (f, m) for m, f in dlls if f.lower() not in fci]
        if enabled:
            for m, f in dlls:
                if m.startswith('(') or m in enabled:
                    continue
                if f.lower() in fci:
                    out.append('plugin %s sits in mod "%s", which the game did not enable, but KCSE loaded it anyway (KCSE scans '
                               'every mod folder)' % (f, m))
                else:
                    out.append('plugin %s sits in mod "%s", which is not enabled (KCSE scans every mod folder, so it may still '
                               'load)' % (f, m))
        return out

    def analyzer(self, known=None, ignore=None, expected=None):
        from loveless_console.core.history import History
        try:
            prev = [r.get('boot_s') for r in History(self.ctx.file('history.json')).runs()[-10:] if r.get('boot_s')]
        except Exception:
            prev = []
        self._man = None
        self._an = Kcd2Analyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, env=self,
                                since=self._t0 - 120 if self._t0 else None, prev_boots=prev)
        return self._an

    def mods_loaded(self, analyzer):
        if analyzer is None:
            return None
        return getattr(analyzer, 'mods_enabled_n', 0) or None

    def game_version(self, analyzer=None):
        an = analyzer or self._an
        if an is not None and getattr(an, 'game_ver', ''):
            return '%s (%s)' % (an.game_ver, an.ext_ver) if an.ext_ver else an.game_ver
        b = (self.ctx.load_state().get('kcd2_build') or {})
        if b.get('game'):
            return b['game']
        sm = P.steam_app_manifest(APPID)
        return ('Steam build %s' % sm['buildid']) if sm.get('buildid') else None

    # ------------------------------------------------------------------ the process
    def watch_process(self, proc, age_s, analyzer):
        if proc is None:
            self._pid = None
            return []
        if proc['pid'] != self._pid:
            self._pid = proc['pid']
            self._t0 = time.time() - (age_s or 0)
        if analyzer is not None and getattr(analyzer, 'since', None) is None and self._t0:
            analyzer.rebase(self._t0)
        return []

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        sv = _ci(self.p('save_dir'), 'saves')
        if not sv:
            return []
        # one folder per playthrough (saves\playline0\*.whs); auto- and quicksaves are skipped unless backup_autosaves is on
        return [NestedSaveSet('saves', sv, r'\.whs$', min_bytes=1024)]

    def dump_dirs(self):
        # BugSplat (the game's own crash reporter) writes "Kingdom Come Deliverance II ... .dmp" into %TEMP%
        return [P.crash_dump_dir(), P.temp_dir(), P.local_appdata('BugSplat')]

    def dump_filter(self, filename):
        f = filename.lower()
        return f.startswith(('kingdomcome', 'kingdom come', 'whgame'))

    dump_families = [
        ('KCD2-asi', lambda d: (d.get('module') or '').lower().endswith('.asi'), 'Crash inside an ASI mod',
         'The faulting code is in an .asi in the game\'s Bin folder: the first suspect. ASIs hook the exe, so a game patch '
         'breaks them.', 'Update it, or move it out of Bin and see if the crash stops.'),
        ('KCD2-engine', lambda d: (d.get('module') or '').lower() in ('kingdomcome.exe', 'whgame.dll'), 'Crash inside the game engine',
         'The engine itself failed: a mod fed it bad data, or a KCSE plugin / ASI patched its code wrongly. The same offset '
         'again means the same cause.', 'Look at the last mod Lua and the last log lines; after a game patch, update the KCSE '
         'plugins and ASIs first.'),
        ('KCD2-audio', lambda d: (d.get('module') or '').lower().startswith(('fmod', 'quatmosphere')), 'Crash in the audio engine',
         'FMOD (the game\'s audio engine) failed: a sound bank from a mod, or the audio device went away.',
         'Check sound mods; switch the audio device back if it changed.'),
    ]
    dump_notes = [(('kcse', 'luautils', 'ptfextender', 'horseroute', 'mcm', 'perkprog'), 'A KCSE plugin is on the crashing thread.'),
                  (('kcd2minimap', 'questnative', 'kcd2db', 'kcd2_'), 'An ASI mod is on the crashing thread.')]

    def snapshot_files(self):
        out = {}
        md = self.p('mods_dir')
        mo = _ci(md, 'mod_order.txt')
        if mo:
            out['mod_order.txt'] = mo
        uc = _ci(self.p('game_dir'), 'user.cfg')
        if uc:
            out['user.cfg'] = uc
        return out

    def fingerprint(self):
        if not self.p('game_dir'):
            return None
        order, _ = self.order()
        items = {}
        for mi in self.manifests(fresh=True).values():
            pk = 0
            dd = _ci(mi['dir'], 'Data')
            for f in _ls(dd):
                if f.lower().endswith('.pak'):
                    pk += _size(os.path.join(dd, f))
            items[mi['folder']] = ('%s %d pak|%s' % (mi['ver'], mi['paks'], human_size(pk))).strip()
        dlls, asi = self._plugins_on_disk()
        for m, f in dlls:
            items['plugin %s' % f] = m
        bd = self.p('bin_dir')
        for a in asi:
            items['ASI ' + a] = human_size(_size(os.path.join(bd, a)))
        files = {}
        for label, p in (('KingdomCome.exe', self.p('exe')), ('WHGame.dll', _ci(bd, 'WHGame.dll')),
                         ('user.cfg', _ci(self.p('game_dir'), 'user.cfg'))):
            s = _stamp(p)
            files[label] = '%s %s' % (human_size(s['size']), s['time']) if s else '(missing)'
        b = self.ctx.load_state().get('kcd2_build') or {}
        return {'game': 'KCD2 %s' % (b.get('ext') or b.get('game') or '?'), 'items': items, 'order': order, 'settings': {},
                'files': files}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F = []
        root = self.p('game_dir')
        if not root:
            F.append(Finding('error', 'Kingdom Come: Deliverance II not found', 'No Steam library has it (app %s).' % APPID,
                             'Set "game_dir" under "paths" in settings.json (the folder that has Bin and Mods).'))
            return preflight_result(F, {}, {'seconds': round(time.time() - t0, 1)})
        say('install')
        exe = self.p('exe')
        st = self.ctx.load_state()
        b = st.get('kcd2_build') or {}
        m = re.search(r'\d+(?:\.\d+)+', b.get('game') or '')
        gnum = m.group(0) if m else ''
        if exe and os.path.isfile(exe):
            F.append(Finding('info', 'KingdomCome.exe in %s%s' % (os.path.basename(os.path.dirname(exe)),
                                                               ('; last game version seen: %s (%s)' % (b['game'], b.get('ext') or '?'))
                                                               if b.get('game') else '; no game version recorded yet (one run with the console open records it)')))
        else:
            F.append(Finding('error', 'KingdomCome.exe not found under Bin', root, 'Verify the game files in Steam.'))
        a, w = b.get('whgame'), self._whgame()
        if a and w:
            if a['size'] != w['size'] or a['time'] != w['time']:
                F.append(Finding('warn', 'The game was patched since the last run (WHGame.dll changed)',
                                 '%s %s -> %s %s. KCSE plugins and ASIs hook the exe, so they break first.' % (
                                     human_size(a['size']), a['time'], human_size(w['size']), w['time']),
                                 'Look for updated versions of the plugins and ASIs before launching.'))
        sm = P.steam_app_manifest(APPID)
        if sm.get('AutoUpdateBehavior') not in (None, '1'):
            F.append(Finding('info', 'Steam may update the game by itself',
                             'A patch can disable mods whose manifest names game versions, and breaks plugins and ASIs.',
                             'Steam > the game > Properties > Updates: "Only update this game when I launch it".'))
        say('mod_order.txt')
        order, info = self.order()
        man = self.manifests(fresh=True)
        merge = (self.ctx.settings.get('merge_patch') or '').strip()
        if not info['exists']:
            F.append(Finding('error', 'mod_order.txt is missing: no mod will load', info['path'],
                             'Deploy from Vortex (it writes the file), or create it with one mod folder name per line.'))
        else:
            F.append(Finding('info', 'mod_order.txt: %d entries' % len(order)))
            if info['bom']:
                F.append(Finding('warn', 'mod_order.txt starts with a UTF-8 BOM', 'The first entry may not match its mod.',
                                 'Save it again as UTF-8 without BOM.'))
            if info['dups']:
                F.append(Finding('warn', 'Duplicate entries in mod_order.txt', items=info['dups']))
            if info['spaces']:
                F.append(Finding('warn', 'Entries with spaces before or after the name', items=['"%s"' % s for s in info['spaces']],
                                 fix='Remove the spaces: the game compares names exactly.'))
            if merge and merge in order:
                if order.index(merge) != len(order) - 1:
                    F.append(Finding('error', '%s is at position %d of %d: it must be last' % (merge, order.index(merge) + 1, len(order)),
                                     'It holds the merged versions of files several mods change; any mod after it replaces them again.',
                                     'Move it to the end of the load order (Vortex: a rule "load after" everything, then deploy).'))
        say('mods')
        by_folder = {mi['folder']: mi for mi in man.values()}
        by_id = {mi['id']: mi for mi in man.values() if mi['id']}
        missing = ['%s  %s' % (e, self.hint(e)) for e in order if e not in by_folder and e not in by_id]
        if missing:
            F.append(Finding('error', '%d mod_order.txt entr%s with no mod (the game logs "not found")' % (
                len(missing), 'y' if len(missing) == 1 else 'ies'), items=missing,
                fix='Fix the spelling (case matters), or remove the entry and deploy again.'))
        listed = set(order)
        on = lambda mi: mi['folder'] in listed or (mi['id'] and mi['id'] in listed)
        stray = sorted(mi['folder'] for mi in man.values() if not on(mi))
        if stray:
            F.append(Finding('warn', '%d mod folder(s) not in mod_order.txt, so they will not load' % len(stray), items=stray,
                             fix='Enable them in Vortex and deploy, or remove the folders.'))
        nm, bad_id, restricted, empty = [], [], [], 0
        for mi in sorted(man.values(), key=lambda x: x['folder'].lower()):
            if not mi['has_manifest']:
                nm.append(mi['folder'] + (' (listed in mod_order.txt)' if on(mi) else ''))
                continue
            if mi['id'] and not MODID_OK.match(mi['id']):
                bad_id.append('%s: modid "%s"' % (mi['folder'], mi['id']))
            if on(mi) and gnum and mi['supports'] and not any(ver_match(gnum, s) for s in mi['supports']):
                restricted.append('%s (%s %s) supports only %s' % (mi['folder'], mi['name'], mi['ver'], ', '.join(mi['supports'])))
            if on(mi) and not mi['paks'] and not mi['plugins']:
                empty += 1
        if nm:
            F.append(Finding('error' if any('listed' in x for x in nm) else 'warn', 'Mod folder(s) without mod.manifest', items=nm,
                             fix='Reinstall the mod; a folder without a manifest is not a mod to the game.'))
        if bad_id:
            F.append(Finding('warn', 'ModIds with characters other than lowercase letters and _', items=bad_id,
                             detail='The game logs "invalid ModId". Digits only warn; capitals stop the mod matching its entry.'))
        if restricted:
            F.append(Finding('error', 'Mods the game will disable: their manifest does not cover game %s' % gnum, items=restricted,
                             fix='Update the mod. Widening <supports> on a copy works for some mods, but test it first.'))
        if not (missing or nm or bad_id or restricted):
            F.append(Finding('info', 'All %d manifests read; every entry matches a mod%s' % (
                len(man), (' and supports game ' + gnum) if gnum else '')))
        if empty:
            F.append(Finding('info', '%d listed mod(s) have no Data\\*.pak and no plugin DLL (config or loose-file mods are fine)' % empty))
        stg = self.p('staging')
        so, _ = read_order(_ci(stg, 'mod_order.txt')) if stg else ([], {})
        if so and so != order:
            F.append(Finding('warn', 'Vortex\'s staging mod_order.txt differs from the deployed one (%d vs %d entries)' % (len(so), len(order)),
                             'The next Vortex deploy replaces the live file with the staging one.',
                             'Deploy from Vortex now, so what you play is what Vortex has.'))
        say('plugins')
        dlls, asi = self._plugins_on_disk()
        items = ['%s  (%s)%s' % (f, m, '' if m.startswith('(') or m in listed or (by_folder.get(m) or {}).get('id') in listed
                                 else '  NOT in mod_order.txt, but KCSE scans every mod folder') for m, f in dlls]
        items += ['%s  (Bin, ASI)' % a for a in asi]
        if items:
            F.append(Finding('info', '%d KCSE plugin(s), %d ASI(s): they hook the exe and break first after a patch' % (len(dlls), len(asi)),
                             items=items))
        if dlls and not _ci(root, 'KCSE'):
            F.append(Finding('warn', 'Plugins are installed but there is no KCSE folder (script extender missing?)',
                             fix='Install the KCD2 script extender (KCSE).'))
        say('settings, saves')
        uc = _ci(root, 'user.cfg')
        if uc:
            try:
                with open(uc, encoding='utf-8', errors='replace') as fh:
                    act = [l.strip() for l in fh if l.strip() and not l.strip().startswith(('--', '//', ';'))]
            except OSError:
                act = []
            F.append(Finding('info', 'user.cfg: %d active line(s)' % len(act), items=act[:20]))
        sv = _ci(self.p('save_dir'), 'saves')
        if sv:
            saves = NestedSaveSet('saves', sv, r'\.whs$').scan()
            if saves:
                newest = max(saves.items(), key=lambda kv: kv[1]['mtime'])
                F.append(Finding('info', '%d save(s); newest %s, %s, %s' % (
                    len(saves), newest[0], time.strftime('%Y-%m-%d %H:%M', time.localtime(newest[1]['mtime'])),
                    human_size(newest[1]['size']))))
                tiny = sorted(n for n, g in saves.items() if g['size'] < 1024)
                if tiny:
                    F.append(Finding('error', 'Save file(s) under 1 KB (empty or cut off)', items=tiny,
                                     fix='Do not load them. Copies are in the save-backups folder if the console was running.'))
        else:
            F.append(Finding('info', 'Save folder not found (Saved Games\\kingdomcome2)', fix='Set "save_dir" under "paths" in settings.json.'))
        from loveless_console.core.sysinfo import disk_free
        for label, p, need in (('game drive', root, 15), ('save drive', self.p('save_dir'), 5)):
            try:
                free = disk_free(p) if p and os.path.exists(p) else None
            except Exception:
                free = None
            if free is not None and free < need * 1024 ** 3:
                F.append(Finding('warn', 'Only %.1f GB free on the %s' % (free / 1024 ** 3, label),
                                 fix='Free some space: the shader cache and saves need room, and a full disk truncates saves.'))
        say('last log')
        kl = _ci(root, 'kcd.log')
        if kl:
            try:
                with open(kl, 'rb') as fh:
                    fh.seek(max(0, os.path.getsize(kl) - 200000))
                    tail = fh.read().decode('utf-8', 'replace')
                F.append(Finding('info', 'kcd.log from the last run %s: %s' % (
                    time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(kl))),
                    'ends with a normal Quit' if 'CSystem::Quit invoked' in tail else
                    'no Quit line at the end (a crash, a forced close, or a close that did not write it)')))
            except OSError:
                pass
        return preflight_result(F, {}, {'seconds': round(time.time() - t0, 1), 'mods': len(man), 'order': len(order)})

    # ------------------------------------------------------------------ paks: overlaps, find, console commands
    def load_list(self):
        """[(name, manifest, listed)] in load order: mod_order.txt first, then folders that are not listed (they don't load)."""
        man = self.manifests(fresh=True)
        by_id = {mi['id']: mi for mi in man.values() if mi['id']}
        out, seen = [], set()
        for e in self.order()[0]:
            mi = man.get(e.lower()) or by_id.get(e)
            if mi and mi['folder'] not in seen:
                seen.add(mi['folder'])
                out.append((e, mi, True))
        for mi in sorted(man.values(), key=lambda x: x['folder'].lower()):
            if mi['folder'] not in seen:
                out.append((mi['folder'], mi, False))
        return out

    def _paks(self, mi):
        dd = _ci(mi['dir'], 'Data')
        return [os.path.join(dd, f) for f in _ls(dd) if f.lower().endswith('.pak')]

    def pak_index(self, fresh=False):
        """{path inside the paks (lower case): [(order, mod, listed, pak, size)]} plus a one-line note."""
        if self._pak is not None and not fresh:
            return self._pak
        idx, bad, n_pak = {}, [], 0
        mods = self.load_list()
        for i, (name, mi, listed) in enumerate(mods):
            for p in self._paks(mi):
                n_pak += 1
                try:
                    with zipfile.ZipFile(p) as z:
                        for e in z.infolist():
                            if e.filename.endswith('/'):
                                continue
                            key = e.filename.replace('\\', '/').lower()
                            idx.setdefault(key, []).append((i, name, listed, os.path.basename(p), e.file_size))
                except (OSError, zipfile.BadZipFile, RuntimeError) as ex:
                    bad.append('%s (%s): %s' % (os.path.basename(p), name, ex))
        note = 'indexed %d pak(s) from %d mod folder(s): %s distinct file paths%s' % (
            n_pak, len(mods), format(len(idx), ','), ('; %d unreadable pak(s)' % len(bad)) if bad else '')
        self._pak = (idx, note, bad)
        return self._pak

    def overlaps(self):
        """-> (lines, groups). Only mods in mod_order.txt count: the others never load, so they cannot win or lose."""
        idx, note, bad = self.pak_index(fresh=True)
        groups = {}
        total = same = 0
        for path, vals in idx.items():
            vals = [v for v in vals if v[2]]
            mods = list(dict.fromkeys(v[1] for v in vals))
            if len(mods) < 2:
                continue
            total += 1
            ident = len({v[4] for v in vals}) == 1
            same += ident
            groups.setdefault(tuple(mods), []).append((path, overlap_kind(path), ident))
        out = [note] + ['unreadable: ' + b for b in bad[:5]]
        if not total:
            return out + ['No file is provided by more than one enabled mod.'], groups
        out.append('%s file path(s) in more than one mod; %s have the same size in every mod (probably identical, harmless).' % (
            format(total, ','), format(same, ',')))
        real = 0
        for mods, files in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            conf = [f for f in files if f[1] != 'merge' and not f[2]]
            mrg = [f for f in files if f[1] == 'merge']
            idn = [f for f in files if f[1] != 'merge' and f[2]]
            real += bool(conf)
            out.append('')
            out.append('%s     winner: %s' % ('  <  '.join(mods), mods[-1]))
            parts = []
            if conf:
                parts.append('%d real conflict(s)' % len(conf))
            if mrg:
                parts.append('%d table file(s) the game merges' % len(mrg))
            if idn:
                parts.append('%d same-size' % len(idn))
            out.append('  ' + ', '.join(parts))
            out += ['    %-6s%s' % (k, p) for p, k, _ in conf[:8]]
            if len(conf) > 8:
                out.append('    ... and %d more' % (len(conf) - 8))
        out.append('')
        out.append('"merge" = table__*.xml files the game combines entry by entry (fine). Every other file is replaced whole by '
                   'the later mod, so the earlier mod\'s copy of it is unused.')
        if not real:
            out.append('No real (different-content) conflicts.')
        return out, groups

    def find_files(self, pattern, limit=60):
        try:
            rx = re.compile(pattern, re.I)
        except re.error as e:
            return ['bad pattern: %s' % e]
        idx, note, _ = self.pak_index()
        out, n = [note], 0
        for path in sorted(idx):
            if not rx.search(path):
                continue
            n += 1
            if n > limit:
                continue
            vals = idx[path]
            out.append(path)
            out.append('    ' + '  <  '.join(v[1] + ('' if v[2] else ' [not in mod_order.txt]') for v in vals) +
                       ('    (the last one wins)' if len(vals) > 1 else ''))
        if not n:
            out.append('nothing matches')
        elif n > limit:
            out.append('... %d more matches (narrow the pattern)' % (n - limit))
        return out

    def console_commands(self):
        """Console commands mods register with System.AddCCommand in their Lua, and the mod .cfg files run at start-up."""
        out, total = [], 0
        for name, mi, listed in self.load_list():
            cmds = set()
            for p in self._paks(mi):
                try:
                    with zipfile.ZipFile(p) as z:
                        for e in z.infolist():
                            if not e.filename.lower().endswith('.lua') or not 0 < e.file_size <= 3 << 20:
                                continue
                            txt = z.read(e).decode('utf-8', 'replace')
                            for m in CMD_RX.finditer(txt):
                                h = re.sub(r'\$\d', '', (m.group(3) or '')).replace('\\n', ' ').strip()
                                cmds.add('%s%s    [%s]' % (m.group(1), (' - ' + h) if h else '', e.filename.split('/')[-1]))
                except (OSError, zipfile.BadZipFile, RuntimeError):
                    pass
            if cmds:
                total += len(cmds)
                out.append('')
                out.append(self._label(mi) + ('' if listed else '   [not in mod_order.txt: not loaded]'))
                out += ['  ' + c for c in sorted(cmds)[:40]]
                if len(cmds) > 40:
                    out.append('  ... and %d more' % (len(cmds) - 40))
        if not total:
            out.append('None found. Mods add commands with System.AddCCommand in Lua; commands inside KCSE plugins are not visible here.')
        else:
            out.insert(0, '%d command(s); type them in the ~ console (the game needs -devmode for it)' % total)
        cfgs = []
        for name, mi, listed in self.load_list():
            for f in _ls(mi['dir']):
                if f.lower().endswith('.cfg') and listed:
                    try:
                        with open(os.path.join(mi['dir'], f), encoding='utf-8', errors='replace') as fh:
                            n = sum(1 for l in fh if re.match(r'^\s*\w', l) and not l.strip().startswith(('--', '//')))
                    except OSError:
                        n = 0
                    cfgs.append('%s\\%s (%d line(s))' % (mi['folder'], f, n))
        if cfgs:
            out += ['', 'Mod .cfg files run at start-up (they set cvars or run console commands):'] + ['  ' + c for c in cfgs]
        return out

    @staticmethod
    def _label(mi):
        s = mi['folder']
        if mi['name'] and mi['name'].lower() != s.lower():
            s += ' (%s%s)' % (mi['name'], (' ' + mi['ver']) if mi['ver'] else '')
        elif mi['ver']:
            s += ' (%s)' % mi['ver']
        return s

    def cmd_overlaps(self):
        if not self.p('mods_dir'):
            return ['no Mods folder found']
        lines, _ = self.overlaps()
        rep = os.path.join(self.ctx.sub('reports'), 'overlaps-%s.txt' % time.strftime('%Y%m%d-%H%M%S'))
        try:
            with open(rep, 'w', encoding='utf-8') as fh:
                fh.write('\n'.join(lines) + '\n')
            lines.append('saved: ' + rep)
        except OSError:
            pass
        return lines

    def cmd_ccommands(self):
        return self.console_commands() if self.p('mods_dir') else ['no Mods folder found']

    # ------------------------------------------------------------------ post-mortem
    def _bugsplat(self, since):
        """BugSplat's own log (%TEMP%\\bugsplat_*.log) from this run: the crash address and whether the GPU dropped out."""
        best = None
        for f in _ls(P.temp_dir()):
            if f.lower().startswith('bugsplat') and f.lower().endswith('.log'):
                p = P.temp_dir(f)
                try:
                    t = os.path.getmtime(p)
                except OSError:
                    continue
                if t >= since and (best is None or t > best[0]):
                    best = (t, p)
        if not best:
            return None
        try:
            with open(best[1], encoding='utf-8', errors='replace') as fh:
                txt = fh.read(2 << 20)
        except OSError:
            return None
        r = {}
        for key, rx in (('mfa', r'(?m)MFA:\s*(\S+)'), ('removed', r'"Device Removed":"([^"]*)"'), ('gpu', r'"GPU Info":"([^"]*)"')):
            m = re.search(rx, txt)
            if m:
                r[key] = m.group(1)
        return r or None

    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        run = pm['run']
        verdict = run['verdict']
        if verdict != 'clean' and an.menu_at is None and an.log_start is not None:
            last = an.lua_init[-1] if an.lua_init else None
            out.append('It ended during the boot (%s).%s Boot failures come from a mod the game cannot read, a KCSE plugin or '
                       'ASI that does not match this game build, or a game patch; k checks the install, and the setup is '
                       'compared with the last good run.' % (an.labels.get(an.phase, an.phase),
                                                              (' The last mod to start its Lua was %s.' % an.mod_label(last)) if last else ''))
        if verdict != 'clean' and an.phase in ('loading', 'level', 'world') and an.loads:
            out.append('It ended while loading %s. If the same save fails again, M shows the mods it was made with against '
                       'the ones enabled now.' % an.loads[-1]['save'])
        if an.save_diff and verdict != 'clean':
            out.append('The save that was loaded was made with a different set of mods (M lists them): a removed mod whose '
                       'items or quests are in the save can crash the game at load or later.')
        if an.disabled:
            out.append('The game disabled %d mod(s) because their manifest does not cover this game version.' % len(an.disabled))
        if verdict != 'clean':
            bs = self._bugsplat((an.log_start or time.time() - 86400) - 60)
            if bs:
                t = 'BugSplat (the game\'s crash reporter) caught it'
                if bs.get('mfa'):
                    t += ' at %s' % bs['mfa']
                if (bs.get('removed') or '').lower() in ('true', 'yes', '1'):
                    t += ', and the graphics device had been removed: a driver reset or the card dropping out, not a mod'
                out.append(t + '.')
            if not pm.get('dumps') and an.err_n == 0 and (run.get('exit_code') not in (None, 0) or an.quit_code is None):
                out.append('If the game did not close normally: with no error in any log and no dump, content mods are '
                           'unlikely; look at the hardware, the driver, an overlay or a native plugin (h shows Windows events).')
        if pm.get('dumps'):
            out.append('KCSE plugins and ASIs are code, so a dump names them when one is on the crashing thread; .pak mods are '
                       'data and never appear in a dump.')
        if verdict != 'clean' and an.saves:
            out.append('Saves written this session are in the save-backups folder (o opens the data folder).')
        return out

    def info_lines(self):
        rows = [('Game folder', self.p('game_dir')), ('Mods', self.p('mods_dir')), ('Bin', self.p('bin_dir')),
                ('Saves', self.p('save_dir')), ('Vortex staging', self.p('staging'))]
        return ['%-14s %s' % (k, v or '-') for k, v in rows]

    def scrub_words(self):
        words = set()
        an = self._an
        if an is not None and getattr(an, 'steam_user', ''):
            words.add(an.steam_user)
        return tuple(sorted(w for w in words if len(w) >= 3))

    # ------------------------------------------------------------------ pack keys
    def _show(self, ui, sid):
        ui.show_section(ui.mon.an.section(sid) or {'title': sid, 'lines': ['nothing yet']})

    def action_mods(self, ui):
        self._show(ui, 'mods')
        an = ui.mon.an
        if an.enabled:
            return
        ui.head('mod_order.txt (the game has not loaded mods this session yet)')
        man = self.manifests()
        for i, e in enumerate(self.order()[0], 1):
            mi = man.get(e.lower())
            ui.out('  %3d  %s' % (i, self._label(mi) if mi else e + '   (no such folder)'))

    def action_overlaps(self, ui):
        ui.head('Pak overlaps: the same file in more than one mod (the later mod in mod_order.txt wins)')
        ui.out('  reading the paks...')
        for l in self.cmd_overlaps():
            ui.out('  ' + l)

    def action_findfile(self, ui):
        pat = ui.keys.line('  file name or pattern (regex) to find inside the mods: ').strip()
        if not pat:
            return
        ui.head('Files matching "%s"' % pat)
        for l in self.find_files(pat):
            ui.out('  ' + l)

    def action_ccommands(self, ui):
        ui.head('Console commands the installed mods register')
        for l in self.console_commands():
            ui.out('  ' + l)

    def action_plugins(self, ui):
        self._show(ui, 'kcse')
        dlls, asi = self._plugins_on_disk()
        ui.head('On disk: %d KCSE plugin(s), %d ASI(s)' % (len(dlls), len(asi)))
        for m, f in dlls:
            ui.out('  %-34s %s' % (f, m))
        for a in asi:
            ui.out('  %-34s Bin (ASI)' % a)
