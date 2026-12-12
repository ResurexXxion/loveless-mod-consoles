r"""Farming Simulator 25 knowledge base: log.txt rules, mod conflict rules, and an optional staged modpack plan.

Ported from FS25 Console 1.x (fs25con/kb.py). Log rules come from FS25's own log format (the developer's log.txt files of
2026-11-20 to 2026-11-24, game 1.25.1.0, plus public FS25 bug reports with log excerpts). Mod rules come from the mod
authors' ModHub pages and docs, read 2026-11-20. Rule ids are the 1.x ids, so an "ignore" list from 1.x still works.

log.txt lines are "YYYY-MM-DD HH:MM:SS.mmm <text>" once a savegame starts loading; the header and the main-menu part
have no time. The analyzer strips the time and leading spaces before the rules see a line (FS25 indents many
Warning:/Error: lines). Rules are case-sensitive like 1.x (inline (?i) where 1.x had it).
"""
import re

from loveless_console.core.rules import Rule


def R(id, pattern, level, cat='', title='', explain='', fix='', **kw):
    """A rule matched case-sensitively, as in 1.x."""
    kw.setdefault('flags', 0)
    return Rule(id, pattern, level, cat, title, explain, fix, **kw)


# Rules whose line is followed by a Lua call stack (the analyzer joins the stack, then records the problem).
STACK = {'lua_method', 'lua_attempt', 'lua_msg', 'script_err', 'wrong_type', 'i3d_child', 'error', 'call_stack'}
# Texture warnings: counted per mod (unoptimised textures cost extra video memory), never listed one by one.
VRAM = {'tex_raw', 'tex_mips', 'tex_pow2', 'tex_array'}

