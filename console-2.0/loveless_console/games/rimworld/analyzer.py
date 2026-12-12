r"""RimWorld Player.log analysis (1.6 Unity logs and 1.7 Waylith logs).

RimWorld 1.7 (Waylith engine, .NET 10) writes Logs\Player.log with a '=== Waylith log ===' header and one
'yyyy-MM-dd HH:mm:ss.fff  LEVEL [Source] message' line per entry, every entry followed by indented stack lines (INFO
included): the level and the time come from the line. Load Them Last (Progression pack) asks for a restart once
('[Restart] Restart requested'); 'Log closed.' ends a clean run.

Player.log has no timestamps: live, a line gets the time it was read. Entries are a header line plus detail lines (stack
trace, file, folders); they are joined before they are matched. The mod behind an error is found from a [Mod] prefix, a
Workshop path, the code namespaces of the active mods' DLLs (mapped by the pre-flight), the patches Harmony lists on a
stack frame, or a [Ref] id seen earlier.

Phases: engine start, vanilla load (mod assemblies and XML), Prepatcher reload, main menu (the pack tells: the Loading
Progress mod writes its timing file then), playing (a save was written), and the clean shutdown (Unity's memory statistics).
"""
import os, re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur
from .rules import SPECIAL, LATE, INTERNAL, OTHER

CONT = re.compile(r'^(\s+at |\s*\(wrapper |\s+--- End of|Rethrow as |\(Filename:|UnityEngine\.(StackTraceUtility|Debug|Logger|DebugLogHandler)|'
                  r'Verse\.Log:|[A-Za-z_][\w.`<>+]*:[\w<>`.|]+ ?\(|\[Ref [0-9A-Fa-f]+\]|file: |\s+- [A-Za-z]:\\|[A-Za-z]:\\[^:]*$|'
                  r'absFilePath:|Exception: |Parameter name:|\s+\[ALLOC|\s+(Peak|Overflow|Large|Used|Requested|Failed)|\s+\d+B: |\s{2,}\S)')
PREPATCH_CONT = re.compile(r'^(Could not (load|resolve)|System\.[\w.]*Exception)')
ERR_WORD = re.compile(r"(exception|error|could not|couldn't|failed|cannot|invalid|missing)", re.I)
WARN_WORD = re.compile(r'(warning|\bwarn\b|deprecated|obsolete)', re.I)
FRAME = re.compile(r'(?:^\s*at\s+|^\s*\(wrapper[^)]*\)\s+|^)([A-Za-z_][\w`]*(?:\.[A-Za-z_<>][\w`<>]*)+)[:.]([\w<>`|]+)\s*\(')
TYPE = re.compile(r'\b([A-Z]\w*(?:\.[A-Z_]\w*){1,6})\b')
WS_PATH = re.compile(r'294100[\\/](\d{6,12})')
SKIP_NS = re.compile(r'^(System|Verse|RimWorld|UnityEngine|Unity|Mono|HarmonyLib|MonoMod|Steamworks|LudeonTK|Prepatcher|DMD|'
                     r'RimWorldLoadingOptimizer|ChrisBridges|ilyvion\.LoadingProgress)\b')
PATCH = re.compile(r'^\s+- (PREFIX|POSTFIX|TRANSPILER|FINALIZER) ([^:]+): .*? ([A-Za-z_][\w.]*)[:.][\w<>`]+\(')
REF = re.compile(r'^\[Ref ([0-9A-Fa-f]+)\]( Duplicate)?')
BRACKET = re.compile(r'^\[([^\]]{2,60})\]')
INNER = re.compile(r'((?:Missing\w+|TypeLoad|NullReference|InvalidCast|Argument\w*|IndexOutOfRange|KeyNotFound|InvalidOperation)Exception)'
                   r'(?::\s*(.{0,140}))?')
