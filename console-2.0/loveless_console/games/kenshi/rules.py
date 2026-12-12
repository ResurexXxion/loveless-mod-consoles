r"""Kenshi knowledge base.

Ported from Kenshi Console 1.3 (PowerShell), whose rules were built from real logs of a 1,400-mod install (Kenshi 1.0.65,
RE_Kenshi 0.3.5, Dust). Each row: id, kind (which log: info = kenshi_info.log, ogre = kenshi.log, re = RE_Kenshi_log.txt,
mygui = MyGUI.log, save = save.log, dust = Dust logs, plain = any other plugin log), regex, mode, level (0 debug .. 3 error),
title. Modes: special = drives the session (the analyzer handles it); hide = routine (counted, hidden); count = counted
quietly; flood = shown a few times, then counted; show = shown, identical lines counted.
Named groups: key = the item, owner = the mod responsible.
"""
import re

from loveless_console.core.rules import Rule

TABLE = [
    # ---- kenshi_info.log
    ('modload', 'info', r'^\[Mods\] Loaded mod: (?P<key>.+?)\s*$', 'special', 1, 'Mod loaded'),
    ('coreload', 'info', r'^\[Mods\] Loaded core(?: mod)?:? ?(?P<key>.*)$', 'special', 1, 'Core data loaded'),
    ('missrec', 'info', r'^\[Mods\] Item (?P<key>.+?) modified by (?P<owner>.+?) does not exist', 'count', 2,
     'Records a mod edits that do not exist (the mod loads before its master, or the master is not installed)'),
    ('missrec2', 'info', r'^\[Mods\] .*does not exist', 'count', 2, 'Other "[Mods] ... does not exist" messages'),
    ('modnotfound', 'info', r"^\[Mods\] Mod '(?P<key>[^']+)' not found", 'show', 3,
     'Mods in mods.cfg the launcher cannot find: they do not load (often the author renamed the file; the launcher '
     'matches capitals exactly, so check the name with --check)'),
    ('badmesh', 'info', r"^Loaded mesh doesn't exist: \.?[\\/]?mods[\\/](?P<owner>[^\\/]+)[\\/](?P<key>.+)$", 'flood', 2,
     'Mesh files a mod points at that are not on disk'),
    ('badmesh2', 'info', r"^Loaded mesh doesn't exist: (?P<key>.+)$", 'flood', 2, 'Mesh files a mod points at that are not on disk'),
    ('zonerm', 'info', r'^Failed to remove (?:\d+-)?(?P<owner>.+?\.(?:mod|base)) at .* from zone', 'count', 1,
     'Objects the game could not take off a map zone (routine bookkeeping)'),
    ('partmap', 'info', r'^Part map contains invalid colour', 'count', 2, 'Race / part maps with an invalid colour (cosmetic)'),
    ('research', 'info', r'^Invalid research requirement', 'flood', 2, 'Research entries with an invalid requirement'),
    ('validate', 'info', r'^\[Launcher\] Validating mod list', 'hide', 1, 'Launcher mod-list validation passes'),
    ('nofaction', 'info', r'^(?P<key>.+): no faction for homeless squad', 'flood', 2, 'Squad templates with no faction (a broken entry in some mod)'),
    ('squadlead', 'info', r"Missing squad (?:leader |\w+ )?data reference(?:.*?for squad '(?P<key>[^']*))?", 'count', 2,
     'Squads whose leader or member-squad record is missing'),
    ('femmesh', 'info', r"^\[Appearance\] No female mesh for '(?P<key>[^']*)'", 'count', 2,
     'Hair or armour with no female mesh (female characters show nothing there)'),
    ('noparent', 'info', r"^\[Building::createPhysical\] Building '(?P<key>[^']*)' \[\d+-(?P<owner>.+?)-INGAME\] has no parent", 'count', 2,
     'Placed parts (turrets, lights) whose parent building is missing: they are not placed'),
    ('layout', 'info', r"^\[Layout::loadLayout\] Exterior layout '(?P<key>[^']*)' does not exist", 'count', 1,
     'Building layouts a town asks for that do not exist (cosmetic)'),
    ('mapfeat', 'info', r'^\[MapFeatureSource\] Map feature (?P<key>\S+) not found', 'count', 1, 'Map features not found (cosmetic)'),
    ('texunit', 'info', r"^\[ResourceLoader::loadTextureUnit\] Texture '(?P<key>[^']*)' is missing", 'flood', 2,
     'Textures a material asks for that are missing'),
    ('itemmat', 'info', r"^\[AppearanceBase::setupItemMaterial\] Attached item '(?P<key>[^']*)' \(\d+-(?P<owner>.+?)\.mod\) has no material", 'count', 2,
     'Attached items with no material (they show untextured)'),
    ('collision', 'info', r"^\[PhysicsActual::convertXMLToBin\] Failed to load collision file '(?P<key>[^']*)'", 'count', 2,
     'Collision files missing (that object has no collision)'),
    ('scytheins', 'info', r'^\[PhysicsActual::scytheInsert\] Scythe insert returned false', 'count', 1, 'Physics objects the engine could not insert'),
    ('badtex', 'info', r'^Invalid texture: (?P<key>\S+?)\.? Likely an invalid resolution', 'count', 2,
     'Textures with an invalid size or format (they show blank)'),
    ('badtex2', 'info', r'^Failed to load texture (?P<key>\S+?): Unsupported FourCC', 'count', 2,
     'Textures with an invalid size or format (they show blank)'),
    ('underground', 'info', r' is underground\s*$', 'count', 1, 'Walls placed underground (cosmetic)'),
    ('racelimits', 'info', r"Missing race editor limits file for race: '(?P<key>[^']*)'", 'count', 2,
     'Races without an editor limits file (the character editor complains when it reaches one)'),
    ('editorxml', 'info', r'loadEditorXMLData', 'count', 2, 'Races with missing character-editor XML'),
    ('version', 'info', r'^Version: (?P<key>\S+)(?P<rest>.*)$', 'special', 1, 'Game version'),
    ('gpu', 'info', r'^Rendering device: (?P<key>.+)$', 'special', 1, 'GPU'),
    ('ram', 'info', r'^Physical memory total: (?P<key>.+)$', 'special', 1, 'RAM'),
    ('skelpre', 'info', r'^\[preprocessSkeleton\] Failed to load skeleton file: (?P<key>.+?)\s*$', 'flood', 2,
     'Skeleton (animation) files a mod points at that are not on disk'),
    ('editorxml2', 'info', r"^\[AppearanceManager::loadEditorXMLData\] Error loading editor config file '\.?[\\/]?mods[\\/](?P<owner>[^\\/]+)[\\/].*for race '(?P<key>[^']*)'",
     'count', 2, 'Races whose character-editor file is missing (the editor complains when it reaches them)'),
    ('editorxml3', 'info', r"^\[AppearanceManager::loadEditorXMLData\] Error loading editor config file .*for race '(?P<key>[^']*)'", 'count', 2,
     'Races whose character-editor file is missing (the editor complains when it reaches them)'),
    ('nofaction2', 'info', r'^(?P<key>.+) has no faction\s*$', 'count', 2, 'Places or squads with no faction (a broken entry in some mod)'),
    ('nosquads', 'info', r'^(?P<key>.+) has no squads\s*$', 'count', 2, 'Factions with no squads'),
    ('baddata', 'info', r"^\[GameDataContainer::load\] Invalid data file '(?P<key>[^']+)'", 'show', 3,
     'A mod\'s data file the game cannot read (wrong format or version): that part of the mod does not load'),
    ('uvsets', 'info', r'has multiple uv sets', 'hide', 0, 'Meshes with several UV sets'),
    ('scythe', 'info', r'^\[Scythe\] Created bin file', 'hide', 0, 'Scythe building its cached .bin files'),
    ('thread', 'info', r"^\*\*\*? ?Thread '(?P<key>[^']+)'|^\*\*\* ", 'hide', 0, 'Threads started'),
    ('kstart', 'info', r'^\*\* Kenshi start \*\*$', 'special', 1, 'Kenshi start'),
    ('lnch_init', 'info', r'^\[Launcher\] Initialised$', 'special', 1, 'Launcher ready'),
    ('lnch_go', 'info', r'^\[Launcher\] Launching game', 'special', 1, 'Play pressed'),
    ('root', 'info', r'^Root Initialised$', 'special', 1, 'Engine up'),
    ('gamedata', 'info', r'^Initialising GameData$', 'special', 1, 'Loading game data'),
    ('compositor', 'info', r'^Compositor Setup$', 'special', 1, 'Renderer'),
    ('title', 'info', r'^Starting Title Screen$', 'special', 1, 'Main menu'),
    ('reset', 'info', r'^Reset game', 'special', 1, 'Starting or loading a game'),
    ('loadgame', 'info', r"^\[Game\] (?:Importing|Loading) game: '(?P<key>[^']*)'", 'special', 1, 'Loading a save'),
    ('newgame', 'info', r'^\[Game\] New game start(?P<key>.*)$', 'special', 1, 'New game'),
    ('chatter', 'info', r'^\[(Scythe|Game|Launcher)\]', 'hide', 1, 'Launcher / game status lines'),
    # ---- kenshi.log (Ogre)
    ('shaderparam', 'ogre', r'^OGRE EXCEPTION\(2:InvalidParametersException\): Parameter called (?P<key>\S+) does not exist', 'count', 1,
     'Shader parameters a material sets that its shader does not have (shader and lighting mods; harmless)'),
    ('ogrenf', 'ogre', r'^OGRE EXCEPTION\(6:FileNotFoundException\): Cannot locate resource (?P<key>\S+)', 'flood', 2,
     'Files the engine could not find (models, textures, particles)'),
    ('ogremodel', 'ogre', r'^OGRE EXCEPTION\(6:FileNotFoundException\): Failed to load model for (?P<key>.+?):', 'count', 2,
     'Items with no model (their inventory icon is blank)'),
    ('ogretex', 'ogre', r'^OGRE EXCEPTION\(\w+:RenderingAPIException\): Error creating texture', 'count', 2,
     'Textures the graphics driver refused (a bad size or format, usually in a mod)'),
    ('ogrefourcc', 'ogre', r'^OGRE EXCEPTION\(5:ItemIdentityException\): Unsupported FourCC', 'count', 2,
     'Textures with an invalid size or format (they show blank)'),
    ('ogrederive', 'ogre', r'^OGRE EXCEPTION\(5:ItemIdentityException\): Unable to derive resource group for (?P<key>\S+)', 'count', 2,
     'Resource group not derived (follows a missing file)'),
    ('ogrestatic', 'ogre', r'^OGRE EXCEPTION\(2:InvalidParametersException\): Calling SceneNode::setStatic', 'count', 1,
     'Objects switched to static after creation (engine bookkeeping; harmless)'),
    ('ogredesc', 'ogre', r'^Error Description:', 'hide', 0, 'Driver error text after an Ogre exception'),
    ('partdxt', 'ogre', r"^Image error: Part map for race '(?P<key>[^']*)' is a dxt format", 'count', 2,
     'Race part maps saved as DXT instead of PNG (the mod author has to convert them)'),
    ('tangents', 'ogre', r'^Warning: \S+ is missing tangents', 'hide', 0, 'Meshes without tangents'),
    ('skel', 'ogre', r'^Error: Skeleton file (?P<key>.+?) not found', 'flood', 2, 'Skeleton (animation) files not found'),
    ('skelx', 'ogre', r'^OGRE EXCEPTION\(5:ItemIdentityException\): Unable to derive resource group for (?P<key>\S+?\.skeleton)', 'count', 2,
     'Skeleton resource group not derived (follows a missing skeleton)'),
    ('tex', 'ogre', r'^Error loading texture (?P<key>.+?)\.? Texture layer will be blank', 'flood', 2, 'Texture files missing'),
    ('ogrex', 'ogre', r'^OGRE EXCEPTION\((?P<key>\d+:\w+)\)', 'show', 3, 'Ogre exception'),
    ('pucomp', 'ogre', r'^Compiler error: (?:unknown error|invalid parameters) in (?P<key>[^\s(]+)', 'count', 2,
     'ParticleUniverse script errors (common with mods; the effect just does not appear)'),
    ('bonewarn', 'ogre', r'^WARNING: the mesh .*(bone|assign)', 'hide', 0, 'Mesh bone-assignment warnings'),
    ('oldfmt', 'ogre', r'^WARNING: .* is an older format', 'hide', 0, 'Old mesh format notices'),
    ('ogrenoise', 'ogre', r'^(Added resource location|Parsing script|DNDN|Mesh:|Texture:|Loading|All done|ParticleUniverse:|D3D11|Registering|'
                          r'Skeleton:|Material|OGRE initialising|Creating resource group|Initialising resource group|Finished parsing|'
                          r'OverlayElement|Overlays|Compiling|Plugin|Installing|Mesh \S+ is|RenderSystem|Terrain|Created|Starting|'
                          r'Stopping|Loaded|Unloading)', 'hide', 0, 'Ogre routine messages'),
    # ---- MyGUI.log
    ('guidup', 'mygui', r"^duplicate resource name '(?P<key>[^']+)'", 'count', 1,
     'MyGUI: UI skins defined twice (a UI mod redefines the core skins; the last one wins, routine)'),
    ('guiskin', 'mygui', r"^Skin '(?P<key>[^']+)' not found", 'flood', 2, 'MyGUI skins not found (a layout uses a missing skin)'),
    ('guiprop', 'mygui', r"^Widget property '(?P<key>[^']+)' not found", 'flood', 2, 'MyGUI widget properties not recognised'),
    ('guiname', 'mygui', r"^Widget with name '(?P<key>[^']+)' not found", 'count', 2, 'MyGUI widgets a layout expects but a UI mod removed'),
    ('guitex', 'mygui', r"^Texture '(?:\.?[\\/]?mods[\\/](?P<owner>[^\\/']+)[\\/])?(?P<key>[^']+)' not found", 'flood', 2,
     'UI images not found (a UI mod points at a file that is not there)'),
    ('guidown', 'mygui', r'^Gui successfully shutdown', 'special', 1, 'MyGUI shut down'),
    # ---- RE_Kenshi_log.txt
    ('logdtor', 're', r'Log manager destructor, probably crashing', 'special', 2, 'RE_Kenshi: the game is being torn down'),
    ('recrash', 're', r'^RE_Kenshi: Unhandled Exception Filter called|(?i:crash detected)', 'special', 3, 'RE_Kenshi detected a crash'),
    ('recrash2', 're', r'^RE_Kenshi: (Main crash handler did not pick up|Packaging crash info)', 'hide', 0, 'RE_Kenshi crash handling steps'),
    ('resave', 're', r'^RE_Kenshi: (?P<key>.*emergency save.*)$', 'show', 2, 'RE_Kenshi emergency save after the crash: {0}'),
    ('recfgdef', 're', r'is an invalid value and has been converted to the default', 'count', 1,
     'Plugin settings with an invalid value (the default is used)'),
    ('rstack', 're', r'^StackSort: \[StackSort\] sweep #', 'hide', 0, 'StackSort sweep stats'),
    ('rcrashrdy', 're', r'Automatic crash reporting ready', 'hide', 0, 'Dust crash reporter ready'),
    ('rfall', 're', r'^FallDamage:', 'hide', 0, 'FallDamage periodic stats'),
    ('rdust', 're', r'^Dust: \[Dust\] (GUI effect list|Present #|GameLoop #|ShaderPatch|ShaderMetadata)', 'hide', 0, 'Dust chatter echoed by RE_Kenshi'),
    ('rperf', 're', r'perf overlay_summary', 'hide', 0, 'Vital-Read perf summaries'),
    ('rhook', 're', r"hooks_installed rows=\d+ ok=\d+ failed='-'", 'hide', 1, 'Hook installs ok'),
    # ---- save.log
    ('savetmp', 'save', r'scanForResidualTempFolders', 'count', 2, 'Save system: residual temp folder scan (harmless on a fresh profile)'),
    ('sesstart', 'save', r'^Session start\.', 'special', 1, 'Save system started'),
    ('sesexit', 'save', r'^Exit\.', 'special', 1, 'Save system: clean exit'),
    ('saved', 'save', r'^Saving complete', 'special', 1, 'Save written'),
    # ---- Dust
    ('dustcrrdy', 'dust', r'Automatic crash reporting ready', 'hide', 0, 'Dust crash reporter ready'),
    ('dustnoise', 'dust', r'^\[Dust\] (GUI effect list|Present #|GameLoop #|ShaderPatch|ShaderMetadata|Config loaded|Loaded effect)', 'hide', 0,
     'Dust periodic chatter'),
    # ---- other plugin logs (SleepFix, BodyMorphCap, SentientSands ...)
    ('sfhook', 'plain', r'orig=0{8,16}\s*$', 'show', 3, 'A plugin hook failed to install (orig=0)'),
    ('sfcfg', 'plain', r'^(\s+\S+=|\s+\S+\s+addr=)|후킹 실패이며', 'hide', 0, 'Plugin config echo'),
    ('ssproc', 'plain', r'HOOK_MSG_PROC', 'hide', 0, 'SentientSands hook messages'),
    ('lualegacy', 'plain', r"Script '@(?P<owner>[^/']+)/[^']*' registered legacy event '(?P<key>[^']*)'", 'count', 1,
     'KenshiLua scripts on the old event API (they work; the script author should update)'),
    ('cfgdefault', 'plain', r'is an invalid value and has been converted to the default', 'count', 1,
     'Plugin settings with an invalid value (the default is used)'),
    # ---- Havok.log (navmesh and doors): engine bookkeeping, only "character not found" is worth a count
    ('hvchar', 'havok', r'^Error: character not found: (?P<key>\S+)', 'count', 1, 'Havok: characters the pathfinder lost track of (routine)'),
    ('hvnoise', 'havok', r'^(Gates - |Streaming [Ee]rror|NavMesh\\|Door )', 'hide', 0, 'Havok navmesh and door bookkeeping'),
]