RULES = [
    # ---------------------------------------------------------------- lifecycle
    R('end', r'^#End\.', 'info', 'life', 'Log closed normally'),
    R('app_quit', r'^Application quit', 'info', 'life', 'Game quit', phase='closing'),
    R('app_forced', r'^Application exit request forced', 'warn', 'life', 'Game was closed with a forced exit',
      'The game was told to close while it was busy (Alt+F4, the window X, or a stuck shutdown).', phase='closing'),
    R('quit_save', r'^quit savegame', 'info', 'life', 'Left the savegame', phase='menu'),
    R('saved', r'^Game saved successfully(?: \((savegame\d+)\))?', 'info', 'life', 'Game saved'),
    R('start_game', r'^Info: Starting (singleplayer|multiplayer) game', 'noise', 'life', 'Loading a {0} savegame', phase='loading'),
    R('load_dlc', r'^Load dlc: (\S+)', 'noise', 'life', 'Loading DLC', phase='loading'),
    R('boot_noise', r'^(?:Register (?:configuration|workAreaType)|Loaded \w+ types|ExtraContent: Unlocked|FSR Upscaler Context|'
                    r'FoliageTransformGroup |\[ImageDescIndexer\]|\[DirectStorage\]|Setting \'|Platform: )', 'noise', 'boot'),
    R('core_lod', r'not enough tiles for core LOD|increasing resolution to \d+ x \d+, allowing for', 'info', 'kb',
      'Terrain texture cache resized by the engine', 'Shows up with base-game maps too. Harmless.', collapse=True),
    R('load_mod', r'^Load mod: (\S+)\s*$', 'noise', 'life', 'Loading mod', phase='loading'),
    R('avail_mod', r'^Available mod: \(Hash: \w+\) \(Version: [\d.]+\) (\S+)', 'noise', 'life', 'Mod found', phase='menu'),
    R('avail_dlc', r'^Available dlc: ', 'noise', 'life', 'DLC found', phase='menu'),
    R('mission_marker', r'(?:Mission load finished|onMissionStarted|loadMission00Finished|Mission started)', 'noise', 'life',
      'Savegame finished loading', phase='ingame'),
    R('screenshot', r'^Saving screenshot', 'noise'),
    R('http_rc', r'^Info: Failed to request rc, HTTP code', 'noise'),
    R('timing', r'^.+\.(?:i3d|gls)\b.*\([\d.]+ ms\)$', 'noise'),
    R('cp_debug', r'\[DEBUG\]|\[debug ', 'noise'),

    # ---------------------------------------------------------------- memory and graphics device
    R('oom', r'(?i)out of (?:video )?memory|E_OUTOFMEMORY|0x8007000E|Failed to allocate|allocation failed|not enough memory',
      'fatal', 'memory', 'Out of memory',
      'The game could not get memory. This is usually video memory: the map, settings and the number of '
      'different mod vehicles and buildings in the world.',
      'Check video memory (V, the ledger). Remove the last batch you added, or lower Volumetric Fog, foliage view distance '
      'or shadows. Do not raise the texture streaming budget.'),
    R('device_removed', r'(?i)DXGI_ERROR_DEVICE_(?:REMOVED|HUNG|RESET)|0x887A000[567]|device (?:removed|lost|hung)|\bTDR\b',
      'fatal', 'gpu', 'Graphics device lost (driver reset or GPU hang)',
      'The GPU stopped responding. Causes: running out of video memory, the driver, an overclock, heat, or power.',
      'Look at the video memory peak of this session (V) and at the Windows display-driver events (h).'),
    R('d3d_err', r'^Error:.*(?:D3D12|DirectX|DXGI|swap ?chain|shader)', 'error', 'gpu', 'Graphics (DirectX) error'),

    # ---------------------------------------------------------------- game registry limits (the savegame is closed)
    R('limit_closed', r'(?i)^Error: (\w[\w ]*?): unable to register .*limit of the game is reached',
      'fatal', 'limits', '{0} could not load: a game limit (fill types or height types) is full; the savegame was closed',
      'Fill types are capped at 255 unless a mod raises it (Production Revamp: 1023); height types (materials that can be '
      'tipped on the ground) are capped by the map: 63 on a 6-channel map, 255 on an 8-channel map (Montana MF 3.2.0.2, for one). '
      'DLCs register after the mods, so a DLC is usually the one that fails.',
      'Untick mods that add tippable materials (see "Height type refused"), biggest first, and load again.'),
    R('heighttype_full', r'^Error: addDensityMapHeightType "([^"]+)": maximum number \((\d+)\) of height types',
      'error', 'limits', 'Height type refused: the {1} slots are full', '',
      'The refs list the materials that did not fit.', collapse=True),
    # seen 2026-12-03 with 4,509 mods: Production Revamp raises the cap to 1023, the mods asked for 1074
    R('filltype_full', r"^Error: FillTypeManager\.addFillType too many fill types\. Only (\d+) fill types are supported\. Ignoring '([^']+)'",
      'fatal', 'limits', 'Fill types full: all {0} slots taken, later fill types were refused',
      'Every product, crop, feed and animal breed is a fill type. Mods load alphabetically, then scripts (Realistic Livestock '
      'RM registers its male breeds here) and DLC: whatever comes after the limit is refused, and anything that uses it '
      'breaks or disappears. The refs list what was refused.',
      'Do not save this game. Quit, remove the mod that adds the most fill types you can live without (the pre-flight lists '
      'the counts from this log), and load again.', collapse=True),
    R('rlrm_drop', r"^Warning: \[RLRM\|H\] loadAnimal: subType '([^']+)' not found in registry - animal will be dropped",
      'fatal', 'limits', 'Realistic Livestock RM dropped saved animals (breed not registered)',
      'Each breed is a fill type. When fill types are full, RLRM cannot register its breeds and removes those animals while '
      'loading. Saving now deletes them from the savegame for good.',
      'Quit without saving, free fill types, load again.', collapse=True, mod=lambda m, l: 'FS25_RealisticLivestockRM'),
    R('rlrm_subtype', r"^Warning: \[RLRM\|H\] loadSubTypes: fillType '([^']+)' not found for subType",
      'error', 'limits', 'Realistic Livestock RM could not register a breed',
      'The breed\'s fill type is missing, usually because fill types were full.', '', collapse=True,
      mod=lambda m, l: 'FS25_RealisticLivestockRM'),
    R('filltype_unknown', r"^Warning: Unknown FillType '([^']+)' in fillTypeCategory", 'info', 'limits',
      'Fill type missing from a category list',
      'Follows a full fill-type list, or a mod naming a fill type from a mod you do not have. Harmless by itself.', collapse=True),
    R('mod_standdown', r'^Loading (.+?) was stopped, (.+?) was detected', 'info', 'mods',
      '{0} switched itself off because {1} is installed',
      'The mod stood down on purpose: it does nothing in this setup, and that is harmless.',
      'Leave it unless you want it gone; if another mod lists it as a required mod (the pre-flight shows that), it must stay.'),
    R('allocreg', r'(?i)allocReg', 'error', 'map', 'allocReg errors (16x map tile registry overflow)',
      'Known for 16x and larger maps: the density map is too big for the multiplayer sync registry.',
      'Use a 4x map, or a 16x map that ships the 8192 px fix.'),

    # ---------------------------------------------------------------- Lua / scripts (a call stack follows)
    R('lua_method', r"^Error: Running LUA method '([^']+)'\.?", 'error', 'lua', "A mod script crashed in '{0}'",
      'A script error inside the game loop. The call stack names the mod. One error per frame can flood the log and cost FPS.',
      'Update the named mod. If it started after adding mods, test without the last batch.'),
    R('lua_attempt', r'^(?:Error: )?((?:[A-Za-z]:)?[^:]*?\.lua):(\d+): (attempt to .+)$', 'error', 'lua', 'Lua error: {2}'),
    R('lua_msg', r'^(?:Error: )?((?:[A-Za-z]:)?[^:]*?\.lua):(\d+): (.+)$', 'error', 'lua', 'Lua error: {2}'),
    R('script_err', r'^Script error(?: in (\w+))?: (.+)$', 'error', 'lua', 'Script error: {1}',
      'An engine function got a bad value from a script (nil, NaN, a deleted object).'),
    R('validity', r'^Validity check failed in (\w+)', 'warn', 'lua', 'Validity check failed in {0}',
      'Usually followed by "Argument is NaN/infinity": a script fed a broken coordinate to the engine.'),
    R('wrong_type', r"^Warning \(script\): '(\w+)': (.+)$", 'warn', 'lua', "Script passed a wrong value to '{0}'"),
    R('call_stack', r'^LUA call stack:?\s*$', 'error', 'lua', 'Script printed a call stack'),

    # ---------------------------------------------------------------- mod packaging and loading
    R('invalid_name', r"^Error: Invalid mod name '([^']+)'", 'error', 'files', "Mod ignored: invalid file name '{0}'",
      'FS only loads zips named with letters, digits and _ (no spaces, brackets or leading digit). "FS25_X (1).zip" is '
      'what Windows makes when you download the same mod twice.',
      'Delete the copy, or rename it to the exact original name if it is the only one.'),
    R('cant_load', r"^Error: Can't load resource '(?:[^']*?[\\/]mods[\\/])?([^']+)'", 'error', 'files', 'File missing: {0}',
      'A file the mod (or map) refers to is not in it: a broken download, a half-updated mod, or a mod that needs another mod.',
      'Re-download the mod named here. If the path names another mod, install that one.', collapse='Files missing'),
    R('xml_first_load', r"^Error: Failed to open xml file '[^']*?(savegame\d+)[\\/]([^']+)'", 'info', 'kb',
      'First load of a mod in this savegame ({1} is not there yet)',
      'Normal: the mod writes this file in {0} at the next save.', collapse=True),
    R('xml_open', r"^Error: Failed to open xml file '(?:[^']*?[\\/](?=mods[\\/]|savegame\d))?([^']+)'", 'error', 'files',
      'Could not open {0}', collapse='XML files that could not be opened'),
    R('dds_banner', r"^Error: Invalid dds banner for file '(?:[^']*?[\\/]mods[\\/])?([^']+)'", 'warn', 'files',
      'Broken texture file {0}', 'The texture is not a valid DDS file (renamed PNG or a corrupt download).', 'Re-download the mod.'),
    R('spec_class', r'could not resolve its class', 'error', 'mods', 'Mod specialization failed to load',
      'The mod\'s script did not load, usually because of an earlier error or an outdated mod.', 'Update the mod.'),
    R('spec_unknown', r'has unknown specialization', 'error', 'mods',
      'Vehicle/placeable type uses a specialization that failed to load', '', 'Update the mod.'),
    R('event_id', r'^Error: Invalid event id for (\S+)', 'error', 'mods', 'Network event mismatch ({0})',
      'Client and host run different versions of a mod (multiplayer) or the mod failed to register.'),
    R('outdated', r"Mod '(FS25_\w+)' in version '([\d.]+)' and lower is outdated", 'error', 'mods', '{0} {1} is outdated',
      'Another mod reports this version as not working.', 'Update {0}.', mod=0),
    R('desc_version', r'(?i)(?:unsupported|invalid|wrong) (?:mod ?)?desc(?:ription)? ?version', 'error', 'mods',
      'Mod uses a modDesc version this game does not accept', 'Often an FS22 mod in the FS25 folder.',
      'Remove it or get the FS25 version.'),
    R('dependency', r'(?i)(?:dependenc|requires mod|required mod).*(?:missing|not (?:found|available|loaded|active))', 'error', 'mods',
      'Required mod missing', '', 'Install the required mod (the pre-flight, k, lists them).'),
    R('duplicate', r'(?i)\b(?:duplicate|already (?:exists|registered|defined|loaded))\b', 'warn', 'mods',
      'Something was registered twice',
      'Two mods define the same thing (fill type, store item, specialization, input action). The second one usually loses.'),
    R('l10n_missing', r"^Warning: Missing l10n '([^']+)' in mod '([^']+)'", 'noise', 'mods', 'Missing translation text'),
    R('l10n_none', r'No l10n file\(s\) found', 'info', 'mods', 'Mod has no translation files'),

    # ---------------------------------------------------------------- texture quality (counted per mod)
    R('tex_raw', r'^Warning \(performance\): Texture (.+?) raw format', 'noise', 'vram', 'Uncompressed texture'),
    R('tex_mips', r"CPU mip generation code activated for texture '([^']+)'", 'noise', 'vram', 'Texture without mipmaps'),
    R('tex_pow2', r'(?i)not (?:a )?power of (?:2|two)', 'noise', 'vram', 'Texture size not a power of two'),
    R('tex_array', r"^Warning: Texture array layer '([^']+)' doesn't match", 'noise', 'vram', 'Texture array layer mismatch'),
    R('perf_other', r'^Warning \(performance\):', 'noise', 'vram', 'Performance warning'),

    # ---------------------------------------------------------------- known messages
    R('gui_profile', r"^Warning: Could not retrieve GUI profile '([^']+)'", 'info', 'kb', 'Missing menu style {0} (harmless)',
      'The game uses its default look for that menu element. Seen in every session, with or without mods.'),
    R('mission_variant', r'^Warning \(.*missions\.xml\): Loading vehicle group identifier does not match mission variant', 'info', 'kb',
      'A saved contract was dropped on load',
      'Contract mods (Contract Boost / Better Contracts) changed how contracts are set up, so an old saved contract no longer '
      'fits. New contracts replace it.'),
    R('revamp_hook', r"^Warning: Production Revamp: '([^']+)' was replaced after Revamp by another mod", 'warn', 'kb',
      'Production Revamp: another mod also changes {0}',
      'Revamp hooks this function and another mod replaced it later. If that mod passes the call on, nothing is lost; if not, '
      'the Revamp features using it (finance statistics for productions) stop working silently.',
      'Check the production finance/statistics page. If it is empty or wrong, the usual suspects are mods that change money '
      '(Enhanced Loan System, Hire Purchasing, Seasonal Prices).', mod=lambda m, l: 'FS25_0_ProductionRevamp'),
    R('gc_emergency', r'^Warning: Performing emergency garbage collection pass', 'info', 'kb', 'Script memory cleanup (short hitch)',
      'Lua memory jumped in one frame and the game cleaned up at once (about 0.2 s). Seen while CoursePlay plans a course. '
      'Harmless unless it repeats every few seconds.'),
    R('i3d_child', r'^Error: Failed to find child (\d+) from node "([^"]+)", only (\d+) children', 'error', 'map',
      'Missing part in {1}',
      'A map or building points at part {0} of an object that only has {2} parts. Usually a map built before a game patch '
      'changed a base-game building it reuses, so that building is partly broken (for example its pallet unloading spot).',
      'Map problem, not your mods: tell the map author, or avoid that building\'s broken feature.'),
    R('i3d_index', r'^Error: Index not found: [\d>|]+$', 'noise', 'map'),

    # ---------------------------------------------------------------- generic fallbacks (keep last)
    R('cp_log', r'^:\d+ \[(error|warning) lp\d+\] (.+)$', 'warn', 'mods', 'Courseplay: {1}',
      'Courseplay logged its own error (usually a worker or course problem, not a crash).',
      'If it repeats every frame, update Courseplay or reset that worker\'s course.', mod=lambda m, l: 'FS25_Courseplay'),
    # grouped by message (the file in brackets differs from line to line), as in 1.x
    R('error', r'^Error\s*(?:\([^)]*\))?\s*:?\s*(.*)$', 'error', 'other', 'Error: {0}', collapse=True),
    R('warning', r'^Warning\s*(?:\([^)]*\))?\s*:?\s*(.*)$', 'warn', 'other', 'Warning: {0}', collapse=True),
    R('devwarning', r'^Dev(?:Warning|warning|Info)', 'noise'),
    R('info', r'^Info[: ]', 'noise'),
    R('modprint', r'^\[[A-Za-z][\w .-]{1,30}\]', 'noise'),
]

