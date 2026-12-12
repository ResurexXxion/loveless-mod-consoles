r"""Elden Ring + Convergence knowledge base: what me3, the DLL mods, Seamless Co-op and the Convergence launcher write.

Ported from Elden Ring Console 1.0.4. First match wins, so specific rules come before general ones.
- cat 'kb':    a known problem. Explained in full the first time it shows in a session, then counted.
- cat 'sp':    lines that drive the session (me3 attached, game version, DLL versions, natives loaded). The analyzer
               handles them; they never show as problems.
- cat 'noise': routine (counted, hidden).
Lines no rule knows are judged by their level (or wording) and shown as "unrecognised" errors and warnings.
"""
import re

from loveless_console.core.rules import builder, Rule

RULES, rule = builder()


def kb(id, rx, level, title, explain='', fix='', mod=None, source=None, collapse=True):
    rule(id, rx, level, 'kb', title, explain, fix, mod=mod, source=source, collapse=collapse)


def first_group(m, line):
    """The first regex group that matched (for patterns with alternatives)."""
    for g in m.groups():
        if g:
            return g.strip()
    return None


def dll_stem(m, line):
    g = first_group(m, line)
    return dll_name(g) if g else None


def dll_name(s):
    """'C:\\x\\mod\\dll\\erdyes.dll' -> 'erdyes'."""
    s = dll_file(s)
    return s[:-4] if s.lower().endswith('.dll') else s


def dll_file(s):
    """The DLL file name in a captured phrase: 'native C:\\x\\erdyes.dll' -> 'erdyes.dll'."""
    return re.split(r'[\s\\/]', s.strip())[-1]


# ---- me3's own launch record (first, so no broader rule takes these lines)
rule('sp.attach_cfg', r'attach_config=AttachConfig \{', 'debug', 'sp', 'me3 launch config (natives and packages it passes to the game)',
     source=None)
rule('sp.log_file', r'created log file log_file_path=.*?[\\/]logs[\\/]+([^\\/"]+)[\\/]+[^\\/"]+\.log', 'debug', 'sp',
     'me3 log file (its folder is the profile name)')

# ---- Convergence launcher crash log (CrashLog_<date>.log)
kb('launcher_close', r'ObjectDisposedException: The CancellationTokenSource has been disposed', 'info',
   'Convergence launcher crashed while closing (harmless)',
   'A known launcher bug: closing its window throws this during shutdown. The install and the game are not affected.',
   'Nothing to fix. Each one can leave ConvergenceLauncher .dmp files (tens of MB) in %LOCALAPPDATA%\\CrashDumps; '
   'delete them to free space.', source='launcher')
kb('launcher_exc', r'^Exception:\s*([\w.]+)', 'error', 'Convergence launcher error: {0}',
   'The Convergence launcher crashed with this exception.',
   'If it happened during an install or update, run the launcher again and let it finish or verify. Otherwise post the '
   'CrashLog on the Convergence Discord (#troubleshooting).', source='launcher', collapse=False)
rule('launcher_hdr', r'^(Timestamp:|Title:|OS:|Amount of cores:|Inn?ermost|\s+at |=+$)', 'debug', 'noise',
     'Launcher crash-log detail lines', source='launcher')

# ---- DLL mods and me3
kb('torrent_off', r'unverified WW ?2\.\d+\.\d+(?:\.\d+)? executable', 'warn', 'Torrent Skin Slots switched itself off',
   "er_torrent_skin_slots recognises this game build but has no verified hooks for it, so it installed none. Torrent's "
   'extra appearance slots will not work. Nothing else is affected, and this cannot crash the game.',
   'Nothing to do now. It returns when Convergence ships an updated DLL (watch the launcher for an update). Do not drop '
   'in DLLs from other packs.')
kb('exposer_off', r'Exposer hooks not installed|Unsupported executable identity', 'error',
   'Scripts-Data-Exposer switched itself off',
   'Scripts-Data-Exposer-FS.dll did not recognise this eldenring.exe and installed no hooks. Convergence features that '
   'read game data through it may not work this session.',
   'Press k: the game must be the version Convergence supports. If both are current, post this log on the Convergence Discord.')
kb('incompatible', r'Unable to find ([\w:]+)\. Incompatible game version', 'error',
   'A DLL mod could not find the game code it needs',
   'Mods such as erdyes and ertransmogrify scan eldenring.exe for known code when they start. This one did not find it '
   '({0}), so that mod is off this session (dye or transmog menu missing).',
   'Usually a Steam update the DLL has not caught up with. Check the Convergence launcher for an update, and set '
   'Steam > Elden Ring > Properties > Updates to "Only update this game when I launch it".')
