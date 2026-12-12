"""Turns log lines into a session: phases with timings, grouped problems (NEW vs known), the mods behind them,
and a verdict. A game pack subclasses Analyzer for anything game-specific (headers, stack traces, crash blocks).
"""
import re, time

from .rules import fill
from .util import level_num

NUM_RE = re.compile(r'\b0x[0-9a-f]+\b|\b\d+(?:\.\d+)*\b', re.I)
PROBLEM_RE = re.compile(r"\b(error|exception|fail(?:ed|ure)?|crash|invalid|can't|cannot|could not|not found|missing|"
                        r"corrupt|unable)\b", re.I)


def norm_key(rule_id, text):
    """Same problem, different numbers -> same key (so it is counted, not repeated)."""
    return rule_id + '|' + NUM_RE.sub('#', text.strip().lower())[:160]


class Group:
    """One kind of problem in this session, counted."""
    __slots__ = ('key', 'rule', 'level', 'cat', 'title', 'explain', 'fix', 'msg', 'count', 'first_ts', 'last_ts', 'n',
                 'mod', 'new', 'source', 'refs', 'trace', 'expected', 'phase', 'script', 'sec')

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))
        self.count = self.count or 0
        self.refs = self.refs or []
        self.trace = self.trace or []

    def to_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


SKIP = object()


def merge_by_time(lines, keyfn):
    """[(source, line)] read from several logs -> the same lines in time order across the logs. keyfn(source, line) gives a
    line's time (seconds, any origin) or None (the line keeps the time of the line before it in its own log). Each log keeps
    its own order; a log whose clock jumps back by more than 12 hours is taken to have passed midnight. Keys may also be absolute
    (epoch seconds with the date): then no log is moved to another day."""
    last, off, out = {}, {}, []
    for i, (src, line) in enumerate(lines):
        try:
            k = keyfn(src, line)
        except Exception:
            k = None
        prev = last.get(src)
        if k is None:
            k = prev if prev is not None else -1.0
        else:
            k += off.get(src, 0)
            if prev is not None and k < prev - 43200:
                off[src] = off.get(src, 0) + 86400
                k += 86400
            if prev is not None:
                k = max(k, prev)
        last[src] = k
        out.append((k, i, src, line))
    # logs that start on either side of midnight: put each on the day of the first timed line read
    first = {}
    for k, _, src, _ in out:
        if k >= 0 and src not in first:
            first[src] = k
    ref = next(iter(first.values()), None)
    # (only for time-of-day keys: a pack whose keys carry the date, such as Hellgate's day logs, is already in order)
    shift = {src: (86400 if k < ref - 43200 else -86400 if k > ref + 43200 else 0) for src, k in first.items()} \
        if ref is not None and ref < 2 * 86400 else {}
    out = [((k + shift.get(src, 0)) if k >= 0 else k, i, src, line) for k, i, src, line in out]
    out.sort(key=lambda t: (t[0], t[1]))
    return [(src, line) for _, _, src, line in out]


