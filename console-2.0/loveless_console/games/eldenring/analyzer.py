"""Elden Ring + me3 session analysis.

Elden Ring writes no log of its own. The session is pieced together from the me3 log (launch, attach, natives), the logs the
DLL mods write, Seamless Co-op's log, the Convergence launcher's crash log, the save guard (saves written) and a look
inside the game process (is me3's DLL in it, and which natives loaded; see Pack.watch_process).

Three line formats: Rust tracing (me3 0.13 writes " INFO me3_mod_host: msg" with no time at all; other builds may put
"2026-11-19T20:00:01.123Z" in front), spdlog ("[2026-11-19 12:00:01.123] [erdyes] [info] msg") and plain lines. Lines that
carry a date are placed in time. During a live session lines without one get the time they were read; when a log is read
after the fact they are counted but do not stretch the session.
"""
import re, time, calendar

from loveless_console.core.analyzer import Analyzer, SKIP
from .rules import OTHER, VANILLA_WRITTEN, SAVE_SMALL, NATIVES_MISSING, dll_name, dll_file

ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
TS_RE = re.compile(r'^\[?(?:(\d{4})-(\d\d)-(\d\d)[T ])?(\d\d):(\d\d):(\d\d)(?:[.,](\d+))?(Z)?\]?\s*')
# a level is "[info]" (any case) or a bare upper-case word ("INFO"), so "loading info for x" is not read as a level
LVL_BRACKET = re.compile(r'\[(trace|debug|info|warn(?:ing)?|error|err|fatal|critical)\]', re.I)
LVL_BARE = re.compile(r'(?:^|[\s|])(TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|ERR|FATAL|CRITICAL)(?=[\s|:]|$)')
ERR_RE = re.compile(r"\[(?:error|err|fatal|crit\w*)\]|\b(?:fatal|exception|crash(?:ed)?|access violation|assertion|unhandled|"
                    r"stack overflow|panic(?:ked)?)\b|(?<![\w=])error[:!]|\bfail(?:ed|ure)?\b(?!\s*[=s_])|\babort(?:ed)?\b", re.I)
WARN_RE = re.compile(r'\[warn\w*\]|\bwarning\b|\bdeprecated\b|\bnot found\b|\bmissing\b|\bcannot\b|\bcould not\b|\binvalid\b|'
                     r'\bunsupported\b|\bincompatible\b', re.I)
TARGET = re.compile(r'^[A-Za-z_][\w:]*?:\s+')
NO_ERRORS = re.compile(r'\b(?:no|0) errors?\b', re.I)
LAUNCHER_TS = re.compile(r'^Timestamp:\s*(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)')
NOT_MODS = ('me3', 'launcher', 'ersc', 'internal')
CFG_NATIVE = re.compile(r'Native \{ path: ModFile\("((?:[^"\\]|\\.)*)"\)(.*?)\}', re.S)
CFG_SAVE = re.compile(r'savefile: Some\("([^"]*)"\)')


def guess_level(msg):
    if ERR_RE.search(msg):
        return 'error'
    if WARN_RE.search(msg):
        return 'warn'
    return 'info'


class ErAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('me3', 'me3 launching the game'), ('loading', 'me3 attached, loading mods'),
              ('ingame', 'Save written (title screen or in game)')]
    FATAL_FROM_RULES = False
    WALLCLOCK = False
    MAX_SHOWN = 3

    def __init__(self, rules, known=None, ignore=None, expected=None, profile=None, since=None, mod_names=None):
        self.profile = profile
        self.since = since
        self.mod_names = dict(mod_names or {})      # log source -> DLL mod it belongs to
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self._lvl = 'info'
        self._old = False
        self._launcher_ts = None
        self.old_lines = 0
        self.me3_start = None
        self.host_seen = False
        self.game_ver_logged = ''
        self.dll_versions = {}
        self.hooks = {}                  # source -> True (hooks installed)
        self.natives_logged = set()
        self.launch_natives = None       # [(dll file, enabled)] from me3's attach config: what this launch really used
        self.launch_savefile = ''
        self.launch_profile = ''         # me3's log folder name = the profile's file name without .me3
        self._launch_told = False
        self.last_save_t = None
        self.modded = None               # True / False once the process was looked at
        self.loaded, self.missing, self.other_modules = [], [], []
        self.mod_checks = 0
        self.saves = {}                  # Convergence save name -> times written
        self.vanilla_touched = []
        self.err_n = self.warn_n = 0
        self.src_counts = {}             # source -> [lines, errors, warnings]

    # ------------------------------------------------------------------ parsing
    def split(self, source, line):
        l = ANSI.sub('', line).rstrip()
        sec, ts, rest = None, '', l
        if source == 'launcher':
            m = LAUNCHER_TS.match(l)
            if m:
                y, mo, d, h, mi, s = map(int, m.groups())
                self._launcher_ts = '%02d:%02d:%02d' % (h, mi, s)
            # the crash log's own time; it is not this session's clock, so it does not move the session's span
            ts = self._launcher_ts or ''
        else:
            m = TS_RE.match(l)
            if m:
                y, mo, d, h, mi, s, frac, z = m.groups()
                ts = '%s:%s:%s' % (h, mi, s)
                rest = l[m.end():]
                if y:
                    tup = (int(y), int(mo), int(d), int(h), int(mi), int(s), 0, 0, -1)
                    sec = calendar.timegm(tup) if z else time.mktime(tup)
                    if frac:
                        sec += float('0.' + frac)
        lvl = None
        lm = LVL_BRACKET.search(rest[:48]) or LVL_BARE.search(rest[:48])
        if lm:
            t = lm.group(1).upper()
            lvl = 'error' if t in ('ERROR', 'ERR', 'FATAL', 'CRITICAL') else 'warn' if t.startswith('WARN') else \
                'info' if t == 'INFO' else 'debug'
            # spdlog "[erdyes] [info] msg" and tracing "INFO me3_mod_host: msg": the message is what follows the level
            rest = rest[lm.end():].lstrip(' ]:-|')
            if lm.re is LVL_BARE:
                rest = TARGET.sub('', rest, 1)      # tracing's "me3_mod_host::loader:" target is not part of the message
        if lvl is None:
            lvl = guess_level(rest)
        elif lvl in ('info', 'debug') and ERR_RE.search(rest) and not NO_ERRORS.search(rest):
            lvl = 'warn'
        self._lvl = lvl
        self._old = False
        if sec is None and source != 'launcher' and self.since is not None:
            sec = time.time()            # live: an undated line happened about now
        elif sec is not None:
            if source == 'me3' and self.me3_start is None:
                self.me3_start = sec
            # DLL logs that append keep earlier runs: a line from before this run (the game process start, or else the
            # start of the me3 log) is counted, not analysed, and does not stretch the session
            since = self.since or ((self.me3_start - 120) if self.me3_start else None)
            if since and sec < since:
                self._old = True
                return None, ts, rest
        return sec, ts, rest

    def rebase(self, game_start):
        """The game process started at game_start (live). Lines from appending DLL logs that were read before the game was
        seen belong to earlier runs: they must not stretch this session."""
        self.since = game_start - 120
        if self.first_sec is not None and self.first_sec < self.since:
            self.first_sec = game_start
        self.phase_log = [(ph, (max(sec, game_start) if sec is not None else sec), t) for ph, sec, t in self.phase_log]

    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v = super().verdict(process_running, exit_code, dumps)
        # Elden Ring under me3 ends with BREAKPOINT 0x80000003 (or 1 after the shutdown hang) after Quit Game. A save written
        # just before the end is the game's quit save, so this reads as a quit, not a crash.
        if v[0] == 'problems' and exit_code is not None and (exit_code & 0xFFFFFFFF) in (1, 0x80000003) and not dumps \
                and self.last_save_t and time.time() - self.last_save_t < 120 \
                and not any(g.level in ('error', 'fatal') for g in self.groups.values()):
            return 'clean', ('Closed after Quit Game (a save %d s before the end; exit %s is how this setup ends).' % (
                time.time() - self.last_save_t, 'BREAKPOINT 0x80000003' if (exit_code & 0xFFFFFFFF) == 0x80000003 else '1'))
        return v

    def touch(self, sec):
        """Something happened at sec (a save, a look at the process): the session spans it."""
        self.first_sec = sec if self.first_sec is None else min(self.first_sec, sec)
        self.last_sec = sec if self.last_sec is None else max(self.last_sec, sec)

    def mod_for(self, source):
        if not source or source in NOT_MODS or source.startswith('me3'):
            return None
        return self.mod_names.get(source, source)

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        c = self.src_counts.setdefault(source, [0, 0, 0])
        c[0] += 1
        if not body.strip():
            return SKIP, []
        if self._old:
            self.old_lines += 1
            return SKIP, []
        lvl = self._lvl
        rule, m = self.rules.classify(body, source)
        if rule is not None and rule.cat == 'sp':
            if not (rule.id == 'sp.native_ok' and lvl in ('warn', 'error')):
                return SKIP, self.special(rule.id, m, source, body, sec, ts)
            rule = None                  # a "loaded ... .dll" line that is really an error
        if rule is not None:
            if rule.level in ('error', 'fatal'):
                c[1] += 1
                self.err_n += 1
            elif rule.level == 'warn':
                c[2] += 1
                self.warn_n += 1
            return SKIP, self.problem(rule, m, body, ts, sec, source)
        if lvl in ('error', 'warn'):
            c[1 if lvl == 'error' else 2] += 1
            if lvl == 'error':
                self.err_n += 1
            else:
                self.warn_n += 1
            r = OTHER[lvl]
            return SKIP, self.problem(r, r.re.search(body.strip()), body, ts, sec, source)
        self.unmatched(source, body, sec, ts)
        return SKIP, []

    def attribute(self, g, m, body):
        if not g.mod:
            g.mod = self.mod_for(g.source)

    def _ph(self, ph, sec=None):
        e = self.set_phase(ph, sec if sec is not None else (self.last_sec or time.time()))
        return [e] if e else []

    def _launch_note(self):
        """Once: which natives me3 passed to the game (the config line comes before the line naming the profile)."""
        if self.launch_natives is None or getattr(self, '_launch_told', False):
            return []
        self._launch_told = True
        on = [n for n, e in self.launch_natives if e]
        return [self.note('me3 launch%s: %d native(s): %s' % (
            (' (profile %s)' % self.launch_profile) if self.launch_profile else '', len(on), ', '.join(on) or 'none'),
            'info', mark='·', always=True)]

    def special(self, rid, m, source, body, sec, ts):
        evs = []
        if rid == 'sp.host_attach':
            self.host_seen = True
            evs += self._launch_note()
            if self.phase in ('start', 'me3'):
                evs += self._ph('loading', sec)
        elif rid == 'sp.game_ver':
            self.game_ver_logged = next((g for g in m.groups() if g), '')
        elif rid == 'sp.log_file':
            self.launch_profile = m.group(1)
            evs += self._launch_note()
        elif rid == 'sp.attach_cfg':
            nat = []
            for path, rest in CFG_NATIVE.findall(body):
                nat.append((dll_file(path.replace('\\\\', '\\')), 'enabled: false' not in rest))
            self.launch_natives = nat
            sm = CFG_SAVE.search(body)
            self.launch_savefile = sm.group(1) if sm else ''

        elif rid == 'sp.dll_ver':
            mod = self.mod_for(source) or source
            first = mod not in self.dll_versions
            self.dll_versions[mod] = m.group(2)
            if first and len(self.dll_versions) <= 8:
                evs.append(self.note('%s: %s version %s' % (mod, m.group(1), m.group(2)), 'info', mark='·'))
        elif rid == 'sp.hooks':
            mod = self.mod_for(source) or source
            if mod not in self.hooks:
                self.hooks[mod] = True
                evs.append(self.note('%s installed its hooks on this game build' % mod, 'info', mark='·'))
        elif rid == 'sp.launch':
            if self.phase == 'start':
                evs += self._ph('me3', sec)
        elif rid == 'sp.native_ok':
            self.natives_logged.add(dll_file(m.group(1)).lower())
        return evs

    # ------------------------------------------------------------------ the process and the saves (live only)
    def modules_seen(self, names, profile_natives, profile_name, other=()):
        """What the pack found inside eldenring.exe. names: lower-case DLL file names."""
        self.mod_checks += 1
        first = self.modded is None
        self.modded = 'me3_mod_host.dll' in names
        if self.modded:
            self.host_seen = True
        self.loaded = [n for n in profile_natives if n.lower() in names]
        self.missing = [n for n in profile_natives if n.lower() not in names]
        self.other_modules = list(other)
        evs = []
        now = time.time()
        if not self.modded:
            if first:
                evs.append(self.note('VANILLA launch: me3_mod_host.dll is not in the game, so no Convergence files or DLLs '
                                     'are active (normal when started from Steam).', 'warn', mark='•', always=True))
            return evs
        if self.phase in ('start', 'me3'):
            evs += self._ph('loading', now)
        tot = len(self.loaded) + len(self.missing)
        if not self.missing:
            if first or self.mod_checks == 2:
                evs.append(self.note('MODDED launch: me3 is in the game and all %d natives from %s are loaded' % (tot, profile_name),
                                     'info', good=True, mark='★', always=True))
        elif self.mod_checks == 1:
            evs.append(self.note('MODDED launch, but %d of %d natives are not loaded yet: %s (checking again in a minute; '
                                 'some start late on purpose)' % (len(self.missing), tot, ', '.join(self.missing)), 'warn',
                                 always=True))
        else:
            r = NATIVES_MISSING
            evs += self.problem(r, r.re.search(', '.join(self.missing)), ', '.join(self.missing),
                                time.strftime('%H:%M:%S'), now, 'internal')
        return evs

    def on_save(self, ev):
        """Save sets (see Pack.save_sets): 'vanilla' = ER0000.sl2, 'convergence' = ER0000.<mod extension>."""
        name = ev.get('save') or ''
        now, ts = time.time(), time.strftime('%H:%M:%S')
        evs = []
        if ev.get('set') == 'vanilla':
            if (self.modded or (self.modded is None and self.host_seen)) and name not in self.vanilla_touched:
                self.vanilla_touched.append(name)
                evs += self.problem(VANILLA_WRITTEN, VANILLA_WRITTEN.re.search(name), name, ts, now, 'internal')
            return evs
        if ev.get('set') != 'convergence':
            return evs
        self.saves[name] = self.saves.get(name, 0) + 1
        self.last_save_t = now
        self.touch(now)
        if sum(self.saves.values()) == 1:
            evs += self._ph('ingame', now)
        if ev.get('size') and ev['size'] < (1 << 20):
            evs += self.problem(SAVE_SMALL, SAVE_SMALL.re.search(name), name, ts, now, 'internal')
        return evs

    # ------------------------------------------------------------------ results
    def sections(self):
        out = []
        prof = self.profile
        names = [n for n, e in self.launch_natives if e] if self.launch_natives is not None else \
            (prof.native_names() if prof is not None else [])
        if names:
            rows = []
            for n in names:
                stem = dll_name(n)
                state = '-' if self.modded is None else ('loaded' if n in self.loaded else 'NOT LOADED') if self.modded else 'vanilla run'
                hooks = 'hooks installed' if self.hooks.get(stem) else ''
                rows.append([n, state, self.dll_versions.get(stem, ''), hooks])
            pname = ('%s.me3' % self.launch_profile) if self.launch_profile else (prof.name if prof is not None else '?')
            out.append({'id': 'natives', 'title': 'Natives (DLL mods) in %s' % pname,
                        'head': ['DLL', 'in the game', 'version (log)', 'its log'], 'rows': rows,
                        'lines': [] if self.modded is not None else ['(the game was not looked at: the console was not running, Windows did not allow it, or not on Windows)']})
        rows = [[k, v] for k, v in sorted(self.saves.items())]
        lines = []
        if self.vanilla_touched:
            lines.append('VANILLA save written during a modded session: %s' % ', '.join(self.vanilla_touched))
        elif self.modded:
            lines.append('vanilla save untouched this session')
        out.append({'id': 'saves', 'title': 'Saves written this session', 'head': ['save', 'writes'] if rows else None,
                    'rows': rows, 'lines': lines, 'empty': 'no Convergence save written'})
        facts = []
        facts.append('launch: %s' % self.launch_text())
        if self.game_ver_logged:
            facts.append('game version (me3 log): %s' % self.game_ver_logged)
        if self.launch_natives is not None:
            facts.append('natives me3 passed to the game%s: %s' % (
                (' (profile %s)' % self.launch_profile) if self.launch_profile else '',
                ', '.join(n + ('' if e else ' (disabled)') for n, e in self.launch_natives) or 'none'))
        if self.natives_logged:
            facts.append('DLLs named as loaded in the logs: %s' % ', '.join(sorted(self.natives_logged)))
        if self.old_lines:
            facts.append('%d line(s) from earlier runs in appending logs were skipped' % self.old_lines)
        for src, (n, e, w) in sorted(self.src_counts.items()):
            facts.append('%-24s %5d lines, %d error(s), %d warning(s)' % (src, n, e, w))
        out.append({'id': 'facts', 'title': 'Logs and facts', 'lines': facts})
        return out

    def launch_text(self):
        prof = self.profile.name if self.profile is not None else '?'
        if self.modded is True:
            tot = len(self.loaded) + len(self.missing)
            return 'modded (me3 in the game), profile %s, %d of %d natives loaded%s' % (
                prof, len(self.loaded), tot, ('; NOT loaded: ' + ', '.join(self.missing)) if self.missing else '')
        if self.modded is False:
            return 'vanilla (no me3 in the game)'
        if self.host_seen:
            return 'modded according to the me3 log (the game process was not looked at)'
        return 'not determined'

    def cards(self):
        c = {'Launch': 'modded' if self.modded or (self.modded is None and self.host_seen) else 'vanilla' if self.modded is False else '?'}
        if self.modded:
            c['Natives'] = '%d / %d' % (len(self.loaded), len(self.loaded) + len(self.missing))
        c['Saves written'] = sum(self.saves.values())
        if self.modded or self.vanilla_touched:
            c['Vanilla save'] = 'WRITTEN' if self.vanilla_touched else 'untouched'
        return c

    def run_extra(self):
        return {'modded': self.modded if self.modded is not None else (True if self.host_seen else None),
                'profile': self.profile.name if self.profile is not None else None,
                'natives_loaded': len(self.loaded), 'natives_missing': list(self.missing),
                'save_writes': sum(self.saves.values()), 'vanilla_touched': list(self.vanilla_touched),
                'game_version_logged': self.game_ver_logged or None}
