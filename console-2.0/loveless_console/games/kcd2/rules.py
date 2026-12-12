r"""Kingdom Come: Deliverance II knowledge base.

Ported from KCD2 Console 1.1 (PowerShell), where every rule was checked against real kcd.log files from a 130-mod install.
Each row: id, kind (which log: kcd, kcse, qn = questnative, mm = minimap, tkh = HenrySenses/TPVCamera/CombatUse, ds =
DualSense, db = kcd2db, launcher), regex, mode, level (0 debug .. 3 error), title.
Modes: special = drives the session (the analyzer handles it); hide = routine (counted, hidden); count = counted quietly;
flood = shown a few times, then counted; show = shown, identical lines counted; pass = shown as info.
Rules are case-sensitive unless the pattern says (?i).
"""
import re

from loveless_console.core.rules import Rule

TABLE = [
    ('logstart', 'kcd', '^Log Started at (?P<d>\\d{4}-\\d\\d-\\d\\d)\\s+(?P<t>\\d\\d:\\d\\d:\\d\\d)', 'special', 1, 'Log opened'),
    ('builddesc', 'kcd', '^\\* description: (?P<key>\\S+)', 'special', 1, 'Build'),
    ('cmdline', 'kcd', "^Cmdline: '(?P<key>.*)'\\s*$", 'special', 1, 'Command line'),
    ('exepath', 'kcd', '^Executable: (?P<key>.+?)\\s*$', 'special', 1, 'Executable'),
    ('ramtotal', 'kcd', '^Total system physical memory: (?P<key>\\d+) MB', 'special', 1, 'RAM'),
    ('gpuline', 'kcd', '^- (?P<key>.+?) \\(vendor = 0x(?P<v>[0-9a-fA-F]+), device = 0x(?P<dv>[0-9a-fA-F]+)\\)\\s*$', 'special', 1, 'GPU'),
    ('vramline', 'kcd', '^\\s+- Dedicated video memory: (?P<key>\\d+) MB', 'special', 1, 'VRAM'),
    ('dispver', 'kcd', '^Displayed build info: (?P<key>\\S+)', 'special', 1, 'Game version'),
    ('extver', 'kcd', '^Extended build info:\\s+(?P<key>\\S+)', 'special', 1, 'Game build'),
    ('steamid', 'kcd', "^\\[Steam\\] Successfully initialized Steam API, user_id=\\d+='(?P<u>[^']*)', build_id=(?P<key>\\d+)", 'special', 1, 'Steam'),
    ('dlcline', 'kcd', '^\\[\\d+ (?P<key>\\w+)\\] \\d+, \\w+, active: (?P<act>[YN]), free: (?P<free>[YN]), save: [YN]', 'special', 1, 'DLC'),
    ('modsdir', 'kcd', "^Mods dir is '(?P<key>[^']*)'", 'special', 1, 'Mods dir'),
    ('modsfound', 'kcd', '^\\[Mod\\] (?P<key>\\d+) mods loaded from ', 'special', 1, 'Mods found'),
    ('modenable', 'kcd', "^\\[Mod\\] '(?P<path>mods/(?P<key>[^']+))' (?:is not limited to any game version|supports game version '(?P<gv>[^']*)' by wildcard '(?P<wc>[^']*)'), it will be enabled", 'special', 1, 'Mod enabled'),
    ('moddisabled', 'kcd', "^\\[Mod\\] '(?P<path>mods/(?P<key>[^']+))' (?P<why>.*will be disabled.*)$", 'special', 3, 'Mod disabled by the game'),
    ('modnover', 'kcd', "^\\[Mod\\] '(?P<path>mods/(?P<key>[^']+))' has no version restrictions in manifest", 'special', 0, 'Mod discovered'),
    ('modsenabled', 'kcd', '^\\[Mod\\] (?P<key>\\d+) mods enabled', 'special', 1, 'Mods enabled'),
    ('modnotfound', 'kcd', '^\\[Mod\\] (?P<key>\\S+) not found\\s*$', 'special', 3, 'mod_order.txt entry with no mod'),
    ('badmodid', 'kcd', '^Mod (?P<path>mods/(?P<key>[^/]+)/mod\\.manifest) has invalid ModId', 'special', 3, 'Invalid ModId'),
    ('modhdr', 'kcd', '^\\[Mod\\] (Loading mods)', 'hide', 0, 'Mod loader chatter'),
    ('basecfg', 'kcd', '^Loading base cfg files', 'special', 1, 'Base cfg'),
    ('usercfg', 'kcd', '^Loading user cfg files', 'special', 1, 'User cfg'),
    ('rendinit', 'kcd', '^Renderer initialization', 'special', 1, 'Renderer'),
    ('startvid', 'kcd', '^Starting startup video', 'special', 1, 'Startup video'),
    ('luainit', 'kcd', '^Loading lua init script for mod (?P<key>\\S+) \\.\\.\\.', 'special', 1, 'Lua init'),
    ('mainmenu', 'kcd', "^PlayVideoOnly 'main_menu", 'special', 1, 'Main menu video'),
    ('evt', 'kcd', '^\\[DEBUG\\] EventSystemListener: actionName\\[(?P<act>\\w+)\\] eventName\\[(?P<key>\\w+)\\]', 'special', 0, 'Game event'),
    ('loadsave', 'kcd', "^Loading saved game '(?P<key>[^']+)' (?P<type>\\w+), created by '(?P<ver>[^']*)', ver\\. (?P<sv>\\d+)", 'special', 1, 'Loading save'),
    ('savemodshdr', 'kcd', '^Mods used while saving \\((?P<key>\\d+)\\):', 'special', 1, 'Save mod list'),
    ('savemod', 'kcd', "^\\* mod '(?P<key>.*)', author: '(?P<author>.*)', desc: '.*', ver: '(?P<ver>[^']*)'\\s*$", 'special', 1, 'Save mod entry'),
    ('level', 'kcd', '^={3,} Loading level (?P<key>\\S+) ={3,}', 'special', 1, 'Level'),
    ('pso', 'kcd', "^={3,} Precached (?P<key>\\d+) (?P<kind>Graphics|Compute) PSOs(?: \\(PrecachingMode = '(?P<mode>\\w+)'\\))? out of \\d+ PSOs in (?P<secs>[\\d\\.]+) seconds", 'special', 1, 'PSO precache'),
    ('saveent', 'kcd', '^SaveEntities: (?P<key>\\d+) entities saved', 'special', 1, 'Save written'),
    ('quit', 'kcd', '^CSystem::Quit invoked from thread (?P<th>\\d+) \\(main is \\d+\\), reason: (?P<key>.*?), exit code: (?P<code>-?\\d+)', 'special', 1, 'Quit'),
    ('pakopen', 'kcd', "^(Pak '|Skipping pak file|Pak files in|\\s+'[^']+\\.pak' \\d+ B$)", 'hide', 0, 'Pak open / listing'),
    ('cfgload', 'kcd', "^Loading config file '", 'hide', 0, 'Config files loaded'),
    ('dllload', 'kcd', "^Loading '[^']+\\.dll' \\.\\.\\.|^Loading Game DLL|^Game DLL is loaded|^GameStartup is created|^Initializing the game|^The game is initialized|^Run: begin", 'hide', 0, 'Engine DLL loading'),
    ('gfxopen', 'kcd', '^CryGFxFileOpener::OpenFile\\(\\)', 'hide', 0, 'UI (GFx) file opens'),
    ('luafile', 'kcd', '^Loading file \\[', 'hide', 0, 'Lua files loaded'),
    ('mfx', 'kcd', '^\\[MFX\\]', 'hide', 0, 'Material FX libraries'),
    ('cryinit', 'kcd', "^(Initializing module|Discovered layout comb|Music probe|Music Manager|Initializing the (Sound|Music)|Sound Module|Init 3D|Initializing (DirectInput|Animation|AI|additional|default)|GfxLoader|\\s+Loaded glyphs|\\s+Added font mapping|Input device added|IBM enhanced|Stream Engine|Font initialization|Network initialization|Lobby initialization|MovieSystem|Console initialization|Time initialization|Input initialization|AI initialization|Entity system|LiveCreate|Dynamic Response|Script System|Physics initialization|Using FreeType|Loading GDK|Quatmosphere|FMOD version|About to initialize FMOD|CryAudioImplFmod|Audio driver|-- |<Audio>|Sign in the default|Prefab templates|Ansel init|Destroying the splash|BinkVideoPlayer|Timestamp:|Active GPUs|NVAPI|Rendering Debug|- (Pix|NVidia|Debug|GPU|DRED)|Creating rendering device|Running machine spec|Windows 11|System language|Windows Directory|Local time is|\\d+MB physical|\\d+MB system|Available Windows drive|PageFile usage|Current display mode|CVar sys_PakPriority|No file 'package.txt'|GameDir:|User folder is|PluginManager|Is Steamdeck|Create Bugsplat|BugSplat initialized|Using Microsoft|Logging video adapters|getDSPBufferSize|Pak files)", 'hide', 0, 'Engine init chatter'),
    ('locale', 'kcd', '^(<Localization>|\\[Localization\\]|CharacterManager::OnFacialsPakChanged|<ThreadConfigInfo>)', 'hide', 0, 'Localisation / thread config'),
    ('platform', 'kcd', '^(\\[(Pros|Steam|net|Plaion telemetry)\\]|Plaion telemetry|\\[Network Version\\]|\\[PlayerProfiles\\]|\\s+Profile \\d)', 'hide', 0, 'Platform / profile chatter'),
    ('psoaux', 'kcd', '^PSO PRECACHING:|^Loading brush list|^Terrain: Waiting', 'hide', 0, 'PSO / terrain streaming chatter'),
    ('saveprop', 'kcd', '^SaveEntityProperties:', 'hide', 0, 'Save entity properties'),
    ('autocfg', 'kcd', '^<<<\\[AutoCfg Loader\\]>>>', 'hide', 0, 'AutoCfgOnSpawn loader chatter'),
    ('xpmon', 'kcd', '^\\[\\d+:\\d+\\]\\[XPMonitor\\]', 'hide', 0, 'XP Monitor gain lines'),
    ('heartbeat', 'kcd', '^\\[arrow_arc\\] heartbeat', 'hide', 0, 'Arrow Arc heartbeat'),
    ('modpaks', 'kcd', '^\\[Mod\\] Opening paks in ', 'hide', 0, 'Mod pak opens'),
    ('tablepatch', 'kcd', "^Table '(?P<key>[^']+)' is patched by '[^']*__(?P<owner>[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*)', lines added: \\d+", 'hide', 0, 'Table patches applied (per mod)'),
    ('locpatch', 'kcd', '^\\[Mod\\] Loading localization patch', 'hide', 0, 'Localisation patches loaded'),
    ('musicmat', 'kcd', '^music_\\w+ has \\d+ item\\(s\\)|^Sequence Music Engine', 'hide', 0, 'Music tables'),
    ('hwdump', 'kcd', '^\\s*-{1,3} (Adapter index|Feature level|Displays connected|Suitable rendering device|System memory|Dedicated video memory|Windows \\d|\\(Authentic|\\(Genuine|Proposed spec)|^\\s*-{3} \\d+ MB|^network hostname|^\\s+ip:|^DLC list:', 'hide', 0, 'Hardware dump in the boot header'),
    ('cheatinit', 'kcd', '^Cheat:|^\\[INFO\\] Loaded KCD2 Cheat|^Enhanced GI initialized', 'hide', 0, 'Mod start-up banners'),
    ('cvarecho', 'kcd', '^\\s{2,}\\w+ = .* \\[[A-Z_,]*\\]\\s*$', 'hide', 0, 'CVar overrides echoed by mods'),
    ('camp_dbg', 'kcd', '^\\[DJB_Camping\\] DEBUG:', 'hide', 0, 'Camping mod debug'),
    ('ls_dbg', 'kcd', '^LegendarySwords DEBUG:', 'hide', 0, 'Legendary Swords debug'),
    ('elemlisten', 'kcd', '^\\[DEBUG\\] (ElementListener|\\d+: )', 'hide', 0, 'UI element events'),
    ('ch_dupid', 'kcd', '^\\[WARN\\] Skipping duplicated item id', 'hide', 1, 'Cheat mod: duplicate item id while indexing (its own noise; the game applies the overrides)'),
    ('ch_skip', 'kcd', '^\\[WARN\\] Skipping item: ', 'hide', 1, 'Cheat mod: item skipped while indexing'),
    ('ch_xmlfail', 'kcd', '^\\[ERROR\\] Failed to load data from XML database \\[(?P<key>[^\\]]+)\\]', 'hide', 1, 'Cheat mod: "Failed to load data from XML database" (a file whose items were already indexed)'),
    ('ch_xmlwarn', 'kcd', '^\\[WARN\\] Found \\[\\d+\\] warnings while loading item XML databases', 'hide', 1, 'Cheat mod: item XML warning total'),
    ('ch_autoexec', 'kcd', '^\\[WARN\\] Autoexe file', 'hide', 1, 'Cheat mod: autoexec.txt is empty'),
    ('ch_bucket', 'kcd', '^\\[ERROR\\] No bucket for soul', 'hide', 1, 'Cheat mod: "No bucket for soul"'),
    ('ch_dbg', 'kcd', '^\\[DEBUG\\] (Cheat:|cheat_\\w+\\.lua loaded|Loading |Done loading|Finished loading|Returning loaded|Loaded \\[|init\\w+Database|Loading XML localization|Found |Version context)', 'hide', 0, 'Cheat mod debug chatter'),
    ('ch_info', 'kcd', '^\\[INFO\\] (cheat timer|Running Autoexec)', 'hide', 0, 'Cheat mod timer chatter'),
    ('cfgknown', 'kcd', "^\\[Error\\] 'mods/autohidehud/mod\\.cfg' ->", 'count', 1, 'AutoHideHUD mod.cfg: lines the game cannot parse (documented as harmless)'),
    ('cfgcomment', 'kcd', "^\\[Error\\] '(?P<owner>[^']+)' -> invalid configuration line: '(?:#.*|\\s*)'\\s*$", 'count', 1, 'Comment lines in a mod .cfg that the game cannot parse (harmless)'),
    ('cfgbad', 'kcd', "^\\[Error\\] '(?P<owner>[^']+)' -> invalid configuration line: '(?P<key>.*)'", 'flood', 2, 'Config line the game did not understand (the setting may not apply)'),
    ('unkcmd', 'kcd', '^\\[Warning\\] Unknown command: (?P<key>\\S+)', 'flood', 2, 'Console command not recognised (a cfg or mod calls a command this game version does not have)'),
    ('luaerr', 'kcd', '^\\[(?P<dt>\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d) (?P<owner>[^\\s\\]]+)\\.ERROR\\]\\s*(?P<key>.*)$', 'show', 3, 'Lua script errors (owner = the mod that logged it)'),
    ('luawarn', 'kcd', '^\\[(?P<dt>\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d) (?P<owner>[^\\s\\]]+)\\.(?:WARN|WARNING)\\]\\s*(?P<key>.*)$', 'show', 2, 'Lua script warnings (owner = the mod that logged it)'),
    ('luainfo', 'kcd', '^\\[(?P<dt>\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d) (?P<owner>[^\\s\\]]+)\\.(?:INFO|DEBUG)\\]\\s*(?P<key>.*)$', 'pass', 1, 'Lua script log lines'),
    ('luastack', 'kcd', '^LUA call stack', 'count', 2, 'Engine printed a Lua call stack (usually follows a script error)'),
    ('luagen', 'kcd', '(?i)(attempt to (call|index|perform|compare|concatenate|arithmetic)|bad argument #\\d|\\bstack traceback\\b|\\bLua error\\b|lua (syntax|runtime) error|\\.lua:\\d+:)', 'show', 3, 'Other script errors'),
    ('gpu', 'kcd', '(?i)(device (was )?(removed|hung|lost)|DXGI_ERROR|GPU (crash|hang|fault|timeout)|out of (video )?memory|D3D12.*(error|fail)|\\bTDR\\b|Aftermath.*(crash|dump|fault))', 'show', 3, 'GPU / D3D12 device problem (driver or hardware, not a mod)'),
    ('oom', 'kcd', '(?i)(bad_alloc|allocation (failed|error)|cannot allocate|not enough memory)', 'show', 3, 'Memory allocation failure'),
    ('fatal', 'kcd', '(?i)(\\bassert(ion)?\\b.*fail|\\bFATAL\\b|unhandled exception|access violation|CrashHandler|fatal error)', 'show', 3, 'Engine assertion / fatal error'),
    ('savefail', 'kcd', "(?i)(save(game)? (failed|error)|failed to (save|load) (game|saved)|corrupt(ed)? (save|data|pak)|can'?t (open|read|write) (save|file))", 'show', 3, 'Save / load failure'),
    ('pakfail', 'kcd', '(?i)(\\bpak\\b.*(failed|corrupt|cannot open|error)|failed to open pak|bad (zip|pak))', 'show', 3, 'Pak file problem'),
    ('missfile', 'kcd', '(?i)(file not found|cannot open file|failed to open file|missing (texture|file|asset|resource)|unable to load)', 'flood', 2, 'File / asset not found'),
    ('itemfail', 'kcd', '^\\[ERROR\\] Failed: name=', 'show', 3, 'Item add failed (cheat/give/Companion)'),
    ('ppc', 'kcd', '^\\[(?P<owner>PerkProgression|PerkMigration|PerkConfig)\\]', 'pass', 1, 'Perk Progression Controller (KCSE plugin) lines'),
    ('comp', 'kcd', '^\\[(?P<owner>QuestTravel|AICompanion|FollowMe|BlackBear)\\]', 'pass', 1, 'Companion / follower mods'),
    ('kc_scan', 'kcse', '^\\s*(Mod folder:|Scanning:|Directory does not exist)', 'hide', 0, 'KCSE: plugin folder scan'),
    ('kc_hdr', 'kcse', '^KCSE v(?P<key>\\S+) \\| (?P<store>\\w+) \\| version (?P<ver>\\S+) \\| build (?P<build>\\S+) \\| ts (?P<ts>\\S+)', 'special', 1, 'KCSE header'),
    ('kc_found', 'kcse', '^\\s*Found DLL: (?P<key>.+?)\\s*$', 'special', 0, 'KCSE: DLL found'),
    ('kc_reg', 'kcse', '^\\s*Registered plugin: (?P<key>.+?) v(?P<ver>\\S+) by (?P<author>.+?)\\s*$', 'special', 1, 'KCSE: plugin registered'),
    ('kc_total', 'kcse', '^Total plugins found: (?P<key>\\d+)', 'special', 1, 'KCSE: total'),
    ('kc_asi', 'kcse', '^Loaded ASI: (?P<key>.+?)\\s*$', 'special', 1, 'KCSE: ASI loaded'),
    ('kc_pload', 'kcse', '^Loaded (?P<key>.+?)\\s*$', 'special', 1, 'KCSE: plugin loaded'),
    ('kc_ready', 'kcse', '^Ready\\.\\s*$', 'special', 1, 'KCSE ready'),
    ('kc_evt', 'kcse', '^(?P<key>PreDataLoaded|DataLoaded|LoadGame|SaveGame)\\s*$', 'special', 1, 'KCSE game event'),
    ('kc_fail', 'kcse', '(?i)(fail|error|unsupported|mismatch|could not|cannot|not compatible|unknown (version|build)|missing|invalid|pattern not found|failed to hook|hooks? (failed|error))', 'show', 3, 'KCSE problem (a plugin or ASI did not load, or the game build is not recognised)'),
    ('qn_start', 'qn', '^QuestNative (?P<key>\\S+) starting', 'special', 1, 'Companion native'),
    ('qn_http', 'qn', '^http: listening on (?P<key>\\S+)', 'special', 1, 'Companion panel'),
    ('qn_act', 'qn', '^overlay (?P<key>(?!shown|hidden)[a-z_]+) (?P<rest>\\S.*)$', 'special', 1, 'Companion action'),
    ('qn_noise', 'qn', '^(WHGame\\.dll at|gEnv at|hooked |DirectInput W hooked|overlay: (swap chain|window procedure|the game reads|mouse buttons|D3D12|language|ImGui))', 'hide', 0, 'Companion native init chatter'),
    ('mm_pak', 'mm', '^(pak: v|status: frames=)', 'hide', 0, 'Minimap periodic state'),
    ('mm_ui', 'mm', '^(menu (opened|closed)|letterbox|minimap (hidden|shown)|objective finished|pushed \\d+)', 'hide', 0, 'Minimap UI events'),
    ('mm_guard', 'mm', '^crash guard armed', 'hide', 1, 'Minimap crash guard armed (not a crash)'),
    ('tk_hook', 'tkh', '^(hook::|Signature health|input::Input: Starting|Async logging|Logger initialized|-{5,}|={5,})', 'hide', 0, 'KCD2Tools init chatter'),
    ('ds_ev', 'ds', '^(\\w+_event|\\w+_footstep|listener_\\w+|combat_audio|weapon_event|horse_event)\\b', 'hide', 0, 'DualSense per-sound events'),
    ('ds_start', 'ds', '^automatic Bridge started', 'hide', 0, 'DualSense bridge started'),
    ('ds_loop', 'ds', '^automatic Bridge stopped exit_code=(?P<key>-?\\d+); restarting', 'flood', 2, 'DualSense bridge keeps stopping and restarting (is DSX closed? pad on USB? port 29756 free?)'),
    ('db_noise', 'db', '^(Loaded \\d+ entries|Data saved|LuaDB loading completed|Registered LuaDB method|SQLite database opened|Found |Scanning|Version context|Game Started)', 'hide', 0, 'LuaDB chatter'),
    ('ln_start', 'launcher', '^Build info:\\s*$', 'special', 1, 'Launcher started'),
    ('ln_ok', 'launcher', '^(?!.*(?i:error|fail|cannot|could not|exception|missing|not found)).*$', 'hide', 0, 'Launcher chatter'),
]