EXPLAIN = {
    'missrec': ('A mod changes records that are not there when it loads: its master mod is missing, or loads after it. The game '
                'skips the change.', 'Usually harmless. If a feature of that mod is missing, move it after its master (M lists '
                'the mods responsible).'),
    'badmesh': ('A mod points at a mesh file that is not in its folder: that item or building is invisible or the game substitutes '
                'nothing.', 'Reinstall (resubscribe) the mod named; if it repeats, the mod is broken.'),
    'skelpre': ('An animation skeleton a mod asks for is missing: that race or animal animates wrongly.', 'F finds which mods name it.'),
    'baddata': ('A data file (level, interior) in a mod has a version or format this game cannot read.', 'Update the mod, or remove it if its author abandoned it.'),
    'badmesh2': ('A mod points at a mesh file that is not on disk.', 'F finds which mods name the file.'),
    'skel': ('An animation skeleton a mod asks for is missing: that race or animal animates wrongly.', 'F finds which mods name it.'),
    'tex': ('A texture a mod asks for is missing: the surface is blank.', 'F finds which mods name it.'),
    'nofaction': ('A squad template has no faction, so the game cannot place it.', 'Usually a mod edited the squad without its master.'),
    'squadlead': ('A squad\'s leader record cannot be found when the squad is made.', 'Seen every session on a big list; harmless unless '
                  'that squad never appears.'),
    'racelimits': ('A race record has no character-editor limits file, so the editor complains when it reaches it.',
                   'Click Ok, and do not pick that race in the character editor.'),
    'ogrex': ('The Ogre engine threw an exception.', 'The text names the file or resource it failed on.'),
    'sfhook': ('A native plugin could not hook the game: its feature is off this run.', 'Update the plugin for this game build.'),
    'guiskin': ('A UI layout uses a skin that no loaded UI mod defines.', 'Usually two UI mods mixed; keep one.'),
}


