"""The X-Ray engine log (appdata\\logs\\xray_<user>.log) on top of the core analyzer.

Adds what is special about this engine: header facts (engine build, CPU, GPU, VRAM, command line), the
FATAL ERROR block, Lua stack tracebacks attached to the error they belong to, script load timings, the
"!" prefix the engine puts on its own warnings, and mod attribution through MO2's virtual file system.
"""
import re

from loveless_console.core.analyzer import Analyzer, SKIP, NUM_RE, PROBLEM_RE
from loveless_console.core.rules import Rule, fill

LINE_RE = re.compile(r'^(?:([!~*#@/\-])\s)?(?:\[(\d\d):(\d\d):(\d\d)\.(\d{3})\]\s?)?(.*)$')
SCRIPT_PATH_RE = re.compile(r'([A-Za-z0-9_\-\.]+)\.script', re.I)
FRAME_RE = re.compile(r'([^\\/\s]+)\.script \(line: (\d+)\) in function (.*)$')
# scripts that only route calls; the culprit is the first frame that is not one of these
PLUMBING = {'_g', 'axr_main', 'dxml_core', 'xr_logic', 'bind_restrictor', 'class', 'callbacks', 'xr_motivator',
            'bind_stalker', 'bind_stalker_ext', 'xr_conditions', 'xr_effects', 'utils_data', 'ui_mcm', 'xr_s'}
SAVE_LOADED_RE = re.compile(r"Game (.+?) is successfully loaded from file '([^']+)' \(([\d.]+)s\)")
HEADER_RES = [
    ('engine', re.compile(r'Modded Exes (?:(.+?) )?version ([\w.\-]+)'), lambda m: ('%s %s' % (m.group(1), m.group(2))) if m.group(1) else m.group(2)),
    ('engine_version', re.compile(r'Modded Exes (?:.+? )?version ([\w.\-]+)'), lambda m: m.group(1)),
    ('xrcore', re.compile(r"'xrCore' build (\d+), (.+)$"), lambda m: 'build %s (%s)' % (m.group(1), m.group(2))),
    ('monolith', re.compile(r'^X-Ray Monolith (v[\d.]+)'), lambda m: m.group(1)),
    ('game_started', re.compile(r'^Game started: (\S+ \S+)'), lambda m: m.group(1)),
    ('cpu', re.compile(r'Detected CPU: (.+?)\s{2,}'), lambda m: m.group(1).strip()),
    ('cpu_threads', re.compile(r'CPU cores/threads: (\S+)'), lambda m: m.group(1)),
    ('gpu', re.compile(r'GPU \[vendor:[0-9A-F]+\]-\[device:[0-9A-F]+\]: (.+)$', re.I), lambda m: m.group(1).strip()),
    ('vram_mb', re.compile(r'Texture memory: (\d+) M'), lambda m: int(m.group(1))),
    ('fs_files', re.compile(r'^FS: (\d+) files cached (\d+) archives'), lambda m: '%s files, %s archives' % (m.group(1), m.group(2))),
    ('fs_init_s', re.compile(r'^Init FileSystem ([\d.]+) sec'), lambda m: float(m.group(1))),
    ('cmdline', re.compile(r'^(?:command line )?"([^"]*anomaly\w*\.exe)"\s*(.*)$', re.I), lambda m: m.group(2).strip()),
    ('exe', re.compile(r'^(?:command line )?"([^"]*anomaly\w*\.exe)"', re.I), lambda m: m.group(1).split('\\')[-1]),
    ('renderer', re.compile(r'Loading DLL: (xrRender_\w+)\.dll'), lambda m: m.group(1)),
]
ORDER = ['engine', 'filesystem', 'render', 'mainloop', 'menu', 'loading', 'ingame', 'quitting', 'closed', 'crashed']
OTHER = Rule('other', r'^(.{0,110})', 'warn', 'other', '{0}')


class Resolver:
    """How the analyzer names mods. The pre-flight swaps in a real one (checks.VfsResolver) once MO2 is read."""
    real = False

    def script_mod(self, script):
        return None

    def file_mod(self, rel):
        return None

    def section_mod(self, section):
        return None

    def mcm_mod(self, prefix):
        return None

    def find_anywhere(self, rel):
        """-> list of (mod, enabled) that contain rel, including disabled mods."""
        return []


