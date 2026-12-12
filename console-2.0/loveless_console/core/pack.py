"""The contract between the core and a game.

A pack is small: where the game keeps its logs, saves and mods; the rules that explain its log lines;
and any check only that game needs. Everything else (tailing, process watch, dumps, Windows events,
save guard, history, known-good diff, reports, sharing, UI) comes from the core.
"""
from .analyzer import Analyzer
from .rules import RuleSet


class Finding(dict):
    """A pre-flight result: level (error|warn|info), title, detail, fix, items."""

    def __init__(self, level, title, detail='', fix='', items=None, id=None):
        super().__init__(level=level, title=title, detail=detail, fix=fix, items=list(items or []), id=id or title)


def preflight_result(findings, expected=None, stats=None):
    import time
    counts = {'error': 0, 'warn': 0, 'info': 0}
    for f in findings:
        counts[f['level']] = counts.get(f['level'], 0) + 1
    order = {'error': 0, 'warn': 1, 'info': 2}
    return {'when': time.strftime('%Y-%m-%d %H:%M:%S'), 'counts': counts, 'expected': expected or {}, 'stats': stats or {},
            'findings': sorted(findings, key=lambda f: order.get(f['level'], 3))}


class GamePack:
    # ---- identity (class attributes)
    id = 'game'                  # folder name under games/ and data/
    name = 'Game'                # full name shown to players
    short = 'Game'               # short name for window titles
    version = '2.0.0'
    status = 'beta'              # done | beta | experimental: only "done" packs ship in releases
    tied_to = None               # e.g. 'The Convergence mod pack' when the pack targets one mod pack
    steam_appid = None
    process_names = []           # game executables
    cmdline_match = None         # regex, for games running as dotnet.exe / javaw.exe
    extra_app_names = ()         # other apps whose crashes matter (MO2, the launcher...)
    keys = {}                    # extra CAPITAL-letter keys: {'P': ('modpack plan', 'plan')}
    DEFAULT_SETTINGS = {}
    rules = []                   # list of core.rules.Rule
    Analyzer = Analyzer          # subclass for game-specific parsing
    dump_families = ()
    dump_notes = ()
    dump_readers = ()            # callables(core.dumps.Dump) -> lines: read a known crash further (registers, kept memory)
    min_ingame_s = 600           # a run this long without a crash counts as good
    session_from_process = False  # True: the game process starting begins a session even before any log is written
                                  # (games that write no log of their own, or none on a vanilla launch)
    commands = {}                # extra command-line modes: {'plan': 'help text'} -> --plan calls cmd_plan()

    def __init__(self, ctx):
        self.ctx = ctx
        self.paths = {}
        self._ruleset = None

    # ---- discovery
    def detect(self):
        """Fill self.paths (game_dir, user_dir, mods_dir...). Return True when the game was found."""
        return False

    def is_installed(self):
        try:
            return bool(self.detect())
        except Exception:
            return False

    def p(self, key):
        """A path, with the player's override from settings.json winning over detection."""
        return self.ctx.path_override(key) or self.paths.get(key)

    # ---- logs and analysis
    def logs(self):
        """{source_name: path} of the logs to follow right now (missing ones may be left out)."""
        return {}

    def source_for(self, path):
        """Which log source a saved file belongs to (for --analyze of a copied log). Default: match by file name."""
        import os
        name = os.path.basename(path).lower()
        for src, p in (self.logs() or {}).items():
            base = os.path.basename(p).lower()
            if name == base or name.endswith('__' + base) or name.startswith(src.lower()):
                return src
        return 'log'

    def ruleset(self):
        if self._ruleset is None:
            self._ruleset = RuleSet(self.rules)
        return self._ruleset

    def analyzer(self, known=None, ignore=None, expected=None):
        return self.Analyzer(self.ruleset(), known=known, ignore=ignore, expected=expected)

    # ---- evidence
    def save_sets(self):
        return []

    def dump_dirs(self):
        from .paths import crash_dump_dir
        return [crash_dump_dir()]

    def dump_filter(self, filename):
        """Only dumps that belong to this game (default: the name starts with one of the exe names)."""
        f = filename.lower()
        return any(f.startswith(n.lower()) for n in self.process_names) or not self.process_names

    def snapshot_files(self):
        """Config files copied into each session folder at its start ({label: path})."""
        return {}

    def fingerprint(self):
        """See core.baseline. None = this game has no known-good diff."""
        return None

    def game_version(self, analyzer=None):
        """Game (or engine) version, if the pack can tell; `analyzer` is the session that was just read."""
        return None

    # ---- optional features (return None when the game doesn't support them)
    def preflight(self, progress=None):
        return None

    def keybind_clashes(self):
        return None

    def online_check(self):
        return None

    def watch_process(self, proc, age_s, analyzer):
        """Called about once a second from the console loop. proc: the game process dict (or None when the game is not
        running); age_s: seconds since the console first saw it. Returns events for the live view (Analyzer.note(...)),
        e.g. what a look inside the process found (which mod DLLs are loaded)."""
        return []

    def launch_check(self):
        """A reason not to launch right now (shown, then the player confirms), or None."""
        return None

    def launch_cwd(self):
        """Folder to start launch_target() in, when it is a script that expects to run from its own folder."""
        return None

    def launch_choices(self):
        """Everything 'L' could start, as [(label, target)]. With two or more, 'L' asks which one (Enter = launch_target())
        and passes the pick to remember_launch(). [] = just start launch_target()."""
        return []

    def remember_launch(self, target):
        """The player picked this in the 'L' menu; launch_target() should offer it first next time."""

    def launch_target(self):
        """What 'L' starts: a steam:// URL or a file path. None = not supported."""
        if self.steam_appid:
            return 'steam://rungameid/%s' % self.steam_appid
        return None

    def reading(self, pm):
        """Extra plain-language lines for the post-mortem's reading of the evidence."""
        return []

    def ui_start(self, ui):
        """The live view is starting: restore view toggles the pack remembers in settings."""
        return None

    def crash_is_harmless(self, an, run, dumps):
        """A crash the game always has on the way out, after everything was saved: -> a short reason, or None.
        The verdict stays "crash", but the run can still count as a good run for the known-good baseline."""
        return None

    def not_good_reason(self, analyzer, run):
        """A reason this run must not become the known-good baseline even though it played long enough
        (for example a game limit was hit and content was dropped): -> short text, or None (default)."""
        return None

    def info_lines(self):
        return ['%-12s %s' % (k, v) for k, v in sorted(self.paths.items())]

    def scrub_words(self):
        """Extra words the share-for-help scrubber removes (e.g. a profile or character name)."""
        return ()

    def mods_loaded(self, analyzer):
        """For the VRAM ledger and history: number of mods the session loaded, if the pack can tell."""
        return None