kb('unsupported_ver', r'unsupported game version|could not detect game version|skipping unsupported game|unsupported version',
   'error', 'Game version refused by me3 or a DLL',
   'me3 or a DLL mod read the game version and refused it. If me3 says this, no mods load at all.',
   'Press k and compare the eldenring.exe version with what Convergence supports. Get me3 updates only through the '
   'Convergence launcher, which ships the me3 it tested.')
kb('pattern', r'(?:(?:pattern|signature|aob)\b.{0,40}(?:not found|failed|missing))|failed to (?:find|locate) (?:pattern|signature|address)',
   'error', 'A DLL could not find the code it patches',
   'DLL mods find their place in eldenring.exe by searching for byte patterns. A miss means the game build changed under '
   'the mod; that feature stays off.',
   'Check for a Convergence update. Keep Steam from updating Elden Ring in the middle of a playthrough.')
kb('load_fail', r"(?:(?:fail(?:ed)?|error|unable|could not|couldn't)\W.{0,60}?(?:load|inject|open)\W.{0,80}?([\w\-. ]+\.dll))|"
                r"(?:([\w\-. ]+\.dll).{0,60}(?:failed|error))", 'error',
   'A DLL mod failed to load',
   'me3 tried to load a native DLL from the profile and Windows refused it. That mod is missing this session.',
   'Press k: it checks that every native in the profile exists. An antivirus quarantine is the usual cause for a DLL that '
   'vanished (restore it, or let the launcher verify). A missing Visual C++ 2015-2022 x64 runtime gives the same error.',
   mod=dll_stem, collapse=False)
kb('param_row', r'Param row (\w+)\[(\d+)\] not found', 'warn', 'A DLL mod looked for a game entry that is not there ({0} {1})',
   'The mod expected this row in the game data, but this regulation.bin does not have it. Overhauls such as Convergence '
   'renumber or remove rows. Only the feature that uses that row is skipped (for Glorious Merchant: one shop item); the '
   'rest of the mod works.',
   'Nothing to do unless something you need is missing. A mod update made for Convergence would fix it.',
   mod=lambda m, line: None)
kb('panic', r"panicked at|thread '[^']*' panicked", 'error', 'A Rust-based tool panicked',
   'me3 and several Convergence DLLs are written in Rust; a panic is their internal error. Inside the game process the '
   'game usually closes right after.',
   'Keep this session folder (o opens the data folder). Post the panic line on the Convergence Discord or as an me3 GitHub issue.')
kb('eac', r'easy ?anti ?cheat|start_protected_game', 'warn', 'Easy Anti-Cheat in the launch path',
   'Convergence has to start through me3 with EAC off. If EAC starts, the mods do not load, and modded files with EAC on '
   'risk an online flag.',
   'Launch only with Start_Convergence.bat or the Convergence launcher, never with Play in Steam.')
kb('steam', r'(?:steam\w*.{0,40}(?:not running|failed|could not|unable|error))|SteamAPI_Init|steam_api\w*.{0,30}fail', 'error',
   'Steam problem', 'Elden Ring needs Steam running and signed in, even though Convergence plays offline.',
   'Start Steam, let it sign in (online), then launch again.')
kb('access', r'access (?:is )?denied|permission denied|os error 5\b', 'error', 'Windows blocked a file',
   'A file could not be opened: antivirus, a read-only or OneDrive folder, or a game still running in the background.',
   'Close any leftover eldenring.exe (Start_Convergence.bat does this), keep the Convergence folder out of OneDrive, and '
   'add an antivirus exclusion for it if Defender flagged a DLL.')
kb('notfound', r'cannot find the (?:file|path)|no such file|file not found|os error [23]\b', 'error', 'A file was not found',
   'A path in the me3 profile or in a DLL config points to something that is not there.',
   'Press k: it checks every path in the active me3 profile.')
kb('gpu', r'DXGI_ERROR_DEVICE_(?:REMOVED|HUNG|RESET)|device (?:removed|hung)', 'error', 'GPU driver reset',
   'The graphics driver stopped responding. That is a driver or GPU problem (video memory, overclock, driver bug), not a mod.',
   'Press h for display-driver events. Lower texture and ray-tracing settings, remove GPU overclocks, update or '
   'clean-install the driver.')
