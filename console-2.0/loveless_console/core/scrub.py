"""Redaction for anything a player shares: user name, PC name, Steam IDs, profile paths, e-mail addresses, IPs.

Used by the "share for help" bundle and by the test-fixture tool, so real logs never carry personal data.
"""
import os, re, socket

from .util import IS_WIN


def _ids():
    out = {}
    user = os.environ.get('USERNAME') or os.environ.get('USER') or ''
    if not user:
        try:
            user = os.path.basename(os.path.expanduser('~'))
        except Exception:
            user = ''
    if user and len(user) >= 3:
        out['user'] = user
    pc = os.environ.get('COMPUTERNAME') or ''
    if not pc:
        try:
            pc = socket.gethostname()
        except Exception:
            pc = ''
    if pc and len(pc) >= 3:
        out['pc'] = pc
    return out


class Scrubber:
    """scrub(text) -> text with personal details replaced by <USER>, <PC>, <STEAMID> ..."""

    def __init__(self, extra_words=(), steam_ids=None, user=None, pc=None):
        ids = _ids()
        self.user = user if user is not None else ids.get('user')
        self.pc = pc if pc is not None else ids.get('pc')
        if steam_ids is None:
            try:
                from .paths import steam_user_ids
                steam_ids = steam_user_ids()
            except Exception:
                steam_ids = []
        self.rules = []
        home = os.path.expanduser('~')
        if home and len(home) > 3:
            self._lit(home, r'%USERPROFILE%')
            self._lit(home.replace('\\', '/'), '%USERPROFILE%')
        if self.user:
            # profile folders first (keeps the path readable), then the bare name as a whole word
            self.rules.append((re.compile(r'(?i)(\\Users\\|/Users/|/home/)' + re.escape(self.user) + r'(?=[\\/]|\b)'), r'\1<USER>'))
            self.rules.append((re.compile(r'(?i)(?<![A-Za-z0-9])' + re.escape(self.user) + r'(?![A-Za-z0-9])'), '<USER>'))
        if self.pc:
            self.rules.append((re.compile(r'(?i)(?<![A-Za-z0-9])' + re.escape(self.pc) + r'(?![A-Za-z0-9])'), '<PC>'))
        for sid in steam_ids or []:
            self.rules.append((re.compile(re.escape(sid)), '<STEAMID>'))
            try:
                acc = str(int(sid) - 76561197960265728)   # SteamID3 account number (userdata folders)
                self.rules.append((re.compile(r'(?<!\d)' + acc + r'(?!\d)'), '<STEAMACCOUNT>'))
            except ValueError:
                pass
        # any SteamID64 at all (they all start 7656119)
        self.rules.append((re.compile(r'(?<!\d)7656119\d{10}(?!\d)'), '<STEAMID>'))
        self.rules.append((re.compile(r'[\w.+-]+@[\w-]+\.[\w.-]+'), '<EMAIL>'))
        # IPv4 addresses, but not version numbers ("1.25.1.0", "v2.7.2.0", "version 10.0.0.1")
        self.rules.append((re.compile(r'(?i)(?<![\d.v])(?<!version )(?<!build )(?:1\d|[2-9]\d|1\d\d|2[0-4]\d|25[0-5])'
                                      r'\.(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){2}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])'), '<IP>'))
        for w in extra_words:
            if w and len(w) >= 3:
                self.rules.append((re.compile(r'(?i)\b' + re.escape(w) + r'\b'), '<REDACTED>'))

    def _lit(self, s, repl):
        self.rules.append((re.compile(re.escape(s), re.I), repl.replace('\\', '\\\\')))

    PROFILE_RE = re.compile(r'(?i)(\\Users\\|/Users/|/home/)([^\\/:*?"<>|\r\n]{2,64}?)(?=[\\/])')
    NOT_USERS = {'public', 'default', 'default user', 'all users', '<user>', '%username%'}

    def scrub(self, text):
        if not text:
            return text
        # profile folders of any user (a log can come from another PC): also hide that name elsewhere in the text
        others = {m.group(2) for m in self.PROFILE_RE.finditer(text)
                  if m.group(2).lower() not in self.NOT_USERS and m.group(2) != self.user}
        for rx, repl in self.rules:
            text = rx.sub(repl, text)
        for name in sorted(others, key=len, reverse=True):
            text = re.sub(r'(?i)(\\Users\\|/Users/|/home/)' + re.escape(name) + r'(?=[\\/])', r'\1<USER>', text)
            if len(name) >= 3:
                text = re.sub(r'(?i)(?<![A-Za-z0-9])' + re.escape(name) + r'(?![A-Za-z0-9])', '<USER>', text)
        return text

    def scrub_obj(self, obj):
        """Recursively scrub every string in a JSON-like structure."""
        if isinstance(obj, str):
            return self.scrub(obj)
        if isinstance(obj, list):
            return [self.scrub_obj(x) for x in obj]
        if isinstance(obj, tuple):
            return tuple(self.scrub_obj(x) for x in obj)
        if isinstance(obj, dict):
            return {self.scrub(k) if isinstance(k, str) else k: self.scrub_obj(v) for k, v in obj.items()}
        return obj
