"""tModLoader log analysis: client.log (multi-line entries), Natives.log (native crashes) and terrariasteamclient.log.

Adds to the core: phases from launch to in-world, a mod-load profiler, world-generation attempts with the pass that
failed and why, world loads, caught exceptions grouped by the mod that threw them, mod-browser downloads, and a
summary of a native stack overflow.
"""
import re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur
from .rules import (SPECIAL, SYS_TAGS, SYS_NS, HEAD_RE, FRAME_RE, NATIVE_FRAME_RE, EXC_RE, SRC_RE, VANILLA_SRC, EVIL_PASS,
                    match_known_exc)

NEEDS_MORE = re.compile(r'^(Silently Caught Exception|A problem was encountered during world generation|Options : \{|Main engine crash)')
LEVELS = {'DEBUG': 0, 'INFO': 1, 'WARN': 2, 'ERROR': 3, 'FATAL': 3}


def owner_of(lines):
    """The mod behind an exception: the first stack frame whose root namespace is not the game or the runtime."""
    for l in lines:
        m = FRAME_RE.match(l)
        if m and m.group('ns') not in SYS_NS:
            return m.group('ns'), m.group('full')[:120]
    return '', ''


def exc_type(lines):
    for l in lines:
        x = l.strip()
        m = EXC_RE.match(x)
        if m:
            t = re.sub(r'^System\.(Collections\.Generic\.)?', '', m.group(1))
            return t, x[len(m.group(1)):].lstrip(': ')[:140]
    return 'exception', ''


def src_line(lines):
    for l in lines:
        m = SRC_RE.search(l)
        if m:
            f = re.sub(r'^.*[\\/]', '', m.group('f'))
            if not VANILLA_SRC.search(f):
                return '%s:%s' % (f, m.group('n'))
    return ''


class Entry:
    __slots__ = ('ts', 'sec', 'thread', 'lvl', 'tag', 'msg', 'more', 'at')

    def __init__(self, ts, sec, thread, lvl, tag, msg):
        self.ts, self.sec, self.thread, self.lvl, self.tag, self.msg = ts, sec, thread, lvl, tag, msg
        self.more = []
        self.at = time.time()


