"""Reads skse64.log (start-up and phases), EngineFixes.log and a Crash Logger report (crash-*.log).

The crash report is gathered whole (exception, relevant objects, probable call stack), then turned into one fatal group
whose "mod" is the first mod DLL in the probable call stack, mapped to its MO2 mod folder when the pack knows it."""
import re

from loveless_console.core.analyzer import Analyzer, SKIP
from loveless_console.core.rules import Rule

GAME_MODULES = re.compile(r'^(skyrimse\.exe|ntdll|kernel|kernelbase|ucrtbase|msvcp|vcruntime|user32|win32u|d3d|dxgi|nv|amd|'
                          r'skse64_|crashlogger|kernel32)', re.I)
# Frameworks and hook chains that sit in almost every call stack (they pass calls through): never the first suspect.
FRAMEWORKS = re.compile(r'^(po3_papyrusextender|po3_tweaks|openanimationreplacer|skseMenuFramework|mcm-unlocked|enginefixes|'
                        r'ssedisplaytweaks|papyrusutil|jcontainers64|consoleutilsse|address|crashlogger|skyprompt|smarttalk|'
                        r'immersiveequipmentdisplays|mcmhelper|behaviordatainjector|nemesis|pandora|precision|truehud|'
                        r'sksemenuframework|po3_baseobjectswapper|po3_spellperkitemdistributor|keywordItemdistributor)\.dll$', re.I)
OBJ_PLUGIN = re.compile(r'\("([^"]+\.es[pml])"\)', re.I)
FRAME = re.compile(r'^\s*\[\s*\d+\]\[([PS])\]\s+0x[0-9A-F]+\s+(\S+?)\+([0-9A-F]+)', re.I)
EXC = re.compile(r'Unhandled exception "([^"]+)" at (0x[0-9A-F]+)(?:\s+(\S+))?', re.I)
SECTION = re.compile(r'^([A-Z][A-Z /]+?)\s*(?:\(.*\))?:\s*$')


