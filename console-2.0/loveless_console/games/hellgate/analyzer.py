"""Hellgate: London log analysis.

The game writes one file per log kind per day (ERR20260226.log) and every run that day appends to it, starting with
"ERR Log Initialized -- Build Version [4756ba00000000]". Lines carry the time of day only; the day comes from the file name
(the pack passes it in). All kinds share one clock, so the console reads them in time order (merge_key) and a new
"Log Initialized" more than a few seconds after the last one starts a new run: the earlier runs of the day are dropped.

Phases: starting, loading data tables, menus (UI loaded), in game (game server attached), leaving (detached; the .hg1 save
is written then), and crashed (the game's own "wrote mini-dump" line).
"""
import re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur

TS = re.compile(r'^(\d\d):(\d\d):(\d\d)\.(\d{3}) (.*)$')
INIT = re.compile(r'^(\w+) Log Initialized -- Build Version \[([0-9a-fA-F]+)\]')
DAYNAME = re.compile(r'(\d{4})(\d\d)(\d\d)\.log$', re.I)


def day_of(path):
    """'.../ERR20260226.log' -> '2026-02-26' (or None)."""
    m = DAYNAME.search(path or '')
    return '%s-%s-%s' % m.groups() if m else None


class HellgateAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('loading', 'Loading data tables'), ('menu', 'Menus'), ('ingame', 'In game'),
              ('leaving', 'Leaving the game (saved)')]
    FATAL_FROM_RULES = True
    WALLCLOCK = False
    MAX_SHOWN = 3
    NEW_RUN_GAP_S = 5

    def __init__(self, rules, known=None, ignore=None, expected=None, days=None):
        self.days = dict(days or {})        # source -> 'YYYY-MM-DD' from the file name
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.run_start = None
        self.build = None
        self.runs_dropped = 0
        self.entered = []          # times a character entered the world
        self.left = []             # times it left (save written)
        self.missing = 0
        self.tables = 0
        self.dump_written = None
        self.saves_seen = []

    # ------------------------------------------------------------------ time
    def _sec(self, source, hh, mm, ss, ms):
        day = self.days.get(source) or time.strftime('%Y-%m-%d')
        try:
            return time.mktime(time.strptime('%s %s:%s:%s' % (day, hh, mm, ss), '%Y-%m-%d %H:%M:%S')) + int(ms) / 1000.0
        except ValueError:
            return None

    def split(self, source, line):
        m = TS.match(line or '')
        if not m:
            return None, '', (line or '').rstrip()
        hh, mm, ss, ms, body = m.groups()
        return self._sec(source, hh, mm, ss, ms), '%s:%s:%s' % (hh, mm, ss), body.rstrip()

    def merge_key(self, source, line):
        m = TS.match(line or '')
        return self._sec(source, *m.groups()[:4]) if m else None

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        m = INIT.match(body)
        if not m:
            return []
        if self.run_start is not None and sec is not None and sec - self.run_start > self.NEW_RUN_GAP_S:
            # an earlier run of the same day ended here: this is a new run, keep only it
            dropped = self.runs_dropped + 1
            known_days = self.days
            self.reset()
            self.days, self.runs_dropped = known_days, dropped
            self.first_sec = self.last_sec = sec
            self.lines = 1
            self.sources.add(source)
        if self.run_start is None or (sec is not None and sec > self.run_start + self.NEW_RUN_GAP_S):
            self.run_start = sec
        self.build = m.group(2)
        self.header['build'] = m.group(2)
        return SKIP, []

    def problem(self, rule, m, body, ts, sec, source, level=None):
        rid = rule.id
        if rid == 'hg.attach':
            self.entered.append(sec)
        elif rid == 'hg.detach':
            self.left.append(sec)
        elif rid == 'hg.missing':
            self.missing += 1
        elif rid == 'hg.excel':
            self.tables += 1
        elif rid == 'hg.dump':
            self.dump_written = sec
            evs = super().problem(rule, m, body, ts, sec, source, level)
            if self.fatal is not None:
                self.fatal['after_leaving'] = self.after_leaving()
            return evs
        return super().problem(rule, m, body, ts, sec, source, level)

    def after_leaving(self):
        """Seconds from the character leaving the world (the save) to the crash, when the crash came within 30 s of it."""
        if self.dump_written is None or not self.left:
            return None
        gap = self.dump_written - self.left[-1]
        return round(gap, 1) if 0 <= gap <= 30 else None

    def on_save(self, ev):
        self.saves_seen.append(ev)
        return [self.note('Save written: %s' % (ev.get('name') or ev.get('save') or 'a character'), 'info')]

    def finish(self):
        return []

    # ------------------------------------------------------------------ results
    def sections(self):
        rows = []
        for i, t in enumerate(self.entered):
            out = self.left[i] if i < len(self.left) else None
            rows.append([time.strftime('%H:%M:%S', time.localtime(t)) if t else '?',
                         time.strftime('%H:%M:%S', time.localtime(out)) if out else '-',
                         fmt_dur(out - t) if (out and t) else '-'])
        return [{'id': 'visits', 'title': 'Time in the world (enter / leave = save)', 'head': ['entered', 'left', 'played'],
                 'rows': rows, 'lines': [], 'empty': 'No character entered the world this run.'}]

    def cards(self):
        c = {'Missing data files': self.missing, 'Data tables loaded': self.tables}
        if self.build:
            c['Build'] = self.build
        gap = self.after_leaving()
        if gap is not None:
            c['Crash after leaving'] = '%s s' % gap
        return c

    def run_extra(self):
        return {'build': self.build, 'missing_files': self.missing, 'entered': len(self.entered), 'left': len(self.left),
                'crash_after_leaving_s': self.after_leaving()}
