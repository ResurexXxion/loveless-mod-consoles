r"""Hellgate: London (single player) knowledge base.

Built 2026-11-24 from a real Revival 4.4 install's logs (Documents\My Games\Hellgate\Logs, SP 1.2 + MP 2.0, x64 DX10): one
log file per kind and per day (ERR20260226.log, EXCEL..., PERSONAL...), appended to by every run that day, each run starting
with "<KIND> Log Initialized -- Build Version [...]". Every line starts with HH:MM:SS.mmm. NODIRECT repeats ERR's missing
files ("FILE NOT FOUND ON DISK") and is not followed. Most kinds (AI, COMBAT, INV, NET, SOUND ...) stay empty in a release
build.

What the logs showed: ~1,580 "FILE NOT FOUND" lines on every start (references in the original game data to files that were
never shipped: routine), "Game server attached" when a character enters the world, "Game server detached" when it leaves
(the .hg1 save is written at that moment), and "Successfully opened crash file and wrote mini-dump." when the game crashes.
"""
from loveless_console.core.rules import builder

RULES, rule = builder()

# ---- the session (the analyzer handles "Log Initialized" itself)
rule('hg.attach', r'Game server attached', 'info', 'session', 'A character entered the world', phase='ingame')
rule('hg.detach', r'Game server detached', 'info', 'session', 'The character left the world (the game saves here)', phase='leaving')
rule('hg.dump', r'Successfully opened crash file and wrote mini-dump', 'fatal', 'crash', 'The game crashed (it wrote a crash dump)',
     explain='Hellgate caught its own crash and wrote minidump_<date>_<time>.dmp in Documents\\My Games\\Hellgate\\Error.',
     fix='Press m for what the dump says. The usual one is the shutdown crash 2-3 s after leaving the world (DX9 and DX10 '
         'alike): the save is written before it.')

# ---- routine
rule('hg.missing', r'^FILE NOT FOUND: (.+)$', 'debug', 'data', 'Missing data file: {0}', collapse='Files the game data names but never shipped',
     explain='The original data points at files Flagship never shipped. About 1,580 per start is normal on Revival 4.4.')
rule('hg.missing.disk', r'^FILE NOT FOUND ON DISK: ', 'noise', 'data')
rule('hg.excel', r'EXCEL_TABLE::LoadFromPak\(\)\s+TABLE: (\S+)', 'noise', 'data', 'Data table {0}', phase='loading')
rule('hg.ui', r'TIMER: \d+ msecs - AsyncFileLoadCallback\(\).*FILE:data\\uix\\xml\\', 'noise', 'ui', 'Menus loaded', phase='menu')
rule('hg.slowload', r'TIMER: (\d{4,}) msecs - (\w+)\(\).*FILE:(\S+)', 'warn', 'disk', 'Slow file load: {2} ({0} ms)',
     collapse='File loads over a second',
     explain='The game waited over a second for one file. Once at the first area load is normal; many in a row point at a slow '
             'or busy drive.',
     fix='Install the game on an SSD and keep antivirus scans off the game folder.')
rule('hg.timer', r'TIMER: \d+ msecs', 'noise', 'disk')
rule('hg.channel', r'^(Channel [0-9A-F]+ |Hijacking channel|Restoring channel|TraceClientPath:)', 'noise', 'net',
     'Single-player server plumbing')
rule('hg.blank', r'^\s*$', 'noise')

# ---- data problems (mods)
rule('hg.datawarn', r'^(?!.*Log Initialized)(.+)$', 'warn', 'data', 'Data warning: {0}', source='DATAWARNING',
     explain='The game found something wrong in its data tables while loading. On a modded install that is usually the '
             'last mod installed.',
     fix='Note the table or item it names and reinstall the mod through the Revival launcher (Utilities > Modifications).')
rule('hg.excel.err', r'(?i)(error|fail\w*|invalid|cannot|could not|missing)\b.*', 'error', 'data', 'Data table error: {0}',
     source='EXCEL',
     explain='A data table did not load cleanly. Mods change these tables, so a mod built for another version is the usual cause.',
     fix='Reinstall the mod through the Revival launcher; it rebuilds the tables from the base game.')
rule('hg.assert', r'(?i)\b(assert(?:ion)?(?: failed)?)\b[:\s]*(.*)', 'error', 'engine', 'Engine assertion: {1}')
rule('hg.error', r'(?i)\b(error|exception|failed|failure|corrupt\w*)\b.*', 'error', 'engine', 'Engine error')
