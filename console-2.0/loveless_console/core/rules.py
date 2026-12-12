r"""Knowledge-base rules: what a log line means, how bad it is, and what to do.

A game pack lists its rules as plain data (see games/<id>/rules.py). Each rule:

    rule('lua.syntax', r"\[LUA\].*?([^\\/\s]+\.script):(\d+):\s*(.*)", 'error', 'lua',
         'Lua error in {0}:{1}', explain='{2}', fix='...', mod=0)

- level: noise | debug | info | warn | error | fatal  (fatal = the game stops)
- title / explain / fix may use {0}, {1}... for the regex groups
- mod: which regex group names the mod (int), or a callable(match, line) -> mod name, or None
- source: only match lines from this log (pack's log name), or None for any
- phase: move the session to this phase when the rule matches (e.g. 'menu'), optional
Rules are tried in order; the first match wins.
"""
import re

LEVELS = ('noise', 'debug', 'info', 'warn', 'error', 'fatal')


class Rule:
    __slots__ = ('id', 're', 'level', 'cat', 'title', 'explain', 'fix', 'mod', 'source', 'phase', 'collapse')

    def __init__(self, id, pattern, level, cat='', title='', explain='', fix='', mod=None, source=None, phase=None,
                 collapse=False, flags=re.I):
        if level not in LEVELS:
            raise ValueError('rule %s: bad level %r' % (id, level))
        self.id, self.level, self.cat = id, level, cat
        self.re = pattern if hasattr(pattern, 'search') else re.compile(pattern, flags)
        self.title, self.explain, self.fix = title or id, explain, fix
        self.mod, self.source, self.phase, self.collapse = mod, source, phase, collapse

    def mod_from(self, m, line):
        if self.mod is None or m is None:
            return None
        try:
            if callable(self.mod):
                return self.mod(m, line)
            return m.group(self.mod + 1) if isinstance(self.mod, int) else m.group(self.mod)
        except (IndexError, re.error):
            return None


class RuleSet:
    def __init__(self, rules):
        self.rules = list(rules)
        ids = [r.id for r in self.rules]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ValueError('duplicate rule ids: %s' % ', '.join(sorted(dup)))
        self.by_id = {r.id: r for r in self.rules}

    def classify(self, msg, source=None):
        for r in self.rules:
            if r.source and source and r.source != source:
                continue
            m = r.re.search(msg)
            if m:
                return r, m
        return None, None


def fill(template, m):
    """'{0} in {1}' with the regex groups; missing groups become '?'."""
    if not template or m is None:
        return template or ''
    groups = [g if g is not None else '?' for g in m.groups()]

    def rep(mm):
        i = int(mm.group(1))
        return groups[i] if i < len(groups) else '?'
    return re.sub(r'\{(\d+)\}', rep, template)


def builder():
    """rules, rule = builder(); rule(...) appends. Lets a pack's rules file read like a list."""
    out = []

    def rule(*a, **kw):
        out.append(Rule(*a, **kw))
    return out, rule
