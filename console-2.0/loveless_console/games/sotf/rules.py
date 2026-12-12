"""What RedLoader's Latest.log and Sons of the Forest's Player.log lines mean.

Noise rules come from the developer's first vanilla and first modded launches (2026-12-12); error rules follow RedLoader's
MelonLoader-style output ([Tag] message, .NET exception text, "at Namespace.Type.Method" frames) and are hints until a
real mod failure is seen."""
from loveless_console.core.rules import builder

RULES, rule = builder()

# ---------------------------------------------------------------- RedLoader: start-up (normal)
rule('rl.reshade', r'^Trying to fix and init Reshade', 'noise', 'redloader', source='redloader')
rule('rl.unity_libs', r'^(Downloading|Extracting downloaded) unity base libraries', 'info', 'redloader',
     'RedLoader fetched Unity base libraries (first launch or after an update)', source='redloader')
rule('rl.unstrip', r'has unsupported type .* the type will be unusable|^Failed to restore \d+ (fields|methods)|IL unstrip statistics|'
     r'potentially dead methods|Dead method statistics', 'noise', 'redloader', source='redloader')
rule('rl.prefs', r'^MelonPreferences Loaded from|^Registered keybind|^Preferences Saved!', 'noise', 'redloader', source='redloader')
rule('rl.chain', r'^\d+ (patchers loaded|assemblies discovered|plugins to load)|^Executing \d+ patch|^Chainloader', 'noise',
     'redloader', source='redloader')

# ---------------------------------------------------------------- RedLoader: problems
rule('rl.load_failed', r'(?:Failed to load|Could not load|Error loading|Unable to load)\s+(?:mod|plugin|assembly)?\s*["\']?([\w.\-]+?)(?:\.dll)?["\']?(?:\s|:|$)',
     'error', 'mods', 'A mod failed to load: {0}',
     explain='RedLoader could not load this mod. Usually it was built for a different RedLoader or game version, or a library it '
             'needs is missing.',
     fix='Check the mod page for a version matching RedLoader 0.8.6; the pre-flight (k) lists missing dependencies.', mod=0,
     source='redloader')
rule('rl.dependency', r'(missing|unresolved|requires?)\s+dependenc\w*\W+([\w.\-]+)', 'error', 'mods', 'Missing dependency: {1}',
     fix='Install {1} (same site as the mod) into Mods\\ or Libs\\.', source='redloader')
rule('rl.harmony', r'(HarmonyException|Patching exception in method|Failed to patch)\s*:?\s*(.*)', 'error', 'mods',
     'A Harmony patch failed',
     explain='A mod tried to change game code that is not where it expects. Its feature will not work and may break things '
             'around it.', fix='Update the mod, or remove it if no update exists for this game build.', source='redloader')
rule('rl.mod_error', r'^\[([^\]]{2,60})\]\s*\[?(?:ERROR|Error|EXCEPTION)\]?:?\s*(.*)', 'error', 'mods', 'Mod error: {0}',
     explain='{1}', mod=0, collapse='Mod errors', source='redloader')
rule('rl.exception', r'\b(\w+(?:Exception|Error))(?::\s*(.*))?$', 'error', 'mods', '{0} in mod code',
     explain='{1}', collapse='Exceptions', source='redloader')

# ---------------------------------------------------------------- Player.log: normal on vanilla
rule('pl.gsm', r'Missing GameSettingsManager Instance', 'noise', 'game', source='player')
rule('pl.volume', r"Couldn't find Volume Profile", 'noise', 'game', source='player')
rule('pl.fps', r'^Fps Limiter set to', 'noise', 'game', source='player')
rule('pl.dupe', r'^Duplicate (FpsLimiter|GameSettingsManager)', 'noise', 'game', source='player')

# ---------------------------------------------------------------- Player.log: settings and problems
rule('pl.invalid_setting', r'^Invalid ([\w ]+?) "([^"]*)"', 'warn', 'settings', 'Setting refused by the game: {0} "{1}"',
     explain='SonsGameSettings.cfg has a value this build does not accept, so the game used its default.',
     fix='Set it again in the in-game menu (or delete that entry from SonsGameSettings.cfg).', source='player')
rule('pl.crash', r'^Crash!!!|Fatal error in gc|^\s*ERROR: SymGetSymFromAddr', 'fatal', 'crash', 'Unity native crash',
     explain='The engine itself crashed; the console\'s dump reader names the module.', source='player')
rule('pl.oom', r'Could not allocate memory|out of memory', 'fatal', 'memory', 'Out of memory',
     fix='Close other programs; lower Textures.', source='player')
rule('pl.nullref', r'NullReferenceException', 'warn', 'game', 'NullReferenceException in game code',
     explain='Common in Sons even unmodded; it matters when it starts right after a new mod or repeats thousands of times.',
     collapse='NullReferenceException', source='player')
rule('pl.exception', r'\b(\w+Exception)\b(?::\s*(.*))?', 'warn', 'game', '{0}', explain='{1}', collapse='Exceptions (Player.log)',
     source='player')