class Analyzer:
    """Generic analyzer. Pack hooks (override in a subclass):

    split(source, line) -> (ts_seconds or None, ts_text, body)   timestamp parsing
    on_line(source, line, body, sec, ts) -> list of extra events headers, stack traces, crash blocks;
                                            return (SKIP, events) to stop the line here (it was consumed)
    attribute(group, match, body)                                extra mod attribution (new groups)
    after_group(group, is_new)                                   e.g. attach a stack trace collected earlier
    unmatched(source, body, sec, ts) -> events                   a line no rule matched
    reattribute()                                                the pack learned more (pre-flight done): redo attribution
    idle(idle_s) -> events                                       called live when no new line came (flush buffered entries,
                                                                 notice stalls); idle_s = seconds since the log last grew
    finish() -> events                                           end of the log: flush anything buffered
    on_save(ev) -> events                                        the save guard saw a save written (live sessions only)
    sections() -> [section]                                      game-specific tables for the summary and reports:
                                                                 {'id','title','head':[...],'rows':[[...]],'lines':[...],'empty'}
    cards() -> {label: value}                                    headline numbers for the report
    run_extra() -> {key: value}                                  extra fields stored with the run in history
    note(text, level) -> ('note', {...})                         a plain-language line for the live view (not a problem)
    PHASES = [(id, label), ...]   in order; 'closed' and 'crashed' are added automatically
    MARKERS = [(regex, phase_id, source or None), ...]
    CLEAN_EXIT = regex that marks a normal shutdown in the log (optional)
    merge_key(source, line) -> seconds or None   optional: the pack's logs share one clock, so lines read from several logs
                                                 at once are put in time order first (see merge_by_time)
    FATAL_FROM_RULES = True: any fatal-level rule ends the session as a crash. False: only the pack calls crash()
                       (for engines that write a dedicated crash block).
    Rule.collapse = 'Missing textures' groups every match per mod into one counted line with examples.
    """
    PHASES = [('start', 'Starting'), ('loading', 'Loading mods'), ('menu', 'Main menu'), ('ingame', 'In game')]
    MARKERS = []
    CLEAN_EXIT = None
    FATAL_FROM_RULES = True
    WALLCLOCK = True         # lines without a timestamp get the time they were read; False: the log's own clock only
    MAX_SHOWN = 3            # the first N lines of a group are shown live, the rest are counted

    def __init__(self, rules, known=None, ignore=None, expected=None):
        self.rules = rules
        self.known = set(known or ())
        self.ignore_ids = {x for x in (ignore or []) if re.fullmatch(r'[\w.\-]+', x)}
        self.ignore_res = [re.compile(x, re.I) for x in (ignore or []) if x not in self.ignore_ids]
        self.expected = expected or {}
        self.labels = dict(self.PHASES)
        self.labels.setdefault('closed', 'Closed')
        self.labels.setdefault('crashed', 'Crashed')
        self.markers = [(re.compile(rx, re.I) if isinstance(rx, str) else rx, ph, src) for rx, ph, src in self.MARKERS]
        self.clean_re = re.compile(self.CLEAN_EXIT, re.I) if isinstance(self.CLEAN_EXIT, str) else self.CLEAN_EXIT
        self.listeners = []
        # live runs: lines stamped before this (epoch s) are older runs left in an appended log. They are still read
        # for problems, but do not stretch the session's span (first_sec/last_sec, so length and load time).
        self.not_before = None
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self):
        self.groups = {}
        self.order = []
        self.lines = 0
        self.phase = 'start'
        self.crash_phase = None
        self.phase_log = [('start', None, time.time())]
        self.first_sec = None
        self.last_sec = None
        self.fatal = None
        self.clean = False
        self.unclassified = {}
        self.ignored = 0
        self.header = {}
        self.sources = set()
        self.last_group = None

    # ------------------------------------------------------------------ hooks
    def split(self, source, line):
        return None, '', line

    def on_line(self, source, line, body, sec, ts=None):
        return []

    def attribute(self, group, match, body):
        pass

    def after_group(self, group, is_new):
        pass

    def unmatched(self, source, body, sec, ts):
        if PROBLEM_RE.search(body):
            k = NUM_RE.sub('#', body.strip())[:200]
            self.unclassified[k] = self.unclassified.get(k, 0) + 1
        return []

    def reattribute(self):
        pass

    def idle(self, idle_s):
        return []

    def on_save(self, ev):
        return []

    def sections(self):
        return []

    def section(self, sid):
        return next((x for x in self.sections() if x.get('id') == sid), None)

    def cards(self):
        return {}

    def run_extra(self):
        return {}

    @staticmethod
    def note(text, level='info', **kw):
        return ('note', dict(kw, text=text, level=level))

    # ------------------------------------------------------------------ feeding
    def feed(self, line, source='log'):
        """One raw line -> list of events: ('phase', dict) or ('problem', Group, shown: bool)."""
        self.lines += 1
        self.sources.add(source)
        sec, ts, body = self.split(source, line)
        if sec is None and self.WALLCLOCK:
            sec = time.time()
        # (the floor is in epoch seconds; packs whose clock is seconds of the day or since start are not affected)
        if sec is not None and not (self.not_before and sec > 1e9 and sec < self.not_before):
            # several logs with their own clocks may interleave: the session spans the earliest to the latest time seen
            self.first_sec = sec if self.first_sec is None else min(self.first_sec, sec)
            self.last_sec = sec if self.last_sec is None else max(self.last_sec, sec)
        r = self.on_line(source, line, body, sec, ts)
        if isinstance(r, tuple) and r and r[0] is SKIP:
            return list(r[1] or [])
        evs = list(r or [])
        for rx, ph, src in self.markers:
            if (src is None or src == source) and rx.search(body):
                e = self.set_phase(ph, sec)
                if e:
                    evs.append(e)
        if self.clean_re is not None and self.clean_re.search(body):
            self.clean = True
            e = self.set_phase('closed', sec)
            if e:
                evs.append(e)
        rule, m = self.rules.classify(body, source)
        if rule is None:
            return evs + list(self.unmatched(source, body, sec, ts) or [])
        if rule.phase:
            e = self.set_phase(rule.phase, sec)
            if e:
                evs.append(e)
        return evs + self.problem(rule, m, body, ts, sec, source)

    def problem(self, rule, m, body, ts, sec, source, level=None):
        """Record one matched line. Packs call this directly for lines they assemble themselves (crash blocks)."""
        level = level or rule.level
        if level in ('noise', 'debug'):
            if level == 'debug':
                self._group(rule, m, body, ts, sec, source, level)
            return []
        if rule.id in self.ignore_ids or any(rx.search(body) for rx in self.ignore_res):
            self.ignored += 1
            return []
        g, shown = self._group(rule, m, body, ts, sec, source, level)
        evs = [('problem', g, shown)]
        if level == 'fatal' and self.FATAL_FROM_RULES and self.fatal is None:
            evs += self.crash(g, body, sec)
        return evs

    def crash(self, g, msg, sec, **extra):
        """The session ended in a crash, caused by group g (may be None). Returns the phase event, if any."""
        self.fatal = dict({'rule': g.rule if g else None, 'title': g.title if g else 'fatal error', 'msg': msg,
                           'phase': self.phase, 'mod': g.mod if g else None}, **extra)
        self.crash_phase = self.phase
        e = self.set_phase('crashed', sec)
        return [e] if e else []

    def _group(self, rule, m, body, ts, sec, source, level=None):
        level = level or rule.level
        title = fill(rule.title, m)
        if isinstance(rule.collapse, str):
            probe = Group(rule=rule.id, msg=body, source=source)
            probe.mod = rule.mod_from(m, body)
            try:
                self.attribute(probe, m, body)
            except Exception:
                pass
            key = rule.id + '|' + (probe.mod or '').lower()
        else:
            probe = None
            key = norm_key(rule.id, title if rule.collapse else body)
        g = self.groups.get(key)
        is_new = g is None
        if g is None:
            g = Group(key=key, rule=rule.id, level=level, cat=rule.cat, title=title,
                      explain=fill(rule.explain, m), fix=fill(rule.fix, m), msg=body[:500], first_ts=ts, n=self.lines,
                      source=source, new=bool(self.known) and key not in self.known, phase=self.phase, sec=sec)
            if probe is not None:
                ref = self._collapse_ref(rule, m, title, body)
                g.mod, g.script, g.refs = probe.mod, probe.script, [ref] + [r for r in probe.refs if r != ref][:2]
            else:
                g.mod = rule.mod_from(m, body)
                try:
                    self.attribute(g, m, body)
                except Exception as e:      # attribution must never break the log view
                    g.refs.append('(attribution failed: %s)' % e)
            exp = self.expected.get(rule.id) if isinstance(self.expected.get(rule.id), str) else None
            if not exp and g.mod and isinstance(self.expected.get('mod:' + g.mod.lower()), str):
                exp = self.expected['mod:' + g.mod.lower()]
            if exp:
                g.expected = exp
            self.groups[key] = g
            self.order.append(key)
        elif probe is not None:
            ref = self._collapse_ref(rule, m, title, body)
            if ref in g.refs:
                pass
            elif len(g.refs) < 12:
                g.refs.append(ref)
            elif len(g.refs) == 12:
                g.refs.append('...')
        g.count += 1
        g.last_ts = ts
        g.sec = sec
        if isinstance(rule.collapse, str):
            g.title = '%s (%d)%s' % (rule.collapse, g.count, (' from ' + g.mod) if g.mod else '')
        self.last_group = g
        try:
            self.after_group(g, is_new)
        except Exception:
            pass
        return g, (g.count == 1) if isinstance(rule.collapse, str) else (g.count <= self.MAX_SHOWN)

    @staticmethod
    def _collapse_ref(rule, m, title, body):
        """The example a collapsed group keeps for one match: the filled title, else the rule's key (or first) group, else the
        line. A fixed title such as "Missing textures" said nothing about which file."""
        if title != rule.title or m is None:
            return title if title != rule.title else body.strip()[:200]
        try:
            if 'key' in m.re.groupindex and m.group('key'):
                return m.group('key').strip()
            if m.re.groups and m.group(1):
                return m.group(1).strip()
        except (IndexError, AttributeError):
            pass
        return body.strip()[:200]

    def set_phase(self, ph, sec):
        if ph == self.phase or (self.phase in ('crashed',) and ph != 'closed'):
            return None
        if ph not in self.labels:
            self.labels[ph] = ph
        if sec is None:
            sec = self.last_sec
        cur = self.phase_log[-1][1] if self.phase_log else None
        if sec is not None and cur is not None and cur - 43200 < sec < cur - 1:
            # a line from another log that arrived late (a later read): it can't move the phase back in time.
            # (A jump back of more than 12 hours is a time-of-day clock passing midnight: that one goes through.)
            # The end of a run still counts, at the current phase's time.
            if ph not in ('crashed', 'closed', 'closing'):
                return None
            sec = cur
        self.phase = ph
        self.phase_log.append((ph, sec, time.time()))
        ev = ('phase', {'phase': ph, 'label': self.labels.get(ph, ph), 'sec': sec})
        for fn in self.listeners:
            try:
                fn('phase', ev[1])
            except Exception:
                pass
        return ev

    def finish(self):
        return []

    # ------------------------------------------------------------------ results
    def timeline(self):
        out = []
        log = self.phase_log
        for i, (ph, sec, _) in enumerate(log):
            nxt = log[i + 1][1] if i + 1 < len(log) else None
            if sec is None:
                sec = self.first_sec
            dur = (nxt - sec) if (nxt is not None and sec is not None) else None
            out.append({'phase': ph, 'label': self.labels.get(ph, ph), 'start': sec, 'duration': dur})
        return out

    def elapsed(self):
        if self.first_sec is None or self.last_sec is None:
            return None
        return max(0, self.last_sec - self.first_sec)

    def reached(self, ph):
        return any(p == ph for p, _, _ in self.phase_log)

    def verdict(self, process_running=None, exit_code=None, dumps=0):
        """-> (verdict, cause). verdict: running | clean | crash | problems | unknown."""
        if process_running:
            return 'running', 'The game is still running.'
        if self.fatal:
            where = self.labels.get(self.crash_phase, self.crash_phase)
            return 'crash', '%s (while: %s)%s' % (self.fatal['title'], where,
                                                 (' - mod: %s' % self.fatal['mod']) if self.fatal.get('mod') else '')
        if dumps:
            return 'crash', 'A crash dump was written.'
        if exit_code is not None and (exit_code & 0xFFFFFFFF) >= 0xC0000000:
            from .sysinfo import describe_exit
            return 'crash', 'The game died with %s in phase "%s".' % (describe_exit(exit_code), self.labels.get(self.phase, self.phase))
        if self.clean or exit_code == 0:
            errs = sum(1 for g in self.groups.values() if level_num(g.level) >= level_num('error'))
            if errs:
                return 'clean', 'Closed normally (%d error kind(s) logged on the way).' % errs
            return 'clean', 'Closed normally.'
        fat = [g for g in self.groups.values() if g.level == 'fatal']
        if fat:
            last = max(fat, key=lambda g: g.n if g.sec is None else (g.sec, g.n))
            return 'crash', 'The log ends after: %s. That is the most likely cause.' % last.title
        if exit_code is not None:
            from .sysinfo import describe_exit
            return 'problems', 'Ended with %s.' % describe_exit(exit_code)
        if not self.lines:
            return 'unknown', 'No log lines were read.'
        return 'unknown', 'The log stops in phase "%s" without a normal shutdown.' % self.labels.get(self.phase, self.phase)

    def top_groups(self, min_level='warn', limit=None):
        gs = [self.groups[k] for k in self.order if level_num(self.groups[k].level) >= level_num(min_level)]
        gs.sort(key=lambda g: (-level_num(g.level), not g.new, -g.count))
        return gs[:limit] if limit else gs

    def by_mod(self, min_level='warn'):
        out = {}
        for g in self.groups.values():
            if level_num(g.level) < level_num(min_level):
                continue
            k = g.mod or '(unattributed)'
            d = out.setdefault(k, {'kinds': 0, 'count': 0, 'worst': 'debug', 'new': 0})
            d['kinds'] += 1
            d['count'] += g.count
            d['new'] += 1 if g.new else 0
            if level_num(g.level) > level_num(d['worst']):
                d['worst'] = g.level
        return sorted(out.items(), key=lambda kv: (-level_num(kv[1]['worst']), -kv[1]['kinds']))

    def summary(self):
        return {'lines': self.lines, 'phase': self.phase, 'phase_label': self.labels.get(self.crash_phase or self.phase),
                'timeline': self.timeline(), 'elapsed': self.elapsed(), 'fatal': self.fatal, 'header': self.header,
                'groups': [g.to_dict() for g in self.top_groups('debug')],
                'by_mod': self.by_mod(), 'ignored': self.ignored, 'clean': self.clean,
                'unclassified': sorted(self.unclassified.items(), key=lambda kv: -kv[1])[:100],
                'sections': self.sections(), 'cards': self.cards()}