class SkyrimAnalyzer(Analyzer):
    PHASES = [('start', 'Starting'), ('loading', 'Loading plugins'), ('menu', 'Main menu'), ('ingame', 'In game')]
    MARKERS = [(r'^checking plugin', 'loading', 'skse'),
               (r'dispatch message \(8\) to plugin listeners', 'menu', 'skse'),          # kMessage_DataLoaded
               (r'dispatch message \((3|7)\) to plugin listeners', 'ingame', 'skse')]    # PostLoadGame / NewGame
    FATAL_FROM_RULES = False

    def __init__(self, rules, known=None, ignore=None, expected=None, owners=None, user_re=None):
        self.owners = owners or {}      # {'dll': {name_lower: mod}, 'plugin': {name_lower: mod}}
        self.user_re = re.compile(user_re or r'^\[NoDelete\]', re.I)   # mods you added (vs the curated list)
        super().__init__(rules, known=known, ignore=ignore, expected=expected)

    def reset(self):
        super().reset()
        self.report = None              # crash report being gathered
        self.reports = []

    # ------------------------------------------------------------------ lines
    def on_line(self, source, line, body, sec, ts=None):
        if source == 'skse':
            m = re.search(r'SKSE64 runtime: initialize \(version = ([\d.]+)', body)
            if m:
                self.header['skse'] = m.group(1)
            return []
        if source != 'crash':
            return []
        r = self.report
        m = re.match(r'Skyrim SSE v([\d.]+)', body)
        if m:
            self.header['game'] = m.group(1)
        m = re.match(r'CrashLogger\S* v(\S+)', body)
        if m:
            self.header['crashlogger'] = m.group(1)
        m = re.match(r'CRASH TIME: (.*)', body)
        if m:
            self._flush(sec)
            self.report = {'time': m.group(1).strip(), 'exc': None, 'objects': [], 'frames': [], 'text': [], 'section': ''}
            return (SKIP, [])
        if r is None:
            m = EXC.search(body)
            if not m:
                return (SKIP, [])
            self.report = r = {'time': '', 'exc': None, 'objects': [], 'frames': [], 'text': [], 'section': ''}
        m = EXC.search(body)
        if m and r['exc'] is None:
            r['exc'] = (m.group(1), m.group(2), m.group(3) or '')
        s = SECTION.match(body.strip())
        if s:
            r['section'] = s.group(1)
            if r['section'].startswith(('REGISTERS', 'STACK', 'MODULES', 'SKSE PLUGINS', 'PLUGINS')):
                self._flush(sec)
            return (SKIP, [])
        if self.report is None:
            return (SKIP, [])
        if len(r['text']) < 60:
            r['text'].append(body)
        if r['section'].startswith('POSSIBLE RELEVANT OBJECTS'):
            r['objects'] += OBJ_PLUGIN.findall(body)
        if r['section'].startswith('CALL STACK'):
            f = FRAME.match(body)
            if f and f.group(1).upper() == 'P':
                r['frames'].append(f.group(2))
        return (SKIP, [])

    def finish(self):
        return self._flush(self.last_sec)

    def idle(self, idle_s):
        return self._flush(self.last_sec) if self.report and idle_s > 3 else []

    # ------------------------------------------------------------------ crash
    def _flush(self, sec):
        r, self.report = self.report, None
        if not r or not r['exc']:
            return []
        self.reports.append(r)
        text = '\n'.join(r['text'])
        dlls = [f for f in r['frames'] if f.lower().endswith('.dll') and not GAME_MODULES.match(f)]
        own = [d for d in dlls if not FRAMEWORKS.match(d)]
        first = (own or dlls or [None])[0]
        owner = self.owners.get('dll', {}).get(first.lower()) if first else None
        # Only a mod YOU added is named as the suspect: list mods are part of a tested whole, and "disable it" would break
        # the list. For a list DLL the reading says where it sits and to report it instead (see Pack.reading).
        mod = owner if owner and self.user_re.search(owner) else None
        suspect = '%s (%s)' % (first, owner) if first and owner else first
        plugins = []
        for p in r['objects']:
            if p not in plugins:
                plugins.append(p)
        rule, m = self.rules.classify(text, 'crash')
        if rule is None:
            rule = Rule('crash.generic', r'.', 'fatal', 'crash', 'Crash')
            m = None
        exc = '%s at %s %s' % r['exc']
        body = '%s | stack: %s | objects: %s' % (exc, ' > '.join(dlls[:4]) or 'game code only', ', '.join(plugins[:6]) or '-')
        if rule.id == 'crash.generic':
            m = re.search(r'(.*)', r['exc'][0])
        evs = self.problem(rule, m, body, r['time'], sec, 'crash')
        g = self.last_group
        if g is not None:
            g.mod = mod
            g.refs = (['DLLs in the call stack: ' + ', '.join(dlls[:6])] if dlls else []) + \
                     (['Plugins near the crash: ' + ', '.join('%s (%s)' % (p, self.owners.get('plugin', {}).get(p.lower(), '?'))
                                                             for p in plugins[:6])] if plugins else [])
        if self.fatal is None:
            evs += self.crash(g, exc, sec, dlls=dlls[:6], plugins=plugins[:10], crash_time=r['time'],
                              suspect=None if mod else suspect)
        return evs

    def sections(self):
        if not self.reports:
            return []
        rows = []
        for r in self.reports:
            dl = [f for f in r['frames'] if f.lower().endswith('.dll') and not GAME_MODULES.match(f)]
            rows.append([r['time'], r['exc'][0], ', '.join(dl[:3]) or 'game code', ', '.join(dict.fromkeys(r['objects']))[:120]])
        return [{'id': 'crashes', 'title': 'Crash Logger reports', 'head': ['time', 'exception', 'mod DLLs in stack', 'plugins near it'],
                 'rows': rows}]

    def cards(self):
        return {'SKSE': self.header.get('skse', '?'), 'Game': self.header.get('game', '?')}