EXPLAIN = {
    'moddisabled': ('The game turns off a mod whose mod.manifest names game versions that do not include this one.',
                    'Update the mod. If none exists, its manifest version range can be widened on a copy (untested; check its '
                    'files first).'),
    'modnotfound': ('mod_order.txt lists a mod id that no folder or manifest in Mods has. The entries are case-sensitive.',
                    'Fix the spelling in Vortex (or remove the entry if the mod is gone), then deploy.'),
    'badmodid': ('A modid may hold only lowercase letters and underscore. Capitals stop it matching its mod_order.txt '
                 'entry; digits only warn and the mod still loads.', 'Usually harmless with digits. With capitals, tell the author.'),
    'cfgbad': ('The engine could not parse a line of a mod .cfg or user.cfg, so that setting does not apply.',
               'Open the named file and fix or remove the line.'),
    'unkcmd': ('A .cfg or mod ran a console command this game version does not have.', 'Remove the command, or update the mod.'),
    'luastack': ('The engine printed a Lua call stack, usually right after a script error.', 'Look at the Lua error above it.'),
    'luagen': ('A Lua script failed. The file path usually names the mod.', 'Update or remove that mod; press x for errors by mod.'),
    'gpu': ('The graphics device reported a fault: a driver, VRAM or hardware problem, not a mod.',
            'Update or roll back the GPU driver, remove any GPU overclock, and press h for Windows driver events.'),
    'oom': ('An allocation failed: the game ran out of memory.', 'Close other programs; lower texture settings; check the page file.'),
    'fatal': ('The engine hit an assertion or fatal error.', 'The lines just before it name what it was doing.'),
    'savefail': ('Saving or loading a save failed.', 'Keep a copy of the save folder (B) before trying again.'),
    'pakfail': ('A .pak file could not be opened or is damaged.', 'Reinstall the mod that owns it (Vortex: reinstall, then deploy).'),
    'missfile': ('A file or asset the game looked for is not there.', 'Usually a mod that expects another mod; check its requirements.'),
    'itemfail': ('Adding an item by id failed (cheat / give / Companion).', 'The item id does not exist in this game version or mod set.'),
    'kc_fail': ('KCSE (the script extender) or one of its plugins / ASIs did not load, or KCSE does not know this game build.',
                'After a game patch: update KCSE and its plugins first.'),
    'ds_loop': ('The DualSense bridge cannot start its output stage, so it keeps restarting.',
                'Close DSX, connect the controller by USB, and make sure nothing else holds UDP port 29756.'),
}


