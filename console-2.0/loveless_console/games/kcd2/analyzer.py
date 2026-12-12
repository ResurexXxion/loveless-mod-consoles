"""Kingdom Come: Deliverance II session analysis.

kcd.log is the engine log (overwritten at each launch; most lines carry no time, Lua lines carry a date). Beside it: the
launcher log, KCSE.log (script extender), and the logs mod plugins and ASIs write (Companion's questnative.log, the minimap,
kcd2db, the tkhquang tools, the DualSense bridge, and any *.log a mod writes in its own folder).

From kcd.log the analyzer follows the boot (mod discovery, load order, config, engine, Lua init), the main menu, save loads
(with the mods the save was made with, compared with what is enabled now), level loads, saves written and the quit. It checks
the enabled order against mod_order.txt and the folders on disk, and KCSE's plugins against the plugin files on disk.
"""
import re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur
from .rules import INTERNAL, OTHER

LUA_TS = re.compile(r'^\[(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d) ')
KCSE_RE = re.compile(r'^\[(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)(?:\.\d+)?\]\s+\[(\w+)\]\s?(.*)$')
QN_RE = re.compile(r'^(\d\d:\d\d:\d\d)(?:\.\d+)?\s+\[(\w+)\]\s?(.*)$')
MM_RE = re.compile(r'^\[t\+(\d+)ms\]\s?(.*)$')
TKH_RE = re.compile(r'^\[(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)(?:\.\d+)?\]\s+\[(\w+)\s*\]\s+::\s?(.*)$')
DS_RE = re.compile(r'^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)(?:\.\d+)?\s+(.*)$')
DB_RE = re.compile(r'^\[(\w+)\s*\]\s?(.*)$')
PLAIN_TS = re.compile(r'^\[?(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)')
TAG_RE = re.compile(r'^(?:\[(?:INFO|DEBUG|WARN|WARNING|ERROR|Info|Debug|Warn|Warning|Error)\]\s*)?\[(?P<owner>[A-Za-z0-9_][A-Za-z0-9_ .\-]{1,32})\]')
TAG_SKIP = {'info', 'debug', 'warn', 'warning', 'error', 'mod', 'steam', 'localization', 'playerprofiles', 'net', 'network version',
            'plaion telemetry', 'telemetry'}
TAG_DLC = re.compile(r'^\d+ ')         # "[1 QuestForValor]": the game listing its DLC, not a mod
RX_ERR = re.compile(r'(?i)(^error\b|\[(error|err|fatal|crit\w*)\]|\b(fatal|exception|crash(ed)?|access violation|assertion|unhandled|'
                    r'stack overflow)\b|(?<![\w=])error[:!]|\bfail(ed|ure)?\b(?!\s*[=s_])|\babort(ed)?\b)')
RX_WARN = re.compile(r'(?i)(^warn|\[warn\w*\]|\bwarning\b|\bdeprecated\b|\bnot found\b|\bmissing\b|\bcannot\b|\bcould not\b|\binvalid\b)')
LUA_FRAME = re.compile(r"(?P<f>[\w/.\-]+\.lua)(?::\d+)?: in function (?:'(?P<fn>[^']+)'|<(?P<loc>[^>]*)>)")
LUA_HEAD = re.compile(r'^(?P<f>[\w/.\-]+\.lua):(?P<ln>\d+):\s*(?P<rest>.*?)(?:\s*Please run with.*)?$')
SCRIPT_OWNER = re.compile(r'(?i)scripts?/(?:mods/)?(?P<owner>[A-Za-z0-9_\-]+)/')
WORD_LVL = {'error': 'error', 'err': 'error', 'fatal': 'error', 'critical': 'error', 'crit': 'error', 'warning': 'warn',
            'warn': 'warn', 'debug': 'debug', 'trace': 'debug', 'verbose': 'debug'}
ORDER_TRIGGERS = ('usercfg', 'rendinit', 'startvid', 'luainit', 'mainmenu', 'loadsave', 'level', 'quit', 'evt')


def guess(msg):
    if RX_ERR.search(msg):
        return 'error'
    if RX_WARN.search(msg):
        return 'warn'
    return 'info'


def norm_name(s):
    return re.sub(r'[^a-z0-9]', '', (s or '').lower())


def kind_of(source):
    s = (source or '').lower()
    if s == 'kcd':
        return 'kcd'
    if s in ('kcd_launcher', 'launcher'):
        return 'launcher'
    if s == 'kcse':
        return 'kcse'
    if s == 'questnative':
        return 'qn'
    if s == 'kcd2minimap':
        return 'mm'
    if s == 'kcd2db':
        return 'db'
    if s in ('kcd2_henrysenses', 'kcd2_tpvcamera', 'kcd2_combatuse'):
        return 'tkh'
    if s.startswith(('kcd2dslistener', 'ds5horsefeedback')):
        return 'ds'
    return 'plain'