PREPATCH_TYPE = re.compile(r"(?:type of field '|Could not load type ')([\w.+]+)")
GFX = re.compile(r'^\s*(Renderer|VRAM|Driver):\s*(.+)$')
PREPATCH_NET = re.compile(r"assembly '(System\.[\w.]+), Version=(\d+)")
WL = re.compile(r'^\d{4}-\d\d-\d\d (\d\d:\d\d:\d\d)\.\d+\s+(TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\s+(?:\[([^\]]*)\]\s?)?(.*)$')
WL_LEVEL = {'TRACE': 'info', 'DEBUG': 'info', 'INFO': 'info', 'WARN': 'warn', 'ERROR': 'error', 'FATAL': 'error'}
# engine subsystems whose INFO/WARN lines are routine (Vulkan start-up, GPU choice, the shutdown allocation report)
WL_NOISE = {'NativeAllocationRuntime', 'Vulkan', 'VulkanStartup', 'GraphicsDevice', 'TextureResidency', 'GpuCrashDiagnostics',
            'UnityStubs', 'UnityDebug'}
WL_GPU = re.compile(r"^Selected GPU '([^']+)'.*?driver \S+ '[^']*' '([^']+)'")
HARMONY_OLD = re.compile(r"Could not load type 'HarmonyLib\.[\w.]+' from assembly '0Harmony, Version=([0-2]\.[\d.]+)")
XMLEXT_WRAP = re.compile(r'^\[(.{2,80}) - Start of stack trace\]\s*$')
# where a 1.7 message stops and its detail starts (a message may wrap: an XPath with line breaks in it)
WL_MSG_END = re.compile(r'^\s*(at |--->|\[Ref [0-9A-Fa-f]+\]|\[End of stack trace\]|Source file:|file: |--- End of|Exception: )|^\s*$')


class Entry:
    __slots__ = ('head', 'lines', 'at', 'sec', 'ts', 'lvl', 'src')

    def __init__(self, head, sec, ts, lvl=None, src=''):
        self.head, self.lines, self.at, self.sec, self.ts = head, [], time.time(), sec, ts
        self.lvl, self.src = lvl, src


class RwAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('engine', 'Engine start'), ('vanilla', "Vanilla load (mods' assemblies and XML)"),
              ('prepatch', 'Prepatcher reload'), ('menu', 'Main menu'), ('ingame', 'Playing'),
              ('aborted', 'Aborted by Prepatcher'), ('restart', 'Restarting (Load Them Last / a mod asked for it)'),
              ('closed', 'Shut down (clean)')]
    FATAL_FROM_RULES = True
    MAX_SHOWN = 2

    def __init__(self, rules, known=None, ignore=None, expected=None, env=None, prev_loads=()):
        self.env = env                       # the pack: nsmap() / names() from the last pre-flight
        self.prev_loads = [x for x in prev_loads if x]
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.pend = None
        self.in_memstats = False
        self.game_ver = self.unity = self.gpu = self.vram = self.driver = self.args = ''
        self.vanilla_s = None
        self.prepatch_ms = None
        self.prepatch_fatal = None
        self.engine_crash = ''
        self.no_content = []
        self.ref_owner = {}
        self.menu_at = None
        self.load_s = None
        self.load_src = ''
        self.shutdown = False
        self.saves = {}
        self.stall_told = 0
        self.noise = {}
        self._ns = self._names = None
        self.waylith = False
        self.runtime = ''
        self.restart = False
        self.harmony_old = ''

    # ------------------------------------------------------------------ the mod behind a line
    def _maps(self):
        if self._ns is None:
            self._ns = (self.env.nsmap() if self.env else None) or {}
            self._names = (self.env.names() if self.env else None) or {}
        return self._ns, self._names

    def reattribute(self):
        """The pre-flight finished: name the mods behind the errors seen so far."""
        self._ns = self._names = None
        ns, _ = self._maps()
        for g in self.groups.values():
            if g.mod or not g.trace:
                continue
            o = self.owner(g.msg or '', g.trace)
            if o:
                g.mod = o

    def ns_owner(self, type_name):
        """The longest namespace prefix of a type name that belongs to exactly one mod."""
        ns, _ = self._maps()
        parts = type_name.split('.')
        for i in range(len(parts) - 1, 0, -1):
            o = ns.get('.'.join(parts[:i]))
            if o:
                return o
        return ''

    def ws_owner(self, text):
        m = WS_PATH.search(text or '')
        if m:
            return self._maps()[1].get(m.group(1), '')
        return ''

    def owner(self, head, lines):
        o = self._owner(head, lines)
        for l in lines or ():
            r = REF.match(l)
            if r:
                if r.group(2):
                    if not o and r.group(1) in self.ref_owner:
                        return self.ref_owner[r.group(1)]
                elif o:
                    self.ref_owner[r.group(1)] = o
                break
        return o

    def _owner(self, head, lines):
        b = BRACKET.match(head)
        if b and (not re.match(r'^(HugsLib|Harmony|Ref [0-9A-Fa-f]+)$', b.group(1)) or not lines):
            return b.group(1)
        o = self.ws_owner(head)
        if o:
            return o
        for l in lines or ():
            f = FRAME.match(l)
            if f:
                t = re.sub(r'^.*DMD<', '', f.group(1))
                if not SKIP_NS.match(t):
                    o = self.ns_owner(t)
                    if o:
                        return o
            hp = PATCH.match(l)
            if hp and not re.search(r'rimworldloadingoptimizer|compatbridges|loadingprogress', hp.group(2), re.I):
                return self.ns_owner(hp.group(3)) or 'Harmony id ' + hp.group(2).strip()
            o = self.ws_owner(l)
            if o:
                return o
        for m in TYPE.finditer(head):
            if not SKIP_NS.match(m.group(1)):
                o = self.ns_owner(m.group(1))
                if o:
                    return o
        return ''

    # ------------------------------------------------------------------ feeding
    def on_line(self, source, line, body, sec, ts=None):
        line = line.rstrip('\r\n')
        if self.in_memstats:
            if not line.strip() or line[:1].isspace():
                return SKIP, []
            self.in_memstats = False
        if not line.strip():
            return SKIP, []
        if line.startswith('=== Waylith log ==='):
            evs = self.flush()
            self.waylith = True
            self.unity = 'Waylith'
            return SKIP, evs + self._ph('engine', sec)
        w = WL.match(line) if (self.waylith or line[:2] == '20') else None
        if w:
            self.waylith = True
            evs = self.flush()
            self.pend = Entry(w.group(4), sec, w.group(1), WL_LEVEL[w.group(2)], w.group(3) or '')
            return SKIP, evs
        if self.waylith:
            p = self.pend
            if p is not None:
                if len(p.lines) < 400:
                    p.lines.append(line)
                p.at = time.time()
            else:             # the file header before the first entry
                k, _, v = line.partition(':')
                if k == 'Version':
                    self.game_ver = self.game_ver or v.strip()
                elif k == 'Runtime':
                    self.runtime = v.strip()
            return SKIP, []
        p = self.pend
        if p is not None and (CONT.match(line) or (p.head.startswith('Prepatcher Error') and PREPATCH_CONT.match(line))):
            if len(p.lines) < 400:
                p.lines.append(line)
            p.at = time.time()
            return SKIP, []
        evs = self.flush()
        self.pend = Entry(line, sec, ts or (time.strftime('%H:%M:%S') if sec else ''))
        return SKIP, evs

    def flush(self):
        p, self.pend = self.pend, None
        if p is None:
            return []
        try:
            return self.entry(p)
        except Exception as e:           # one odd entry must not take the analysis down
            return [self.note('could not read a log entry (%s: %s)' % (type(e).__name__, e), 'debug')]

    def idle(self, idle_s):
        evs = []
        if self.pend is not None and time.time() - self.pend.at >= 0.7:
            evs += self.flush()
        # a 1,500-mod load is long and parts of it write nothing: say so once at 15 minutes, again at 30
        if self.phase in ('vanilla', 'prepatch') and idle_s >= 900 * (self.stall_told + 1) and self.stall_told < 2:
            self.stall_told += 1
            evs += self._raise('stall', 'Player.log has not moved for %s (%s). Parts of a big load write nothing for a long '
                                        'time; if the game window is frozen and this keeps growing, the load is stuck.' % (
                                            fmt_dur(idle_s), self.labels.get(self.phase, self.phase)))
        return evs

    def finish(self):
        return self.flush()

    def _raise(self, key, text, owner=None, trace=None, refs=None, sec=None, ts=None):
        r = INTERNAL[key]
        evs = self.problem(r, r.re.search(text), text, ts or time.strftime('%H:%M:%S'), sec or self.last_sec, 'internal')
        g = next((e[1] for e in evs if e[0] == 'problem'), None)
        if g is not None and g.count == 1:
            if owner and not g.mod:
                g.mod = owner
            if trace:
                g.trace = [t.strip() for t in trace if t.strip()][:12]
            for x in refs or ():
                if x and x not in g.refs:
                    g.refs.append(x)
        return evs

    def problem(self, rule, m, body, ts, sec, source, level=None):
        evs = super().problem(rule, m, body, ts, sec, source, level)
        if rule.cat == 'kb':     # a known issue: explained once, then counted
            evs = [('problem', e[1], e[1].count == 1) if e[0] == 'problem' else e for e in evs]
        return evs

    def _ph(self, ph, sec=None):
        e = self.set_phase(ph, sec)
        return [e] if e else []

    def attribute(self, g, m, body):
        if g.mod or g.source == 'internal':
            return
        g.mod = self.owner(body, getattr(self, '_cur', ())) or None

    # ------------------------------------------------------------------ one entry
    def entry(self, p):
        # XML Extensions wraps patch errors: '[Mod - Start of stack trace]' / the message / '[End of stack trace]'
        xw = XMLEXT_WRAP.match(p.head)
        if xw and p.lines:
            msg = _wrapped(p.lines)
            if msg:
                p.head = '[%s] %s' % (xw.group(1), msg)
        elif p.lvl and p.lines and not WL_MSG_END.match(p.lines[0]):
            more = _wrapped(p.lines)
            if more:
                p.head = (p.head + ' ' + more)[:3000]
        h = p.head
        self._cur = p.lines              # for attribute(), which only sees the header
        if p.src in WL_NOISE and p.lvl != 'error':
            g = WL_GPU.match(h)
            if g:
                self.gpu, self.driver = g.group(1), g.group(2)
                return []
            self.noise['engine ' + p.src] = self.noise.get('engine ' + p.src, 0) + 1
            return []
        if p.src == 'Restart' or h.startswith('Restart requested'):
            self.restart = True
            return [self.note('the game asked for a restart (Load Them Last after a mod list change, or a mod): it closes and '
                              'starts again by itself; the relaunch is a new run', 'info', mark='·')] + self._ph('restart', p.sec)
        if h.startswith('Log closed.') and self.waylith:
            self.shutdown = True
            if self.prepatch_fatal or self.engine_crash:
                return []
            self.clean = True
            return [] if self.restart else self._ph('closed', p.sec)
        ho = HARMONY_OLD.search(' '.join([h] + p.lines[:4]))
        if ho:
            self.harmony_old = self.harmony_old or ho.group(1)
            owner = self.owner(h, p.lines) or 'Harmony'
            return self._raise('harmony_old', ho.group(1), owner=owner, trace=p.lines, refs=[h[:200]], sec=p.sec, ts=p.ts)
        for sid, rx in SPECIAL:
            if sid in LATE:
                continue
            m = rx.search(h)
            if m:
                r = self.special(sid, m, p)
                if r is not None:
                    return r
        rule, m = self.rules.classify(h, 'player')
        if rule is not None:
            if rule.cat == 'noise':
                self.noise[rule.id] = self.noise.get(rule.id, 0) + 1
                return []
            return self.problem(rule, m, h, p.ts, p.sec, 'player')
        for sid, rx in SPECIAL:
            if sid not in LATE:
                continue
            m = rx.search(h)
            if m:
                r = self.special(sid, m, p)
                if r is not None:
                    return r
        lvl = self.level_of(p)
        if lvl in ('error', 'warn'):
            owner = self.owner(h, p.lines)
            r = OTHER[lvl]
            evs = self.problem(r, r.re.search(h.strip()), h, p.ts, p.sec, 'player')
            g = self.last_group
            if g is not None and g.count == 1:
                if owner:
                    g.mod = owner
                g.trace = [l.strip() for l in p.lines if l.strip()][:12]
            return evs
        return self.unmatched('player', h, p.sec, p.ts) or []

    @staticmethod
    def level_of(p):
        if p.lvl:
            return p.lvl
        for l in p.lines:
            if l.startswith('Verse.Log:Error'):
                return 'error'
            if l.startswith('Verse.Log:Warning'):
                return 'warn'
            if l.startswith('Verse.Log:Message'):
                return 'info'
        if ERR_WORD.search(p.head):
            return 'error'
        if WARN_WORD.search(p.head):
            return 'warn'
        if any(l.lstrip().startswith('at ') for l in p.lines):
            return 'error'
        return 'info'

    def special(self, sid, m, p):
        """-> events, or None to treat the entry as an ordinary line."""
        h, sec = p.head, p.sec
        if sid == 'engine':
            self.unity = m.group('v').strip()
            return self._ph('engine', sec)
        if sid == 'gfx':
            for l in p.lines:
                g = GFX.match(l)
                if g:
                    setattr(self, {'Renderer': 'gpu', 'VRAM': 'vram', 'Driver': 'driver'}[g.group(1)], re.sub(r'\s*\(ID=0x[0-9a-fA-F]+\)', '', g.group(2).strip()))
            return []
        if sid == 'args':
            self.args = m.group('v').strip()
            return []
        if sid == 'version':
            self.game_ver = m.group('v')
            self.header['game'] = 'RimWorld ' + self.game_ver
            evs = [self.note('RimWorld %s%s%s' % (self.game_ver, ('   GPU %s %s' % (self.gpu, self.vram)) if self.gpu else '',
                                                  ('   args %s' % self.args) if self.args else ''), 'info', mark='·')]
            return evs + self._ph('vanilla', sec)
        if sid == 'prepatch_start':
            self.vanilla_s = float(m.group('s'))
            evs = [self.note('vanilla load took %s; Prepatcher now reloads the game with patched assemblies' % fmt_dur(self.vanilla_s),
                             'info', mark='·')]
            return evs + self._ph('prepatch', sec)
        if sid == 'prepatch_proc':
            self.prepatch_ms = float(m.group('ms'))
            return []
        if sid == 'prepatch_fatal':
            txt = ' '.join([h] + p.lines[:8])
            mod, why = '', ''
            mt = PREPATCH_TYPE.search(txt)
            if mt:
                tn = re.sub(r'\+.*$', '', mt.group(1))
                mod = self.ns_owner(tn)
                if not mod:
                    segs = tn.split('.')
                    mod = 'code namespace %s' % '.'.join(segs[:min(2, max(1, len(segs) - 1))])
            mn = PREPATCH_NET.search(txt)
            if mn:
                why = '%s %s.0: built for .NET %s; RimWorld 1.6 runs .NET Framework 4.7.2 and cannot load it' % (
                    mn.group(1), mn.group(2), mn.group(2))
            self.prepatch_fatal = {'mod': mod, 'why': why, 'line': h, 'type': mt.group(1) if mt else ''}
            evs = self._ph('aborted', sec)
            evs += self._raise('prepatch', mod or 'a mod it could not identify', owner=mod if mod and not mod.startswith('code ') else None,
                               trace=p.lines, refs=[why] if why else None, sec=sec, ts=p.ts)
            return evs
        if sid == 'memstats':
            self.shutdown = True
            self.in_memstats = True
            if self.prepatch_fatal or self.engine_crash:
                return []              # Unity still closes in order after Prepatcher gave up: not a clean run
            self.clean = True
            return self._ph('closed', sec)
        if sid == 'unitycrash':
            self.engine_crash = h.strip()
            return self._raise('engine', h.strip()[:160], trace=p.lines, sec=sec, ts=p.ts)
        if sid == 'nocontent':
            self.no_content.append(m.group('m'))
            self.noise['nocontent'] = self.noise.get('nocontent', 0) + 1
            return []
        if sid == 'audio':
            path = next((re.sub(r'^absFilePath:\s*', '', l) for l in p.lines if l.startswith('absFilePath:')), '')
            owner = self.ws_owner(path) or self.owner(h, p.lines) or (('Workshop ' + WS_PATH.search(path).group(1)) if WS_PATH.search(path) else '?')
            return self._raise('audio', owner, owner=owner, refs=[os.path.basename(path.replace('\\', '/'))] if path else None,
                               sec=sec, ts=p.ts)
        if sid == 'dupid':
            folders = [l.strip() for l in p.lines if re.match(r'^\s*[A-Za-z]:\\', l)]
            return self._raise('dupid', m.group('p'), refs=folders, sec=sec, ts=p.ts)
        if sid == 'instantiate':
            cls = m.group('c')
            owner = self.ns_owner(cls) or self.owner(h, p.lines)
            inner = None
            for l in [h] + p.lines:
                inner = INNER.search(l)
                if inner:
                    break
            text = '%s (class %s)%s' % (owner or '?', cls, (': %s %s' % (inner.group(1), (inner.group(2) or '').strip())).rstrip()
                                        if inner else '')
            return self._raise('instantiate', text, owner=owner, trace=p.lines, sec=sec, ts=p.ts)
        if sid == 'xmltype':
            cls = m.group('c')
            owner = self.ns_owner(cls) or self.owner(h, p.lines)
            return self._raise('xmltype', cls, owner=owner, trace=p.lines, sec=sec, ts=p.ts)
        if sid == 'patchfail':
            owner = m.group('m')
            return self._raise('patchfail', owner, owner=owner, refs=[h[:200]], sec=sec, ts=p.ts)
        if sid in ('missingmeth', 'harmony', 'tick', 'savefail'):
            owner = self.owner(h, p.lines)
            text = '%s: %s' % (owner or '?', h.strip()[:160])
            frames = [l.strip() for l in p.lines if l.lstrip().startswith('at ') and not re.match(r'\s*at (System|Verse\.Log|UnityEngine)\.', l)]
            return self._raise(sid, text, owner=owner, trace=frames or p.lines, sec=sec, ts=p.ts)
        return None

    # ------------------------------------------------------------------ from the pack (live)
    def menu_reached(self, wall_s, lp_s=None):
        """The Loading Progress mod wrote its timing file: the game is at the main menu."""
        if self.menu_at is not None:
            return []
        self.menu_at = time.time()
        self.load_s, self.load_src = (lp_s, 'Loading Progress') if lp_s else (wall_s, 'process start to main menu')
        t = 'MAIN MENU reached after %s' % fmt_dur(wall_s) if wall_s else 'MAIN MENU reached'
        if lp_s:
            t += ' (Loading Progress measured %s)' % fmt_dur(lp_s)
        if len(self.prev_loads) >= 3 and self.load_s:
            usual = sorted(self.prev_loads)[len(self.prev_loads) // 2]
            if self.load_s > usual * 1.4 and self.load_s - usual > 120:
                t += '; usually %s, so slower this time (u lists what changed)' % fmt_dur(usual)
        errs = sum(1 for g in self.groups.values() if g.level in ('error', 'fatal') and g.new)
        evs = [self.note(t, 'info', good=True, mark='★', always=True)]
        if errs:
            evs.append(self.note('%d NEW error kind(s) during the load (x lists them by mod)' % errs, 'warn'))
        return evs + self._ph('menu', None)

    def on_save(self, ev):
        name = ev.get('save') or ''
        self.saves[name] = self.saves.get(name, 0) + 1
        evs = []
        if ev.get('size') is not None and ev['size'] < 2048:
            evs += self._raise('save_small', name)
        if self.phase in ('menu', 'vanilla', 'prepatch') and (self.menu_at is not None or self.phase == 'menu'):
            evs += self._ph('ingame', None)
        return evs

    # ------------------------------------------------------------------ results
    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v = super().verdict(process_running, exit_code, dumps)
        if v[0] == 'unknown' and self.lines and not self.shutdown and self.menu_at is None and self.phase in ('vanilla', 'prepatch', 'engine'):
            return 'unknown', ('Player.log ends during loading (%s), with no crash in it. With about 1,500 mods a load takes 10 to 40 '
                               'minutes; if the game was closed by hand, that is expected.' % self.labels.get(self.phase, self.phase))
        return v

    def sections(self):
        out = []
        lines = []
        if self.game_ver:
            lines.append('RimWorld %s, %s %s%s' % (self.game_ver, 'engine' if self.waylith else 'Unity', self.unity or '?',
                                                  (' (%s)' % self.runtime) if self.runtime else ''))
        if self.harmony_old:
            lines.append('an OLD 0Harmony %s loaded before the Harmony mod: Harmony patches failed (k: the pre-flight names the mod)' % self.harmony_old)
        if self.restart:
            lines.append('restart requested during this run (Load Them Last / a mod); the relaunch is a new run')
        if self.gpu:
            lines.append('GPU %s, %s%s' % (self.gpu, (self.vram + ', ') if self.vram else '', 'driver ' + (self.driver or '?')))
        if self.args:
            lines.append('command line: %s' % self.args)
        if self.vanilla_s is not None:
            lines.append('vanilla load: %s' % fmt_dur(self.vanilla_s))
        if self.prepatch_ms is not None:
            lines.append('Prepatcher processing: %.1f s' % (self.prepatch_ms / 1000.0))
        if self.prepatch_fatal:
            pf = self.prepatch_fatal
            lines.append('Prepatcher ABORTED on %s%s' % (pf['mod'] or '(not identified)', ('. ' + pf['why']) if pf['why'] else ''))
            if pf['type']:
                lines.append('  the type it could not load: %s' % pf['type'])
        if self.load_s:
            lines.append('load to the main menu: %s (%s)' % (fmt_dur(self.load_s), self.load_src))
        elif self.lines:
            lines.append('main menu: not reached' + ('' if self.env else ''))
        if self.engine_crash:
            lines.append('engine crash: %s' % self.engine_crash)
        lines.append('shutdown: %s' % (('closed in order (%s)' % ('"Log closed."' if self.waylith else 'Unity wrote its memory statistics'))
                                       if self.shutdown else 'no shutdown block in Player.log'))
        if self.no_content:
            lines.append('%d mod(s) loaded no content for this version (normal for conditional patch mods; 100+ right after a '
                         'Prepatcher abort means the load never reached the content)' % len(self.no_content))
        if self.saves:
            lines.append('saves written: ' + ', '.join('%s x%d' % kv for kv in sorted(self.saves.items())))
        hidden = sum(self.noise.values())
        if hidden:
            lines.append('%d routine line(s) hidden (%s)' % (hidden, ', '.join('%s %d' % kv for kv in sorted(self.noise.items(), key=lambda kv: -kv[1]))))
        out.append({'id': 'load', 'title': 'Load and run', 'lines': lines})
        return out

    def cards(self):
        return {'RimWorld': self.game_ver or None, 'Vanilla load': fmt_dur(self.vanilla_s) if self.vanilla_s else None,
                'Load to menu': fmt_dur(self.load_s) if self.load_s else None,
                'Prepatcher': ('ABORTED' if self.prepatch_fatal else 'ok') if (self.vanilla_s or self.prepatch_fatal) else None}

    def run_extra(self):
        return {'game': self.game_ver or None, 'vanilla_s': self.vanilla_s, 'load_s': round(self.load_s, 1) if self.load_s else None,
                'menu': self.menu_at is not None, 'prepatcher_abort': (self.prepatch_fatal or {}).get('mod'),
                'shutdown': self.shutdown}


def _wrapped(lines):
    """The message lines before the detail starts, joined (RimWorld 1.7 keeps a wrapped message in the entry's body)."""
    out = []
    for l in lines:
        if WL_MSG_END.match(l):
            break
        out.append(l.strip())
        if len(out) >= 60:
            break
    return ' '.join(out)
