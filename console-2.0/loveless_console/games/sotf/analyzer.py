r"""Reads RedLoader's _Redloader\Latest.log ([HH:MM:SS.mmm] lines) and Unity's Player.log (no timestamps).

Built from the developer's first modded launch (2026-12-12 06:26, RedLoader 0.8.6, 16 mods, clean title screen and quit).
From that log: every mod prints a banner (name vN (id) / by author / Assembly: X.dll) then "Loaded mod <name> for game <v>";
"N plugins to load" + "Chainloader startup complete" end the loading; "Preferences Saved!" is written on a normal quit.
Player.log reaches the title in SonsTitleScene; SonsMain is the world scene (in-game marker: inferred, not yet seen live).
Mod exceptions are attributed by the [Tag] RedLoader prints, else by the first stack frame whose namespace is a mod's.
RedLoader writes an untagged exception as one stamped line followed by unstamped frames (and, for IL2CPP exceptions, a second
copy of the message inside BEGIN/END IL2CPP STACK TRACE). Such an exception is held until the next stamped line, so it is
grouped by the mod its frames name; "====== HARMONY EXCEPTION ======" plus the stamped line after it is one exception, named by
the game method it hit when no mod frame is present. Checked against the first world session (2026-12-12 09:16, 3 per-frame
spammers: Better Parry 10,755, RPG of the Forest 4,273, GunDamage 3,075)."""
import re

from loveless_console.core.analyzer import Analyzer, SKIP

HEAD = re.compile(r'^\[(\d\d):(\d\d):(\d\d)\.(\d{3})\]\s?(.*)$')
BANNER = re.compile(r'^(.+?) v(\S+) \(([^)]+)\)$')
ASM = re.compile(r'^Assembly: (\S+\.dll)$', re.I)
LOADED = re.compile(r'^Loaded mod (.*?) for game ?(\S*)$')
TAG = re.compile(r'^\[([^\]]{2,60})\]\s')
FRAME = re.compile(r'(?:^|\s)at ([A-Za-z_][\w.`]*)\.')
EXC_HEAD = re.compile(r'^(?:Il2CppInterop\.Runtime\.Il2CppException: )?(?:[\w.]+\.)?\w+(?:Exception|Error)\b(?::|$)')
HARMONY_HEAD = re.compile(r'^=+ HARMONY EXCEPTION =+$')
NATIVE_FRAME = re.compile(r'at \(il2cpp -> managed\) (\w+)\(|at ([\w.`]+)\.(\w+)\(')
GAME_NS = re.compile(r'^(Sons|Endnight|TheForest|UnityEngine|System|Il2Cpp|RedLoader|SonsSdk|HarmonyLib|MonoMod|Bolt|Pathfinding|FMOD)\b')


class SotfAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('loading', 'RedLoader loading mods'), ('menu', 'Title screen'), ('ingame', 'In game')]
    MARKERS = [(r'^(Chainloader initialized|Generating interop assemblies|Running under Unity)', 'loading', 'redloader'),
               (r'SonsTitleScene', 'menu', 'player'),
               (r'^Chainloader startup complete', 'menu', 'redloader'),
               (r'\bSonsMain\b', 'ingame', 'player'),
               (r'^=== Game Scene Initialized ===$', 'ingame', 'redloader')]   # printed when a world finishes loading (09:20:18 in world 1)
    CLEAN_EXIT = r'^Preferences Saved!$'
    WALLCLOCK = False

    def __init__(self, rules, known=None, ignore=None, expected=None, owners=None):
        self.owners = {k.lower(): v for k, v in (owners or {}).items()}
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self._day, self._prev_tod = 0, None
        self.loader_ver = None
        self.game_ver = ''
        self.unity = ''
        self.loaded = {}            # mod id -> 'loaded' | 'failed'
        self.versions = {}          # mod id -> version
        self.planned = None         # "N plugins to load"
        self.interop_s = 0
        self._interop_t0 = None
        self._banner = None
        self.mod_errors = {}        # mod -> count
        self.menu_at = None
        self._pend = None           # held untagged exception: dict(body, ts, sec, frames, harmony)
        self._hint = None
        self._hint_ref = None
        self._src = None
        self.patch_owner = None     # set by the pack: game method name -> [mod names whose DLL contains that name]

    # ------------------------------------------------------------------ time
    def _tod(self, h, mi, s, ms):
        tod = int(h) * 3600 + int(mi) * 60 + int(s) + int(ms) / 1000.0
        if self._prev_tod is not None and tod < self._prev_tod - 12 * 3600:
            self._day += 86400
        self._prev_tod = tod
        return tod + self._day

    def split(self, source, line):
        line = line.rstrip('\r\n')
        if source == 'redloader':
            m = HEAD.match(line)
            if m:
                return self._tod(*m.groups()[:4]), '%s:%s:%s.%s' % m.groups()[:4], m.group(5)
        return None, '', line

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        self._src = source
        if source == 'player':
            m = re.match(r'Initialize engine version: (\S+)', body)
            if m:
                self.unity = m.group(1)
            return []
        evs = []
        stamped = bool(HEAD.match(line))
        if self._pend is not None:
            if not stamped:
                self._pend['frames'].append(body)
                return (SKIP, [])
            if self._pend['harmony'] and self._pend['body'] is None and EXC_HEAD.match(body) and not TAG.match(body):
                self._pend.update(body=body, ts=ts, sec=sec)       # the exception line that belongs to the Harmony header
                return (SKIP, [])
            evs = self._flush()
        if stamped and HARMONY_HEAD.match(body):
            self._pend = {'body': None, 'ts': ts, 'sec': sec, 'frames': [], 'harmony': True}
            return (SKIP, evs)
        if stamped and EXC_HEAD.match(body) and not TAG.match(body):
            self._pend = {'body': body, 'ts': ts, 'sec': sec, 'frames': [], 'harmony': False}
            return (SKIP, evs)
        if not stamped and re.match(r'\s*at \S', body):
            # a stack frame under the last exception: name the mod from it if the exception line could not
            g = self.last_group
            if g is not None and g.mod is None and g.level in ('error', 'fatal'):
                mod = self._mod_from_frames(body)
                if mod:
                    g.mod = mod
                    self.mod_errors[mod] = self.mod_errors.get(mod, 0) + 1
            return (SKIP, evs)
        m = re.match(r'Running under Unity (\S+)', body)
        if m:
            self.unity = m.group(1)
            self.loader_ver = self.loader_ver or '?'
        if body.startswith('Generating interop assemblies'):
            self._interop_t0 = sec
        elif body.startswith('Writing method pointer map') and self._interop_t0 is not None and sec is not None:
            self.interop_s = int(sec - self._interop_t0)
        b = BANNER.match(body)
        if b and not body.startswith('Running'):
            self._banner = {'name': b.group(1), 'ver': b.group(2), 'id': b.group(3)}
            return (SKIP, evs)
        if self._banner and (body.startswith('by ') or ASM.match(body) or body.startswith('-----')):
            a = ASM.match(body)
            if a:
                self._banner['dll'] = a.group(1)
                self.owners.setdefault(a.group(1)[:-4].lower(), self._banner['name'])
            return (SKIP, evs)
        m = LOADED.match(body)
        if m and self._banner:
            mid = self._banner['id']
            self.loaded[mid] = 'loaded'
            self.versions[mid] = self._banner['ver']
            self._banner = None
            return (SKIP, evs)
        m = re.match(r'(\d+) plugins to load', body)
        if m:
            self.planned = int(m.group(1))
        if self.menu_at is None and sec is not None and body.startswith('Chainloader startup complete'):
            self.menu_at = sec
        return evs

    def _flush(self):
        """Group the held exception now that its frames are known."""
        p, self._pend = self._pend, None
        if p is None:
            return []
        frames = '\n'.join(p['frames'])
        body = p['body'] or 'Harmony exception'
        hint = None
        if p['harmony'] and not self._mod_from_frames(frames):
            for f in NATIVE_FRAME.finditer(frames):
                meth = f.group(1) or f.group(3)
                if f.group(1) or not GAME_NS.match(f.group(2)):
                    hint = '(Harmony patch on %s)' % meth
                    names = []
                    if self.patch_owner:
                        try:
                            names = self.patch_owner(meth) or []
                        except Exception:
                            names = []
                    if len(names) == 1:
                        hint = names[0]
                        self._hint_ref = ('Harmony patch on %s: %s is the only installed mod whose DLL names that method '
                                          '(inferred)' % (meth, names[0]))
                    elif names:
                        hint = '(Harmony patch on %s: one of %s)' % (meth, ', '.join(names[:4]))
                    break
        rule, m = self.rules.classify(body, 'redloader')
        if rule is None:
            return []
        self._hint = hint
        try:
            return self.problem(rule, m, body + '\n' + frames, p['ts'], p['sec'], 'redloader')
        finally:
            self._hint = self._hint_ref = None

    def idle(self, idle_s):
        # live view: a quiet log means the held exception's frames are all written
        return self._flush() if self._pend is not None and idle_s >= 1 else []

    def finish(self):
        return self._flush()

    def attribute(self, group, match, body):
        if group.mod:
            low = group.mod.lower()
            group.mod = self.owners.get(low) or self.owners.get(re.sub(r'[\W_]', '', low)) or group.mod
            return
        t = TAG.match(body)
        if t:
            tag = t.group(1).lower()
            key = tag if tag in self.owners else re.sub(r'[\W_]', '', tag)   # [Nebula_Menu] -> nebulamenu
            if key in self.owners:
                group.mod = self.owners[key]
                return
        group.mod = self._mod_from_frames(body)
        if not group.mod and self._hint:
            group.mod = self._hint
            if self._hint_ref:
                group.refs.append(self._hint_ref)

    def _mod_from_frames(self, text):
        for f in FRAME.finditer(text):
            ns = f.group(1)
            if GAME_NS.match(ns):
                continue
            root = ns.split('.')[0].lower()
            if root in self.owners:
                return self.owners[root]
        return None

    def after_group(self, group, is_new):
        if group.level in ('error', 'fatal') and group.mod:
            self.mod_errors[group.mod] = self.mod_errors.get(group.mod, 0) + 1

    def set_phase(self, ph, sec):
        # Player.log has no clock, so when the two logs are read one after the other its title-screen marker can arrive
        # after RedLoader's "Preferences Saved!": never step back from Closed to an earlier phase.
        if self.phase == 'closed' and ph in ('loading', 'menu'):
            return None
        # ...and its title-screen line is read after RedLoader's world-load line: don't step back from In game on it.
        if self.phase == 'ingame' and ph == 'menu' and self._src == 'player':
            return None
        return super().set_phase(ph, sec)

    # ------------------------------------------------------------------ report
    def sections(self):
        rows = [[mid, self.versions.get(mid, '?'), st] for mid, st in sorted(self.loaded.items(), key=lambda kv: kv[0].lower())]
        lines = []
        if self.planned is not None and self.planned != len(rows):
            lines.append('RedLoader planned %d mods but %d printed "Loaded mod".' % (self.planned, len(rows)))
        if self.interop_s:
            lines.append('Interop assemblies rebuilt this launch (%d s).' % self.interop_s)
        return [{'id': 'mods', 'title': 'RedLoader mods', 'head': ['id', 'version', 'status'], 'rows': rows, 'lines': lines,
                 'empty': 'RedLoader did not list any mods this run'}]

    def cards(self):
        return {'Mods loaded': '%d%s' % (len(self.loaded), ('/%d' % self.planned) if self.planned is not None else ''),
                'Unity': self.unity or '?', 'Mod errors': sum(self.mod_errors.values())}