# 1.x matched 'error'/'warning' on "^Error[: (]" / "^Warning[: (]": the generic patterns above also need that boundary
for _r in RULES:
    if _r.id == 'error':
        _r.re = re.compile(r'^Error(?=[: (])\s*(?:\([^)]*\))?\s*:?\s*(.*)$')
    elif _r.id == 'warning':
        _r.re = re.compile(r'^Warning(?=[: (])\s*(?:\([^)]*\))?\s*:?\s*(.*)$')

HEADER_KEYS = {
    'Renderer': 'renderer', 'Effective Window Size': 'window', 'Effective Swap Chain Size': 'swapchain',
    'Level': 'hw_level', 'DLSS Quality': 'dlss', 'DLSS Frame Generation': 'dlss_fg', 'AMD FidelityFx SR 3.0 Quality': 'fsr3',
    'Volumetric Fog Quality': 'fog', 'Texture Streaming Memory Budget': 'tex_budget', 'Shadow Quality': 'shadow_q',
    'Shadowmap Size': 'shadowmap', 'View Distance Factor': 'view_dist', 'Foliage View Distance Factor': 'foliage_dist',
    'LOD Distance Factor': 'lod_dist', 'Skip Mipmaps': 'skip_mips', 'Memory': 'ram', 'CPU': 'cpu', 'Game-Version': 'game_version',
    'ModDesc Version': 'moddesc', 'Mod Directory': 'mod_dir', 'Driver version': 'driver', 'OS': 'os', 'Time': 'game_time',
    'Enable Texture Streaming': 'tex_streaming', 'Terrain Quality': 'terrain_q', 'Shader Quality': 'shader_q',
    'Max. Number of Volumetric Lights': 'vol_lights', 'Driver': 'render_driver',
}