def _level(mode, lvl):
    if mode in ('special', 'hide'):
        return 'debug'
    return ('debug', 'info', 'warn', 'error')[max(0, min(3, lvl))]


def build():
    out = []
    for rid, kind, rx, mode, lvl, title in TABLE:
        cat = {'special': 'sp', 'hide': 'noise'}.get(mode, mode)
        exp, fix = EXPLAIN.get(rid, ('', ''))
        mod = 'owner' if '(?P<owner>' in rx else None
        out.append(Rule(rid, re.compile(rx), _level(mode, lvl), cat, title, exp, fix, mod=mod, source=kind,
                        collapse=title if mode in ('flood', 'count') else False))
    return out


RULES = build()


def _r(id, level, title, explain='', fix='', collapse=False):
    return Rule(id, r'^(.+)$', level, 'kb', title, explain, fix, source='internal', collapse=collapse)


INTERNAL = {
    'recrash': _r('re.crash', 'fatal', '{0}', 'RE_Kenshi caught the game crashing.',
                  'The crash dump (m) names the code that faulted; the last errors before it name what the game was doing.'),
    'order': _r('order.diff', 'warn', 'Mods loaded out of the mods.cfg order: {0}',
                'The game loaded mods in an order mods.cfg does not say (the launcher can reorder on save).', 'M lists them.'),
    'not_loaded': _r('order.not_loaded', 'warn', 'mods.cfg entries that never loaded: {0}',
                     'The .mod file is missing, or its name differs from the mods.cfg line.',
                     'Resubscribe the mod or fix the line in the launcher; M lists them.'),
    'not_named': _r('order.not_named', 'warn', 'Mods that loaded but are not in mods.cfg: {0}', '', 'M lists them.'),
    'after_kcf': _r('order.after_kcf', 'error', '{0}',
                    'The launcher appended them when Play was pressed: it switches on installed mods it has not seen before. '
                    'They load last and override everything, and were not part of the checked list.',
                    'Quit before starting or loading a game. Restore mods.cfg (or untick them in the launcher), and '
                    'unsubscribe the ones you do not want so it cannot happen again.'),
    'slow': _r('mod.slow', 'info', 'Slow mods while loading: {0}', 'Gaps of 5 s or more between two "Loaded mod" lines.',
               'Big texture or record mods are slow; only a concern if the load keeps growing.'),
    'stall': _r('load.stall', 'info', '{0}'),
}
OTHER = {
    'error': Rule('other.error', r'^(.{1,180})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('other.warn', r'^(.{1,180})', 'warn', 'other', '{0}', source='internal'),
}


# Mods to keep off, with the reason (name without .mod, lower case). The pre-flight warns when one
# is switched on again. More can be added under "left_out" in data\kenshi\settings.json ({"name": "reason"}).
LEFT_OUT = {}

# Two editions of one mod: keep one (they create the same records).
ONE_OF = [
    # third item 'later': fine when the second (a newer edition that keeps most of the first) loads after the first
    ('cheating in the resource', 'cheating in the resource revised version', 'later'),
    ('more combat stance mia+', 'more combat stance miabc+'),
]