def format_lua(owner, key):
    """A long Lua error line -> "[owner] file:line  message   <- fn < fn"."""
    i = key.find('stack traceback:')
    pre = key if i < 0 else key[:i]
    mh = LUA_HEAD.match(pre.strip())
    head = ('%s:%s  %s' % (mh.group('f'), mh.group('ln'), mh.group('rest').strip())) if mh else pre.strip()
    chain = []
    if i >= 0:
        for f in LUA_FRAME.finditer(key[i:]):
            fn = f.group('fn') or '<%s>' % f.group('loc')
            chain.append('%s:%s' % (f.group('f').split('/')[-1], fn))
            if len(chain) >= 5:
                break
    s = '[%s] %s' % (owner, head)
    if chain:
        s += '   <- ' + ' < '.join(chain)
    return s


class Kcd2Analyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('boot', 'Booting (log opened)'), ('discover', 'Discovering mods'),
              ('order', 'Mod order applied'), ('cfg', 'Loading game config, paks and tables'),
              ('usercfg', 'Applying mod .cfg and user.cfg'), ('engine', 'Engine init (renderer, audio, input)'),
              ('video', 'Startup video'), ('lua', 'Mod Lua scripts initialising'), ('menu', 'Main menu'),
              ('loading', 'Loading a save'), ('level', 'Loading level'), ('world', 'World loaded (streaming in)'),
              ('ingame', 'In game'), ('exiting', 'Exiting')]
    FATAL_FROM_RULES = False
    WALLCLOCK = False
    MAX_SHOWN = 3

    def __init__(self, rules, known=None, ignore=None, expected=None, env=None, since=None, prev_boots=()):
        self.env = env                   # the pack: order(), manifests(), hint(), plugins_on_disk(), on_version()
        self.since = since
        self.prev_boots = [b for b in prev_boots if b]
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self._lvl = 'info'
        self._old = False
        self.old_lines = 0
        self.noise = {}                  # rule id -> count
        self.in_header = False
        self.log_start = None
        self.build = self.game_ver = self.ext_ver = self.cmdline = self.exe = self.gpu = self.steam_build = self.steam_user = ''
        self.devmode = None
        self.vram_mb = self.ram_mb = 0
        self.dlc = []
        self.mods_found = self.mods_enabled_n = 0
        self.enabled = []
        self.disabled = []               # (mod, why)
        self.not_found = []
        self.bad_ids = []
        self.wild = {}
        self.order_checked = False
        self.order_pending = False
        self.order_report = {}
        self.lua_init = []
        self.loads = []                  # {'save', 'type', 'ver', 'at', 'secs'}
        self._load_open = None
        self._save_mods = None
        self._save_expect = 0
        self.save_diff = []
        self.levels = []
        self.pso = []
        self.saves_written = 0
        self.entities = 0
        self.menu_at = None
        self.gameplay = 0
        self.pauses = 0
        self.quit_reason = ''
        self.quit_code = None
        self.kc = {'ver': '', 'gamever': '', 'build': '', 'found': [], 'registered': [], 'loaded': [], 'asi': [], 'ready': False,
                   'total': 0, 'events': [], 'first': None, 'data': None}
        self.comp = []
        self.tags = {}                   # owner -> [lines, errors, warnings]
        self.saves = {}
        self.err_n = self.warn_n = 0
        self.src_counts = {}

    @property
    def live(self):
        return self.since is not None

    # ------------------------------------------------------------------ parsing
    def split(self, source, line):
        l = line.rstrip('\r\n')
        k = kind_of(source)
        sec, ts, body, lvl = None, '', l, None
        date = tod = None
        if k == 'kcd':
            m = LUA_TS.match(l)
            if m:
                date, tod = '%s-%s-%s' % m.groups()[:3], '%s:%s:%s' % m.groups()[3:]
            if l.startswith(('[ERROR]', '[Error]')):
                lvl = 'error'
            elif l.startswith(('[WARN]', '[Warning]', '[WARNING]')):
                lvl = 'warn'
            elif l.startswith('[DEBUG]'):
                lvl = 'debug'
            elif l.startswith('[INFO]'):
                lvl = 'info'
            else:
                lvl = guess(l)
                if lvl != 'error' and len(l) > 12 and 'DEBUG' in l[:48]:
                    lvl = 'debug'
        elif k in ('kcse', 'tkh'):
            m = (KCSE_RE if k == 'kcse' else TKH_RE).match(l)
            if m:
                date, tod, w, body = m.groups()
                lvl = WORD_LVL.get(w.lower(), 'info')
        elif k == 'qn':
            m = QN_RE.match(l)
            if m:
                tod, w, body = m.groups()
                lvl = WORD_LVL.get(w.lower(), 'info')
        elif k == 'mm':
            m = MM_RE.match(l)
            if m:
                body = m.group(2)
        elif k == 'ds':
            m = DS_RE.match(l)
            if m:
                date, tod, body = m.groups()
                lvl = guess(body)
                if lvl == 'error' and re.match(r'^\w+_event', body):
                    lvl = 'info'
        elif k == 'db':
            m = DB_RE.match(l)
            if m:
                lvl = WORD_LVL.get(m.group(1).lower(), 'info')
                body = m.group(2)
        else:
            m = PLAIN_TS.match(l)
            if m:
                date, tod = m.groups()
        if lvl is None:
            lvl = guess(body)
        self._lvl = lvl
        if tod:
            ts = tod
        if date and tod:
            try:
                sec = time.mktime(time.strptime(date + ' ' + tod, '%Y-%m-%d %H:%M:%S'))
            except ValueError:
                sec = None
        self._old = bool(sec is not None and self.since and sec < self.since)
        if self._old:
            return None, ts, body
        if sec is None and self.live:
            sec = time.time()
            ts = ts or time.strftime('%H:%M:%S')
        return sec, ts, body

    def rebase(self, game_start):
        """Live: the game process started at game_start. Lines dated before it come from earlier runs of appending logs."""
        self.since = game_start - 120

    def touch(self, sec):
        self.first_sec = sec if self.first_sec is None else min(self.first_sec, sec)
        self.last_sec = sec if self.last_sec is None else max(self.last_sec, sec)

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        c = self.src_counts.setdefault(source, [0, 0, 0])
        c[0] += 1
        if not body.strip():
            return SKIP, []
        if self._old:
            self.old_lines += 1
            return SKIP, []
        k = kind_of(source)
        lvl = self._lvl
        evs = []
        rule, m = self.rules.classify(body, k)
        if k == 'kcd' and line[:1] == '[':
            tm = TAG_RE.match(line)
            if tm and tm.group('owner').lower() not in TAG_SKIP and not TAG_DLC.match(tm.group('owner')):
                self._tag(tm.group('owner'), lvl if rule is None or rule.cat != 'pass' else rule.level)
        if rule is not None and rule.cat == 'sp':
            if self.order_pending and rule.id in ORDER_TRIGGERS:
                self.order_pending = False
                evs += self.check_order()
            return SKIP, evs + self.special(rule.id, m, source, body, sec, ts)
        if rule is not None and rule.cat == 'noise':
            self.noise[rule.id] = self.noise.get(rule.id, 0) + 1
            return SKIP, evs
        if rule is not None:
            if rule.id in ('luaerr', 'luawarn'):
                owner = m.group('owner')
                self._tag(owner, rule.level)
                r = INTERNAL['lua_err' if rule.id == 'luaerr' else 'lua_warn']
                text = format_lua(owner, m.group('key'))
                self._count(c, r.level)
                return SKIP, evs + self.problem(r, r.re.search(text), text, ts, sec, source)
            if rule.id == 'luainfo':
                self.noise['luainfo'] = self.noise.get('luainfo', 0) + 1
                return SKIP, evs
            self._count(c, rule.level)
            return SKIP, evs + self.problem(rule, m, body, ts, sec, source)
        # the boot header is a wall of hardware / engine text: only what the rules picked out matters
        if k == 'kcd' and lvl in ('info', 'debug') and (self.in_header or self.menu_at is None):
            self.noise['boot'] = self.noise.get('boot', 0) + 1
            return SKIP, evs
        if lvl in ('error', 'warn'):
            self._count(c, lvl)
            r = OTHER[lvl]
            return SKIP, evs + self.problem(r, r.re.search(body.strip()), body, ts, sec, source)
        self.unmatched(source, body, sec, ts)
        return SKIP, evs

    def _count(self, c, lvl):
        if lvl in ('error', 'fatal'):
            c[1] += 1
            self.err_n += 1
        elif lvl == 'warn':
            c[2] += 1
            self.warn_n += 1

    def _tag(self, owner, lvl):
        t = self.tags.setdefault(owner, [0, 0, 0])
        t[0] += 1
        if lvl in ('error', 'fatal'):
            t[1] += 1
        elif lvl == 'warn':
            t[2] += 1

    def attribute(self, g, m, body):
        if g.mod:
            return
        if g.rule == 'luagen':
            so = SCRIPT_OWNER.search(body or '')
            if so:
                g.mod = so.group('owner')
                return
        tm = TAG_RE.match(body or '')
        if tm and tm.group('owner').lower() not in TAG_SKIP:
            g.mod = tm.group('owner')
        elif g.source and kind_of(g.source) not in ('kcd', 'launcher') and g.source != 'internal':
            g.mod = g.source

    def _ph(self, ph, sec=None):
        e = self.set_phase(ph, sec if sec is not None else (time.time() if self.live else self.last_sec))
        return [e] if e else []

    def _raise(self, key, text, sec=None):
        r = INTERNAL[key]
        now = sec or (time.time() if self.live else self.last_sec)
        return self.problem(r, r.re.search(text), text, time.strftime('%H:%M:%S'), now, 'internal')

    def mod_label(self, mid):
        mi = (self.env.manifests() if self.env else {}).get((mid or '').lower())
        if not mi:
            return mid
        if mi.get('name') and mi['name'].lower() != mid.lower():
            return '%s (%s%s)' % (mid, mi['name'], (' ' + mi['ver']) if mi.get('ver') else '')
        return '%s (%s)' % (mid, mi['ver']) if mi.get('ver') else mid

    # ------------------------------------------------------------------ special lines
    def special(self, rid, m, source, body, sec, ts):
        evs = []
        g = m.groupdict() if m is not None else {}
        if rid == 'logstart':
            try:
                self.log_start = time.mktime(time.strptime('%s %s' % (g['d'], g['t']), '%Y-%m-%d %H:%M:%S'))
            except ValueError:
                self.log_start = sec
            if self.log_start:
                if self.since and self.log_start < self.since:
                    self.log_start = None        # the previous run's kcd.log; the game rewrites it in a moment
                else:
                    self.touch(self.log_start)
            self.in_header = True
            n = len(self.env.order()[0]) if self.env else 0
            evs.append(self.note('KCD2 start %s%s' % (time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.log_start)) if self.log_start
                                                      else '', ('   (mod_order.txt: %d entries)' % n) if n else ''),
                                 'info', mark='→', always=True))
            evs += self._ph('boot', self.log_start)
        elif rid == 'ln_start':
            if self.phase == 'start':
                evs += self._ph('boot', sec)
        elif rid == 'builddesc':
            self.build = g['key']
        elif rid == 'cmdline':
            self.cmdline = g['key']
            self.devmode = bool(re.search(r'(?i)-devmode', self.cmdline))
            if not self.devmode:
                evs.append(self.note('started WITHOUT -devmode: the ~ console and exec-based .cfg commands are not available',
                                     'warn', always=True))
        elif rid == 'exepath':
            self.exe = g['key']
        elif rid == 'ramtotal':
            self.ram_mb = int(g['key'])
        elif rid == 'gpuline':
            if not self.gpu and 'Basic Render' not in g['key']:
                self.gpu = g['key']
        elif rid == 'vramline':
            self.vram_mb = self.vram_mb or int(g['key'])
        elif rid == 'extver':
            self.ext_ver = g['key']
        elif rid == 'steamid':
            self.steam_build = g['key']
            self.steam_user = g.get('u') or ''        # a Steam display name: the share scrubber removes it
        elif rid == 'dlcline':
            if g.get('act') == 'Y':
                self.dlc.append(g['key'])
        elif rid == 'dispver':
            self.game_ver = g['key']
            self.header['game'] = self.game_ver
            evs.append(self.note('game %s  build %s  GPU %s %s MB  RAM %s MB  devmode %s' % (
                self.game_ver, self.ext_ver or '?', self.gpu or '?', self.vram_mb or '?', self.ram_mb or '?',
                'on' if self.devmode else 'OFF' if self.devmode is False else '?'), 'info', mark='·'))
            if self.env and self.live:
                for text in self.env.on_version(self.game_ver, self.ext_ver, self.build) or []:
                    evs += self._raise('game_updated', text, sec)
        elif rid == 'modsdir':
            self.in_header = False
            evs += self._ph('discover', sec)
        elif rid == 'modsfound':
            self.mods_found = int(g['key'])
        elif rid == 'modnover':
            pass
        elif rid == 'modenable':
            self.enabled.append(g['key'])
            if g.get('wc'):
                self.wild[g['key']] = g['wc']
        elif rid == 'moddisabled':
            k, why = g['key'], g['why'].strip()
            self.disabled.append((k, why))
            self._count(self.src_counts[source], 'error')
            evs += self._raise('disabled', '%s - %s' % (k, why), sec)
        elif rid == 'modsenabled':
            self.mods_enabled_n = int(g['key'])
            self.labels['order'] = 'Mod order applied: %d enabled' % self.mods_enabled_n
            evs += self._ph('order', sec)
            self.order_pending = True    # the per-mod "will be enabled" lines come after the count: check once they are in
        elif rid == 'modnotfound':
            k = g['key']
            self.not_found.append(k)
            hint = self.env.hint(k) if self.env else ''
            evs += self._raise('notfound', k + ('  ' + hint if hint else ''), sec)
        elif rid == 'badmodid':
            self.bad_ids.append(g['key'])
            evs += self._raise('badid', g['key'], sec)
        elif rid == 'basecfg':
            evs += self._ph('cfg', sec)
        elif rid == 'usercfg':
            evs += self._ph('usercfg', sec)
        elif rid == 'rendinit':
            evs += self._ph('engine', sec)
        elif rid == 'startvid':
            evs += self._ph('video', sec)
        elif rid == 'luainit':
            if not self.lua_init:
                evs += self._ph('lua', sec)
            self.lua_init.append(g['key'])
        elif rid == 'mainmenu':
            if self.phase not in ('menu', 'loading', 'level', 'world', 'ingame'):
                evs += self._ph('menu', sec)
        elif rid == 'evt':
            evs += self.event(g['key'], sec)
        elif rid == 'loadsave':
            name = re.sub(r'^%USER%/saves/', '', g['key'])
            ld = {'save': name, 'type': g['type'], 'ver': g['ver'], 'at': time.time() if self.live else None, 'secs': None}
            self.loads.append(ld)
            self._load_open = ld
            self.labels['loading'] = 'Loading save %s' % name
            evs += self._ph('loading', sec)
            evs.append(self.note('save: %s  (%s, written by game %s)' % (name, g['type'], g['ver']), 'info', mark='·'))
            if self.ext_ver and g['ver'] and not self.ext_ver.startswith(g['ver']) and g['ver'] not in self.ext_ver:
                evs.append(self.note('this save was written by build %s but the game is %s (normal after a patch; keep a backup '
                                     'of the save)' % (g['ver'], self.ext_ver), 'warn'))
        elif rid == 'savemodshdr':
            self._save_mods = []
            self._save_expect = int(g['key'])
            if self._save_expect == 0:
                evs += self.finish_save_mods()
        elif rid == 'savemod':
            if self._save_mods is not None:
                self._save_mods.append({'name': g['key'], 'author': g['author'], 'ver': g['ver']})
                if len(self._save_mods) >= self._save_expect:
                    evs += self.finish_save_mods()
        elif rid == 'level':
            self.levels.append(g['key'])
            self.labels['level'] = 'Loading level %s' % g['key']
            evs += self._ph('level', sec)
        elif rid == 'pso':
            secs = float(g['secs'])
            txt = 'shader PSO precache: %s %s PSOs in %.1f s' % (format(int(g['key']), ','), g['kind'].lower(), secs)
            self.pso.append(txt)
            if secs >= 1.0:
                evs.append(self.note(txt, 'info', mark='·'))
        elif rid == 'saveent':
            n = int(g['key'])
            self.saves_written += 1
            self.entities = n
            evs.append(self.note('game saved (%s entities)' % format(n, ','), 'info', good=True, mark='·'))
        elif rid == 'quit':
            self.quit_reason, self.quit_code = g['key'], int(g['code'])
            evs += self._ph('exiting', sec)
            if self.quit_code == 0:
                self.clean = True
                evs += self._ph('closed', sec)
            ok = self.quit_code == 0 and 'ExitGame' in self.quit_reason
            evs.append(self.note('%s: %s, exit code %d' % ('normal quit' if ok else 'quit', self.quit_reason, self.quit_code),
                                 'info' if ok else 'warn', good=ok, always=True))
        elif rid == 'qn_start':
            evs.append(self.note('Companion native layer %s started' % g['key'], 'info', mark='·'))
        elif rid == 'qn_http':
            evs.append(self.note('Companion panel: http://%s' % g['key'], 'info', mark='·'))
        elif rid == 'qn_act':
            self.comp.append('%s %s %s' % (ts, g['key'], g['rest'][:120]))
            del self.comp[:-200]
        else:
            evs += self.kcse(rid, g, sec, ts)
        return evs

    def event(self, ev, sec):
        evs = []
        if ev == 'OnSystemStarted':
            first = self.menu_at is None
            self.menu_at = time.time() if self.live else (sec or 0)
            evs += self._ph('menu', sec)
            if first:
                b = self.boot_s()
                t = 'Reached the main menu. Mods enabled: %d%s.' % (
                    self.mods_enabled_n, (' of %d in mod_order.txt' % len(self.env.order()[0])) if self.env else '')
                if b is not None:
                    t += ' Boot took %s' % fmt_dur(b)
                    if len(self.prev_boots) >= 3:
                        usual = sorted(self.prev_boots)[len(self.prev_boots) // 2]
                        if b > usual * 1.5 and b - usual > 20:
                            t += ' (usually %s: slower this time)' % fmt_dur(usual)
                    t += '.'
                evs.append(self.note(t, 'info', good=True, mark='★', always=True))
        elif ev == 'OnLoadingComplete':
            evs += self._ph('world', sec)
        elif ev == 'OnGameplayStarted':
            self.gameplay += 1
            ld, self._load_open = self._load_open, None
            x = ''
            if ld and ld.get('at') and self.live:
                ld['secs'] = time.time() - ld['at']
                x = '  (load took %s)' % fmt_dur(ld['secs'])
            evs += self._ph('ingame', sec)
            evs.append(self.note('Gameplay started' + x, 'info', good=True, mark='★'))
        elif ev == 'OnQuickLoadingStart':
            ld = {'save': '(quick load)', 'type': 'QuickLoad', 'ver': '', 'at': time.time() if self.live else None, 'secs': None}
            self.loads.append(ld)
            self._load_open = ld
            self.labels['loading'] = 'Loading a save (quick load)'
            evs += self._ph('loading', sec)
        elif ev == 'OnGamePause':
            self.pauses += 1
        return evs

    def kcse(self, rid, g, sec, ts):
        K = self.kc
        evs = []
        if rid == 'kc_hdr':
            K.update(ver=g['key'], gamever=g['ver'], build=g['build'], first=sec)
            evs.append(self.note('KCSE v%s for game %s build %s (%s)' % (g['key'], g['ver'], g['build'], g['store']), 'info', mark='·'))
            if self.game_ver and g['ver'] and g['ver'] != self.game_ver:
                evs.append(self.note('KCSE reports game version %s but the game says %s' % (g['ver'], self.game_ver), 'warn'))
        elif rid == 'kc_found':
            K['found'].append(g['key'])
        elif rid == 'kc_reg':
            K['registered'].append('%s v%s by %s' % (g['key'], g['ver'], g['author']))
        elif rid == 'kc_total':
            K['total'] = int(g['key'])
        elif rid == 'kc_asi':
            K['asi'].append(g['key'])
        elif rid == 'kc_pload':
            K['loaded'].append(g['key'])
        elif rid == 'kc_ready':
            K['ready'] = True
            bad = []
            if len(K['found']) > len(K['registered']):
                bad.append('%d DLL(s) found but not registered' % (len(K['found']) - len(K['registered'])))
            if len(K['registered']) > len(K['loaded']):
                bad.append('%d plugin(s) registered but not loaded' % (len(K['registered']) - len(K['loaded'])))
            line = 'KCSE ready: %d plugin(s) registered, %d loaded, %d ASI(s) loaded' % (len(K['registered']), len(K['loaded']), len(K['asi']))
            if bad:
                evs += self._raise('kcse_partial', '; '.join(bad), sec)
            evs.append(self.note(line, 'info', good=not bad, mark='·'))
            if self.env:
                for text in self.env.plugin_problems(K['found'], K['asi'], set(self.enabled)) or []:
                    evs += self._raise('plugin', text, sec)
        elif rid == 'kc_evt':
            ev = g['key']
            if ev == 'DataLoaded':
                K['data'] = sec
                if K['first'] and sec:
                    evs.append(self.note('KCSE: game data loaded %s after launch' % fmt_dur(sec - K['first']), 'info', mark='·'))
            if ev in ('LoadGame', 'SaveGame'):
                K['events'].append('%s %s' % (ts, ev))
                del K['events'][:-100]
        return evs

    # ------------------------------------------------------------------ checks
    def check_order(self):
        """The order the game enabled vs mod_order.txt vs the folders on disk (once, after the per-mod lines)."""
        if self.order_checked or not self.env:
            return []
        order, info = self.env.order()
        if not order:
            return []
        self.order_checked = True
        evs = []
        en = set(self.enabled)
        en_ci = {e.lower() for e in self.enabled}
        idx = {n: i for i, n in enumerate(order)}
        not_loaded, diff = [], []
        dis = dict(self.disabled)
        for o in order:
            if o in en:
                continue
            why = 'not enabled'
            if o.lower() in en_ci:
                why = 'enabled under a different capitalisation'
            elif o in self.not_found:
                why = 'not found (no mod with that id)'
            elif o in dis:
                why = 'disabled by the game: ' + dis[o]
            not_loaded.append('%s - %s' % (o, why))
        for e in self.enabled:
            if e not in idx:
                diff.append('"%s" was enabled but is not (exactly) in mod_order.txt' % e)
        last, last_name = -1, ''
        for e in self.enabled:
            if e in idx:
                if idx[e] < last:
                    if len(diff) < 60:
                        diff.append('"%s" (file position %d) was enabled after "%s" (file position %d)' % (e, idx[e] + 1, last_name, last + 1))
                else:
                    last, last_name = idx[e], e
        zz = ''
        if 'zzz_merge_patch' in order and order.index('zzz_merge_patch') != len(order) - 1:
            zz = 'zzz_merge_patch is at position %d of %d: it must be LAST so its merged files win' % (order.index('zzz_merge_patch') + 1, len(order))
        stray = []
        for folder, mi in sorted((self.env.manifests() or {}).items()):
            f = mi.get('folder') or folder
            if f not in en and f.lower() not in en_ci and (mi.get('id') or '') not in en:
                stray.append(f)
        self.order_report = {'not_loaded': not_loaded, 'diff': diff, 'zzz': zz, 'stray': stray, 'entries': len(order)}
        for x in not_loaded:
            if not any(x.startswith(n + ' ') for n in self.not_found) and 'disabled by the game' not in x:
                evs += self._raise('not_loaded', x)
        if diff:
            evs += self._raise('order_diff', '%d difference(s); first: %s' % (len(diff), diff[0]))
        if zz:
            evs += self._raise('zzz', zz)
        if stray:
            evs += self._raise('stray', '%d: %s%s' % (len(stray), ', '.join(stray[:6]), ' ...' if len(stray) > 6 else ''))
        if not (not_loaded or diff or zz):
            evs.append(self.note('load order check: all %d enabled mods follow mod_order.txt exactly' % len(self.enabled),
                                 'info', good=True, mark='·'))
        return evs

    def finish_save_mods(self):
        """'Mods used while saving' vs what is installed and enabled now."""
        lst, self._save_mods = self._save_mods, None
        if lst is None:
            return []
        save = self.loads[-1]['save'] if self.loads else '?'
        man = self.env.manifests() if self.env else {}
        if not man:
            return [self.note('save %s was made with %d mods (the Mods folder is not readable here, so no comparison)' % (save, len(lst)),
                              'info', mark='·')]
        en = set(self.enabled)
        active = {}
        for mi in man.values():
            on = (mi['folder'] in en or (mi.get('id') or '') in en) if en else True
            for key in (norm_name(mi.get('name')), norm_name(mi['folder'])):
                if key and key not in active:
                    active[key] = (mi, on)
        missing, off, verdiff, seen = [], [], [], set()
        for sm in lst:
            nm = norm_name(sm['name'])
            seen.add(nm)
            hit = active.get(nm)
            if hit is None and len(nm) >= 6:
                hit = next((v for k2, v in active.items() if len(k2) >= 6 and (k2 in nm or nm in k2)), None)
            if hit is None:
                missing.append(sm['name'] + ((' ' + sm['ver']) if sm['ver'] else ''))
                continue
            mi, on = hit
            seen.add(norm_name(mi['folder']))
            seen.add(norm_name(mi.get('name')))
            if not on:
                off.append(sm['name'])
            elif sm['ver'] and mi.get('ver') and sm['ver'] != mi['ver'] and sm['ver'] != 'Unknown':
                verdiff.append('%s %s -> %s' % (sm['name'], sm['ver'], mi['ver']))
        added = []
        for mi in sorted(man.values(), key=lambda x: x['folder'].lower()):
            on = (mi['folder'] in en or (mi.get('id') or '') in en) if en else True
            if on and norm_name(mi.get('name')) not in seen and norm_name(mi['folder']) not in seen:
                added.append(mi.get('name') or mi['folder'])
        self.save_diff = (['in the save, NOT installed now: ' + x for x in missing] +
                          ['in the save, installed but NOT enabled now: ' + x for x in off] +
                          ['version changed since the save: ' + x for x in verdiff] +
                          ['enabled now, not in the save (new since it was written): ' + x for x in added])
        head = 'save %s was written with %d mods' % (save, len(lst))
        evs = []
        if not self.save_diff:
            evs.append(self.note(head + '; the same mods (and versions) are active now', 'info', good=True, mark='·'))
            return evs
        evs.append(self.note('%s: %d missing, %d not enabled, %d changed version, %d new (M lists them)' % (
            head, len(missing), len(off), len(verdiff), len(added)), 'warn' if (missing or off) else 'info'))
        if missing:
            evs += self._raise('save_missing', ', '.join(missing[:8]) + (' ...' if len(missing) > 8 else ''))
        if off:
            evs += self._raise('save_off', ', '.join(off[:8]) + (' ...' if len(off) > 8 else ''))
        return evs

    # ------------------------------------------------------------------ live hooks
    def on_save(self, ev):
        name = ev.get('save') or ''
        now = time.time()
        self.saves[name] = self.saves.get(name, 0) + 1
        self.touch(now)
        if ev.get('size') is not None and ev['size'] < 1024:
            return self._raise('save_small', name, now)
        return []

    def finish(self):
        evs = []
        if self.order_pending:
            self.order_pending = False
            evs += self.check_order()
        if self._save_mods:
            evs += self.finish_save_mods()
        return evs

    # ------------------------------------------------------------------ results
    def boot_s(self):
        if self.log_start is None or self.menu_at is None or not self.live:
            return None
        return max(0.0, self.menu_at - self.log_start)

    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v = super().verdict(process_running, exit_code, dumps)
        if v[0] in ('unknown', 'problems') and self.log_start is not None and self.quit_code is None and not dumps \
                and (exit_code is None or exit_code == 0) and not process_running:
            where = self.labels.get(self.phase, self.phase)
            return 'unknown', ('kcd.log ends without a Quit line (last phase: %s): a crash, a forced close, a PC reset, or a '
                               'normal window close that did not write it.%s' % (
                                   where, '' if exit_code is None else ' The exit code was 0, so a normal close is likely.'))
        return v

    def sections(self):
        out = []
        r = self.order_report
        lines = []
        if self.mods_found or self.mods_enabled_n:
            lines.append('%d mod folders found, %d enabled%s' % (self.mods_found, self.mods_enabled_n,
                                                                ('; mod_order.txt has %d entries' % r['entries']) if r else ''))
        lines += ['DISABLED by the game: %s - %s' % (k, w) for k, w in self.disabled]
        lines += ['not found: %s' % k for k in self.not_found]
        lines += ['invalid ModId: %s' % k for k in self.bad_ids]
        if r:
            lines += ['not enabled: ' + x for x in r['not_loaded']]
            lines += ['order: ' + x for x in r['diff']]
            if r['zzz']:
                lines.append(r['zzz'])
            if r['stray']:
                lines.append('on disk, not enabled: ' + ', '.join(r['stray']))
            if not (r['not_loaded'] or r['diff'] or r['zzz']):
                lines.append('load order: all %d enabled mods follow mod_order.txt exactly' % len(self.enabled))
        if self.wild:
            lines.append('enabled through a version wildcard: ' + ', '.join('%s (%s)' % kv for kv in sorted(self.wild.items())))
        if self.save_diff:
            lines.append('the save loaded last, compared with the mods now:')
            lines += ['  ' + x for x in self.save_diff[:40]]
        if self.lua_init:
            lines.append('%d mods ran a Lua init script; the last was %s' % (len(self.lua_init), self.lua_init[-1]))
        out.append({'id': 'mods', 'title': 'Mods and load order', 'lines': lines, 'empty': 'no mod lines in the log yet'})
        K = self.kc
        lines = []
        if K['ver']:
            lines.append('KCSE v%s for game %s build %s' % (K['ver'], K['gamever'], K['build']))
            lines.append('plugins registered: %s' % (', '.join(K['registered']) or 'none'))
            lines.append('plugins loaded: %s' % (', '.join(K['loaded']) or 'none'))
            lines.append('ASIs loaded: %s' % (', '.join(K['asi']) or 'none'))
            lines.append('ready: %s' % ('yes' if K['ready'] else 'NO (KCSE.log never said Ready)'))
            if K['events']:
                lines.append('game events: ' + ', '.join(K['events'][-10:]))
        out.append({'id': 'kcse', 'title': 'Script extender (KCSE)', 'lines': lines, 'empty': 'no KCSE.log this run'})
        rows = [[l['save'], l['type'], l['ver'], fmt_dur(l['secs']) if l.get('secs') is not None else ''] for l in self.loads]
        out.append({'id': 'loads', 'title': 'Saves loaded', 'head': ['save', 'type', 'written by', 'load took'], 'rows': rows,
                    'lines': (['levels loaded: ' + ', '.join(self.levels)] if self.levels else []) +
                             (['saves written: %d (last %s entities)' % (self.saves_written, format(self.entities, ','))] if self.saves_written else []) +
                             (['save files written: ' + ', '.join('%s x%d' % kv for kv in sorted(self.saves.items()))] if self.saves else []),
                    'empty': 'no save loaded'})
        rows = [[k, v[0], v[1], v[2]] for k, v in sorted(self.tags.items(), key=lambda kv: (-kv[1][1], -kv[1][2], -kv[1][0]))[:40]]
        out.append({'id': 'chatter', 'title': 'Log lines by the mod that wrote them ([Tag] at the start of a kcd.log line)',
                    'head': ['mod tag', 'lines', 'errors', 'warnings'], 'rows': rows, 'empty': 'no tagged mod lines'})
        facts = []
        if self.game_ver:
            facts.append('game %s, build %s (%s)%s' % (self.game_ver, self.ext_ver, self.build,
                                                       (', Steam build ' + self.steam_build) if self.steam_build else ''))
        if self.cmdline:
            facts.append('command line: %s' % self.cmdline)
        if self.gpu:
            facts.append('GPU %s, %s MB VRAM; RAM %s MB' % (self.gpu, self.vram_mb, self.ram_mb))
        if self.dlc:
            facts.append('DLC active: ' + ', '.join(self.dlc))
        b = self.boot_s()
        if b is not None:
            facts.append('launch to main menu: %s' % fmt_dur(b))
        facts += self.pso[-4:]
        if self.quit_code is not None:
            facts.append('quit: %s, exit code %d' % (self.quit_reason, self.quit_code))
        else:
            facts.append('quit: no Quit line in kcd.log')
        if self.comp:
            facts.append('Companion actions: %d (last: %s)' % (len(self.comp), self.comp[-1]))
        if self.pauses:
            facts.append('paused %d time(s)' % self.pauses)
        hidden = sum(self.noise.values())
        top = sorted(self.noise.items(), key=lambda kv: -kv[1])[:6]
        facts.append('%d routine line(s) hidden (%s)' % (hidden, ', '.join('%s %d' % kv for kv in top)))
        if self.old_lines:
            facts.append('%d line(s) from earlier runs in appending logs were skipped' % self.old_lines)
        for src, (n, e, w) in sorted(self.src_counts.items()):
            facts.append('%-20s %6d lines, %d error(s), %d warning(s)' % (src, n, e, w))
        out.append({'id': 'facts', 'title': 'Logs and facts', 'lines': facts})
        return out

    def cards(self):
        lua = sum(g.count for g in self.groups.values() if g.rule == 'lua.error')
        b = self.boot_s()
        return {'Game': self.game_ver or None,
                'Mods enabled': self.mods_enabled_n or None,
                'Boot to menu': fmt_dur(b) if b is not None else None,
                'Lua errors': lua,
                'Saves loaded': len(self.loads) or None,
                'Saves written': self.saves_written or None,
                'KCSE plugins': len(self.kc['loaded']) if self.kc['ver'] else None}

    def run_extra(self):
        b = self.boot_s()
        return {'game': self.game_ver or None, 'build': self.ext_ver or None, 'mods': self.mods_enabled_n,
                'boot_s': round(b, 1) if b is not None else None, 'loads': len(self.loads), 'levels': list(self.levels),
                'quit_code': self.quit_code, 'lua_init_last': self.lua_init[-1] if self.lua_init else None,
                'save_writes': self.saves_written}