# ---------------------------------------------------------------------------------------------------------------------
# Mod rules, matched on zip name or English title (case-insensitive).
# kind: conflict (never together), overlap (pick one), duplicate (same content), needs (requires another), warn, info.
MOD_RULES = [
    ('conflict', r'MoistureSystem|^Moisture System$', r'RealisticWeather|^Realistic Weather$',
     'Moisture System and Realistic Weather do not work together (Moisture System author\'s note).'),
    ('conflict', r'MoistureSystem|^Moisture System$', r'NonStopCrop|^Non-Stop Crop$',
     'Moisture System and Non-Stop Crop do not work together (Moisture System author\'s note).'),
    ('conflict', r'RealisticLivestockRM|Realistic Livestock RM', r'^FS25_RealisticLivestock$|^Realistic Livestock$',
     'Realistic Livestock RM and Arrow-kb\'s Realistic Livestock cannot run together (RLRM docs: remove the old zips).'),
    ('conflict', r'RealisticLivestockRM|Realistic Livestock RM', r'MoreVisualAnimals|More Visual Animals',
     'Realistic Livestock RM shows a conflict dialog with MoreVisualAnimals (RLRM changelog).'),
    ('overlap', r'RealisticLivestock|Realistic Livestock', r'EnhancedAnimalSystem|Enhanced Animal System',
     'Both rewrite breeding and offspring. Keep one (inferred from their descriptions).'),
    ('overlap', r'SeasonalCropStress|Seasonal Crop Stress', r'MoistureSystem|^Moisture System$',
     'Both simulate soil moisture; Seasonal Crop Stress notes a Shift+M key conflict with Moisture System.'),
    ('overlap', r'AdvancedDamageSystem|Advanced Damage System', r'AdvancedMaintenance|Advanced Maintenance',
     'Both add breakdowns and maintenance. Keep one.'),
    ('overlap', r'ZGuaranteedCropPrices|Guaranteed Crop Prices', r'SeasonalPrices|Seasonal Prices',
     'One fixes prices, the other moves them with the seasons. They fight each other.'),
    ('overlap', r'RM_Subsidy|^Government Subsidy$', r'agriculturalSubsidy|^Agricultural Subsidy$',
     'Two subsidy money placeables doing the same job. Keep one.'),
    ('duplicate', r'Krone_Trailer_Pack|^Krone Trailer Pack$', r'Meiller_Trailer_Pack|^Meiller Trailer Pack$',
     'Same HKD 302 / TKD 302 trailer models in two packs. Keep one.'),
    ('info', r'0_ProductionRevamp|^Production Revamp$', r'ProductionStorageControl|ProductionSupplyTrader',
     'Production Revamp switches these off when it is installed ("Loading ... was stopped"). Keep ProductionStorageControl '
     'anyway if a map lists it as a required mod (Maps Supplementary Package does).'),
    # From a 2026-12-03 audit: one mod per job, the kept one named first.
    ('conflict', r'0_ProductionRevamp|^Production Revamp$', r'productionsLimitIncreaser',
     'More Productions Possible sets the limit to a fixed number at map load, which undoes Production Revamp\'s 360 '
     '(log: "Current Production Chain Limit: 360" then "New ... 120"). Keep Revamp only.'),
    ('conflict', r'RealisticLivestockRM|Realistic Livestock RM', r'ExcessAnimalsSold|Excess Animals Sold',
     'Excess Animals Sold hooks the husbandry period change that Realistic Livestock RM replaces, so it never runs.'),
    ('overlap', r'EnhancedHelpMenu|Enhanced Help Menu', r'InputHelpPager|ExtendedHUD',
     'Enhanced Help Menu hides and replaces the F1 help panel (with its own pages); mods that extend the old panel do nothing.'),
    ('overlap', r'^FS25_Tonnes$|^Tonnes$', r'LitresToTonnes',
     'Both show weight instead of litres; Tonnes also covers silos, bales, pallets and animal food. Keep Tonnes.'),
    ('overlap', r'EnhancedShopSorting|Enhanced Shop Sorting', r'^FS25_ShopSorting$|^Shop Sorting$',
     'Two shop sorters; Enhanced Shop Sorting sorts by name, price, power, speed or weight. Keep it.'),
    ('overlap', r'LightAssistant|Light Assistant', r'SmartLights|Smart Lights',
     'Two light automations would fight over the same lights. Keep Light Assistant (turn signals too).'),
    ('overlap', r'ContractBoost|Contract Boost', r'MoreMissions|Contracts_Plus|MissionsExpanded',
     'Same job as Contract Boost (mission limits, rewards, borrowed equipment); stacking them double-dips. Keep Contract Boost.'),
    ('overlap', r'RealisticLivestockRM|Realistic Livestock RM', r'^FS25_ToPastureAndBack$|^To Pasture And Back$|LivestockVisibility|Livestock Visibility',
     'Kijbev\'s To Pasture And Back and Livestock Visibility switch themselves off while Realistic Livestock RM is loaded '
     '(their own code; in-game message 2026-12-04). The RLRM edition is FS25_ToPastureAndBack_RL (not on ModHub).'),
    ('warn', r'ProductionContainer|Production Container', None,
     'Adds 65 fill types; with it the 1023 fill-type limit overflowed and Realistic Livestock RM dropped animals.'),
    ('needs', r'AdvancedDamageSystem|Advanced Damage System', r'VehicleYears|Vehicle Years',
     'Advanced Damage System requires Vehicle Years.'),
    ('warn', r'TextureStreamingBudget|Texture Streaming Budget', None,
     'Raises the 4 GB texture pool. On a card with 11 GB or less that trades blurry textures for out-of-memory crashes.'),
    ('warn', r'16x|MapFix', None, '16x maps need far more memory and can crash with allocReg errors.'),
    ('info', r'UniversalAutoload|Universal Autoload', None,
     'Older builds took over the crab-steering key (TOGGLE_TIPSIDE / CRABSTEERING_ALLWHEEL). Check your key bindings.'),
]
MOD_RULES = [(k, re.compile(a, re.I), re.compile(b, re.I) if b else None, t) for k, a, b, t in MOD_RULES]