def _level(mode, lvl):
    if mode in ('special', 'hide'):
        return 'debug'
    if mode in ('count', 'pass'):
        return 'info' if lvl >= 1 else 'debug'
    return ('debug', 'info', 'warn', 'error')[max(0, min(3, lvl))]


def build():
    out = []
    for rid, kind, rx, mode, lvl, title in TABLE:
        if mode == 'special':
            cat = 'sp'
        elif mode == 'hide':
            cat = 'noise'
        else:
            cat = mode
        exp, fix = EXPLAIN.get(rid, ('', ''))
        mod = 'owner' if '(?P<owner>' in rx else None
        out.append(Rule(rid, re.compile(rx), _level(mode, lvl), cat, title, exp, fix, mod=mod, source=kind,
                        collapse=(mode in ('flood', 'count'))))
    return out


RULES = build()
BY_ID = {r.id: r for r in RULES}

# ---- what the analyzer raises itself
def _r(id, level, title, explain='', fix='', collapse=False):
    return Rule(id, r'^(.+)$', level, 'kb', title, explain, fix, source='internal', collapse=collapse)


INTERNAL = {
    'lua_err': Rule('lua.error', r'^\[([^\]]+)\] (.*)$', 'error', 'lua', '[{0}] {1}',
                    'A mod\'s Lua script logged an error (the bracket names the mod).',
                    'Update that mod, or check it against the game version; press x for errors by mod.', mod=0, source='internal'),
    'lua_warn': Rule('lua.warn', r'^\[([^\]]+)\] (.*)$', 'warn', 'lua', '[{0}] {1}', mod=0, source='internal'),
    'order_diff': _r('order.diff', 'warn', 'Load order differs from mod_order.txt: {0}',
                     'The game enabled mods in an order (or under names) that mod_order.txt does not say.',
                     'Press M for the list. Redeploy in Vortex if mod_order.txt was edited by hand.'),
    'not_loaded': _r('order.not_loaded', 'warn', 'mod_order.txt entry not enabled: {0}',
                     'This entry did not load this run.', 'Press M: the reason is next to each entry.', collapse='Entries not enabled'),
    'zzz': _r('order.zzz', 'error', '{0}', 'zzz_merge_patch holds the merged keybind / Lua / hit_reaction files; any mod after it '
              'replaces those files again.', 'Move zzz_merge_patch to the end of the load order in Vortex, then deploy.'),
    'stray': _r('order.stray', 'warn', 'Mod folders on disk that are not enabled: {0}',
                'They are in Mods but not in mod_order.txt, so they do not load.', 'Enable them in Vortex, or remove them.'),
    'save_missing': _r('save.missing', 'warn', 'The save uses mods that are not installed now: {0}',
                       'Removing a mod that added items, scripts or quest data from a live save can break it; script-only mods are '
                       'usually safe.', 'Reinstall the mod, or load a save made without it.'),
    'save_off': _r('save.off', 'warn', 'The save uses mods that are installed but not enabled: {0}', '',
                   'Enable them in Vortex, or load a save made without them.'),
    'save_small': _r('save.small', 'error', 'Save looks truncated: {0}', 'A KCD2 save is megabytes; this one is under 1 KB.',
                     'Load an earlier save, or restore the copy from the save-backups folder (o opens the data folder).'),
    'game_updated': _r('game.updated', 'warn', 'The game was updated since the last run: {0}',
                       'KCSE plugins and the .asi files hook the game exe, so they are the first to break after a patch.',
                       'Watch the KCSE lines; update KCSE and its plugins before blaming content mods.'),
    'kcse_partial': _r('kcse.partial', 'warn', 'KCSE: {0}', 'Not every plugin KCSE found was registered and loaded.',
                       'Update the plugin that is missing (P lists them).'),
    'plugin': _r('kcse.plugin', 'warn', '{0}', 'A plugin or ASI on disk does not match what KCSE loaded.', 'P lists the plugins.'),
    'disabled': Rule('mod.disabled', r'^(\S+) - (.*)$', 'error', 'kb', 'Mod disabled by the game: {0}',
                     EXPLAIN['moddisabled'][0], EXPLAIN['moddisabled'][1], mod=0, source='internal'),
    'notfound': Rule('mod.notfound', r'^(\S+)(.*)$', 'error', 'kb', 'mod_order.txt lists "{0}" but no mod has that id.{1}',
                     EXPLAIN['modnotfound'][0], EXPLAIN['modnotfound'][1], mod=0, source='internal'),
    'badid': Rule('mod.badid', r'^(\S+)$', 'warn', 'kb', 'Invalid ModId in mods/{0}/mod.manifest', EXPLAIN['badmodid'][0],
                  EXPLAIN['badmodid'][1], mod=0, source='internal'),
}
OTHER = {
    'error': Rule('other.error', r'^(.{1,160})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('other.warn', r'^(.{1,160})', 'warn', 'other', '{0}', source='internal'),
}
