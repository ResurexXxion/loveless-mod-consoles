"""Subnautica BepInEx\\LogOutput.log analysis.

LogOutput.log is overwritten at each launch and has no timestamps of its own: live, a line gets the time it was read
(some mods, Archon and Echelon, print the time inside their lines; that is used for the time line when it is there).

Phases: BepInEx preloader, plugins starting (one `Loading [Name version]` per plugin; an error before the next one belongs
to that plugin), game start-up, main menu, loading a save (the mods read their save data, then the Main scene), in game.

The mod behind a line: the BepInEx source when it is a plugin's own logger; the plugin that was starting when the line
came (during start-up, also for Nautilus' and Unity's lines, which are written on a mod's behalf); the code namespace of
the first mod frame of the stack trace (the pre-flight maps namespaces to Vortex mods); else the first namespace.
"""
import re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur
from .rules import SPECIAL, GENERIC, NOISY_SOURCES, INTERNAL, OTHER

HEAD = re.compile(r'^\[(Fatal|Error|Warning|Message|Info|Debug)\s*:\s*([^\]]*?)\s*\]\s?(.*)$')
INLINE_TS = re.compile(r'(?:^|\s)(\d\d):(\d\d):(\d\d)\.(\d{3})\s')
FRAME = re.compile(r'^\s*(?:at\s+|Rethrow as \w+: |\(wrapper [^)]*\)\s+)?([A-Za-z_][\w`]*(?:\.[A-Za-z_<>][\w`<>|]*)+?)'
                   r'(?:[.:]|\+<?)([\w<>`|.]+)\s*\(')
TYPEREF = re.compile(r'(?:class/assembly |type of field \'|Could not load type \'|Field \'|Method \'|for \')([\w.+`]+)')
EXC = re.compile(r'\b((?:Missing\w+|TypeLoad|TypeInitialization|ReflectionTypeLoad|NullReference|InvalidCast|Argument\w*|'
                 r'IndexOutOfRange|KeyNotFound|InvalidOperation|FileNotFound|DllNotFound|IO|Harmony)Exception)\b')
OLDAPI = re.compile(r'\b(Missing(Field|Method|Member)Exception|TypeLoadException|ReflectionTypeLoadException)\b')
SKIP_NS = re.compile(r'^(System|UnityEngine|Unity|Mono|BepInEx|HarmonyLib|MonoMod|Nautilus|DMD|Steamworks|FMOD|FMODUnity|'
                     r'TMPro|Newtonsoft|UWE|Platform|ProtoBuf|DelegateList|ManagedUpdate|UnityEngineInternal)\b')
TIDY = re.compile(r'^(\[\w+\]\s+)?\d\d:\d\d:\d\d\.\d{3}[\s│├└─<>]*')
QUIET = {'debug': 'info', 'message': 'info', 'info': 'info', 'warning': 'warn', 'error': 'error', 'fatal': 'error'}


class Entry:
    __slots__ = ('level', 'src', 'msg', 'lines', 'at', 'sec', 'ts', 'plugin', 'phase')

    def __init__(self, level, src, msg, sec, ts, plugin, phase):
        self.level, self.src, self.msg, self.sec, self.ts = level, src, msg, sec, ts
        self.lines, self.at, self.plugin, self.phase = [], time.time(), plugin, phase


class SnAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('preload', 'BepInEx preloader'), ('plugins', 'Plugins starting'),
              ('boot', 'Game start-up'), ('menu', 'Main menu'), ('loadsave', 'Loading a save'), ('ingame', 'In game')]
    MAX_SHOWN = 2

    def __init__(self, rules, known=None, ignore=None, expected=None, env=None, prev_loads=()):
        self.env = env                       # the pack: nsmap() and structmap() from the last pre-flight
        self.prev_loads = [x for x in prev_loads if x]
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.pend = None
        self.bepinex = self.unity = self.game_ver = self.nautilus = ''
        self.plugin_count = None
        self.plugins = []                    # [(name, version)] in load order
        self.cur_plugin = None
        self.failed = {}                     # plugin -> first error title
        self.plugins_s = None
        self.menu_s = None
        self.world_s = None
        self.scene_times = {}
        self.modsaves = []
        self.last_step = ''
        self.last_step_at = None
        self.outdated = []
        self.slots_bad = []
        self.heap_mb = None
        self.stall_told = 0
        self.noise = {}
        self.saves = {}
        self._ns = None
        self._t = {}

    # ------------------------------------------------------------------ the mod behind a line
    def _nsmap(self):
        if self._ns is None:
            self._ns = (self.env.nsmap() if self.env else None) or {}
        return self._ns

    def reattribute(self):
        self._ns = None
        for g in self.groups.values():
            if g.mod and not g.mod.startswith('code '):
                continue
            o = self.code_owner(g.trace)
            if o:
                g.mod = o

    def ns_owner(self, type_name):
        ns = self._nsmap()
        parts = type_name.split('.')
        for i in range(len(parts) - 1, 0, -1):
            o = ns.get('.'.join(parts[:i]))
            if o:
                return o
        return ''

    def code_owner(self, lines, guess=True):
        """The mod whose code is on the stack (the first frame outside the game, Unity, BepInEx and Nautilus)."""
        first = ''
        lines = list(lines or ())
        for rx in (FRAME, TYPEREF):             # the code on the stack first; a type it could not load only after
            for l in lines:
                m = rx.search(l) if rx is TYPEREF else rx.match(l)
                if not m:
                    continue
                t = re.sub(r'^.*DMD<', '', m.group(1)).split('+')[0]
                if SKIP_NS.match(t) or '.' not in t:
                    continue
                o = self.ns_owner(t)
                if o:
                    return o
                first = first or t.split('.')[0]
        return ('code ' + first) if (first and guess) else ''

    def owner(self, e):
        src = (e.src or '').strip()
        if src and src.lower() not in GENERIC:
            return src
        if e.phase == 'plugins' and e.plugin:
            return e.plugin
        return self.code_owner([e.msg] + e.lines)

    # ------------------------------------------------------------------ feeding
    def split(self, source, line):
        # no timestamps in LogOutput.log: lines get the time they were read (WALLCLOCK)
        return None, '', line

    def on_line(self, source, line, body, sec, ts=None):
        line = line.rstrip('\r\n')
        m = HEAD.match(line)
        if not m:
            p = self.pend
            if p is not None:
                if len(p.lines) < 300:
                    p.lines.append(line)
                p.at = time.time()
                return SKIP, []
            if not line.strip():
                return SKIP, []
            m = None
        evs = self.flush()
        if m:
            lvl, src, msg = m.group(1).lower(), m.group(2), m.group(3)
        else:                                 # Player.log lines without the BepInEx prefix
            lvl, src, msg = ('error' if EXC.search(line) else 'info'), 'Unity Log', line
        if src.lower() in NOISY_SOURCES:
            self.noise[src] = self.noise.get(src, 0) + 1
            return SKIP, evs
        t = INLINE_TS.search(msg[:40])
        self.pend = Entry(lvl, src, msg, sec, ts or (time.strftime('%H:%M:%S') if sec else '') if not t else
                          '%s:%s:%s' % t.groups()[:3], self.cur_plugin, self.phase)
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
        # loading a save is quick (well under a minute on this install); a log that stops then is a hang
        if self.phase in ('loadsave', 'plugins', 'boot') and self.stall_told < 2 and idle_s >= (90, 300)[self.stall_told]:
            self.stall_told += 1
            where = self.labels.get(self.phase, self.phase)
            last = (' The last step logged: %s.' % self.last_step) if self.last_step else ''
            hint = ''
            if self.phase == 'loadsave' and self.last_step:
                nxt = self.last_step.split(' ')[0]
                hint = (' If the game window is frozen, the step after %s is the one that hangs; an error from %s earlier '
                        'in this session (x) is the first suspect.' % (nxt, nxt))
            evs += self._raise('stall', 'The log has not moved for %s while %s.%s%s' % (fmt_dur(idle_s), where.lower(), last, hint))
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
        if rule.cat == 'kb':
            evs = [('problem', e[1], e[1].count == 1) if e[0] == 'problem' else e for e in evs]
        return evs

    def _ph(self, ph, sec=None):
        e = self.set_phase(ph, sec)
        return [e] if e else []

    def attribute(self, g, m, body):
        e = getattr(self, '_cur', None)
        if g.mod or g.source == 'internal' or e is None:
            return
        if g.rule == 'n.spawn':
            sm = self.env.structmap() if self.env else {}
            files = sm.get(m.group(1)) if m else None
            g.mod = ('Epic Structure Loader: ' + ', '.join(files[:2])) if files else 'Epic Structure Loader'
            return
        g.mod = self.owner(e) or None

    # ------------------------------------------------------------------ one entry
    def entry(self, e):
        self._cur = e
        msg = e.msg
        for sid, rx in SPECIAL:
            m = rx.search(msg)
            if m:
                r = self.special(sid, m, e)
                if r is not None:
                    return r
        rule, m = self.rules.classify(msg, 'bepinex')
        if rule is not None:
            if rule.cat == 'noise' and rule.level == 'noise':
                self.noise[rule.id] = self.noise.get(rule.id, 0) + 1
                return []
            if rule.id == 'g.noslot' and m:
                self.slots_bad.append(m.group(1))
            evs = self.problem(rule, m, msg, e.ts, e.sec, 'bepinex')
            g = self.last_group
            if g is not None and g.count == 1 and e.lines and not g.trace:
                g.trace = [l.strip() for l in e.lines if l.strip()][:12]
            return evs
        lvl = QUIET.get(e.level, 'info')
        text = ' '.join([msg] + [l.strip() for l in e.lines[:3]])
        if lvl == 'error' or (lvl == 'warn' and EXC.search(text)):
            return self.error_entry(e, text)
        if lvl == 'warn':
            r = OTHER['warn']
            t = TIDY.sub(lambda m: m.group(1) or '', msg.strip()) or '?'
            evs = self.problem(r, r.re.search(t), t, e.ts, e.sec, 'bepinex')
            g = self.last_group
            if g is not None and g.count == 1:
                g.mod = g.mod or self.owner(e) or None
                g.trace = [l.strip() for l in e.lines if l.strip()][:8]
            return evs
        return []

    def error_entry(self, e, text):
        owner = self.owner(e)
        frames = [l.strip() for l in e.lines if l.strip() and not re.match(r'\s*(UnityEngine\.(Debug|Logger|DebugLogHandler)|'
                                                                             r'Stack trace:|\(Filename:)', l)]
        head = e.msg.strip()
        harm = re.search(r'Failed to patch (.+?):\s', text)
        if harm or 'IL Compile Error' in text:
            what = harm.group(1) if harm else head[:120]
            return self._raise('harmony', '%s: %s' % (owner or '?', what[:140]), owner=owner, trace=frames, sec=e.sec, ts=e.ts)
        if OLDAPI.search(text):
            t = TYPEREF.search(text)
            missing = t.group(1) if t else ''
            if e.phase == 'plugins' and e.plugin and owner == e.plugin:
                self.failed.setdefault(e.plugin, head[:160])
            coroutine = any('MoveNext' in f or 'Coroutine' in f for f in frames[:3])
            key = 'coroutine' if coroutine and e.phase != 'plugins' else 'oldapi'
            text2 = '%s: %s%s' % (owner or '?', OLDAPI.search(text).group(1), (' (%s)' % missing) if missing else '')
            if key == 'coroutine':
                text2 = '%s: a loading routine stopped: %s' % (owner or '?', text2.split(': ', 1)[1])
            return self._raise(key, text2, owner=owner, trace=[head] + frames, refs=[missing] if missing else None,
                               sec=e.sec, ts=e.ts)
        if e.phase == 'plugins' and e.plugin and owner == e.plugin and EXC.search(text):
            self.failed.setdefault(e.plugin, head[:160])
            return self._raise('nostart', '%s failed to start: %s' % (owner, head[:140]), owner=owner, trace=frames,
                               sec=e.sec, ts=e.ts)
        if EXC.search(head) or (frames and frames[0].startswith('at ')):
            return self._raise('exception', '%s: %s' % (owner or '?', head[:150]), owner=owner, trace=frames, sec=e.sec, ts=e.ts)
        r = OTHER['error']
        head = TIDY.sub(lambda m: m.group(1) or '', head) or '?'
        evs = self.problem(r, r.re.search(head), head, e.ts, e.sec, 'bepinex')
        g = self.last_group
        if g is not None and g.count == 1:
            g.mod = g.mod or owner or None
            g.trace = frames[:10]
        return evs

    def special(self, sid, m, e):
        """-> events, or None to treat the entry as an ordinary line."""
        sec = e.sec
        if sid == 'bepinex':
            self.bepinex = m.group('v')
            return self._ph('preload', sec)
        if sid == 'unity':
            self.unity = m.group('v')
            return []
        if sid == 'count':
            self.plugin_count = int(m.group('n'))
            self._t['plugins'] = time.time() if sec is None else sec
            return self._ph('plugins', sec)
        if sid == 'loading':
            name, ver = m.group('p'), m.group('v') or ''
            self.plugins.append((name, ver))
            self.cur_plugin = name
            evs = []
            if name.lower() == 'nautilus':
                self.nautilus = ver
            if re.match(r'smlhelper|qmodmanager', name, re.I):
                evs += self._raise('nostart', '%s is loaded: it does not work with Nautilus on the current game' % name, owner=name)
            if self.phase in ('start', 'preload'):
                evs += self._ph('plugins', sec)
            return evs
        if sid == 'chain_done':
            self.cur_plugin = None
            t0 = self._t.get('plugins')
            now = time.time() if sec is None else sec
            if t0 is not None and self.lines and now - t0 > 0.5:
                self.plugins_s = now - t0
            evs = []
            if self.failed:
                evs.append(self.note('%d of %d plugins threw while starting: %s' % (len(self.failed), len(self.plugins),
                                                                                    ', '.join(sorted(self.failed))), 'warn'))
            return evs + self._ph('boot', sec)
        if sid in ('gamever', 'appver'):
            if not self.game_ver:
                self.game_ver = m.group('v')
                self.header['game'] = 'Subnautica ' + self.game_ver
            return []
        if sid == 'scene':
            s = m.group('s')
            if s == 'XMenu':
                return self._menu(sec)
            if s == 'Main':
                self.last_step = 'the Main scene (the world)'
                return []
            return []
        if sid == 'took':
            self.scene_times[m.group('s')] = float(m.group('t'))
            if m.group('s') == 'SceneMain':
                t0 = self._t.get('loadsave')
                now = time.time() if sec is None else sec
                if t0 is not None and now - t0 > 0.5:
                    self.world_s = now - t0
                return [self.note('In game%s' % ((' after %s of loading' % fmt_dur(self.world_s)) if self.world_s else ''),
                                  'info', good=True, mark='★')] + self._ph('ingame', sec)
            return []
        if sid == 'modsave':
            self.modsaves.append(m.group('m'))
            self.last_step = '%s read its save data' % m.group('m')
            self.last_step_at = time.time()
            if self.phase in ('menu', 'boot'):
                self._t['loadsave'] = time.time() if sec is None else sec
                return [self.note('Loading a save...', 'info', mark='·')] + self._ph('loadsave', sec)
            return []
        if sid == 'saving':
            return []
        if sid == 'fmu':
            self.outdated.append((m.group('p'), m.group('a'), m.group('b')))
            return self._raise('outdated', '%s %s -> %s' % (m.group('p'), m.group('a'), m.group('b')), owner=m.group('p'))
        if sid == 'heartbeat':
            try:
                self.heap_mb = float(m.group('m'))
            except ValueError:
                pass
            return []
        return None

    def _menu(self, sec):
        if self.phase == 'menu':
            return []
        first = self.menu_s is None
        evs = []
        if first:
            now = time.time() if sec is None else sec
            if self.first_sec is not None and now - self.first_sec > 0.5:
                self.menu_s = now - self.first_sec
            t = 'MAIN MENU' + ((' after %s' % fmt_dur(self.menu_s)) if self.menu_s else '')
            if self.menu_s and len(self.prev_loads) >= 3:
                usual = sorted(self.prev_loads)[len(self.prev_loads) // 2]
                if self.menu_s > usual * 1.4 and self.menu_s - usual > 30:
                    t += '; usually %s, so slower this time (u lists what changed)' % fmt_dur(usual)
            evs.append(self.note(t, 'info', good=True, mark='★', always=True))
            errs = sum(1 for g in self.groups.values() if g.level in ('error', 'fatal') and g.new)
            if errs:
                evs.append(self.note('%d NEW error kind(s) during start-up (x lists them by mod)' % errs, 'warn'))
        return evs + self._ph('menu', sec)

    def on_save(self, ev):
        name = ev.get('save') or ''
        self.saves[name] = self.saves.get(name, 0) + 1
        return []

    # ------------------------------------------------------------------ results
    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v = super().verdict(process_running, exit_code, dumps)
        if v[0] == 'unknown' and self.lines and self.phase == 'loadsave':
            return 'unknown', ('The log stops while a save was loading. The last step logged: %s. If the game froze there, '
                               'the next mod in line hung (see the reading below).' % (self.last_step or '?'))
        return v

    def sections(self):
        lines = []
        if self.game_ver:
            lines.append('Subnautica %s, BepInEx %s, Unity %s, Nautilus %s' % (self.game_ver, self.bepinex or '?',
                                                                               self.unity or '?', self.nautilus or '-'))
        if self.plugin_count is not None:
            lines.append('plugins: %d to load, %d started%s' % (self.plugin_count, len(self.plugins),
                                                               (' (in %s)' % fmt_dur(self.plugins_s)) if self.plugins_s else ''))
        if self.failed:
            lines.append('threw while starting (%d): %s' % (len(self.failed), ', '.join(sorted(self.failed))))
        if self.menu_s:
            lines.append('start to main menu: %s' % fmt_dur(self.menu_s))
        if self.modsaves:
            lines.append('save loaded: %d mods read their save data%s' % (len(self.modsaves),
                                                                        (', world in %s' % fmt_dur(self.world_s)) if self.world_s else ''))
        if self.phase == 'loadsave' and self.last_step:
            lines.append('last step while loading: %s' % self.last_step)
        if self.slots_bad:
            lines.append('save slots without game data: %s' % ', '.join(self.slots_bad))
        if self.outdated:
            lines.append('Find My Updates: %d plugin(s) with a newer version on Nexus' % len(self.outdated))
        if self.heap_mb:
            lines.append('managed memory at last heartbeat: %.0f MB' % self.heap_mb)
        hidden = sum(self.noise.values())
        if hidden:
            lines.append('%d routine line(s) hidden (%s)' % (hidden, ', '.join('%s %d' % kv for kv in sorted(self.noise.items(), key=lambda kv: -kv[1])[:8])))
        return [{'id': 'load', 'title': 'Start-up and loading', 'lines': lines}]

    def cards(self):
        return {'Subnautica': self.game_ver or None, 'Nautilus': self.nautilus or None,
                'Plugins': ('%d (%d threw)' % (len(self.plugins), len(self.failed))) if self.plugins else None,
                'To main menu': fmt_dur(self.menu_s) if self.menu_s else None}

    def run_extra(self):
        return {'game': self.game_ver or None, 'nautilus': self.nautilus or None, 'plugins': len(self.plugins),
                'failed': sorted(self.failed), 'load_s': round(self.menu_s, 1) if self.menu_s else None,
                'world_s': round(self.world_s, 1) if self.world_s else None, 'ingame': self.reached('ingame')}
