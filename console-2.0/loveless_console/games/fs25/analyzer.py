r"""log.txt analysis for Farming Simulator 25: header facts, phases (menu, savegame loading, in game), Lua call stacks
joined to the error above them and the mod behind them, texture warnings counted per mod.

Ported from FS25 Console 1.x (fs25con/logparse.py) onto the shared core analyzer.

- Times: "YYYY-MM-DD HH:MM:SS.mmm" starts each line once a savegame loads. The header and the main menu have none, so
  those lines take the header's "Time:" (and later the last time seen). WALLCLOCK is off: an old log read now keeps its
  own clock.
- "In game" is a guess (FS25 writes nothing when a savegame finishes loading): the first save, a 40 s gap in the log's
  own clock after the mods loaded, or (live) 40 quiet seconds with the game responding.
- A Lua error is held until its call stack has been read, then recorded with the mod the stack names. A mod frame that
  only hands the call on (wrapped by Utils.lua) is not blamed.
"""
import os, re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import level_num
from .rules import HEADER_KEYS, STACK, VRAM

TS_RX = re.compile(r'^(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)(\.\d+)? ?')
HDR_TIME = re.compile(r'^\s*Time: (\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)')
MOD_PATH_RX = re.compile(r'(?:^|[\\/=\s\'"])mods[\\/](?P<mod>[A-Za-z0-9_]+)[\\/]', re.I)
MOD_TOKEN_RX = re.compile(r"(?:mod ['\"]|\$moddir\$)(?P<mod>[A-Za-z0-9_]+)")
FS_TOKEN_RX = re.compile(r'\b(?P<mod>FS25_[A-Za-z0-9_]+)\b')
FRAME_RX = re.compile(r'^\s*=?(?P<file>(?:[A-Za-z]:)?[^\s:]*\.lua)(?::| \()(?P<line>\d+)\)?\s*:?\s*(?P<fn>\S*)')
LUA_MSG = re.compile(r'^(?P<file>(?:[A-Za-z]:)?[^:]*?\.lua):(?P<line>\d+): (?P<msg>.+)$')   # paths have spaces (My Games)
AVAIL_MOD = re.compile(r'^Available mod: \(Hash: \w+\) \(Version: ([\d.]+)\) (\S+)')
AVAIL_DLC = re.compile(r'^Available dlc: \(Hash: \w+\) \(Version: [\d.]+\) (\S+)')
LOAD_MOD = re.compile(r'^Load mod: (\S+)\s*$')
SAVED = re.compile(r'^Game saved successfully(?: \((savegame\d+)\))?')
MAP_LOADED = re.compile(r'\] Map loaded: (\S+?), Savegame name: (.+)$')
INGAME_GAP_S = 40


def mod_of(text, known=None):
    for rx in (MOD_PATH_RX, MOD_TOKEN_RX):
        m = rx.search(text)
        if m:
            return m.group('mod')
    m = FS_TOKEN_RX.search(text)
    if m:
        return m.group('mod')
    for name in known or ():
        if name and name in text:
            return name
    return None


def short_path(p):
    p = p.replace('\\', '/')
    m = re.search(r'mods/(.+)$', p)
    if m:
        return m.group(1)
    parts = p.split('/')
    return '/'.join(parts[-3:]) if len(parts) > 3 else p


def settings_findings(h, card_gb=None):
    """Video-memory-relevant settings read from the log header -> [(level, text)]."""
    out = []
    card = card_gb or h.get('vram_gb')
    if h.get('window') and h.get('swapchain') and h['window'].replace(' ', '') != h['swapchain'].replace(' ', ''):
        out.append(('warn', 'Rendering at %s but the window is %s: the picture is stretched. Set the resolution in Settings > Display.'
                    % (h['swapchain'], h['window'])))
    try:
        tb = int(h.get('tex_budget', '0'))
        if tb and card and tb > 4 * 1024 ** 3 and card <= 10.5:
            out.append(('warn', 'Texture streaming budget is %.1f GB on a %.1f GB card (a budget mod is active). That removes the '
                                'safety margin: expect out-of-memory crashes instead of blur.' % (tb / 1024 ** 3, card)))
        elif tb:
            out.append(('info', 'Texture streaming budget %.1f GB (default). Textures past this go blurry instead of crashing.'
                        % (tb / 1024 ** 3)))
    except ValueError:
        pass
    if (h.get('dlss') or '').lower() == 'off' and (h.get('fsr3') or 'off').lower() == 'off' and card and card <= 12:
        out.append(('info', 'DLSS is off. DLSS Quality renders at about 2/3 resolution and upscales: less video memory for render '
                            'targets and more FPS.'))
    if (h.get('fog') or '').lower() in ('ultra',):
        out.append(('info', 'Volumetric Fog is on Ultra, one of the heavier settings. High looks close and costs less.'))
    return out


class FsAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('menu', 'Main menu'), ('loading', 'Loading savegame'), ('ingame', 'In game'),
              ('closing', 'Closing')]
    ORDER = ['start', 'menu', 'loading', 'ingame', 'closing', 'closed']
    CLEAN_EXIT = r'^#End\.'
    FATAL_FROM_RULES = False     # an out-of-memory line followed by "#End." is a bad session, not a crash
    WALLCLOCK = False

    def __init__(self, rules, known=None, ignore=None, expected=None, env=None):
        self.env = env
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.dlc = []
        self.available = {}          # mod name -> version (the mods folder, read at start)
        self.loaded = []             # mods loaded into the savegame, in order
        self.saves = []              # {'ts', 'slot'}
        self.texwarn = {}            # mod -> unoptimised-texture warnings
        self.cur_mod = None
        self.map_loaded = None
        self.in_header = True
        self.pending = None          # a Lua error waiting for its call stack
        self._flushing = False
        self._clock = None           # last time seen in the log
        self._prev = None            # time of the line before this one
        self.inferred_ingame = None  # how "in game" was worked out

    # ------------------------------------------------------------------ helpers
    def installed(self):
        names = set(self.available)
        try:
            names |= set(self.env.installed_names()) if self.env is not None else set()
        except Exception:
            pass
        return names

    def mod_of(self, text):
        return mod_of(text, self.installed())

    def trace_mod(self, trace):
        """-> (mod, passed_through). A mod frame directly wrapped by Utils.lua (overwrittenFunction / appendedFunction) that is
        not the innermost frame only hands the call on to the game, so it is not blamed; the first mod frame doing real work is."""
        via = []
        for i, f in enumerate(trace):
            m = self.mod_of(f)
            if not m:
                continue
            nxt = trace[i + 1] if i + 1 < len(trace) else ''
            if i > 0 and 'Utils.lua' in nxt:
                if m not in via:
                    via.append(m)
                continue
            return m, via
        return None, via

    def set_phase(self, ph, sec):
        cur = self.phase
        if ph in self.ORDER and cur in self.ORDER and self.ORDER.index(ph) < self.ORDER.index(cur) \
                and not (ph == 'menu' and cur in ('loading', 'ingame')):
            return None
        if ph == 'loading' and cur == 'ingame':
            return None
        return super().set_phase(ph, sec)

    def _ingame(self, how, sec, live=False):
        if self.phase != 'loading' or not self.loaded:
            return []
        e = self.set_phase('ingame', sec)
        if not e:
            return []
        self.inferred_ingame = how
        return [e, self.note('in game (inferred: %s; FS25 does not log when a savegame finishes loading)' % how)]

    # ------------------------------------------------------------------ feeding
    def split(self, source, line):
        line = line.rstrip('\r\n')
        m = TS_RX.match(line)
        if m:
            y, mo, d, h, mi, s, frac = m.groups()
            sec = time.mktime((int(y), int(mo), int(d), int(h), int(mi), int(s), 0, 0, -1)) + (float(frac) if frac else 0.0)
            self._prev, self._clock = self._clock, sec
            return sec, '%s:%s:%s' % (h, mi, s), line[m.end():].strip()
        hm = HDR_TIME.match(line) if self.in_header else None
        if hm and self._clock is None:
            y, mo, d, h, mi, s = hm.groups()
            self._clock = time.mktime((int(y), int(mo), int(d), int(h), int(mi), int(s), 0, 0, -1))
        self._prev = self._clock
        return self._clock, '', line.strip()

    def on_line(self, source, line, body, sec, ts=None):
        evs = []
        if self.pending is not None:
            if self._absorb(body):
                return SKIP, []
            evs += self._flush()
        if not body:
            return SKIP, evs
        if self.in_header:
            self._header(body)
        m = AVAIL_MOD.match(body)
        if m:
            self.available[m.group(2)] = m.group(1)
            self.in_header = False
            return evs
        if body.startswith('Available dlc: '):
            dm = AVAIL_DLC.match(body)
            if dm and dm.group(1) not in self.dlc:
                self.dlc.append(dm.group(1))
            self.in_header = False
            return evs
        if body.startswith('Info: Starting '):
            self.loaded = []          # a new savegame load (after going back to the menu)
            self.cur_mod = None
        m = LOAD_MOD.match(body)
        if m:
            self.loaded.append(m.group(1))
            self.cur_mod = m.group(1)
            return evs
        # a long silence in the log's own clock after the mods loaded: the player was in the game
        if self.phase == 'loading' and sec is not None and self._prev is not None and sec - self._prev >= INGAME_GAP_S:
            evs += self._ingame('the log went quiet for %ds after loading' % (sec - self._prev), self._prev + 1)
        m = SAVED.match(body)
        if m:
            self.saves.append({'ts': ts, 'slot': m.group(1), 'sec': sec})
            evs += self._ingame('a save was written', sec)
        m = MAP_LOADED.search(body)
        if m:
            self.map_loaded = m.group(1)
        return evs

    def idle(self, idle_s):
        evs = []
        if self.pending is not None and idle_s >= 1:
            evs += self._flush()
        if idle_s >= INGAME_GAP_S and self.phase == 'loading' and self.loaded:
            responding = getattr(self.env, 'responding', None) if self.env is not None else None
            if responding is not False:
                evs += self._ingame('%ds quiet with the game responding' % idle_s, self.last_sec, live=True)
        return evs

    def finish(self):
        return self._flush()

    def _header(self, body):
        m = re.match(r'^([A-Za-z][\w .()-]*?)\s*:\s*(.+?)\s*$', body)
        if m and m.group(1) in HEADER_KEYS:
            k = HEADER_KEYS[m.group(1)]
            self.header.setdefault(k, m.group(2))
        if body.startswith('GIANTS Engine Runtime'):
            self.header['engine'] = body
        if 'renderer' in self.header and 'vram_gb' not in self.header:
            mm = re.search(r'([\d.]+)\s*GB', self.header['renderer'])
            if mm:
                self.header['vram_gb'] = float(mm.group(1))

    # ------------------------------------------------------------------ Lua call stacks
    def problem(self, rule, m, body, ts, sec, source, level=None):
        if rule.id in VRAM:
            mod = self.mod_of(body) or '(base game)'
            self.texwarn[mod] = self.texwarn.get(mod, 0) + 1
            return []
        if rule.id in STACK and not self._flushing:
            evs = self._flush()
            self.pending = {'rule': rule, 'm': m, 'body': body, 'ts': ts, 'sec': sec, 'source': source, 'level': level,
                            'trace': [], 'msg': None, 'msg_mod': None, 'blanks': 0}
            return evs
        return super().problem(rule, m, body, ts, sec, source, level)

    def _absorb(self, body):
        """A line that belongs to the pending error (blank line, LUA call stack:, a frame, the Lua message) -> True."""
        p = self.pending
        b = body.strip()
        if not b:
            # FS25 often puts an empty line between the error and its "LUA call stack:" block
            p['blanks'] += 1
            return not p['trace'] and p['blanks'] <= 2
        if re.match(r'^LUA call stack:?$', b):
            return not p['trace']      # a second stack belongs to the next error
        if b.startswith('=[C]') or b.startswith('[C]'):
            return True
        if b.startswith('=') or (FRAME_RX.match(b) and '.lua' in b and not re.match(r'^(Error|Warning)', b) and not LUA_MSG.match(b)):
            p['trace'].append(b[:220])
            return True
        mm = LUA_MSG.match(b)
        if mm and not p['trace'] and p['rule'].id in ('lua_method', 'call_stack', 'script_err', 'validity', 'wrong_type') \
                and p['msg'] is None:
            p['msg'] = mm.group('msg')
            p['msg_mod'] = self.mod_of(b)
            return True
        return False

    def _flush(self):
        p, self.pending = self.pending, None
        if p is None:
            return []
        rule, trace = p['rule'], p['trace']
        level = p['level']
        if rule.id == 'call_stack':
            if not trace or 'CpUtil.lua' in trace[0]:
                return []           # Courseplay prints its stack before its own message line (cp_log)
            level = 'warn'
        top = re.sub(r':\d+', '', trace[0]) if trace else ''
        body = p['body'] + ((' | ' + p['msg']) if p['msg'] else '') + ((' @ ' + top) if top else '')
        self._cur = p
        self._flushing = True
        try:
            return super().problem(rule, p['m'], body, p['ts'], p['sec'], p['source'], level)
        finally:
            self._flushing = False
            self._cur = None

    # ------------------------------------------------------------------ attribution and titles
    def attribute(self, g, m, body):
        rid = g.rule
        cur = getattr(self, '_cur', None)
        if cur is not None:
            g.trace = list(cur['trace'])
            if cur['msg'] and rid in ('lua_method',):
                g.title = (g.title + ': ' + cur['msg'])[:200]
            if cur['msg_mod']:
                g.mod = g.mod or cur['msg_mod']
            if rid == 'script_err' and m is not None:
                g.title = 'Script error%s: %s' % ((' in ' + m.group(1)) if m.group(1) else '', m.group(2))[:200]
            if rid == 'call_stack' and g.trace:
                g.title = 'Script printed a call stack (%s)' % short_path(g.trace[0].lstrip('=').split(' ')[0])
                g.level = 'warn'
        if rid == 'i3d_child' and m is not None:
            g.title = 'Missing part in %s' % '|'.join(m.group(2).split('|')[-3:])
        if g.mod is None:
            g.mod = self.mod_of(body.split(' @ ')[0].split(' | ')[0])
        if g.trace and (g.mod is None or g.mod.startswith('(')):
            mod, via = self.trace_mod(g.trace)
            if mod:
                g.mod = mod
            elif via:
                g.explain = ((g.explain + ' ') if g.explain else '') + (
                    'The error is in the game\'s own code; %s only pass%s the call on, so %s not the cause.'
                    % (', '.join(via), 'es' if len(via) == 1 else '', 'it is' if len(via) == 1 else 'they are'))
        if g.mod is None:
            if '[AD]' in body:
                g.mod = 'FS25_AutoDrive'
            elif rid == 'cant_load':
                g.mod = '(map or base game)'
        if rid in ('error', 'warning') and len(g.title) > 190:
            g.title = g.title[:190]

    # ------------------------------------------------------------------ verdict and results
    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v, cause = super().verdict(process_running=process_running, exit_code=exit_code, dumps=dumps)
        fatal = [g for g in self.groups.values() if g.level == 'fatal']
        if v == 'clean' and fatal:
            return 'problems', 'The game closed normally, but the log has a fatal-level problem: %s.' % fatal[0].title
        if self.clean or self.fatal or v in ('running', 'clean'):
            return v, cause
        if self.phase == 'closing' and v in ('unknown', 'problems'):
            return 'problems', 'The game started closing but the log never reached "#End." (hang or crash during shutdown).'
        if process_running is False and v == 'unknown' and self.lines:
            errs = [g for g in self.groups.values() if level_num(g.level) >= level_num('error')]
            last = max(errs, key=lambda g: g.n).title if errs else ''
            return 'crash', 'The log stops while %s without "#End.", so the game died. %s' % (
                self.labels.get(self.phase, self.phase).lower(),
                ('Last problem logged: %s.' % last) if last else 'Nothing in the log explains it: look at video memory, dumps and Windows events.')
        return v, cause

    def sections(self):
        h = self.header
        lines = ['Game %s (modDesc %s), %s' % (h.get('game_version', '?'), h.get('moddesc', '?'), h.get('renderer', '?')),
                 '%d DLC, %d mods in the mods folder, %d loaded into the savegame' % (len(self.dlc), len(self.available), len(self.loaded))]
        if self.map_loaded:
            lines.append('Map: %s' % self.map_loaded)
        if self.phase == 'loading' and self.cur_mod:
            lines.append('Still loading the savegame; the last mod it started was %s' % self.cur_mod)
        if self.saves:
            lines.append('Saves this session: %d (%s)' % (len(self.saves), ', '.join(sorted({s['slot'] or '?' for s in self.saves}))))
        if self.inferred_ingame:
            lines.append('In game inferred from: %s' % self.inferred_ingame)
        out = [{'id': 'fs25', 'title': 'Farming Simulator 25 session', 'lines': lines}]
        tw = sorted(self.texwarn.items(), key=lambda kv: -kv[1])[:15]
        out.append({'id': 'textures', 'title': 'Unoptimised-texture warnings by mod (video memory suspects)', 'head': ['mod', 'warnings'],
                    'rows': [[k, v] for k, v in tw], 'empty': 'none'})
        sf = settings_findings(h)
        if sf:
            out.append({'id': 'graphics', 'title': 'Graphics settings that matter for video memory',
                        'lines': ['%s%s' % ('! ' if lv == 'warn' else '', t) for lv, t in sf]})
        return out

    def cards(self):
        c = {}
        if self.header.get('game_version'):
            c['Game'] = self.header['game_version']
        c['Mods loaded'] = len(self.loaded)
        if self.saves:
            c['Saves'] = len(self.saves)
        return c

    def run_extra(self):
        x = {'mods_loaded': len(self.loaded), 'mods_available': len(self.available)}
        slot = self.saves[-1]['slot'] if self.saves else None
        if self.env is not None and self.loaded:
            try:
                sg = self.env.slot_info(slot)
                if sg:
                    x['savegame'] = '%s "%s"' % (sg['slot'], sg['name'])
                    x['map'] = sg.get('map_title') or sg.get('map')
            except Exception:
                pass
        if self.map_loaded and not x.get('map'):
            x['map'] = self.map_loaded
        return x
