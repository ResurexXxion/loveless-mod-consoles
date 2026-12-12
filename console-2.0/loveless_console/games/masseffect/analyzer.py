"""Mass Effect Legendary Edition session analysis.

The games write no engine log. What there is comes from the ASI layer ME3Tweaks Mod Manager installs:
- bink2w64_proxy.log   LEBinkProxy (the ASI loader): "HH:MM:SS.fff  msg", plus a few header lines with no time
- <ASI>.log            the ASIs (AutoloadEnabler, TextureOverride, ...): "[HH:MM:SS.fff info] (LE1AutoloadEnabler) msg"

From those the analyzer builds the boot (proxy attached, engine hooked, DLC mods scanned / registered / mounted), checks it
(hooks that never came up, ASIs that never attached, mods found but not mounted, shared mount priorities), follows where
you are from the texture names TextureOverride reports (BIOA_STA20_... = the Citadel), and counts textures per mod.
The logs carry only a time of day; it is placed on today's date (and rolls over at midnight).
"""
import re, time

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.util import fmt_dur
from .rules import INTERNAL, OTHER, AREAS

PROXY_TS = re.compile(r'^(\d\d):(\d\d):(\d\d)(?:\.(\d+))?\s+(.*)$')
ASI_TS = re.compile(r'^\[(\d\d):(\d\d):(\d\d)(?:\.(\d+))?\s+(\w+)\]\s*(?:\(([^)]+)\)\s*)?(.*)$')
LEVEL_RE = re.compile(r'^BIOA_([A-Z]{3})(\d{2})(?:_|\.)', re.I)
DLC_RE = re.compile(r'\bDLC_MOD_\w+', re.I)
ERR_WORDS = re.compile(r'\b(error|exception|crash(?:ed)?|access violation|fatal)\b', re.I)
WARN_WORDS = re.compile(r'\b(fail(?:ed|ure)?|unable|could not|cannot|can\'t|not found|missing|invalid)\b', re.I)
AREA_HITS = 10          # consecutive level textures from a new area before it counts as a move (streaming flickers)


def base_name(path):
    return re.split(r'[\\/]', path.strip())[-1]


class MeAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('proxy', 'ASI loader attached'), ('hooked', 'Engine hooked, ASI mods starting'),
              ('scan', 'Autoload: scanning DLC mods'), ('tfc', 'Autoload: registering texture files'),
              ('isb', 'Autoload: registering sound banks'), ('mount', 'Autoload: mounting DLC mods'),
              ('ready', 'Mods ready (title screen)'), ('ingame', 'In game'), ('closing', 'Shutting down')]
    CLEAN_EXIT = r'^OnDetach: goodbye'
    FATAL_FROM_RULES = False
    WALLCLOCK = False
    MAX_SHOWN = 3

    def __init__(self, rules, known=None, ignore=None, expected=None, mod_names=None, level_names=None, since=None,
                 prev_boots=()):
        self.mod_names = {k.lower(): v for k, v in (mod_names or {}).items()}
        self.level_names = dict(level_names or {})
        self.since = since
        self.prev_boots = [b for b in prev_boots if b]
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self._base = None                # local midnight the times of day are placed on
        self._prev = None
        self._lvl = 'info'
        self._old = False
        self.old_lines = 0
        self.noise = 0
        self.game = ''                   # ME1 / ME2 / ME3 (from the exe the proxy names)
        self.proxy_ver = ''
        self.exe = ''
        self.attach_t = None
        self.bind_hook = False
        self.offsets = 0
        self.asi_found = []              # file names, in load order
        self.asi_info = {}               # name -> (version, author)
        self.attached = set()
        self.hooks_created, self.hooks_enabled = [], set()
        self.autoload_seen = False
        self.mounts = {}                 # DLC_MOD folder -> mount priority
        self.mounted = []
        self.startup = []
        self.alldone_t = None
        self.boot_checked = False
        self.manifests = []
        self.tex = {}                    # DLC_MOD -> textures replaced
        self.tex_total = 0
        self.last_tex = ('', '')
        self.area = ''
        self.sublevel = ''
        self._cand, self._cand_n = '', 0
        self.areas = []                  # [{'area', 'first', 'subs': {code: hits}, 'hits'}] in the order first visited
        self.detaching = False
        self.stall_told = False
        self.saves = {}                  # save -> writes
        self.small_saves = []
        self.modded = None               # from a look inside the process: True / False
        self.asi_modules = []
        self.src_counts = {}             # source -> [lines, errors, warnings]

    # ------------------------------------------------------------------ time
    def _clock(self, h, m, s, frac):
        tod = int(h) * 3600 + int(m) * 60 + int(s) + (float('0.' + frac) if frac else 0.0)
        if self._base is None:
            lt = time.localtime()
            self._base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
            if self._base + tod > time.time() + 300:
                self._base -= 86400          # a log from before midnight read after it
        sec = self._base + tod
        if self._prev is not None and sec < self._prev - 43200:
            self._base += 86400              # the session ran past midnight
            sec += 86400
        self._prev = sec if self._prev is None else max(self._prev, sec)
        return sec

    def split(self, source, line):
        l = line.rstrip('\r\n')
        sec, ts, body, lvl = None, '', l.strip(), None
        m = ASI_TS.match(l)
        if m:
            h, mi, s, frac, level, who, rest = m.groups()
            sec, ts, body = self._clock(h, mi, s, frac), '%s:%s:%s' % (h, mi, s), rest.strip()
            lv = level.lower()
            lvl = 'error' if lv in ('error', 'err', 'fatal', 'critical') else 'warn' if lv.startswith('warn') else \
                'debug' if lv in ('debug', 'trace') else 'info'
            if who and source not in self.header:
                self.header[source] = who
        else:
            m = PROXY_TS.match(l)
            if m:
                h, mi, s, frac, rest = m.groups()
                sec, ts, body = self._clock(h, mi, s, frac), '%s:%s:%s' % (h, mi, s), rest.strip()
        if lvl is None:
            lvl = 'error' if ERR_WORDS.search(body) else 'warn' if WARN_WORDS.search(body) else 'info'
        self._lvl = lvl
        # older than this run: the pack's own floor (rebase) or the monitor's (the game process's start)
        floor = max([f for f in (self.since, self.not_before) if f] or [0])
        self._old = bool(sec is not None and floor and sec < floor)
        if self._old:
            return None, ts, body
        return sec, ts, body

    def merge_key(self, source, line):
        """Time of day in seconds, for putting lines from the three logs in order (see core merge_by_time)."""
        m = ASI_TS.match(line) or PROXY_TS.match(line)
        if not m:
            return None
        h, mi, s, frac = m.groups()[:4]
        return int(h) * 3600 + int(mi) * 60 + int(s) + (float('0.' + frac) if frac else 0.0)

    def rebase(self, game_start):
        """The game process started at game_start (live): lines from before it belong to an earlier run."""
        self.since = game_start - 120

    def touch(self, sec):
        self.first_sec = sec if self.first_sec is None else min(self.first_sec, sec)
        self.last_sec = sec if self.last_sec is None else max(self.last_sec, sec)

    # ------------------------------------------------------------------ labels
    def mod_label(self, dlc):
        if not dlc:
            return ''
        n = self.mod_names.get(dlc.lower())
        return '%s (%s)' % (dlc, n) if n else dlc

    def area_name(self, area):
        names = AREAS.get(self.game or 'ME1', {})
        return self.level_names.get(area.upper()) or names.get(area.upper()) or area.upper()

    def sub_name(self, code):
        return self.level_names.get(code.upper(), '')

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        c = self.src_counts.setdefault(source, [0, 0, 0])
        c[0] += 1
        if not body:
            return SKIP, []
        if self._old:
            self.old_lines += 1
            return SKIP, []
        evs = []
        if self.clean_re.search(body):
            self.clean = True
            evs += self._ph('closed', sec)
        rule, m = self.rules.classify(body, source)
        if rule is not None and rule.cat == 'sp':
            return SKIP, evs + self.special(rule.id, m, source, body, sec, ts)
        if rule is not None and rule.cat == 'noise':
            self.noise += 1
            return SKIP, evs
        lvl = self._lvl
        if rule is not None:
            lvl = rule.level
        elif lvl in ('error', 'warn'):
            rule = OTHER[lvl]
            m = rule.re.search(body)
        else:
            self.unmatched(source, body, sec, ts)
            return SKIP, evs
        if lvl in ('error', 'fatal'):
            c[1] += 1
        elif lvl == 'warn':
            c[2] += 1
        return SKIP, evs + self.problem(rule, m, body, ts, sec, source)

    def attribute(self, g, m, body):
        if not g.mod:
            d = DLC_RE.search(body or '')
            if d:
                g.mod = self.mod_label(d.group(0))
            elif g.source not in ('proxy', 'internal'):
                g.mod = self.header.get(g.source) or g.source

    def _ph(self, ph, sec=None):
        e = self.set_phase(ph, sec if sec is not None else (self.last_sec or time.time()))
        return [e] if e else []

    def _raise(self, key, text, sec=None):
        r = INTERNAL[key]
        return self.problem(r, r.re.search(text), text, time.strftime('%H:%M:%S'), sec or self.last_sec or time.time(), 'internal')

    def special(self, rid, m, source, body, sec, ts):
        evs = []
        if rid == 'p_attach':
            self.attach_t = sec
            evs += self._ph('proxy', sec)
        elif rid == 'p_ver':
            self.proxy_ver = m.group(1)
        elif rid == 'p_exe':
            self.exe = m.group(1).strip()
            gm = re.search(r'MassEffect([123])\.exe', self.exe, re.I)
            if gm:
                self.game = 'ME' + gm.group(1)
        elif rid == 'p_found':
            self.asi_found.append(m.group(1).strip())
        elif rid == 'p_info':
            self.asi_info[m.group(1)] = (m.group(2), m.group(3))
        elif rid == 'p_attached':
            self.attached.add(m.group(1))
        elif rid == 'p_offs':
            self.offsets += 1
        elif rid == 'p_hook':
            if m.group(1) == 'UFunctionBind' and not self.bind_hook:
                self.bind_hook = True
                evs += self._ph('hooked', sec)
                asis = [self._asi_text(a) for a in self.asi_found]
                evs.append(self.note('core hook installed: the ASI mods are live (%d: %s)' % (len(asis), ', '.join(asis)),
                                     'info', mark='·', always=True))
        elif rid == 'p_shc':
            if m.group(1) not in self.hooks_created:
                self.hooks_created.append(m.group(1))
        elif rid == 'p_she':
            self.hooks_enabled.add(m.group(1))
        elif rid == 'p_detach':
            self.detaching = True
            evs += self._ph('closing', sec)
        elif rid == 'p_bye':
            evs.append(self.note('the ASI loader shut down normally ("goodbye"): the game closed cleanly', 'info', good=True,
                                 mark='·', always=True))
        elif rid == 'a_scan':
            self.autoload_seen = True
            evs += self._ph('scan', sec)
        elif rid == 'a_found':
            self.mounts[base_name(m.group(1))] = int(m.group(2))
        elif rid == 'a_tfc':
            evs += self._ph('tfc', sec)
        elif rid == 'a_isb':
            evs += self._ph('isb', sec)
        elif rid == 'a_mounting':
            evs += self._ph('mount', sec)
        elif rid == 'a_mountone':
            self.mounted.append(base_name(m.group(1)))
        elif rid == 'a_mountdone':
            pass
        elif rid == 'a_startup':
            self.startup.append(m.group(1).strip())
        elif rid == 'a_alldone':
            self.alldone_t = sec
            evs += self._ph('ready', sec)
            evs.append(self.note(self._ready_text(), 'info', good=True, mark='★', always=True))
            evs += self.boot_findings(sec)
        elif rid == 't_manifest':
            self.manifests.append(m.group(1))
        elif rid == 't_replace':
            evs += self._texture(m.group(1), m.group(2), sec)
        return evs

    def _asi_text(self, fname):
        stem = re.sub(r'\.asi$', '', fname, flags=re.I)
        for k, (ver, _) in self.asi_info.items():
            if stem.lower().startswith(k.lower()):
                return '%s %s' % (k, ver)
        return stem

    def boot_s(self):
        if self.attach_t is None or self.alldone_t is None:
            return None
        return max(0.0, self.alldone_t - self.attach_t)

    def _ready_text(self):
        b = self.boot_s()
        t = 'Mods ready: %d DLC mods mounted, %d startup file(s), %d ASI(s)' % (len(self.mounted), len(self.startup),
                                                                                  len(self.asi_found))
        if b is not None:
            t += '; launch to ready in %s' % fmt_dur(b)
            if len(self.prev_boots) >= 3:
                usual = sorted(self.prev_boots)[len(self.prev_boots) // 2]
                if usual and b > usual * 1.6 and b - usual > 10:
                    t += ' (usually %s: slower this time; a new or rebuilt texture mod, or the disk was busy)' % fmt_dur(usual)
        return t

    def boot_findings(self, sec=None):
        """What the boot lines add up to (once): hooks, ASIs, mounts."""
        if self.boot_checked or self.attach_t is None:
            return []
        self.boot_checked = True
        evs = []
        if not self.bind_hook:
            evs += self._raise('no_bind', 'UFunctionBind never installed', sec)
            return evs
        if self.game == 'ME1' and 0 < self.offsets < 2:
            evs += self._raise('offsets', '%d of 2' % self.offsets, sec)
        for a in self.asi_found:
            stem = re.sub(r'\.asi$', '', a, flags=re.I).lower()
            has_info = any(stem.startswith(k.lower()) for k in self.asi_info)
            if has_info and a not in self.attached:
                evs += self._raise('asi_unattached', a, sec)
        for h in self.hooks_created:
            if h not in self.hooks_enabled:
                evs += self._raise('hook_off', h, sec)
        by = {}
        for d, n in self.mounts.items():
            by.setdefault(n, []).append(d)
        for n, ds in sorted(by.items()):
            if len(ds) > 1:
                evs += self._raise('mount_dup', '%d: %s' % (n, ', '.join(self.mod_label(d) for d in sorted(ds))), sec)
        if self.mounts and self.mounted and len(set(self.mounted)) != len(self.mounts):
            missing = sorted(set(self.mounts) - set(self.mounted))
            evs += self._raise('mount_count', 'found %d, mounted %d%s' % (
                len(self.mounts), len(set(self.mounted)), ('; not mounted: ' + ', '.join(missing[:6])) if missing else ''), sec)
        return evs

    def _texture(self, obj, via, sec):
        evs = []
        self.tex_total += 1
        self.tex[via] = self.tex.get(via, 0) + 1
        self.last_tex = (obj, via)
        if self.tex_total == 1:
            evs.append(self.note('texture overrides are live (first: %s via %s)' % (obj, self.mod_label(via)), 'info', mark='·'))
        lm = LEVEL_RE.match(obj)
        if not lm:
            return evs
        area, code = lm.group(1).upper(), (lm.group(1) + lm.group(2)).upper()
        if self.phase in ('start', 'proxy', 'hooked', 'scan', 'tfc', 'isb', 'mount', 'ready'):
            evs += self._ph('ingame', sec)
        cur = self.areas[-1] if self.areas and self.areas[-1]['area'] == self.area else None
        if area == self.area:
            self._cand_n = 0
            if cur is not None:
                cur['subs'][code] = cur['subs'].get(code, 0) + 1
                cur['hits'] += 1
            if code != self.sublevel:
                self.sublevel = code
            return evs
        if area == self._cand:
            self._cand_n += 1
        else:
            self._cand, self._cand_n = area, 1
        if self._cand_n >= (1 if not self.area else AREA_HITS):
            self.area, self.sublevel, self._cand_n = area, code, 0
            self.areas.append({'area': area, 'first': sec, 'subs': {code: 1}, 'hits': 1})
            sub = self.sub_name(code)
            evs.append(self.note('→ loading %s (%s%s)   from texture names' % (self.area_name(area), code, (' = ' + sub) if sub else ''),
                                 'info', mark='→', always=True))
        return evs

    # ------------------------------------------------------------------ live hooks
    def idle(self, idle_s):
        if self.stall_told or self.detaching or idle_s < 60 or self.attach_t is None:
            return []
        stuck = (self.autoload_seen and self.alldone_t is None) or not self.bind_hook
        if not stuck:
            return []
        self.stall_told = True
        return [self.note('No log line for %d s while the mods were still loading (phase: %s). If the game window is frozen, '
                          'this is a boot hang: usually a DLC mod folder that is broken, or an ASI that does not match this '
                          'game build.' % (idle_s, self.labels.get(self.phase, self.phase)), 'warn', always=True)]

    def modules_seen(self, names):
        """What the pack found inside the game process. names: lower-case module file names."""
        first = self.modded is None
        self.asi_modules = sorted(n for n in names if n.endswith('.asi'))
        self.modded = 'bink2w64_original.dll' in names or bool(self.asi_modules)
        if not first:
            return []
        if not self.modded:
            return [self.note('VANILLA launch: no ASI loader in the game, so no ASI mods and (in ME1) no DLC mods this run. '
                              'Mods installed with ME3Tweaks Mod Manager need its ASI loader (M3: Tools > ASI Mod Manager).',
                              'warn', always=True)]
        return [self.note('ASI loader is in the game with %d ASI(s) loaded' % len(self.asi_modules), 'info', mark='·')]

    def on_save(self, ev):
        name = ev.get('save') or ''
        now = time.time()
        self.saves[name] = self.saves.get(name, 0) + 1
        self.touch(now)
        evs = []
        if self.phase not in ('ingame', 'closing', 'closed', 'crashed'):
            evs += self._ph('ingame', now)
        if ev.get('size') is not None and ev['size'] < 1024:
            self.small_saves.append(name)
            evs += self._raise('save_small', name, now)
        return evs

    def finish(self):
        if not self.boot_checked and self.attach_t is not None and (self.bind_hook or self.lines > 40):
            return self.boot_findings()
        return []

    # ------------------------------------------------------------------ results
    def verdict(self, process_running=None, exit_code=None, dumps=0):
        v = super().verdict(process_running, exit_code, dumps)
        if v[0] == 'unknown' and self.attach_t is not None and not self.detaching:
            where = self.labels.get(self.phase, self.phase)
            if self.alldone_t is None and self.autoload_seen and process_running is False:
                return 'crash', 'The game stopped while the DLC mods were loading (%s): the ASI loader never reached its shutdown.' % where
            return 'unknown', ("The log ends without the ASI loader's shutdown (last phase: %s): the game was closed by force, "
                               'crashed, or was still running when the log was read.' % where)
        return v

    def where_text(self):
        if not self.area:
            return ''
        sub = self.sub_name(self.sublevel)
        return '%s (%s%s)' % (self.area_name(self.area), self.sublevel, (' = ' + sub) if sub else '')

    def sections(self):
        out = []
        rows = []
        for a in self.areas:
            subs = ', '.join('%s%s' % (c, (' ' + self.sub_name(c)) if self.sub_name(c) else '')
                             for c, _ in sorted(a['subs'].items(), key=lambda kv: -kv[1]))
            rows.append([self.area_name(a['area']), a['area'], subs,
                         time.strftime('%H:%M', time.localtime(a['first'])) if a['first'] else '', a['hits']])
        out.append({'id': 'places', 'title': 'Where you went (from the textures TextureOverride replaced)',
                    'head': ['area', 'code', 'sub-levels', 'arrived', 'textures'], 'rows': rows,
                    'lines': ['now: ' + self.where_text()] if self.area else [],
                    'empty': 'no level textures seen (still on the title screen, or no texture mod with TextureOverride)'})
        rows = []
        for a in self.asi_found:
            stem = re.sub(r'\.asi$', '', a, flags=re.I)
            info = next(((k, v) for k, v in self.asi_info.items() if stem.lower().startswith(k.lower())), None)
            hooks = [h for h in self.hooks_created if info and h.lower().startswith(info[0].lower() + '_')]
            state = 'attached' if a in self.attached else ('loaded (no SPI)' if not info else 'NOT ATTACHED')
            on = sum(1 for h in hooks if h in self.hooks_enabled)
            rows.append([a, info[1][0] if info else '', info[1][1] if info else '', state,
                         ('%d/%d' % (on, len(hooks))) if hooks else ''])
        lines = []
        if self.proxy_ver:
            lines.append('LEBinkProxy %s; core hook [UFunctionBind] %s' % (self.proxy_ver, 'installed' if self.bind_hook else 'NOT installed'))
        if self.modded is not None:
            lines.append('inside the game: %s' % (('%d ASI module(s): %s' % (len(self.asi_modules), ', '.join(self.asi_modules)))
                                                  if self.modded else 'no ASI loader (vanilla launch)'))
        out.append({'id': 'asis', 'title': 'ASI plugins and their hooks', 'head': ['file', 'version', 'by', 'state', 'hooks on'],
                    'rows': rows, 'lines': lines, 'empty': 'no ASI loader log this run'})
        rows = []
        for d, n in sorted(self.mounts.items(), key=lambda kv: kv[1]):
            rows.append([n, d, self.mod_names.get(d.lower(), ''), 'yes' if d in self.mounted else 'NO', self.tex.get(d, '')])
        out.append({'id': 'mods', 'title': 'DLC mods (mount priority: higher wins where two replace the same file)',
                    'head': ['mount', 'folder', 'name', 'mounted', 'textures'], 'rows': rows,
                    'lines': (['startup files: ' + ', '.join(self.startup)] if self.startup else []),
                    'empty': 'no autoload log this run (ME2 / ME3 mount DLC mods themselves, without a log)'})
        tot = self.tex_total or 1
        rows = [[self.mod_label(d), n, '%d%%' % round(100.0 * n / tot)] for d, n in sorted(self.tex.items(), key=lambda kv: -kv[1])]
        out.append({'id': 'textures', 'title': 'Textures replaced, by mod (%d)' % self.tex_total, 'head': ['mod', 'textures', 'share'],
                    'rows': rows, 'lines': (['last: %s via %s' % (self.last_tex[0], self.mod_label(self.last_tex[1]))]
                                            if self.tex_total else []) + (['manifests: ' + ', '.join(self.manifests)] if self.manifests else []),
                    'empty': 'no texture overrides this run'})
        rows = [[k, v] for k, v in sorted(self.saves.items())]
        out.append({'id': 'saves', 'title': 'Saves written this session', 'head': ['save', 'writes'] if rows else None,
                    'rows': rows, 'lines': [], 'empty': 'no save written'})
        facts = []
        if self.game:
            facts.append('game: %s (%s)' % (self.game, self.exe))
        b = self.boot_s()
        if b is not None:
            facts.append('launch to mods ready: %s' % fmt_dur(b))
        if self.mounts:
            facts.append('DLC mods: %d found, %d mounted' % (len(self.mounts), len(set(self.mounted))))
        facts.append('shutdown: %s' % ('clean ("goodbye")' if self.clean else 'begun, not finished' if self.detaching else 'not in the log'))
        if self.old_lines:
            facts.append('%d line(s) from an earlier run were skipped' % self.old_lines)
        facts.append('%d routine line(s) counted and hidden' % self.noise)
        for src, (n, e, w) in sorted(self.src_counts.items()):
            facts.append('%-12s %6d lines, %d error(s), %d warning(s)' % (src, n, e, w))
        out.append({'id': 'facts', 'title': 'Logs and facts', 'lines': facts})
        return out

    def cards(self):
        b = self.boot_s()
        return {'Game': self.game or None,
                'ASIs': len(self.asi_found) or None,
                'DLC mods mounted': len(set(self.mounted)) or None,
                'Launch to ready': fmt_dur(b) if b is not None else None,
                'Last area': self.where_text() or None,
                'Textures replaced': self.tex_total or None,
                'Saves written': sum(self.saves.values()) or None}

    def run_extra(self):
        b = self.boot_s()
        return {'game': self.game or None, 'boot_s': round(b, 1) if b is not None else None,
                'mounted': len(set(self.mounted)), 'asis': len(self.asi_found), 'last_area': self.where_text() or None,
                'areas': [a['area'] for a in self.areas], 'textures': self.tex_total, 'teardown': bool(self.clean),
                'modded': self.modded, 'save_writes': sum(self.saves.values())}