# ---------------------------------------------------------------------------------------------------------------------
# A staged modpack plan: (batch, file stem, title, modhub id, version, released, size MB, kind). Empty in the
# public build; P and the batch labels of the video memory ledger switch on when rows are added here.
PLAN = []
# Plan rows that no longer apply (stem -> why): not counted, never suggested.
PLAN_RETIRED = {}
# With this many mods outside the plan the staged plan is finished: the setup is the full collection.
PLAN_FULL_SET_EXTRAS = 200
# Mods to keep out (stem -> reason). The pre-flight flags these if they show up. Empty in the public build.
LEFT_OUT = {}
# Known ModHub ids by file stem (plan + left-out), so the online check needs no search for these.
KNOWN_IDS = {stem: mid for _, stem, _, mid, *_ in PLAN if mid}
KNOWN_IDS.update({'FS25_FDAYMap4x': 311199, 'FS25_EnhancedAnimalSystem': 333555, 'FS25_RM_Subsidy': 301283,
                  'FS25_Meiller_Trailer_Pack': 310736, 'FS25_ZGuaranteedCropPrices': 303428, 'FS25_NonStopCrop': 363554,
                  'FS25_TextureStreamingBudget': 346266, 'FS25_ProductionStorageControl': 315838, 'FS25_Pack_Autoload': 304453})
BATCH_TITLES = {}


def match_rules(mods):
    """mods: objects with .name and .title -> [(kind, text, [names])]."""
    out = []

    def hits(rx):
        return [m for m in mods if rx.search(m.name) or (m.title and rx.search(m.title))]
    for kind, a, b, text in MOD_RULES:
        ha = hits(a)
        if not ha:
            continue
        if b is None:
            out.append((kind, text, [m.name for m in ha]))
            continue
        hb = [m for m in hits(b) if m not in ha]
        if kind == 'needs':
            if not hb:
                out.append(('needs', text, [m.name for m in ha]))
        elif hb:
            out.append((kind, text, [m.name for m in ha] + [m.name for m in hb]))
    return out