class XRayAnalyzer(Analyzer):
    PHASES = [('engine', 'Engine start'), ('filesystem', 'File system ready'), ('render', 'Render device'),
              ('mainloop', 'Main loop / scripts'), ('menu', 'Main menu'), ('loading', 'Loading save'), ('ingame', 'In game'),
              ('quitting', 'Quitting'), ('closed', 'Closed cleanly'), ('crashed', 'CRASHED')]
    MARKERS = [
        (r'^Init FileSystem ([\d.]+) sec', 'filesystem', None),
        (r'^Starting RENDER device', 'render', None),
        (r'\[x-ray\]: Starting Main Loop|^Starting engine\.\.\.', 'mainloop', None),
        (r'^intro_start intro_logo|^intro_delete ::update_logo_intro', 'menu', None),
        (r'^CLevel::CLevel\(\)|^Loading objects\.\.\.$', 'loading', None),
        (r'^intro_start game_loaded', 'ingame', None),
        (r'^quit$|^Disconnect$|^Destroying level', 'quitting', None),
    ]
    # Older engines print InternalCloseLog; Modded Exes 2026.11.15+ ends with the Discord thread shutdown instead.
    # (refCount:* device teardown lines also appear after a FATAL, so they are not proof of a clean exit.)
    CLEAN_EXIT = r'InternalCloseLog called|\[Discord\] pApp destroyed'
    FATAL_FROM_RULES = False          # only the FATAL ERROR block ends a session; fatal-looking lines elsewhere are reported
    WALLCLOCK = False                 # the engine stamps its own lines; header lines have no time
    MAX_SHOWN = 1                     # each kind of problem is shown once live; the count keeps going
    resolver = None

    def __init__(self, rules, known=None, ignore=None, expected=None, resolver=None):
        self.resolver = resolver or Resolver()
        super().__init__(rules, known, ignore, expected)
        self.markers = [(re.compile(rx), ph, src) for rx, ph, src in self.MARKERS]   # case-sensitive, as the engine writes them

    def reset(self):
        super().reset()
        self.phase = 'engine'
        self.phase_log = [('engine', None, self.phase_log[0][2])]
        self.day_offset = 0
        self._pfx = None
        self._fatal_mode = None
        self._lua_kind = None
        self._tb = None
        self._pending_tb = None
        self.saves_loaded = []
        self.script_times = {}
        self._last_script = None
        self.scripts_loaded = 0
        self.failed_scripts = []

    # ------------------------------------------------------------------ hooks
    def split(self, source, line):
        m = LINE_RE.match(line.rstrip('\r\n'))
        pfx, hh, mi, ss, ms, msg = m.groups()
        self._pfx = pfx
        self._raw_tab = line.startswith('\t')
        self._has_ts = hh is not None
        if hh is None:
            return None, '', msg.strip()
        sec = int(hh) * 3600 + int(mi) * 60 + int(ss) + int(ms) / 1000.0
        # crossed midnight: the clock jumped back by more than half a day (23:59 -> 00:01). A line only an hour or two
        # older is out of order, not a new day (2026-11-21: one such line made an 85-minute run 25.8 hours long).
        if self.last_sec is not None and sec + self.day_offset < self.last_sec - 43200:
            self.day_offset += 86400
        return sec + self.day_offset, '%s:%s:%s' % (hh, mi, ss), msg.strip()

    def set_phase(self, ph, sec):
        if ph == self.phase:
            return None
        if ph not in ORDER or self.phase not in ORDER:
            return super().set_phase(ph, sec)
        if self.phase == 'crashed':
            return None
        # loading another save from in game goes back to "loading"; everything else only moves forward
        if ph == 'loading' and self.phase in ('ingame', 'menu', 'mainloop'):
            pass
        elif ph == 'menu' and self.phase == 'ingame':
            return None
        elif ph != 'crashed' and ORDER.index(ph) < ORDER.index(self.phase):
            return None
        return super().set_phase(ph, sec)

    def on_line(self, source, line, body, sec, ts=None):
        out = []
        # ---- FATAL ERROR block
        if body == 'FATAL ERROR':
            self._fatal = {'n': self.lines, 'ts': ts, 'fields': {}, 'stack': [], 'phase': self.phase}
            self._fatal_mode = 'fields'
            return SKIP, out
        if self._fatal_mode == 'fields':
            fm = re.match(r'^\[error\](\w+)\s*:\s*(.*)$', body)
            if fm:
                self._fatal['fields'][fm.group(1).lower()] = fm.group(2).strip()
                return SKIP, out
            if body.startswith('stack trace'):
                self._fatal_mode = 'stack'
                return SKIP, self._fatal_event(ts, sec, source)
            if not body:
                return SKIP, out
            self._fatal_mode = None           # block ended without a stack trace line
            out += self._fatal_event(ts, sec, source)
        elif self._fatal_mode == 'stack':
            if body and not body.startswith(('refCount', 'SymInit', 'OS-Version', 'DeviceREF', '[Discord]')):
                if len(self.fatal['stack']) < 60:
                    self.fatal['stack'].append(body)
            return SKIP, out
        # ---- Lua tracebacks (tab-indented frames)
        if self._tb is not None:
            if self._raw_tab or (not body and self._has_ts and not self._pfx):
                fr = FRAME_RE.search(body)
                if fr:
                    self._tb['frames'].append((fr.group(1), int(fr.group(2)), fr.group(3)))
                elif body:
                    self._tb['frames'].append((None, 0, body))
                return SKIP, out
            if re.match(r'^-{20,}$', body):
                self._close_tb(sec)
                return SKIP, out
            self._close_tb(sec)
        if body == 'STACK TRACEBACK:':
            self._tb = {'frames': [], 'sec': sec}
            return SKIP, out
        if re.match(r'^-{20,}$', body):
            return SKIP, out
        # ---- header facts
        if self.lines < 400 or 'GPU' in body or 'Texture memory' in body or 'anomaly' in body.lower()[:40]:
            for key, rx, fn in HEADER_RES:
                if key not in self.header:
                    hm = rx.search(body)
                    if hm:
                        self.header[key] = fn(hm)
        sm = SAVE_LOADED_RE.search(body)
        if sm:
            self.saves_loaded.append({'name': sm.group(1), 'file': sm.group(2).split('\\')[-1], 'seconds': float(sm.group(3)), 'ts': ts})
        # ---- script load timing
        lm = re.match(r'^loading script (\S+?)\.script', body)
        if lm:
            ls = self._last_script
            if ls and sec is not None and ls[1] is not None and ls[2] == self.phase:
                d = (sec - ls[1]) * 1000
                if d < 30000:
                    self.script_times[ls[0]] = max(d, self.script_times.get(ls[0], 0))
            self._last_script = (lm.group(1), sec, self.phase)
            self.scripts_loaded += 1
            return SKIP, out
        if not body:
            return SKIP, out
        if body.startswith('[LUA] SCRIPT '):
            self._lua_kind = 'syntax' if 'SYNTAX' in body else 'runtime'
        vm = re.match(r'^Valid arguments: (.*)', body)
        if vm:
            g = self.last_group
            if g is not None and g.rule == 'cvar.range' and vm.group(1) not in ' '.join(g.refs):
                g.refs.append('valid: ' + vm.group(1))
            return SKIP, out
        fm = re.search(r'Failed to load script (\S+)', body)
        if fm:
            name = fm.group(1)
            self.failed_scripts.append(name)
            g = self.last_group
            if g is not None and g.script and g.script.lower() == name.lower() and g.rule == 'lua.syntax':
                if not any(r.startswith('the whole script failed') for r in g.refs):
                    g.refs.append('the whole script failed to load, so every feature in %s.script is off' % name)
                return SKIP, out
        return out

    def unmatched(self, source, body, sec, ts):
        if self._pfx != '!':
            return []
        k = NUM_RE.sub('#', body)[:160]
        self.unclassified[k] = self.unclassified.get(k, 0) + 1
        return self.problem(OTHER, OTHER.re.search(body), body, ts, sec, source,
                            level='warn' if PROBLEM_RE.search(body) or 'nil value' in body or 'attempt to' in body else 'info')

    def attribute(self, g, m, body):
        if g.rule == 'lua.syntax' and self._lua_kind:
            g.title = ('Lua syntax error in ' if self._lua_kind == 'syntax' else 'Lua runtime error in ') + g.title.split(' in ', 1)[-1]
            self._lua_kind = None
        self._attribute(g, m)

    def after_group(self, g, is_new):
        if self._pending_tb is not None and not g.trace:
            tb = self._pending_tb
            if not is_new or g.sec is None or tb['sec'] is None or abs(g.sec - tb['sec']) < 0.05:
                self._attach_tb(g, tb)
            self._pending_tb = None

    def reattribute(self):
        for g in self.groups.values():
            if g.mod or g.rule == 'other':
                continue
            rule = self.rules.by_id.get(g.rule)
            m = rule.re.search(g.msg) if rule else None
            self._attribute(g, m)

    # ------------------------------------------------------------------ internals
    def _close_tb(self, sec):
        tb, self._tb = self._tb, None
        if not tb or not tb['frames']:
            return
        tb['culprit'] = next(((s, l, f) for s, l, f in tb['frames'] if s and s.lower() not in PLUMBING), None)
        g = self.last_group
        if g is not None and not g.trace and g.sec is not None and sec is not None and abs(g.sec - sec) < 0.05:
            self._attach_tb(g, tb)
        else:
            self._pending_tb = tb

    def _attach_tb(self, g, tb):
        g.trace = [('%s.script:%d %s' % (s, l, f)) if s else f for s, l, f in tb['frames']][:12]
        c = tb.get('culprit')
        if c and not g.script:
            g.script = c[0]
            if g.rule in ('lua.cb_missing', 'lua.cb_nil') and g.title.startswith('Script '):
                g.title = c[0] + '.script' + g.title[len('Script'):]
            mod = self.resolver.script_mod(c[0])
            if mod and not g.mod:
                g.mod = mod
            g.refs.append('called from %s.script line %d%s' % (c[0], c[1], (' (' + mod + ')') if mod else ''))

    def _fatal_event(self, ts, sec, source):
        f = self._fatal['fields']
        text = f.get('arguments') or f.get('description') or f.get('expression') or 'fatal error'
        rule, m = self.rules.classify(text, source)
        if rule is None or rule.level != 'fatal':
            rule = self.rules.by_id['fatal.assert']
            m = rule.re.search('[error]Expression : ' + text)
        evs = self.problem(rule, m, text, ts or self._fatal['ts'], sec, source, level='fatal')
        g = evs[0][1] if evs else self.last_group
        if g is not None:
            g.refs.append('engine: %s (%s:%s)' % (f.get('function', '?'), (f.get('file') or '?').split('\\')[-1], f.get('line', '?')))
        evs += self.crash(g, text, sec, fields=f, stack=self._fatal['stack'], n=self._fatal['n'], ts=self._fatal['ts'])
        return evs

    def _attribute(self, g, m):
        """Name the mod responsible and add cross-references."""
        r, rid = self.resolver, g.rule
        if rid == 'lua.syntax' and m is not None:
            g.script = m.group(1).rsplit('.', 1)[0]
        elif rid == 'lua.load_failed' and m is not None:
            g.script = m.group(1)
        if not getattr(r, 'real', False):
            return
        if g.script:
            g.mod = r.script_mod(g.script)
            if g.script in (self.expected.get('scripts') or ()):
                g.expected = 'pre-flight flagged %s.script' % g.script
        if rid == 'fatal.model' and m is not None:
            rel = 'meshes\\' + m.group(1).replace('/', '\\').lower()
            if not rel.endswith('.ogf'):
                rel += '.ogf'
            where = r.find_anywhere('gamedata\\' + rel)
            if where:
                dis = [mod for mod, en in where if not en]
                if dis:
                    g.refs.append('this file exists only in DISABLED mod(s): ' + ', '.join(dis[:4]))
                    g.fix = ('Copy %s from "%s" into a small [NoDelete] mod (keep the source mod disabled). ' % (rel, dis[0])) + (g.fix or '')
            else:
                g.refs.append('no mod in your MO2 folder contains %s' % rel)
            key = m.group(1).replace('/', '\\').lower()
            key = key[:-4] if key.endswith('.ogf') else key
            exp = self.expected.get('models') or {}
            if key in exp:
                g.expected = 'pre-flight listed this missing model (used by %s)' % exp[key]
        elif rid == 'fatal.shader' and m is not None:
            f = m.group(1)
            mod = r.file_mod('gamedata\\shaders\\r3\\' + f) or r.file_mod('gamedata\\shaders\\r4\\' + f)
            if mod:
                g.mod = mod
                g.refs.append('%s comes from %s' % (f, mod))
            inc = re.search(r"failed to open source file: '([^']+)'", g.msg)
            if inc:
                where = r.find_anywhere('gamedata\\shaders\\r3\\' + inc.group(1).lower())
                g.refs.append(('%s exists in: %s' % (inc.group(1), ', '.join('%s%s' % (mod, '' if en else ' (disabled)') for mod, en in where[:4])))
                              if where else '%s is in no mod: the including file is from a newer/other shader pack' % inc.group(1))
        elif rid == 'mcm.badpath' and m is not None:
            g.mod = r.mcm_mod(m.group(1)) or g.mod
        elif rid == 'dltx.override_missing' and m is not None and m.group(3):
            base = m.group(2).replace('/', '\\').lower()
            i = base.find('gamedata\\')
            d = base[i:].rsplit('\\', 1)[0] if i >= 0 else 'gamedata\\configs'
            g.mod = r.file_mod(d + '\\' + m.group(3).lower())
            if g.mod:
                g.refs.append('%s is in %s' % (m.group(3), g.mod))
        elif rid == 'dltx.missing_parent' and m is not None:
            g.mod = r.section_mod(m.group(1))
            pm = r.section_mod(m.group(2))
            g.refs.append('[%s] from %s; [%s] %s' % (m.group(1), g.mod or '?', m.group(2),
                                                    ('from ' + pm) if pm else 'is not in any config the console read'))
        elif rid == 'treasure.no_tier':
            # the tier comes from grok_items_tier.ltx, not from the item's own file: no item mod causes this line
            tm = r.file_mod('gamedata\\configs\\items\\settings\\grok_items_tier.ltx')
            if tm:
                g.refs.append('the tier table (grok_items_tier.ltx) in use is from %s' % tm)
        elif rid == 'npc.loadout' and m is not None:
            look = getattr(r, 'section_origin', None) or r.section_mod
            mod = look(m.group(1))                   # the mod whose file defines the item / loadout section
            if mod and mod != '<base game>':
                g.mod = mod
                g.refs.append('[%s] is defined in the winning copy of a file from %s' % (m.group(1), mod))
        elif rid == 'lua.not_loaded' and m is not None and '.' in m.group(1):
            g.script = m.group(1).split('.', 1)[0]
            g.mod = r.script_mod(g.script)
        elif rid in ('lua.cb_missing', 'lua.cb_nil') and m is not None and hasattr(r, 'callback_scripts'):
            # no traceback: the scripts that register this callback; one script names its mod, several are listed
            hits = r.callback_scripts(m.group(1))
            if len(hits) == 1:
                g.script, g.mod = hits[0]
                if g.title.startswith('Script '):
                    g.title = g.script + '.script' + g.title[len('Script'):]
                g.refs.append('%s.script is the only script that registers %s' % (g.script, m.group(1)))
            elif 1 < len(hits) <= 6:
                g.refs.append('registered by: ' + ', '.join('%s.script (%s)' % (s, md or 'base game') for s, md in hits))
            elif hits:
                g.refs.append('%d scripts register %s' % (len(hits), m.group(1)))
        elif rid in ('fatal.section', 'fatal.ltxkey') and m is not None:
            sec = m.group(2) if rid == 'fatal.ltxkey' else (m.group(1) or m.group(2))
            if sec:
                mod = r.section_mod(sec)
                g.refs.append('[%s] %s' % (sec, ('last edited by ' + mod) if mod else 'is not in any config the console read'))
        if not g.mod:
            pm = SCRIPT_PATH_RE.search(g.msg or '')
            if pm:
                g.mod = r.script_mod(pm.group(1))

    # ------------------------------------------------------------------ results
    def finish(self):
        if self._tb is not None:
            self._close_tb(self.last_sec)
        if self._fatal_mode == 'fields' and self.fatal is None:
            self._fatal_event(self._fatal['ts'], self.last_sec, 'log')
        self._fatal_mode = None

    def slow_scripts(self, n=10):
        return sorted(self.script_times.items(), key=lambda kv: -kv[1])[:n]

    def summary(self):
        s = super().summary()
        s.update({'saves_loaded': self.saves_loaded, 'scripts_loaded': self.scripts_loaded,
                  'failed_scripts': self.failed_scripts, 'slow_scripts': self.slow_scripts(15)})
        return s
