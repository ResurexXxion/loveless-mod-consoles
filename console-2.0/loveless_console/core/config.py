"""Settings and state for one game: data\\<game>\\settings.json (the player edits it) and state.json (ours)."""
import os, sys, json

from .util import load_json, save_json

CORE_DEFAULTS = {
    "mode": "gamer",              # gamer | dev: what the live view shows at start
    "min_level": "warn",          # live view: debug | info | warn | error (NEW problems always show)
    "ignore": [],                 # rule ids or regexes to hide entirely
    "pins": {},                   # setting -> value you chose; the pre-flight warns when it changes
    "keep_sessions": 40,          # session folders kept (crash sessions are kept twice as long)
    "keep_save_backups": 10,      # copies kept per save
    "backup_saves": True,
    "backup_autosaves": False,
    "backup_at_launch": True,     # copy every save when the game starts
    "archive_interval_s": 30,     # how often the running session's logs are copied
    "gpu_poll_s": 10,
    "vram_yellow_gb": 0,          # 0 = work it out from your card (77 % / 87 % / 95 %)
    "vram_red_gb": 0,
    "vram_total_red_gb": 0,
    "online_checks": False,       # anything that needs the internet is opt-in
    "windows_events": True,
    "raw": False,                 # the raw log lines (r) at start; r remembers what you chose last
    "hang_dump": False,           # mini-dump of the game when Windows says "not responding" (a hang leaves no crash dump)
    "hang_dump_after_s": 30,      # ... after this many seconds of "not responding" (loading screens can stall a while)
    "paths": {},                  # override any detected path, e.g. {"game_dir": "D:\\\\Games\\\\Kenshi"}
}


def app_dir():
    """Folder of the program itself (next to the .exe when frozen)."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def default_data_root():
    return os.path.join(app_dir(), 'data')


class Ctx:
    def __init__(self, pack_cls, data_root=None, overrides=None):
        self.pack_id = pack_cls.id
        self.data_dir = os.path.join(data_root or default_data_root(), pack_cls.id)
        os.makedirs(self.data_dir, exist_ok=True)
        self.settings_path = os.path.join(self.data_dir, 'settings.json')
        self.settings = json.loads(json.dumps(CORE_DEFAULTS))
        self.settings.update(json.loads(json.dumps(pack_cls.DEFAULT_SETTINGS)))
        user = load_json(self.settings_path, None)
        self.settings_error = None
        if isinstance(user, dict):
            self.settings.update(user)
        elif os.path.exists(self.settings_path):
            self.settings_error = 'settings.json could not be read; using defaults (fix or delete it)'
        else:
            self.save_settings()
        for k, v in (overrides or {}).items():
            if v is None:
                continue
            if k == 'paths':
                self.settings['paths'] = dict(self.settings.get('paths') or {}, **v)   # this run only; not saved
            else:
                self.settings[k] = v
        self.sessions_dir = self.sub('sessions')
        self.save_backup_dir = self.sub('save-backups')
        self.cache_dir = self.sub('cache')
        self.state_path = os.path.join(self.data_dir, 'state.json')

    def sub(self, name):
        p = os.path.join(self.data_dir, name)
        os.makedirs(p, exist_ok=True)
        return p

    def file(self, name):
        return os.path.join(self.data_dir, name)

    def path_override(self, key):
        return (self.settings.get('paths') or {}).get(key) or None

    def save_settings(self):
        save_json(self.settings_path, self.settings, indent=2)

    def remember(self, key, value):
        """Set one setting now and in settings.json, leaving the rest of the file (and this run's overrides) as they are."""
        self.settings[key] = value
        user = load_json(self.settings_path, None)
        if not isinstance(user, dict):
            if os.path.exists(self.settings_path):
                return          # a settings.json we can't read is the player's to fix; don't overwrite it
            user = {}
        user[key] = value
        save_json(self.settings_path, user, indent=2)

    def load_state(self):
        return load_json(self.state_path, {}) or {}

    def save_state(self, st):
        save_json(self.state_path, st)