kb('oom', r'out of memory|bad_alloc|allocation failed|OutOfMemory', 'error', 'Out of memory',
   'A program ran out of memory.',
   'Close other heavy programs. Leave the me3 memory patch on (it is on unless the launch uses --no-mem-patch).')
kb('coop_ver', r'version mismatch|different (?:mod |game )?version|incompatible (?:mod )?version', 'error',
   'Co-op version mismatch', 'Seamless Co-op needs every player on the same game, Convergence and Seamless versions.',
   "Compare the Convergence version.txt and the Seamless version with your partner's; both need the same mod list.")
kb('coop_pw', r'(?:(?:empty|no|missing) (?:co-?op )?password)|(?:password (?:is )?(?:empty|missing|required))', 'warn',
   'Seamless Co-op password not set', 'Seamless Co-op only connects players who share a session password.',
   'Set cooppassword in SeamlessCoop\\ersc_settings.ini (both players the same).')

# ---- session state (handled by the analyzer)
rule('sp.host_attach', r'Beginning host attach|host attach(?:ed)?\b', 'debug', 'sp', 'me3 attached to the game')
rule('sp.game_ver', r'game version\W{1,4}(\d+\.\d+(?:\.\d+){0,2})|Attaching to ELDEN RING\S*\s+(\d+\.\d+(?:\.\d+){0,2})', 'debug',
     'sp', 'Game version logged')
rule('sp.dll_ver', r'(Armor dye mod|Transmog|Torrent Skin Slots|loaded) version[ =:]+([\w.\-]+)', 'debug', 'sp', 'DLL version logged')
rule('sp.hooks', r'\bhooks installed\b|safety gate accepted', 'debug', 'sp', 'DLL installed its hooks')
rule('sp.launch', r'\b(?:launch(?:ing|ed)?|spawn(?:ed|ing)?|start(?:ing|ed))\b.{0,60}\beldenring(?:\.exe)?\b', 'debug', 'sp',
     'me3 launching the game')
rule('sp.native_ok', r'\b(?:loaded|loading|injected|injecting|attached|initiali[sz]ed|initiali[sz]ing)\b.{0,80}?([\w\-. ]+\.dll)\b',
     'debug', 'sp', 'Native DLL loaded')
rule('sp.savefile', r'savefile|save file|\bER0000\.\w+', 'debug', 'sp', 'Save file redirection')

# ---- routine
rule('n.arxan', r'arxan|guardit', 'debug', 'noise', 'me3 neutralised Arxan (normal)')
rule('n.package', r'(?:package|vfs|override|asset)\b.{0,40}\b(?:mount|register|added|loaded|found)', 'debug', 'noise',
     'Package / file override registered')
rule('n.singleton', r'Unknown singleton \w+', 'debug', 'noise', 'DLL mod found an unnamed game singleton (normal)')
rule('n.regulation', r'regulation\.bin', 'debug', 'noise', 'regulation.bin mentioned')

# ---- lines no rule knows (the analyzer files them here by their level)
OTHER = {
    'error': Rule('other.error', r'^(.{1,160})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('other.warn', r'^(.{1,160})', 'warn', 'other', '{0}', source='internal'),
}
VANILLA_WRITTEN = Rule('save.vanilla', r'^(.+)$', 'error', 'kb', 'Vanilla save written during a modded session: {0}',
                       'Your vanilla save (.sl2) changed while the modded game was running. Convergence should only write '
                       'its own save (ER0000.cnv / .cnvco2).',
                       'Do not take this save online until you have checked it. A copy from before is in the save-backups '
                       'folder (o opens the data folder).', source='internal')
SAVE_SMALL = Rule('save.small', r'^(.+)$', 'error', 'kb', 'Save looks truncated: {0}',
                  'A full Elden Ring save is about 28 MB; this one is under 1 MB.',
                  'Quit the game and restore the last copy from the save-backups folder before you play on.', source='internal')
NATIVES_MISSING = Rule('natives.missing', r'^(.+)$', 'error', 'kb', 'Natives from the profile not loaded in the game: {0}',
                       'me3 is in the game, but these DLL mods from the profile never loaded, so their features are off.',
                       'Press k: an antivirus quarantine or a game update the DLL does not support are the usual causes.',
                       source='internal')
EXTRA = [OTHER['error'], OTHER['warn'], VANILLA_WRITTEN, SAVE_SMALL, NATIVES_MISSING]