class TmlAnalyzer(Analyzer):
    PHASES = [('start', 'Starting tModLoader'), ('finding', 'Finding mods'), ('loading', 'Loading mods'),
              ('adding', 'Adding mod content'), ('finalizing', 'Finalizing mods'), ('menu', 'Main menu'),
              ('worldgen', 'Generating world'), ('savingnew', 'Saving new world'), ('saving', 'Saving world'),
              ('loadworld', 'Loading world'), ('ingame', 'In world'), ('closed', 'Shutting down (clean)')]
    FATAL_FROM_RULES = True
    WALLCLOCK = False
    MAX_SHOWN = 2

    def __init__(self, rules, known=None, ignore=None, expected=None, enabled=None, prev_loads=None):
        self.enabled = set(enabled or ())
        self.prev_loads = list(prev_loads or [])       # mod load seconds of earlier runs (history)
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.pend = None
        self._day = 0
        self._prev_tod = None
        self.cont_noise = 0
        self.selected, self.selected_from = {}, {}
        self.sandboxed = self.mods_n = self.add_idx = 0
        self.add_cur, self.add_cur_t = '', None
        self.add_times = {}
        self.load_start = None
        self.load_ms = 0
        self.reloads = 0
        self.load_done = False
        self.loaded_mods, self.loaded_disp = {}, {}
        self.disabled = []
        self.gens, self.gen = [], None
        self.worlds, self.wload = [], None
        self.in_world = self.player = ''
        self.caught = {}             # sig -> dict
        self.known_lines = 0
        self.downloads, self.dl_pending = [], None
        self.shutdown = self.steam_lost = False
        self.engine_crash = ''
        self.native = None
        self.native_told = -1
        self.leaks = 0
        self.tml_ram = 0.0
        self.guard = {'loaded': False, 'hooked': 0, 'dropped': [], 'loops': [], 'loopguard': False}
        self.gen_abort = False
        self.abort_noise = 0
        self.qwerty = ''
        self.recent3 = ''

    # ------------------------------------------------------------------ helpers
    def _rule_problem(self, rid, text, ts, sec, mod=None, trace=None, refs=None, level=None):
        """Raise one of the internal rules with a text the analyzer built."""
        rule = self.rules.by_id[rid]
        m = rule.re.search(text)
        evs = self.problem(rule, m, text, ts, sec, 'client', level=level)
        g = next((e[1] for e in evs if e[0] == 'problem'), None)
        if g is not None and g.count == 1:
            if mod and not g.mod:
                g.mod = mod
            if trace:
                g.trace = [t.strip() for t in trace[:10]]
            for r in refs or []:
                if r and r not in g.refs:
                    g.refs.append(r)
        return evs

    def problem(self, rule, m, body, ts, sec, source, level=None):
        evs = super().problem(rule, m, body, ts, sec, source, level)
        if rule.cat == 'known':
            self.known_lines += 1
            evs = [('problem', e[1], e[1].count == 1) if e[0] == 'problem' else e for e in evs]    # explained once, then counted
        return evs

    def _ph(self, ph, sec, label=None):
        if label:
            self.labels[ph] = label
        e = self.set_phase(ph, sec)
        return [e] if e else []

    def _tod(self, h, mi, s, frac):
        tod = int(h) * 3600 + int(mi) * 60 + int(s) + (float('0.' + frac) if frac else 0.0)
        if self._prev_tod is not None and tod < self._prev_tod - 12 * 3600:
            self._day += 86400
        self._prev_tod = tod
        return tod + self._day

    # ------------------------------------------------------------------ feeding
    def split(self, source, line):
        m = HEAD_RE.match(line)
        if m:
            sec = self._tod(m.group(1), m.group(2), m.group(3), m.group(4))
            return sec, '%s:%s:%s.%s' % (m.group(1), m.group(2), m.group(3), (m.group(4) or '000')[:3]), line
        return None, '', line

    def on_line(self, source, line, body, sec, ts=None):
        line = line.rstrip('\r')
        if source == 'natives':
            return SKIP, self._native(line)
        m = HEAD_RE.match(line)
        if source == 'steam':
            if 'closed unexpectedly' in line:
                self.steam_lost = True
                msg = m.group(8) if m else line
                return SKIP, self._rule_problem('steam.lost', msg, ts, sec)
            return SKIP, []
        if m:
            evs = self.flush()
            self.pend = Entry(ts, sec, m.group(5), LEVELS.get(m.group(6).upper(), 1), m.group(7), m.group(8))
            if not (NEEDS_MORE.match(self.pend.msg) or self.pend.lvl >= 3):
                evs += self.flush()
            return SKIP, evs
        if self.pend is not None:
            if len(self.pend.more) < 120 and line.strip():
                self.pend.more.append(line)
            self.pend.at = time.time()
            return SKIP, []
        self.cont_noise += 1         # continuation of an entry already handled (JSON dump, long stack)
        return SKIP, []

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
        n = self.native
        if n and n['kind'] and self.native_told < n['frames'] and time.time() - n['at'] >= 2:
            self.native_told = n['frames']
            evs += [self.note(l, 'error', mark='!') for l in self.native_summary()]
        g = self.gen
        if g and not g['result'] and self.phase == 'worldgen' and not g['stall'] and g.get('pass_wall') and time.time() - g['pass_wall'] >= 90:
            g['stall'] = True
            msg = 'last step: "%s".' % g['pass'].rstrip('.')
            if 'Generating A Pyramid' in g['pass'] and 'ContinentOfJourney' in self.enabled:
                msg += (" The next step is Homeward Journey's Shadow Wall (\"Forming the Barrier\" on screen), which normally takes about a "
                        'second. A long wait here is its framing loop.')
            else:
                msg += ' Some passes are slow on large worlds; if it stays like this for several minutes, it is probably stuck.'
            evs += self._rule_problem('gen.stall', msg, None, self.last_sec)
        return evs

    def finish(self):
        evs = self.flush()
        n = self.native
        if n and n['kind'] and self.fatal is not None and not self.fatal.get('mod'):
            once = [k for k in n['order'] if n['mods'][k] <= 5]
            rep = sorted(n['mods'].items(), key=lambda kv: -kv[1])
            first = once[-1] if once else (rep[0][0] if rep else '')
            if first:
                self.fatal['mod'] = first.split('.')[0]
        if n and n['kind'] and self.native_told < n['frames']:
            self.native_told = n['frames']
            evs += [self.note(l, 'error', mark='!') for l in self.native_summary()]
        return evs

    # ------------------------------------------------------------------ one client.log entry
    def entry(self, p):
        key = '[%s] %s' % (p.tag, p.msg)
        g = self.gen
        if g is not None and not g['result'] and p.lvl == 1 and (
                (p.tag == 'tML' and p.thread == 'Main Thread' and not re.match(r'^(IL)?Hook |Generation of |A problem was', p.msg))
                or p.tag == 'StatusText'):
            return self.gen_pass(p)
        for sid, rx in SPECIAL:
            m = rx.search(key)
            if m:
                return self.special(sid, m, p) or []
        rule, m = self.rules.classify(key, 'client')
        if rule is not None:
            return self.problem(rule, m, key, p.ts, p.sec, 'client')
        if p.lvl >= 3:
            owner, frame = owner_of(p.more)
            mod = owner or (p.tag if p.tag not in SYS_TAGS else None)
            refs = ['stack: %s %s' % (owner, frame)] if owner else []
            k = match_known_exc(p.msg + '\n' + '\n'.join(p.more)) if p.more else None
            if k:
                refs.append('known pattern: %s. %s' % k)
            return self._rule_problem('tml.error', key, p.ts, p.sec, mod=mod, trace=p.more, refs=refs)
        if p.lvl == 2:
            return self._rule_problem('tml.warn', key, p.ts, p.sec, mod=p.tag if p.tag not in SYS_TAGS else None)
        return []

    # ------------------------------------------------------------------ lifecycle lines
    def special(self, sid, m, p):
        sec, ts, h = p.sec, p.ts, self.header
        if sid == 'start':
            h['tModLoader'] = m.group('v').split('|')[0]
            return self._ph('start', sec)
        if sid in ('os', 'cpu', 'savedir', 'quota', 'adapter', 'maxres'):
            h[{'os': 'OS', 'cpu': 'CPU / RAM', 'savedir': 'Save folder', 'quota': 'Steam Cloud quota', 'adapter': 'GPU',
               'maxres': 'Max resolution'}[sid]] = m.group('v')
            return []
        if sid == 'finding':
            # tML also runs "Finding Mods" when the Mods menu opens; only the first one is a phase
            if self.load_ms or self.sandboxed or self.phase in ('finding', 'loading'):
                return []
            self.load_start = sec
            return self._ph('finding', sec)
        if sid == 'recent3':
            first = not self.recent3
            self.recent3 = h['Recently updated'] = m.group('v')
            return [self.note('most recently updated Workshop mods: ' + m.group('v'))] if first else []
        if sid == 'selected':
            self.selected[m.group('m')] = m.group('v')
            self.selected_from[m.group('m')] = m.group('f')
            if m.group('f') != 'Workshop':
                return [self.note('local mod: %s %s' % (m.group('m'), m.group('v')))]
            return []
        if sid == 'sandbox':
            evs = []
            if self.sandboxed == 0 or self.load_done:
                if self.load_done:
                    self.reloads += 1
                    evs += self._rule_problem('reload', str(self.reloads), ts, sec)
                self.load_done = False
                self.sandboxed = self.add_idx = self.mods_n = 0
                self.add_times, self.add_cur = {}, ''
                self.disabled, self.loaded_disp, self.loaded_mods = [], {}, {}
                if self.load_start is None:
                    self.load_start = sec
                evs += self._ph('loading', sec)
            self.sandboxed += 1
            self.loaded_mods[m.group('m')] = m.group('v') or ''
            from .mods import norm_name
            if m.group('d'):
                self.loaded_disp[norm_name(m.group('d'))] = m.group('m')
            self.loaded_disp[norm_name(m.group('m'))] = m.group('m')
            return evs
        if sid == 'dlstart':
            self.dl_pending = {'name': m.group('n').strip(), 'ts': ts, 'loaded': None}
            return []
        if sid == 'dldone':
            if self.dl_pending:
                d, self.dl_pending = self.dl_pending, None
                self.downloads.append(d)
                return [self.note('downloaded from the mod browser: %s (it loads only once it is enabled and the mods reload)' % d['name'])]
            return []
        if sid == 'leak':
            self.leaks += 1
            return self._rule_problem('reload.leak', m.group('m'), ts, sec) if self.leaks == 1 else []
        if sid == 'adding':
            evs = []
            if self.add_idx == 0:
                self.mods_n = max(self.sandboxed, 1)
                evs += self._ph('adding', sec)
            evs += self._close_add(sec)
            self.add_idx += 1
            self.add_cur, self.add_cur_t = m.group('m'), sec
            return evs
        if sid == 'finalize':
            if self.add_cur:
                evs = self._close_add(sec)
                self.add_cur = ''
                return evs + self._ph('finalizing', sec)
            return []
        if sid == 'loaddone':
            return self._load_done(m, sec, ts)
        if sid == 'disabling':
            self.disabled.append(m.group('m'))
            return self._rule_problem('mod.disabled', m.group('m'), ts, sec, mod=m.group('m'))
        if sid == 'ram':
            self.tml_ram = float(m.group('gb'))
            return self._rule_problem('ram.high', m.group('gb'), ts, sec) if self.tml_ram >= 24 else []
        if sid == 'gencreate':
            g = {'seed': m.group('seed'), 'w': m.group('w'), 'h': m.group('h'), 'expert': m.group('x'), 'name': '', 'evil': '',
                 'start': sec, 'pass': '', 'pass_t': None, 'passes': 0, 'slow': [], 'result': '', 'fail_pass': '', 'cause': '',
                 'took': '', 'guard': None, 'aborted': False, 'abort_note': '', 'stall': False, 'pass_wall': time.time()}
            self.gen = g
            self.gens.append(g)
            return [self.note('WORLD GENERATION #%d   seed %s   %sx%s' % (len(self.gens), g['seed'], g['w'], g['h']), mark='▶', always=True)] \
                + self._ph('worldgen', sec)
        if sid == 'genname':
            if self.gen:
                self.gen['name'] = m.group('n')
                return [self.note('world name: ' + m.group('n'))]
            return []
        if sid == 'gendone':
            g = self.gen
            if not g:
                return []
            self._close_pass(sec)
            g['result'], g['took'] = 'OK', m.group('t')
            g['evil'] = g['evil'] or m.group('e')
            more = ['slow passes: ' + ', '.join(g['slow'][:6])] if g['slow'] else []
            return [self.note('WORLD GENERATED: %s (%s) in %s, %d passes' % (g['name'], m.group('e'), g['took'], g['passes']),
                              'info', good=True, mark='✔', always=True, more=more)] + self._ph('savingnew', sec)
        if sid == 'genfail':
            return self._gen_failed(p)
        if sid == 'guardgen':
            b, c = int(m.group('b')), int(m.group('c'))
            sk = int(m.group('s')) if m.group('s') else 0
            if self.gen:
                self.gen['guard'] = (b, c, sk)
            msg = 'World Gen Guard: blocked %d off-map tile placements, cut %d runaway TileFrame chains' % (b, c)
            if m.group('s'):
                msg += ', skipped %d repeated tile checks' % sk
            if sk:
                msg += ' (a framing loop was stopped%s)' % ('; looping: ' + m.group('lt') if m.group('lt') else '')
            elif c:
                msg += ' (a Shadow-Wall-type chain reaction was stopped)'
            return [self.note(msg, color='mag')]
        if sid == 'guardloop':
            t = '%s at (%s, %s)' % (m.group('t'), m.group('x'), m.group('y'))
            self.guard['loops'].append(t)
            return self._rule_problem('gen.loop', t, ts, sec, mod='WorldGenGuard')
        if sid == 'guardchk':
            self.guard['loopguard'] = True
            return []
        if sid == 'guardhook':
            self.guard['loaded'] = True
            self.guard['hooked'] = int(m.group('n'))
            return []
        if sid == 'guarddrop':
            t = '%s at (%s, %s)' % (m.group('t').split('.')[-1], m.group('x'), m.group('y'))
            self.guard['dropped'].append(t)
            return self._rule_problem('guard.drop', t, ts, sec, mod='WorldGenGuard')
        if sid == 'awgabort':
            self.gen_abort = True
            since = ''
            g = self.gen
            if g and g['pass_t'] is not None and sec is not None:
                since = ' after %s with no new step' % fmt_dur(sec - g['pass_t'])
            if g:
                g['aborted'], g['abort_note'] = True, since
            return [self.note('world gen ABORTED (the Abort button)%s. Errors until the abort finishes are side effects and are not counted.'
                              % since, 'warn')]
        if sid == 'awgabend':
            self.gen_abort = False
            return []
        if sid == 'qwerty':
            self.qwerty = h['Qwerty bridge'] = '%s entries, %s skipped' % (m.group('n'), m.group('s'))
            return self._rule_problem('qwerty.skipped', m.group('s'), ts, sec, mod='QwertyChecklistBridge') if int(m.group('s')) else []
        if sid == 'saving':
            if self.phase == 'ingame':
                return [self.note('world saving')]
            if self.phase not in ('saving', 'savingnew'):
                return self._ph('saving', sec)
            return []
        if sid == 'loadworld':
            evs = []
            if self.wload and not self.wload['result']:
                self.wload['result'] = 'FAILED'
                evs += self._load_failed(ts, sec)
            w = {'name': m.group('n'), 'cloud': m.group('c') == 'True', 'start': sec, 'result': '', 'reason': '', 'player': ''}
            self.wload = w
            self.worlds.append(w)
            return evs + self._ph('loadworld', sec, 'Loading world ' + w['name'])
        if sid == 'enter':
            self.player = m.group('p')
            took = ''
            w = self.wload
            if w:
                w['result'], w['player'] = 'OK', self.player
                self.in_world = w['name']
                if w['start'] is not None and sec is not None:
                    took = ' (load took %s)' % fmt_dur(sec - w['start'])
            return self._ph('ingame', sec, 'In world: %s' % (self.in_world or '?')) + [
                self.note('entered %s%s%s' % (self.in_world or 'a world', took, '   (Steam Cloud world)' if m.group('c') == 'True' else ''),
                          good=True, mark='✔', always=True)]
        if sid == 'menuind':
            w = self.wload
            if w and not w['result'] and self.phase == 'loadworld':
                w['result'] = 'FAILED'
                return self._load_failed(ts, sec) + self._ph('menu', sec)
            if self.phase in ('ingame', 'saving', 'savingnew', 'worldgen'):
                self.in_world = ''
                return self._ph('menu', sec)
            return []
        if sid == 'shutdown':
            g = self.gen
            if g and not g['result']:
                g['result'], g['fail_pass'], g['cause'] = 'ABORTED', g['pass'], 'game closed during world generation'
            w = self.wload
            if w and not w['result']:
                w['result'] = 'NOT ENTERED'
                w['reason'] = w['reason'] or 'game closed before "Entering world" (failed silently, or you quit while it loaded)'
            self.shutdown = self.clean = True
            return self._ph('closed', sec)
        if sid in ('engine', 'engine2'):
            if self.engine_crash:
                return []
            self.engine_crash = p.msg
            g = self.gen
            owner, frame = owner_of(p.more)
            t, tm = exc_type(p.more)
            txt = p.msg
            if t != 'exception' and t not in p.msg:
                txt += ' - %s %s' % (t, tm)
            k = match_known_exc(p.msg + '\n' + '\n'.join(p.more))
            if g and not g['result']:
                g['result'], g['fail_pass'] = 'CRASHED', g['pass']
                g['cause'] = k[0] if k else 'game crashed: ' + p.msg[:120]
            refs = ['first mod in the stack: %s (%s)' % (owner, frame)] if owner else []
            if k:
                refs.append('known pattern: %s. %s' % k)
            return self._rule_problem('engine', txt, ts, sec, mod=owner or None, trace=p.more, refs=refs)
        if sid == 'silent':
            return self._caught(p)
        return []

    # ------------------------------------------------------------------ mod loading
    def _close_add(self, sec):
        if not self.add_cur or self.add_cur_t is None or sec is None:
            return []
        d = max(0.0, sec - self.add_cur_t)
        self.add_times[self.add_cur] = self.add_times.get(self.add_cur, 0) + d
        self.add_cur_t = None
        if d >= 30:
            return [self.note('%s took %ds to add its content' % (self.add_cur, d))]
        return []

    def _load_done(self, m, sec, ts):
        evs = self._close_add(sec)
        self.load_ms = float(m.group('ms'))
        self.load_done = True
        evs += self._ph('menu', sec)
        cmp = ''
        prev = [x for x in self.prev_loads[-10:] if x]
        if prev:
            avg = sum(prev) / len(prev)
            cmp = '   (your last %d runs averaged %s)' % (len(prev), fmt_dur(avg))
            if self.load_ms / 1000 - avg > 60:
                cmp += '  %ds slower' % (self.load_ms / 1000 - avg)
        more = []
        slow = sorted(self.add_times.items(), key=lambda kv: -kv[1])[:6]
        if slow:
            more.append('slowest: ' + ', '.join('%s %ds' % kv for kv in slow) + '   (P = full table)')
        if self.known_lines:
            more.append('%d known-issue lines so far, all diagnosed before and harmless (N = list)' % self.known_lines)
        evs.append(self.note('Mods loaded: %d in %s%s' % (self.mods_n or self.sandboxed, fmt_dur(self.load_ms / 1000), cmp),
                             good=True, mark='★', always=True, more=more))
        en = self.enabled
        if 'WorldGenPreviewer' in self.selected and 'WorldGenPreviewer' in en:
            evs.append(self.note('WorldGenPreviewer is enabled. It crashes world generation with large mod lists ("Collection was modified"). '
                                 'Disable it.', 'error', mark='!'))
        if 'CompatChecker' in en:
            evs.append(self.note('CompatChecker is enabled; its web service is gone, so it does nothing.', 'warn', mark='!'))
        from .mods import norm_name
        for d in self.downloads:
            if d['loaded'] is not None:
                continue
            hit = self.loaded_disp.get(norm_name(d['name']), '')
            d['loaded'] = hit
            if hit:
                evs.append(self.note('new mod loaded: %s (%s %s)' % (d['name'], hit, self.loaded_mods.get(hit, '')), good=True, mark='✔'))
            else:
                evs += self._rule_problem('dl.notloaded', d['name'], ts, sec)
        return evs

    # ------------------------------------------------------------------ world generation
    def gen_pass(self, p):
        g = self.gen
        self._close_pass(p.sec)
        name = p.msg.strip()
        g['pass'], g['pass_t'], g['pass_wall'], g['stall'] = name, p.sec, time.time(), False
        g['passes'] += 1
        evs = []
        for k, evil in EVIL_PASS.items():
            if name.startswith(k):
                g['evil'] = evil
                if 'Origins' in evil and 'SOTS' in self.enabled:
                    evs.append(self.note('evil biome: %s. SOTS fails at "SOTS: Structures" with an Origins evil (it only finds vanilla '
                                         'Corruption/Crimson): expect this world to fail; pick Corruption or Crimson by hand.' % evil, 'error'))
                else:
                    evs.append(self.note('evil biome: ' + evil))
        evs.append(self.note('[%d] %s' % (g['passes'], name), 'debug', color='dim'))
        return evs

    def _close_pass(self, sec):
        g = self.gen
        if not g or not g['pass'] or g['pass_t'] is None or sec is None:
            return
        d = sec - g['pass_t']
        if d >= 8:
            g['slow'].append('%s %ds' % (g['pass'].rstrip('.'), d))
        g['pass_t'] = None

    def _gen_failed(self, p):
        g = self.gen
        if g is None:
            g = {'seed': '?', 'w': '', 'h': '', 'expert': '', 'name': '?', 'evil': '', 'start': p.sec, 'pass': '', 'pass_t': None,
                 'passes': 0, 'slow': [], 'result': '', 'fail_pass': '', 'cause': '', 'took': '', 'guard': None, 'aborted': False,
                 'abort_note': '', 'stall': False, 'pass_wall': None}
            self.gens.append(g)
            self.gen = g
        ps = p.more[0].strip() if p.more else (g['pass'] or '?')
        t, tm = exc_type(p.more)
        owner, frame = owner_of(p.more)
        src = src_line(p.more)
        allt = '\n'.join(p.more)
        shadow = 'Forming the Barrier' in ps or 'ShadowWallPass' in allt
        g['fail_pass'] = ps
        if g['aborted']:
            cause = 'you aborted it%s (the error after an abort is a side effect).' % g['abort_note']
            if shadow:
                cause += (" The step was Homeward Journey's Shadow Wall (\"Forming the Barrier\"), which normally takes about a second: "
                          'a framing loop.')
            g['result'], g['cause'] = 'ABORTED', cause
            return self._rule_problem('gen.aborted', '%s|%s' % (ps, cause), p.ts, p.sec) + self._ph('menu', p.sec)
        rid = 'gen.failed'
        if shadow and re.search(r'StackOverflow|IndexOutOfRange', t):
            rid, cause = 'gen.shadowwall', "Homeward Journey's Shadow Wall pass (\"Forming the Barrier\") framing loop."
        elif 'FlattenEvilBiome' in allt:
            rid = 'gen.sots_evil'
            cause = 'SOTS Abandoned Village found no vanilla Corruption/Crimson (evil was %s).' % (g['evil'] or 'not detected')
        elif 'Bismuth' in allt and 'IndexOutOfRange' in t:
            rid, cause = 'gen.bismuth', 'Bismuth placed a tile outside the map.'
        elif 'WorldGenPreviewer' in allt:
            rid, cause = 'gen.previewer', 'WorldGenPreviewer touched the UI from the world-generation thread.'
        elif owner:
            cause = '%s threw %s%s.' % (owner, t, (' at ' + src) if src else '')
        else:
            cause = ('%s %s' % (t, tm)).strip()
        g['result'], g['cause'] = 'FAILED', cause
        refs = ['%s in %s%s' % (t, owner, (' (%s)' % src) if src else '')] if owner else []
        fix = self.rules.by_id[rid].fix
        return self._rule_problem(rid, '%s|%s' % (ps, cause), p.ts, p.sec, mod=owner or None, trace=p.more, refs=refs) + \
            [self.note('cause: ' + cause, 'warn', mark=' ', more=['what to do: ' + fix] if fix else [])] + self._ph('menu', p.sec)

    # ------------------------------------------------------------------ caught exceptions, world loads
    def _caught(self, p):
        if self.gen_abort:
            self.abort_noise += 1
            return []
        t, tm = exc_type(p.more)
        owner, frame = owner_of(p.more)
        owner = owner or '(game/tML)'
        allt = '\n'.join(p.more)
        k = match_known_exc(allt)
        is_load = bool(re.search(r'WorldFile\.LoadWorld|WorldIO\.Load', allt))
        sig = '%s|%s|%s' % (owner, t, frame)
        c = self.caught.get(sig)
        if c is None:
            c = self.caught[sig] = {'owner': owner, 'type': t, 'msg': tm, 'frame': frame, 'count': 0, 'first': p.ts, 'known': k, 'load': is_load}
        c['count'] += 1
        w = self.wload
        if is_load and w and not w['result']:
            w['reason'] = '%s: %s at %s%s' % (owner, t, frame, ('  (%s)' % k[0]) if k else '')
        mod = owner if owner != '(game/tML)' else None
        if k:
            return self._rule_problem('caught.known', '%s|%s|%s|%s' % (k[0], k[1], owner, t), p.ts, p.sec, mod=mod)
        rid = 'caught.load' if is_load else 'caught'
        return self._rule_problem(rid, '%s|%s|%s|%s' % (owner, t, frame, tm), p.ts, p.sec, mod=mod, trace=p.more)

    def _load_failed(self, ts, sec):
        w = self.wload
        why = w['reason'] or ('no exception was logged for it (tML logs each caught exception only once per launch; an earlier '
                              'identical one may be the cause)')
        w['reason'] = why
        if 'TELabHologramProjector' in why and not self.guard['loaded']:
            why += ". Calamity's lab hologram projector lost its tile; the world loads again once a mod drops that broken tile entity."
        return self._rule_problem('world.loadfail', '%s|%s' % (w['name'], why), ts, sec) + [self.note('reason: ' + why, 'warn', mark=' ')]

    # ------------------------------------------------------------------ Natives.log
    def _native(self, line):
        if self.native is None:
            self.native = {'kind': '', 'frames': 0, 'mods': {}, 'order': [], 'lines': 0, 'at': time.time()}
        n = self.native
        n['lines'] += 1
        n['at'] = time.time()
        if re.match(r'^(Stack overflow|Fatal error|Unhandled exception|Process terminated)', line):
            if n['kind']:
                return []
            n['kind'] = line.strip().rstrip('.')
            g = self.gen
            if g and not g['result']:
                g['result'], g['fail_pass'], g['cause'] = 'CRASHED', g['pass'], 'native crash: ' + n['kind']
            return self._rule_problem('native.crash', n['kind'], None, self.last_sec)
        if not n['kind']:
            return []
        m = NATIVE_FRAME_RE.match(line)
        if m:
            n['frames'] += 1
            ns, full = m.group('ns'), m.group('full')
            if ns not in SYS_NS:
                if full not in n['mods']:
                    n['mods'][full] = 0
                    n['order'].append(full)
                n['mods'][full] += 1
        return []

    def native_summary(self):
        n = self.native
        if not n or not n['kind']:
            return []
        out = ['%s: %d stack frames in Natives.log' % (n['kind'], n['frames'])]
        rep = sorted(((k, v) for k, v in n['mods'].items() if v > 5), key=lambda kv: -kv[1])[:3]
        once = [k for k in n['order'] if n['mods'][k] <= 5]
        if rep:
            out.append('repeating mod frames (the loop): ' + ', '.join('%s x%d' % kv for kv in rep))
        if once:
            out.append('mod frames below the loop (what started it): ' + '  <-  '.join(once[-6:]))
        if 'ShadowWallPass' in ' '.join(n['order']):
            out.append("Known pattern: Homeward Journey's Shadow Wall chain reaction during world generation.")
        elif n['kind'].startswith('Stack overflow'):
            out.append('A stack overflow kills the process instantly, so client.log has no error. The mod frames above are the evidence.')
        return out

    # ------------------------------------------------------------------ results
    def gen_summary(self):
        return [{'name': g['name'], 'seed': g['seed'], 'evil': g['evil'], 'result': g['result'] or 'CUT OFF', 'pass': g['fail_pass'],
                 'cause': g['cause'], 'took': g['took']} for g in self.gens]

    def sections(self):
        out = []
        rows = []
        lines = []
        for i, g in enumerate(self.gens, 1):
            res = g['result'] or ('RUNNING' if g is self.gen and self.phase == 'worldgen' else 'CUT OFF')
            rows.append([i, res, g['name'], g['evil'] or '?', g['seed'], '%sx%s' % (g['w'], g['h']), g['took'] or '-',
                         ('%s: %s' % (g['fail_pass'], g['cause'])) if g['fail_pass'] or g['cause'] else ''])
            if g['guard']:
                lines.append('#%d World Gen Guard: %d off-map placements blocked, %d frame chains cut, %d repeated checks skipped' % ((i,) + g['guard']))
            if g['slow']:
                lines.append('#%d slow passes: %s' % (i, ', '.join(g['slow'][:8])))
            if res == 'RUNNING':
                lines.append('#%d now at pass %d: %s' % (i, g['passes'], g['pass']))
        out.append({'id': 'worldgen', 'title': 'World generation', 'head': ['#', 'Result', 'World', 'Evil', 'Seed', 'Size', 'Took',
                                                                             'Failing pass / cause'],
                    'rows': rows, 'lines': lines, 'empty': 'No world was generated this launch.'})
        if self.worlds:
            out.append({'id': 'worlds', 'title': 'World loads', 'head': ['World', 'Result', 'Player', 'Reason'],
                        'rows': [[w['name'], w['result'] or 'in progress', w['player'], w['reason'] if w['result'] != 'OK' else '']
                                 for w in self.worlds]})
        tot = sum(self.add_times.values())
        top = sorted(self.add_times.items(), key=lambda kv: -kv[1])[:25]
        ll = []
        if top:
            ll.append('%d mods, %s adding content%s. The rest of the load is finding, sandboxing and finalizing.' % (
                len(self.add_times), fmt_dur(tot), (' of %s total' % fmt_dur(self.load_ms / 1000)) if self.load_ms else ''))
        prev = [x for x in self.prev_loads[-10:] if x]
        if prev:
            ll.append('previous loads: ' + ', '.join(fmt_dur(x) for x in prev))
        out.append({'id': 'loadprof', 'title': 'Mod load profiler (seconds in "Adding Content")', 'head': ['Mod', 'Seconds', 'Share'],
                    'rows': [[k, '%.1f' % v, '%.1f%%' % (100 * v / tot if tot else 0)] for k, v in top], 'lines': ll,
                    'empty': 'No mod load in this log.'})
        cg = [c for c in self.caught.values()]
        if cg:
            out.append({'id': 'caught', 'title': 'Caught exceptions by mod (tML caught these; they did not crash the game)',
                        'head': ['Count', 'Mod', 'Type', 'Where', 'Known'],
                        'rows': [[c['count'], c['owner'], c['type'], c['frame'], c['known'][0] if c['known'] else ('WHILE LOADING A WORLD' if c['load'] else '')]
                                 for c in sorted(cg, key=lambda c: (bool(c['known']), -c['count']))]})
        kn = [g for g in self.groups.values() if g.cat == 'known']
        noise = sorted((g for g in self.groups.values() if g.cat == 'noise'), key=lambda g: -g.count)
        if kn or noise:
            out.append({'id': 'known', 'title': 'Known issues (explained, harmless or handled)', 'head': ['Count', 'Issue', 'Note'],
                        'rows': [[g.count, g.title, g.explain] for g in sorted(kn, key=lambda g: -g.count)],
                        'lines': (['hidden routine noise: ' + ', '.join('%s x%d' % (g.title, g.count) for g in noise[:12])] if noise else [])
                        + (['%d continuation lines (stack traces and JSON dumps of entries already handled)' % self.cont_noise] if self.cont_noise else [])})
        if self.downloads:
            out.append({'id': 'downloads', 'title': 'Downloaded from the mod browser', 'head': ['Time', 'Mod', 'Loaded after the reload'],
                        'rows': [[d['ts'], d['name'], ('yes (%s)' % d['loaded']) if d['loaded'] else ('NO: not enabled' if d['loaded'] == '' else 'no reload yet')]
                                 for d in self.downloads]})
        nat = self.native_summary()
        if nat:
            out.append({'id': 'native', 'title': 'Natives.log (native crash output)', 'lines': nat})
        facts = []
        if self.guard['loaded']:
            facts.append('World Gen Guard: guarding %d tile entity types; dropped %d%s' % (
                self.guard['hooked'], len(self.guard['dropped']), (': ' + ', '.join(self.guard['dropped'])) if self.guard['dropped'] else ''))
        if self.reloads:
            facts.append('mods were reloaded %d time(s) in game' % self.reloads)
        if self.abort_noise:
            facts.append('%d caught exceptions during a world-gen abort were not counted' % self.abort_noise)
        if self.tml_ram:
            facts.append('tModLoader last reported %.1f GB RAM' % self.tml_ram)
        if facts:
            out.append({'id': 'facts', 'title': 'tModLoader facts', 'lines': facts})
        return out

    def cards(self):
        ok = sum(1 for g in self.gens if g['result'] == 'OK')
        return {'tModLoader': self.header.get('tModLoader', '').split('+')[-1] or None,
                'Mods loaded': self.mods_n or self.sandboxed or None,
                'Mod load': fmt_dur(self.load_ms / 1000) if self.load_ms else None,
                'Worlds made': ('%d / %d' % (ok, len(self.gens))) if self.gens else None,
                'Known issue lines': self.known_lines or None}

    def run_extra(self):
        return {'mods': self.mods_n or self.sandboxed, 'mod_load_s': round(self.load_ms / 1000, 1) if self.load_ms else None,
                'reloads': self.reloads, 'gens': self.gen_summary(),
                'world_loads': [{'name': w['name'], 'result': w['result'] or 'CUT OFF', 'reason': w['reason']} for w in self.worlds],
                'native': self.native['kind'] if self.native else '', 'engine': self.engine_crash}
