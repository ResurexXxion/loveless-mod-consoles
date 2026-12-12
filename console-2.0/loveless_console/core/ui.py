"""The live console window, the same for every game.

Keys come from core.keymap (one standard keymap); a key's action is looked up as `do_<action>` here,
then as `action_<action>(ui)` on the game pack. Gamer view shows what a player needs; Dev view adds
rule ids, raw messages and traces.
"""
import os, sys, time, re, threading, shutil, subprocess, textwrap, traceback, zipfile

from .util import IS_WIN, fmt_dur, level_num, LEVELS, gb, now_stamp, read_text
from . import keymap, dumps, sysinfo, archive
from .pack import GamePack
from .history import verdict_label, cause_text
from .. import VERSION, BRAND, DISCORD, SITE

C = {'reset': '\033[0m', 'dim': '\033[90m', 'bold': '\033[1m', 'red': '\033[91m', 'yel': '\033[93m', 'grn': '\033[92m',
     'cyn': '\033[96m', 'mag': '\033[95m', 'blu': '\033[94m', 'wht': '\033[97m', 'bgred': '\033[41;97m',
     'ember': '\033[38;2;255;91;58m', 'amber': '\033[38;2;255;179;71m'}
LVL_C = {'fatal': 'bgred', 'error': 'red', 'warn': 'yel', 'info': 'cyn', 'debug': 'dim', 'noise': 'dim'}
VIEW_LEVELS = ['info', 'warn', 'error']


_ANSI = re.compile(r'\033\[[0-9;]*m')


def fit_width(text, width):
    """Cut text to `width` visible characters, keeping colour codes intact (they take no room).

    The status line is redrawn in place with '\r'; a line wider than the window wraps, and '\r' then only
    reaches back to its last row, so every redraw would leave the earlier rows behind."""
    if width <= 0:
        return ''
    out, seen, pos = [], 0, 0
    for m in _ANSI.finditer(text):
        chunk = text[pos:m.start()]
        if seen + len(chunk) > width:
            out.append(chunk[:width - seen])
            return ''.join(out) + (C['reset'] if _ANSI.search(text) else '')
        out.append(chunk)
        seen += len(chunk)
        out.append(m.group())
        pos = m.end()
    chunk = text[pos:]
    if seen + len(chunk) > width:
        out.append(chunk[:width - seen])
        return ''.join(out) + (C['reset'] if _ANSI.search(text) else '')
    out.append(chunk)
    return ''.join(out)


def status_width():
    # one short of the window: writing the last column leaves Windows' cursor in a pending wrap
    return max(20, shutil.get_terminal_size((120, 30)).columns - 1)


def enable_vt(title):
    if IS_WIN:
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            k.GetConsoleMode(h, ctypes.byref(mode))
            k.SetConsoleMode(h, mode.value | 0x0004)
            k.SetConsoleTitleW(title)
        except Exception:
            pass
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass


def open_path(p, cwd=None):
    try:
        if IS_WIN and cwd:
            # a script that expects to run from its own folder (cmd's "start" opens it in its own window)
            subprocess.Popen(['cmd.exe', '/c', 'start', '', p], cwd=cwd, creationflags=0x08000000)
        elif IS_WIN:
            os.startfile(p)
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', p])
        else:
            subprocess.Popen(['xdg-open', p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


class Keys:
    def __init__(self):
        self.ok = False
        if IS_WIN:
            import msvcrt
            self.m = msvcrt
            self.ok = True
        elif sys.stdin.isatty():
            import termios, tty, select
            self.termios, self.select, self.tty = termios, select, tty
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
            self.ok = True

    def get(self):
        if not self.ok:
            return None
        if IS_WIN:
            if self.m.kbhit():
                ch = self.m.getwch()
                if ch in ('\x00', '\xe0'):
                    self.m.getwch()
                    return None
                return ch
            return None
        r, _, _ = self.select.select([sys.stdin], [], [], 0)
        return sys.stdin.read(1) if r else None

    def wait(self, timeout=None):
        end = time.time() + timeout if timeout else None
        while end is None or time.time() < end:
            k = self.get()
            if k:
                return k
            time.sleep(0.05)
        return None

    def line(self, prompt):
        self.restore()
        try:
            return input(prompt)
        except EOFError:
            return ''
        finally:
            if not IS_WIN and self.ok:
                self.tty.setcbreak(self.fd)

    def restore(self):
        if not IS_WIN and self.ok:
            self.termios.tcsetattr(self.fd, self.termios.TCSADRAIN, self.old)


def overridden(pack, name):
    """True when the pack implements an optional GamePack method itself."""
    return getattr(type(pack), name, None) is not getattr(GamePack, name, None)


def live_postmortem(mon):
    """A post-mortem-shaped dict for the session in progress (for reports and sharing before the game closes)."""
    an = mon.an
    v, cause = an.verdict(process_running=bool(mon.proc) if IS_WIN else None)
    return {'run': {'verdict': v, 'cause': cause, 'phase_label': an.labels.get(an.crash_phase or an.phase),
                    'duration': an.elapsed(), 'start': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(an.first_sec)) if an.first_sec else None,
                    'errors': sum(1 for g in an.groups.values() if level_num(g.level) >= level_num('error')),
                    'new': sum(1 for g in an.groups.values() if g.new and level_num(g.level) >= level_num('warn')),
                    'game_version': mon.pack.game_version(mon.an), 'session_dir': mon.session.dir if mon.session else None},
            'analysis': an.summary(), 'dumps': [], 'events': [], 'saves': mon.session_saves, 'preflight': mon.pf,
            'reading': ['Session still in progress.']}


class ConsoleUI:
    def __init__(self, mon, opts=None):
        self.mon = mon
        self.pack = mon.pack
        self.o = dict(opts or {})
        st = mon.ctx.settings
        self.color = not self.o.get('nocolor') and (IS_WIN or sys.stdout.isatty())
        self.dev = bool(self.o.get('dev') or st.get('mode') == 'dev')
        self.min_level = self.o.get('min_level') or st.get('min_level', 'warn')
        if self.min_level not in VIEW_LEVELS:
            self.min_level = 'warn'
        self.raw = bool(self.o.get('raw') or st.get('raw'))
        self.routine = True
        self.include = re.compile(self.o['include'], re.I) if self.o.get('include') else None
        self.exclude = re.compile(self.o['exclude'], re.I) if self.o.get('exclude') else None
        self.status_shown = False
        self.status_len = 0
        self.lock = threading.RLock()
        self.progress = ''
        self.last_hang_note = 0
        self.keys_map = keymap.merge(self.pack.keys)
        self.available = self._available()
        mon.listeners.append(self.on_event)
        try:
            self.pack.ui_start(self)
        except Exception as e:
            self.o.setdefault('_ui_start_error', str(e))

    def _available(self):
        p, out = self.pack, set()
        for k, (label, action) in self.keys_map.items():
            out.add(action)
        if not overridden(p, 'preflight'):
            out -= {'preflight', 'preflight_rerun'}
        if not overridden(p, 'fingerprint'):
            out -= {'changes', 'bless'}
        if not overridden(p, 'keybind_clashes'):
            out.discard('keybinds')
        if not overridden(p, 'online_check'):
            out.discard('online')
        if not p.launch_target():
            out.discard('launch')
        if not self.mon.saves or not self.mon.saves.sets:
            out.discard('backup_saves')
        if self.mon.sampler is None:
            out.discard('vram')
        if not IS_WIN:
            out.discard('events')
        return out

    # ------------------------------------------------------------------ output helpers
    def c(self, name, text):
        return (C[name] + text + C['reset']) if self.color else text

    def out(self, text=''):
        with self.lock:
            if self.status_shown:
                self._clear_status()
            sys.stdout.write(text + '\n')
            sys.stdout.flush()

    def _clear_status(self):
        """Wipe the status line (caller holds the lock). If the window got narrower since it was drawn, the
        terminal has re-wrapped it over several rows: step up over those first, or the top rows stay behind."""
        if self.color:
            cols = max(1, shutil.get_terminal_size((120, 30)).columns)
            rows = -(-self.status_len // cols) if self.status_len else 1
            sys.stdout.write(('\033[%dA' % (rows - 1) if rows > 1 else '') + '\r\033[J')
        else:
            sys.stdout.write('\r' + ' ' * status_width() + '\r')
        self.status_shown = False

    def head(self, title):
        self.out(self.c('bold', '\n── %s ──' % title))

    def wrap(self, text, indent=6, color=None):
        w = max(60, shutil.get_terminal_size((120, 30)).columns - 2)
        for line in textwrap.wrap(str(text), w - indent) or ['']:
            self.out(' ' * indent + (self.c(color, line) if color else line))

    def counts(self):
        e = w = new = 0
        for g in self.mon.an.groups.values():
            n = level_num(g.level)
            if n >= level_num('error'):
                e += g.count
            elif n >= level_num('warn'):
                w += g.count
            if g.new and n >= level_num('warn'):
                new += 1
        return e, w, new

    def status(self):
        m, an = self.mon, self.mon.an
        parts = []
        if m.state == 'waiting':
            parts.append(self.c('dim', 'waiting for the game'))
        else:
            parts.append(self.c('red' if an.phase == 'crashed' else 'grn', an.labels.get(an.phase, an.phase)))
            if an.elapsed():
                parts.append(fmt_dur(an.elapsed()))
        e, w, new = self.counts()
        parts.append('%s %s %s' % (self.c('red', 'E%d' % e), self.c('yel', 'W%d' % w), self.c('cyn', 'NEW %d' % new)))
        if m.proc:
            parts.append('RAM %s MB%s' % (m.proc.get('mem_mb'), '' if m.proc.get('responding', True) else self.c('yel', ' not responding')))
        if m.sampler and m.sampler.last and m.proc:
            _, pb, tb = m.sampler.last
            v = pb or tb
            if v:
                z = m.thresholds.zone(gb(pb) if pb else None, gb(tb) if tb else None) if m.thresholds else 'green'
                parts.append(self.c({'red': 'red', 'yellow': 'yel'}.get(z, 'grn'), 'VRAM %.1f GB' % gb(v)))
        if m.gpu and m.gpu.get('temp_c') is not None:
            parts.append('GPU %d°C' % m.gpu['temp_c'])
        idle = m.tail.idle_s()
        if m.state == 'running' and idle and idle > 20 and an.phase not in ('ingame', 'closed', 'crashed'):
            parts.append(self.c('yel', 'log quiet %s' % fmt_dur(idle)))
        if m.pf_running:
            parts.append(self.c('dim', (self.progress or 'pre-flight...')[:40]))
        elif m.pf:
            pc = m.pf['counts']
            parts.append('pre-flight %s/%s' % (self.c('red', str(pc['error'])), self.c('yel', str(pc['warn']))))
        parts.append(self.c('mag', 'DEV') if self.dev else self.c('dim', 'GAMER'))
        if self.raw:
            parts.append(self.c('mag', 'RAW'))
        if m.paused:
            parts.append(self.c('yel', 'PAUSED'))
        parts.append(self.c('dim', '? keys'))
        with self.lock:
            line = fit_width(' | '.join(parts), status_width())
            if self.status_shown:
                self._clear_status()
            else:
                sys.stdout.write('\r\033[K' if self.color else '\r')
            sys.stdout.write(line)
            self.status_len = len(_ANSI.sub('', line))
            sys.stdout.flush()
            self.status_shown = True

    # ------------------------------------------------------------------ events from the monitor
    def on_event(self, kind, p):
        m = self.mon
        if kind == 'phase':
            t = (' after %s' % fmt_dur(m.an.elapsed())) if m.an.elapsed() is not None else ''
            self.out(self.c('red' if p.get('phase') == 'crashed' else 'grn', '── %s%s ──' % (p.get('label'), t)))
        elif kind == 'launch':
            self.out(self.c('bold', '\n══ New game launch ══'))
            if self.routine and m.session:
                self.out(self.c('dim', '   recording to %s' % m.session.dir))
        elif kind == 'process':
            if self.routine:
                self.out(self.c('dim', '   game process %s (pid %s)' % (p.get('name'), p.get('pid'))))
        elif kind == 'vram':
            col = 'red' if p['zone'] == 'red' else 'yel'
            self.out(self.c(col, '   video memory %.1f GB: %s' % (p['gb'], p['meaning'])))
        elif kind == 'process_exit':
            if p is not None:
                self.out(self.c('dim', '   game process ended: %s' % sysinfo.describe_exit(p)))
        elif kind == 'hang':
            if time.time() - self.last_hang_note > 300:
                self.last_hang_note = time.time()
                self.out(self.c('yel', '   the game has not responded for %s (Windows "not responding"). '
                                       'If it stays that way, press a to keep the logs before you close it.' % fmt_dur(p)))
        elif kind == 'save':
            if p.get('warning'):
                self.out(self.c('red', '   save "%s": %s' % (p['save'], p['warning'])))
            elif self.routine:
                note = '  backed up' if p.get('backup') else ('  (autosave, not backed up)' if p.get('auto') else '')
                self.out(self.c('grn', '   saved: %s' % p['save']) + self.c('dim', note))
        elif kind == 'preflight':
            c = p['counts']
            secs = (p.get('stats') or {}).get('seconds')
            self.out(self.c('bold', '── Pre-flight done%s: %d problem(s), %d warning(s), %d note(s) ── ' % (
                (' in %ss' % secs) if secs else '', c['error'], c['warn'], c['info'])) + self.c('dim', 'k for details'))
            for f in p['findings']:
                if f['level'] == 'error':
                    self.out('   ' + self.c('red', '✖ ' + f['title']))
        elif kind == 'progress':
            self.progress = p
        elif kind == 'postmortem':
            self.show_postmortem(p)
        elif kind == 'error':
            self.out(self.c('red', '! ' + str(p)))
        elif kind == 'line':
            self.show_line(*p)
        elif kind == 'info':
            if self.routine:
                self.out(self.c('dim', '   ' + str(p)))

    def passes(self, text):
        if self.include and not self.include.search(text):
            return False
        return not (self.exclude and self.exclude.search(text))

    def show_line(self, source, line, evs):
        if self.raw and line is not None and self.passes(line):
            tag = ('[%s] ' % source) if len(self.mon.tail.files) > 1 else ''
            self.out(self.c('dim', tag + line))
        for ev in evs:
            if ev[0] == 'phase':
                self.on_event('phase', ev[1])
                continue
            if ev[0] == 'note':
                self.show_note(ev[1])
                continue
            if ev[0] != 'problem':
                continue
            g, shown = ev[1], ev[2]
            if not shown:
                continue
            new_warn = g.new and level_num(g.level) >= level_num('warn')
            known_dev = self.dev and g.cat == 'known' and g.level == 'info'
            if level_num(g.level) < level_num(self.min_level) and not new_warn and not known_dev:
                continue
            if not self.passes(g.msg + ' ' + g.title):
                continue
            self.print_group(g, brief=not self.dev)

    def show_note(self, n):
        """A plain-language line from the game pack (mods loaded, world generated, evil biome...)."""
        lv = n.get('level', 'info')
        if lv in ('debug', 'noise') and not self.dev:
            return
        if lv == 'info' and not self.routine and not n.get('always'):
            return
        if not self.passes(n.get('text', '')):
            return
        col = n.get('color') or {'error': 'red', 'fatal': 'red', 'warn': 'yel', 'good': 'grn'}.get(lv, 'cyn')
        if n.get('good'):
            col = 'grn'
        self.out(self.c(col, '   %s %s' % (n.get('mark', '•'), n['text'])))
        for x in n.get('more') or []:
            self.wrap(x, 7, 'dim')

    def show_section(self, sec):
        if not sec:
            self.out(self.c('dim', '\n  nothing recorded yet'))
            return
        from .monitor import section_text
        lines = section_text(sec)
        self.head(lines[0])
        for l in lines[1:]:
            self.out(l)

    def print_group(self, g, brief=True):
        tag = self.c(LVL_C.get(g.level, 'wht'), '%-5s' % g.level.upper())
        new = self.c('red', ' NEW') if g.new and level_num(g.level) >= level_num('warn') else ''
        mod = self.c('mag', ' [%s]' % g.mod) if g.mod else ''
        cnt = self.c('dim', ' x%d' % g.count) if g.count > 1 else ''
        exp = self.c('dim', ' [expected: %s]' % g.expected) if g.expected else ''
        self.out('%s %s %s%s%s%s%s' % (self.c('dim', (g.last_ts or g.first_ts or '').ljust(8)[:12]), tag, g.title, cnt, new, mod, exp))
        # cat 'kb': a knowledge-base entry whose explanation is the point, so it is shown the first time each session
        if g.level == 'fatal' or not brief or g.new or (g.cat == 'kb' and g.count == 1):
            if g.explain and g.explain != g.title:
                self.wrap(g.explain, 15, 'dim')
            for r in g.refs or []:
                self.wrap('↳ ' + r, 15, 'cyn')
            if g.fix:
                self.wrap('→ ' + g.fix, 15, 'grn')
        if self.dev:
            self.out(self.c('dim', '               %s  [%s] line %s  %s' % (g.rule, g.source, g.n, (g.msg or '')[:200])))
            for t in (g.trace or [])[:8]:
                self.out(self.c('dim', '                 ' + t))

    def show_postmortem(self, pm, live=True):
        r = pm['run']
        v = r['verdict']
        col = 'grn' if (v == 'crash' and r.get('harmless_crash') and not r.get('hang')) else {'crash': 'red', 'clean': 'grn'}.get(v, 'yel')
        self.out('')
        self.out(self.c(col, '══════════════ POST-MORTEM: %s ══════════════' % verdict_label(r)))
        self.wrap(cause_text(r), 2)
        self.out('  reached %s%s, session %s, %d error kind(s), %d new' % (
            r.get('phase_label'), (' (start to in-game %s)' % fmt_dur(r['load_s'])) if r.get('load_s') else '',
            fmt_dur(r.get('duration')), r.get('errors', 0), r.get('new', 0)))
        if r.get('exit'):
            self.out('  process: ' + r['exit'])
        extra = []
        if r.get('ram_peak_mb'):
            extra.append('RAM peak %s MB' % r['ram_peak_mb'])
        if r.get('vram_peak'):
            extra.append('VRAM peak %s' % r['vram_peak'])
        if extra:
            self.out('  ' + ', '.join(extra))
        an = pm['analysis']
        if an.get('fatal'):
            self.wrap('stopped by: ' + (an['fatal'].get('msg') or '')[:400], 2, 'red')
            g = next((g for g in an.get('groups', []) if g['level'] == 'fatal'), None)
            if g:
                for x in g.get('refs') or []:
                    self.wrap('↳ ' + x, 10, 'cyn')
                if g.get('fix'):
                    self.wrap('→ ' + g['fix'], 10, 'grn')
        for d in pm.get('dumps') or []:
            self.out(self.c('red', '  dump: %s  [%s]' % (d.get('family_title'), d.get('file'))))
            if d.get('module'):
                self.out(self.c('dim', '        faulting module %s' % d['module']))
        for e in (pm.get('events') or [])[:6]:
            self.out(self.c('yel', '  windows: %s %s' % (e['time'][:19], e['title'])))
        if v != 'clean' and r.get('changes_since_good'):
            self.out(self.c('bold', '  changed since the last good run (%s):' % r.get('last_good')))
            for x in r['changes_since_good'][:12]:
                self.out('    ' + x)
            if len(r['changes_since_good']) > 12:
                self.out(self.c('dim', '    ... %d more (key u)' % (len(r['changes_since_good']) - 12)))
        if r.get('top_mods'):
            self.out('  most errors from: ' + ', '.join(r['top_mods']))
        warn_saves = [s for s in pm.get('saves') or [] if s.get('warning')]
        for s in warn_saves:
            self.out(self.c('red', '  save "%s": %s' % (s['save'], s['warning'])))
        self.out(self.c('bold', '  Reading of the evidence') + self.c('dim', ' (inferred, not proven):'))
        for x in pm.get('reading') or []:
            self.wrap('- ' + x, 4)
        if r.get('blessed'):
            self.out(self.c('grn', '  good run: this setup is remembered as "last good"'))
        if r.get('session_dir'):
            self.out(self.c('dim', '  saved in %s (report.html, summary, logs, dumps). w opens the report, S makes a shareable copy.' % r['session_dir']))
        self.out(self.c(col, '═' * 60))
        if live:
            self.out(self.c('dim', 'Waiting for the next launch. q to quit.'))

    # ------------------------------------------------------------------ screens (do_<action>)
    def do_help(self):
        self.head('%s %s: %s' % (BRAND, VERSION, self.pack.name))
        self.out(keymap.help_text(self.keys_map, self.available))
        hidden = sorted(k for k, (_, a) in self.keys_map.items() if a not in self.available)
        if hidden:
            self.out(self.c('dim', '  not available for this game or system: ' + ' '.join(hidden)))
        self.out(self.c('dim', '  help and updates: %s   Discord: %s' % (SITE, DISCORD)))

    def do_summary(self):
        an = self.mon.an
        self.head('Summary')
        for k, v in sorted((an.header or {}).items()):
            if v not in (None, ''):
                self.out('  %-14s %s' % (k, str(v)[:120]))
        e, w, new = self.counts()
        self.out('  phase: %s, %d lines read, %d error line(s), %d warning line(s), %d NEW kind(s), %d hidden by your ignore list' % (
            an.labels.get(an.phase, an.phase), an.lines, e, w, new, an.ignored))
        v, cause = an.verdict(process_running=bool(self.mon.proc) if IS_WIN else None)
        self.wrap('reading: ' + cause, 2)
        for g in an.top_groups('warn', 12):
            self.out('   %s x%-4d %s%s%s' % (self.c(LVL_C.get(g.level, 'wht'), '%-5s' % g.level), g.count, g.title[:90],
                                           self.c('red', ' NEW') if g.new else '', self.c('mag', ' [%s]' % g.mod) if g.mod else ''))
        if self.dev and an.unclassified:
            self.out(self.c('dim', '  lines that look like problems but match no rule (top 8):'))
            for k, n in sorted(an.unclassified.items(), key=lambda kv: -kv[1])[:8]:
                self.out(self.c('dim', '   x%-4d %s' % (n, k[:150])))

    def do_timeline(self):
        an = self.mon.an
        self.head('Load timeline')
        for t in an.timeline():
            now = t['phase'] == an.phase and self.mon.state == 'running' and t['phase'] not in ('closed', 'crashed')
            self.out('  %-24s %s' % (t['label'], fmt_dur(t['duration']) if t['duration'] else ('now' if now else '-')))
        runs = [r for r in self.mon.history.runs() if r.get('load_s')]
        if runs:
            ls = sorted(r['load_s'] for r in runs[-20:])
            self.out(self.c('dim', '  start to in-game over the last %d runs: best %s, typical %s, worst %s' % (
                len(ls), fmt_dur(ls[0]), fmt_dur(ls[len(ls) // 2]), fmt_dur(ls[-1]))))

    def do_recent(self, only_new=False):
        gs = self.mon.an.top_groups('warn')
        if only_new:
            gs = [g for g in gs if g.new]
        gs = [g for g in gs if self.passes(g.msg + ' ' + g.title)]
        self.head('%s (%d)' % ('NEW problems' if only_new else 'Problems this session', len(gs)))
        n = 60 if self.dev else 25
        for g in gs[:n]:
            self.print_group(g, brief=level_num(g.level) < level_num('error') and not g.new)
        if len(gs) > n:
            self.out(self.c('dim', '  ... %d more kinds (the report lists all: w)' % (len(gs) - n)))
        if not gs:
            self.out('  none')

    def do_recent_new(self):
        self.do_recent(True)

    def do_by_mod(self):
        self.head('Problems by mod')
        rows = self.mon.an.by_mod('warn')
        for mod, d in rows[:30]:
            self.out('  %s %-50s %3d kind(s) %5d line(s)%s' % (self.c(LVL_C.get(d['worst'], 'wht'), '%-5s' % d['worst']), mod[:50],
                                                            d['kinds'], d['count'], self.c('red', '  %d NEW' % d['new']) if d['new'] else ''))
        if not rows:
            self.out('  none')

    def do_preflight(self):
        m = self.mon
        p = m.pf
        if not p:
            why = ('running: ' + self.progress) if m.pf_running else ('failed: %s' % m.pf_error if m.pf_error else 'not run yet (K runs it)')
            self.out(self.c('dim', '\n  pre-flight ' + why))
            return
        secs = (p.get('stats') or {}).get('seconds')
        self.head('Pre-flight (%s%s)' % (p['when'], (', %ss' % secs) if secs else ''))
        for f in p['findings']:
            if f['level'] == 'info' and not self.dev and not f.get('fix'):
                continue
            self.out('  %s %s' % (self.c(LVL_C.get(f['level'], 'wht'), '%-5s' % f['level']), f['title']))
            if f.get('detail'):
                self.wrap(f['detail'], 8, 'dim')
            if f.get('fix'):
                self.wrap('→ ' + f['fix'], 8, 'grn')
            n = 12 if self.dev else 5
            for it in f.get('items', [])[:n]:
                self.out(self.c('dim', '        - ' + str(it)[:200]))
            if len(f.get('items', [])) > n:
                self.out(self.c('dim', '        ... %d more (full list in the report)' % (len(f['items']) - n)))
        st = p.get('stats') or {}
        if st and self.dev:
            self.out(self.c('dim', '  ' + ', '.join('%s %s' % (k, v) for k, v in st.items() if not isinstance(v, (list, dict)))))

    def do_preflight_rerun(self):
        self.out(self.c('dim', '  pre-flight started' if self.mon.start_preflight() else '  pre-flight already running'))

    def do_changes(self):
        fp = self.pack.fingerprint()
        if not fp:
            self.out(self.c('dim', '\n  could not read the current setup'))
            return
        old, ch = self.mon.baseline.changes(fp)
        if not old:
            self.out(self.c('dim', '\n  No "last good" setup yet. It is saved after a good run (10+ minutes in game, no crash), or press b.'))
            return
        self.head('Changed since the last good run (%s, %s)' % (old.get('when'), old.get('reason', '')))
        for _, t in ch[:80] or [('', 'nothing')]:
            self.out('  ' + t)
        if len(ch) > 80:
            self.out(self.c('dim', '  ... %d more' % (len(ch) - 80)))

    def do_bless(self):
        fp = self.pack.fingerprint()
        if not fp:
            self.out(self.c('red', '  could not read the current setup'))
            return
        self.mon.baseline.bless(fp, reason='manual (b)')
        self.out(self.c('grn', '  current setup remembered as "last good"'))

    def do_history(self):
        self.head('Run history')
        for l in self.mon.history.lines(20) or ['(no runs recorded yet)']:
            self.out('  ' + l)

    def do_dumps(self):
        self.head('Crash dumps')
        ps = dumps.find_dumps(self.pack.dump_dirs(), self.pack.dump_filter)
        lines, fam, _ = dumps.listing(ps[-20:], self.pack.dump_families, self.pack.dump_notes, self.pack.dump_readers,
                                      dev=self.dev)
        for l in lines:
            self.out('  ' + l)
        if fam:
            self.out(self.c('bold', '  by kind: ') + ', '.join('%s x%d' % kv for kv in sorted(fam.items(), key=lambda kv: -kv[1])))
        if not ps:
            self.out('  none found in: ' + '; '.join(d for d in self.pack.dump_dirs() if d))
            if IS_WIN:
                self.out(self.c('dim', '  Enable-CrashDumps.bat makes Windows keep a dump the next time the game crashes.'))

    def do_events(self):
        self.head('Windows events, last 24 h')
        evs = sysinfo.windows_events(24, self.pack.process_names, self.pack.extra_app_names)
        for e in evs[:25]:
            self.out('  %s %s' % (e['time'][:19], self.c('yel' if e.get('hardware') else 'wht', e['title'])))
            if e.get('meaning'):
                self.wrap(e['meaning'], 6, 'dim')
            if self.dev and e.get('detail'):
                self.wrap(e['detail'][:300], 6, 'dim')
        if not evs:
            self.out('  none found')

    def do_hardware(self):
        m = self.mon
        self.head('Hardware now')
        g = sysinfo.gpu_status()
        for a in sysinfo.gpu_adapters() or []:
            self.out('  GPU %s, %s, driver %s' % (a.get('name'), ('%.0f GB' % gb(a['vram_bytes'])) if a.get('vram_bytes') else 'memory unknown',
                                                 a.get('driver') or '?'))
        if g:
            self.out('  %d°C, %d%% load, %d/%d MB in use, %s W, driver %s' % (g['temp_c'], g['util'], g['mem_used'], g['mem_total'], g['power_w'], g['driver']))
        if m.sampler and m.sampler.samples:
            st = m.sampler.stats()
            if st.get('proc_peak'):
                self.out('  game video memory: peak %.1f GB, typical %.1f GB (%s)' % (gb(st['proc_peak']), gb(st['proc_median']), st['source']))
            elif st.get('total_peak'):
                self.out('  card video memory: peak %.1f GB (%s)' % (gb(st['total_peak']), st['source']))
        mi = sysinfo.machine_info()
        if mi:
            self.out('  RAM free %s of %s GB; RAM + page file free %s of %s GB' % (mi.get('ram_free_gb'), mi.get('ram_total_gb'),
                                                                            mi.get('commit_free_gb'), mi.get('commit_limit_gb')))
            if mi.get('commit_free_gb') is not None and mi['commit_free_gb'] < 4:
                self.out(self.c('yel', '  little room left in RAM + page file: games crash with out-of-memory. A larger page file helps.'))
        for key in ('game_dir', 'user_dir'):
            d = self.pack.p(key)
            if d and os.path.isdir(d):
                free = sysinfo.disk_free(d)
                if free is not None:
                    self.out('  free space where %s is: %.1f GB%s' % (key.replace('_', ' '), gb(free),
                                                                      self.c('yel', '  (low)') if free < 5 * 1024 ** 3 else ''))
        if m.proc:
            self.out('  game: %s MB now, peak %s MB, %s' % (m.proc.get('mem_mb'), m.ram_peak, 'responding' if m.proc.get('responding', True) else 'NOT responding'))
        v = sysinfo.windows_version()
        if v:
            self.out(self.c('dim', '  ' + v))

    def do_keybinds(self):
        self.head('Keybind clashes')
        lines = self.pack.keybind_clashes()
        for l in lines or ['none found']:
            self.out('  ' + l)

    def report_pm(self):
        return self.mon.postmortem or live_postmortem(self.mon)

    def do_report(self, open_it=True):
        from .report import render_session
        m = self.mon
        d = m.session.dir if m.session else m.ctx.data_dir
        p = os.path.join(d, 'report.html')
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(render_session(self.pack.name, self.report_pm(), m.history.runs()))
        self.out(self.c('grn', '  report written: ' + p))
        if open_it:
            open_path(p)
        return p

    def do_share(self):
        p = make_share_bundle(self.mon, self.report_pm())
        self.out(self.c('grn', '  shareable copy: ' + p))
        self.wrap('Your Windows user name, PC name, Steam IDs, e-mail addresses and IP addresses are replaced with placeholders. '
                  'Open report.html and skim it before you post it: the scrubber catches names and paths, not everything you might '
                  'consider private. Post the .zip in the Discord help channel: ' + DISCORD, 4, 'dim')
        open_path(os.path.dirname(p))

    def do_snapshot(self):
        m = self.mon
        s = m.session
        if not s:
            s = archive.Session(m.ctx.sessions_dir, label='manual')
        n = s.copy_logs(m.tail.paths(), force=True)
        self.out(self.c('grn', '  %d log file(s) copied to %s' % (n, s.dir)))

    def do_backup_saves(self):
        done = self.mon.saves.backup_all(include_auto=True)
        self.out(self.c('grn', '  %d save(s) copied to %s' % (len(done), self.mon.ctx.save_backup_dir)))

    def do_vram(self):
        m = self.mon
        th = m.thresholds
        self.head('Video memory ledger')
        if th:
            self.out(self.c('dim', '  card %s GB: yellow from %.1f GB, red from %.1f GB used by the game' % (
                m.card_gb or '?', th.yellow, th.red)))
        lines = m.ledger.lines(th) if th else []
        for l in lines or ['(no sessions measured yet)']:
            self.out('  ' + l)
        st = m.ctx.load_state()
        self.out(self.c('dim', '  label for the next sessions: %s' % (st.get('ledger_label') or '(none)')))
        txt = self.keys.line('  new label (e.g. "added texture pack"; Enter keeps it, "-" clears): ').strip()
        if txt:
            st = m.ctx.load_state()
            st['ledger_label'] = None if txt == '-' else txt[:40]
            m.ctx.save_state(st)
            self.out(self.c('grn', '  label set'))

    def do_online(self):
        if not self.mon.ctx.settings.get('online_checks'):
            self.out(self.c('dim', '\n  Online checks are off (nothing is sent anywhere unless you turn them on).'))
            if (self.keys.line('  Check online just this once? (y/n) ').strip().lower()[:1]) != 'y':
                return
        self.head('Online check')
        try:
            for l in self.pack.online_check() or ['nothing to report']:
                self.out('  ' + l)
        except Exception as e:
            self.out(self.c('red', '  online check failed: %s' % e))

    def do_launch(self):
        t = self.pack.launch_target()
        choices = self.pack.launch_choices()
        if len(choices) > 1:
            dflt = next((i for i, (_, c) in enumerate(choices) if c == t), 0)
            self.out('  Start which one?')
            for i, (label, _) in enumerate(choices):
                self.out(('  %d  %s' % (i + 1, label)) + (self.c('dim', '   (Enter)') if i == dflt else ''))
            ans = self.keys.line('  Pick 1-%d, Enter = %d, anything else = cancel: ' % (len(choices), dflt + 1)).strip()
            if not ans:
                i = dflt
            elif ans.isdigit() and 1 <= int(ans) <= len(choices):
                i = int(ans) - 1
            else:
                self.out(self.c('dim', '  not launched'))
                return
            t = choices[i][1]
            self.pack.remember_launch(t)
        if not t:
            self.out(self.c('yel', '  nothing to launch for this game'))
            return
        why = self.pack.launch_check()
        if why:
            self.wrap(why, 2, 'yel')
            if (self.keys.line('  Launch anyway? (y/n) ').strip().lower()[:1]) != 'y':
                self.out(self.c('dim', '  not launched'))
                return
        ok = open_path(t, self.pack.launch_cwd())
        self.out(self.c('dim', '  starting %s' % t) if ok else self.c('red', '  could not start %s' % t))

    def do_toggle_view(self):
        self.dev = not self.dev
        self.mon.o['dev'] = self.dev
        self.out(self.c('dim', '  %s view: %s' % ('Dev' if self.dev else 'Gamer', 'rule ids, raw messages and traces' if self.dev
                                                  else 'what you need to act on, explained')))

    def do_cycle_level(self):
        i = (VIEW_LEVELS.index(self.min_level) + 1) % len(VIEW_LEVELS)
        self.min_level = VIEW_LEVELS[i]
        self.out(self.c('dim', '  showing %s and above (NEW warnings always show)' % self.min_level))

    def do_toggle_noise(self):
        self.routine = not self.routine
        self.out(self.c('dim', '  routine messages (saves, process, archive) %s' % ('shown' if self.routine else 'hidden')))

    def do_toggle_raw(self):
        self.raw = not self.raw
        self.mon.ctx.remember('raw', self.raw)
        self.out(self.c('dim', '  raw log lines %s (remembered for next time)' % ('on' if self.raw else 'off')))

    def do_pause(self):
        self.mon.paused = not self.mon.paused
        self.out(self.c('dim', '  %s' % ('paused (nothing is lost: the log is read on resume)' if self.mon.paused else 'resumed')))

    def do_clear(self):
        os.system('cls' if IS_WIN else 'clear')

    def _filter(self, which):
        txt = self.keys.line('  %s filter regex (empty = off): ' % which)
        try:
            rx = re.compile(txt, re.I) if txt.strip() else None
        except re.error as e:
            self.out(self.c('red', '  bad regex: %s' % e))
            return
        setattr(self, which, rx)
        self.out(self.c('dim', '  %s filter %s' % (which, ('= ' + txt) if rx else 'off')))

    def do_filter_include(self):
        self._filter('include')

    def do_filter_exclude(self):
        self._filter('exclude')

    def do_open_data(self):
        open_path(self.mon.ctx.data_dir)

    def do_info(self):
        m = self.mon
        self.head('Setup')
        for l in self.pack.info_lines():
            self.out('  ' + l)
        for src, p in sorted(m.tail.paths().items()):
            self.out('  %-12s %s' % ('log ' + src if len(m.tail.paths()) > 1 else 'log', p))
        self.out('  %-12s %s' % ('data', m.ctx.data_dir))
        self.out('  %-12s %s' % ('session', m.session.dir if m.session else '-'))
        if self.pack.tied_to:
            self.out('  %-12s %s' % ('made for', self.pack.tied_to))
        self.out(self.c('dim', '  Settings: %s (edit, then restart the console). "paths" overrides any path above.' % m.ctx.settings_path))
        if m.ctx.settings_error:
            self.out(self.c('red', '  ' + m.ctx.settings_error))

    # ------------------------------------------------------------------ main loop
    def run(self):
        m, p = self.mon, self.pack
        enable_vt('%s: %s' % (p.short, BRAND))
        self.keys = Keys()
        self.out(self.c('ember', '♥ ') + self.c('bold', '%s %s' % (BRAND, VERSION)) + self.c('amber', '  %s' % p.name) +
                 self.c('dim', '  by Loveless Gaming'))
        self.out(self.c('dim', '  read-only toward the game and your mods; writes only to %s' % m.ctx.data_dir))
        if p.tied_to:
            self.out(self.c('dim', '  made for %s' % p.tied_to))
        if m.ctx.settings_error:
            self.out(self.c('red', '  ' + m.ctx.settings_error))
        if not p.is_installed():
            self.out(self.c('yel', '  %s was not found. Set its folder under "paths" in %s' % (p.name, m.ctx.settings_path)))
        how = m.attach_existing()
        if how == 'running':
            self.out(self.c('grn', '  the game is running: reading its log from the start'))
        elif how == 'previous':
            v, cause = m.an.verdict(process_running=False if IS_WIN else None)
            self.out(self.c('dim', '  last session in the log: %s, reached %s. %s' % (v, m.an.labels.get(m.an.phase), '' if v == 'clean' else cause)))
            self.out(self.c('dim', '  (s, e and x show it; w writes its report)'))
        else:
            self.out(self.c('dim', '  no log yet; it appears when the game starts'))
        m.start_background_pollers()
        m.start_preflight()
        self.out(self.c('dim', '  ? for keys. Start the game whenever you like%s.\n' % (' (or press L)' if 'launch' in self.available else '')))
        last_status, errors = 0, 0
        try:
            while True:
                try:
                    m.tick()            # lines arrive through on_event('line') in order with phases
                    ch = self.keys.get()
                    if ch and not self.key(ch):
                        break
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    errors += 1      # never let one bad line or screen take the console down
                    self.out(self.c('red', '! console error (%s: %s); still running' % (type(e).__name__, e)))
                    if self.dev or errors < 3:
                        self.out(self.c('dim', traceback.format_exc()[-1500:]))
                if time.time() - last_status > 1:
                    self.status()
                    last_status = time.time()
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            self.keys.restore()
            if m.state == 'running' and m.session:
                m.session.copy_logs(m.tail.paths(), force=True)
            self.out(self.c('dim', 'bye'))

    def key(self, ch):
        m = self.mon
        if ch not in self.keys_map:
            return True
        label, action = self.keys_map[ch]
        if action == 'quit':
            if m.state == 'running' and m.proc:
                self.out(self.c('yel', 'The game is still running; this session will not get a post-mortem. Quit anyway? (y/n)'))
                return (self.keys.wait() or 'n').lower() != 'y'
            return False
        if action not in self.available:
            self.out(self.c('dim', '  %s: not available for %s' % (label, self.pack.name)))
            return True
        fn = getattr(self, 'do_' + action, None)
        if fn:
            fn()
        else:
            fn = getattr(self.pack, 'action_' + action, None)
            if fn:
                fn(self)
            else:
                self.out(self.c('dim', '  %s: not implemented' % label))
        return True


# ------------------------------------------------------------------ share for help
def make_share_bundle(mon, pm, logs=None, log_lines=3000):
    """A zip with a scrubbed report, summary and the end of each log, for posting in a help channel."""
    from .scrub import Scrubber
    from .report import render_session
    from .monitor import postmortem_text
    pack = mon.pack
    sc = Scrubber(extra_words=getattr(pack, 'scrub_words', lambda: ())())
    spm = sc.scrub_obj(pm)
    d = os.path.join(mon.ctx.sub('share'), now_stamp())
    os.makedirs(d, exist_ok=True)
    files = {'report.html': render_session(pack.name, spm, [sc.scrub_obj(r) for r in mon.history.runs()[-20:]], scrubbed=True),
             'summary.txt': sc.scrub('\n'.join(postmortem_text(pack, spm)) + '\n')}
    for src, p in (logs or mon.tail.paths() or {}).items():
        try:
            txt = read_text(p)
        except OSError:
            continue
        tail = '\n'.join(txt.splitlines()[-log_lines:])
        files['log-%s.txt' % re.sub(r'[^\w.-]', '_', src)] = sc.scrub(tail)
    if pm.get('preflight'):
        from .report import render_preflight
        files['preflight.html'] = render_preflight(pack.name, sc.scrub_obj(pm['preflight']))
    for name, text in files.items():
        with open(os.path.join(d, name), 'w', encoding='utf-8') as fh:
            fh.write(text)
    zp = d + '.zip'
    with zipfile.ZipFile(zp, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in files:
            z.write(os.path.join(d, name), '%s-%s/%s' % (pack.id, os.path.basename(d), name))
    return zp
