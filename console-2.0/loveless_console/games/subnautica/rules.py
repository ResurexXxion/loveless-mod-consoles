r"""Subnautica knowledge base (BepInEx\LogOutput.log).

Every line of LogOutput.log is `[Level  :   Source] message`; the source is the plugin's logger (its display name), or
`Unity Log` for the game and for exceptions Unity caught, `BepInEx`, `HarmonyX`, `Console` (mods using Console.WriteLine).
Lines without that prefix belong to the entry above them (stack traces, Nautilus' multi-line warnings). The analyzer joins
them and matches the message of the header.

Items were taken from real logs of the developer's install (game 1.22.83031, BepInEx 5.4.23.5, Nautilus 1.0.0-pre.53/56,
156 plugins, the "Subnautica++ (July 2026)" collection plus about 60 more): the 2026-09-06 session and the 2026-11-22
session that hung while a save loaded. cat 'kb' = a known issue: explained the first time, then counted. cat 'noise' =
routine, counted and hidden.
"""
import re

from loveless_console.core.rules import Rule

# lifecycle and bookkeeping lines the analyzer handles itself (before the knowledge base)
SPECIAL = [
    ('bepinex', r'^BepInEx (?P<v>\d+\.\d+\.\d+(?:\.\d+)?) - (?P<game>.+?) \('),
    ('unity', r'^Running under Unity v(?P<v>\S+)'),
    ('count', r'^(?P<n>\d+) plugins to load'),
    ('loading', r'^Loading \[(?P<p>.+?)(?: (?P<v>\d[\w.\-]*))?\]$'),
    ('chain_done', r'^Chainloader startup complete'),
    ('gamever', r'^Game Version: (?P<v>\S+)'),
    ('appver', r'^Application version: (?P<v>\S+)'),
    ('scene', r'^AddressablesUtility\.LoadSceneAsync loading scene: (?P<s>\w+) in mode (?P<m>\w+)'),
    ('took', r"^'(?P<s>\w+)' took (?P<t>[\d.]+) seconds"),
    ('modsave', r'^\[(?P<m>[^\]]+)\] Loaded save data from (?P<f>\S+)'),
    ('saving', r'^(?:\[(?P<m>[^\]]+)\] )?Sav(?:ed|ing) (?:save data|game)'),
    ('fmu', r'^(?P<p>.+?) is outdated\. You are using (?P<a>\S+) and the latest available version is (?P<b>\S+)'),
    ('heartbeat', r'^Heartbeat CSV, time s,(?P<t>[\d.]+), GC\.GetTotalMemory MB,(?P<m>[\d.]+)'),
]
SPECIAL = [(sid, re.compile(rx)) for sid, rx in SPECIAL]

# BepInEx sources that are not a mod: the mod behind their lines is found another way
GENERIC = {'unity log', 'bepinex', 'harmonyx', 'console', 'preloader', 'splash', 'unity audio patcher', 'game info',
           'timestamp', 'file tree', 'nautilus', 'configuration manager', 'bepinex tweaks', 'findmyupdates'}
# sources whose Info lines are a wall of text: counted, not shown
NOISY_SOURCES = {'file tree'}


def _quoted(m, l):
    return m.group(1)


RULES = [
    # ---------------------------------------------------------------- loader and libraries
    Rule('bep.missingdep', r'^Could not load \[(.+?)\] because it has missing dependencies: (.+)$', 'error', 'loader',
         '{0} did not load: missing {1}', 'BepInEx skipped the plugin because a mod it needs is not installed (or failed).',
         'Install and enable the missing mod in Vortex, or disable {0}.', mod=0),
    Rule('bep.incompat', r'^Could not load \[(.+?)\] because it is incompatible with: (.+)$', 'error', 'loader',
         '{0} did not load: incompatible with {1}', 'Its author marks it as incompatible with another installed mod.',
         'Keep one of the two in Vortex.', mod=0),
    Rule('bep.newer', r'^Skipping \[(.+?)\] because a newer version exists \((.+?)\)', 'warn', 'loader',
         '{0} is installed twice; BepInEx loads the newer {1}', 'Two copies of the same plugin are deployed.',
         'Disable the older version in Vortex and deploy.', mod=0),
    Rule('bep.loaderr', r'^Error loading \[(.+?)\]\s*:?\s*(.*)$', 'error', 'loader', '{0} failed to load: {1}',
         'BepInEx could not start the plugin.', 'Look for an update for the current game, or disable it.', mod=0),
    Rule('bep.wrongver', r'^Plugin \[(.+?)\] targets a wrong version of BepInEx', 'warn', 'loader',
         '{0} was built for another BepInEx version', 'It may work; it may not.', mod=0),
    # ---------------------------------------------------------------- Nautilus registrations
    Rule('n.enumdup', r'^(.+?) already exists in TEnum!', 'warn', 'nautilus', 'Two mods register the same item name: {0}',
         'Nautilus keeps the first one; the second mod\'s item with that name is missing or merged.',
         'Usually harmless. If an item is missing, the mod loading at that moment (x) is the second one.'),
    Rule('n.techdata', r"^CustomTechData already exists for '(.+?)'", 'warn', 'nautilus', 'Recipe of {0} overwritten by a later mod',
         'Two mods set the recipe of the same item; the one that loads later wins.', 'Harmless unless you want the other recipe.'),
    Rule('n.overwrite', r"^(\w+) already exists for '(.+?)'", 'warn', 'nautilus', '{0} of {1} overwritten by a later mod',
         'Two mods register the same entry; the later one wins.', 'Usually harmless.', collapse=True),
    Rule('n.spawn', r'^Failed to get prefab name for (.+?); process for Coordinated Spawn canceled', 'warn', 'world',
         'World structure prop not found: {0}',
         'A world-structure file (Epic Structure Loader) places a prop from a mod that is not installed, so that piece of '
         'the structure is missing in the world.', 'W lists the structure files and how much of each is missing.',
         collapse='World structure props that did not load'),
    Rule('n.spawndup', r'^SpawnInfo .* already registered', 'noise', 'noise', 'Coordinated spawn registered twice (Nautilus)'),
    Rule('n.combo', r'^Failed to add (\S+) to (.+?) as it is not a registered combination', 'warn', 'nautilus',
         '{0} could not go into the {1} crafting tab', 'The tab it names does not exist (a mod for another game version, '
         'or a typo in a custom-items file).', 'The item still exists; craft it from another tab or the console.'),
    Rule('n.nolocal', r"^Directory '(.+?)' does not exist\. Skipping localization", 'noise', 'noise', 'No translations folder'),
    Rule('n.quickslot', r'^Registering EquipmentGadget for TechType .* QuickSlotType\.None', 'noise', 'noise',
         'Equipment without a quick-slot type (cosmetic)'),
    # ---------------------------------------------------------------- the game
    # the game logs this for every folder in SavedGames (even 'options'), also when the save then loads fine
    Rule('g.noslot', r'^RegisterSaveGame: load operation for (\S+) was not successful', 'noise', 'noise',
         'Save slot registration (routine)'),
    Rule('g.avsslot', r'No valid JSON data found in files for \w+ in slot', 'noise', 'noise', 'Archon: slot without its data (routine)'),
    Rule('g.nolwe', r'^No LargeWorldEntity found on (\S+?);', 'warn', 'kb', 'Mod prefab without LargeWorldEntity: {0}',
         'A mod\'s prefab lacks the component the world streamer needs; that object may not save or may pop in and out.',
         'Harmless unless an item vanishes after reloading.', collapse='Mod prefabs without LargeWorldEntity'),
    Rule('n.tab', r'^Cannot add tab: (\S+) to (\S+) at (\S+) as the parent node could not be found', 'warn', 'nautilus',
         'Crafting tab {0} could not be added to {1}', 'A mod adds a sub-tab under a tab that another mod (or an older '
         'version of itself) was meant to create.', 'Items in that tab are missing from the fabricator.',
         collapse='Crafting tabs that could not be added'),
    Rule('n.node', r'^Cannot add Crafting node: (\S+) to (\S+) at (.+?) as the parent node could not be found', 'warn', 'nautilus',
         '{0} could not go into {1} > {2}', 'The tab it is meant for does not exist (the mod that makes it is off, or renamed it).',
         'That item cannot be crafted there; check that the mod which adds the tab is on.',
         collapse='Crafting entries whose tab is missing'),
    Rule('n.dupnode', r"^Prevented attempt to add node with duplicate id '(.+?)'", 'warn', 'nautilus',
         'Two mods add crafting entry {0}', 'The second one is dropped.', 'Harmless unless that item is missing.',
         collapse='Crafting entries added twice'),
    Rule('g.idclash', r"^Overwriting id '(\S+)' \(old class '(\S+)', new class '(\S+)'", 'warn', 'kb',
         'Two objects share id {0}', 'A world object (often from a structure file) reuses an id; the game keeps the newer one.',
         'Harmless unless something goes missing in the world.', collapse='World objects with clashing ids'),
    Rule('g.deco', r"^Failed to find GameObject with name '(.+?)' for Deco '(.+?)'", 'warn', 'kb', 'Decoration {1} has no model {0}',
         'A decorations mod looks for a game model that is not in this game version.', 'That one decoration is missing.',
         collapse='Decorations without their model'),
    Rule('g.bepupdate', r'There is a BepInEx Pack update available', 'info', 'kb', 'Archon says a BepInEx Pack update is out',
         'Archon compares the installed Tobey\'s BepInEx Pack with the latest.', 'Update it in Vortex when convenient.'),
    Rule('g.equipdup', r"^uGUI_EquipmentSlot with duplicate '(.+?)' identifier found", 'warn', 'kb',
         'Two mods add the same equipment slot: {0}', 'Seen with Prototype Sub and the bag mods. One of the two slots is '
         'ignored.', 'Harmless unless a slot is missing in the PDA.', collapse='Equipment slots added twice'),
    Rule('g.splash', r'Stopped receiving log messages from the game, assuming preloader/chainloader has crashed', 'info', 'kb',
         'The BepInEx splash screen gave up waiting', 'It only means a plugin took a long time to start (big asset bundles); '
         'the game carries on.', ''),
    Rule('g.vfbuild', r'^Do not use BuildingTweaks to build things inside/on (.+?) submarines', 'info', 'kb',
         '{0}: do not use Building Tweaks inside its subs', 'Buildables placed with some Building Tweaks options do not '
         'anchor to these subs.', 'Build inside modded subs without Building Tweaks.'),
    Rule('g.missingscript', r'The referenced script .* on this Behaviour is missing', 'warn', 'kb',
         'An object refers to code that is not loaded', 'A mod that failed to start (or was removed) left objects behind.',
         'x shows which mods failed to start.', collapse='Objects whose script is missing'),
    # ---------------------------------------------------------------- routine noise
    Rule('noise.cell', r'^Resetting cell with \d+ waiters', 'noise', 'noise', 'World cells reset (quitting)'),
    Rule('noise.streamer', r'^Streamer not ready for', 'noise', 'noise', 'Streamer not ready (loading)'),
    Rule('noise.lod', r'^SetLODs: Attempting to force a LOD', 'noise', 'noise', 'LOD on a disabled group'),
    Rule('noise.box', r'^BoxColliders does not support negative scale', 'noise', 'noise', 'Negative collider scale'),
    Rule('noise.kin', r'^Kinematic body only supports', 'noise', 'noise', 'Kinematic collision mode'),
    Rule('noise.ui', r'^Missing platform services, returning default UI scale', 'noise', 'noise', 'UI scale default'),
    Rule('noise.sentry', r'^error sending request to sentry', 'noise', 'noise', 'Crash reporter offline'),
    Rule('noise.ddol', r'^DontDestroyOnLoad only works for root', 'noise', 'noise', 'DontDestroyOnLoad on a child'),
    Rule('noise.inactive', r"^Coroutine couldn't be started because the the game object '.+' is inactive", 'noise', 'noise',
         'Coroutine on an inactive object (quitting)'),
    Rule('noise.destroyed', r'^GameObjects can not be made active when they are being destroyed', 'noise', 'noise',
         'Activating a destroyed object (quitting)'),
    Rule('noise.unreg', r"^Unregistering id '.+' .* failed because", 'noise', 'noise', 'Unregistering an object (quitting)'),
    Rule('noise.audio', r'^Data longer than the AudioClip', 'noise', 'noise', 'Audio clip longer than its buffer'),
    Rule('noise.ts', r'^(Failed to get remote timestamp|Could not resolve host|A connection attempt failed|One or more errors occurred)',
         'noise', 'noise', 'Timestamp plugin offline'),
    Rule('noise.purge', r'Content mismatch\. Not purging', 'noise', 'noise', 'Vehicle Framework recipe file kept'),
    Rule('noise.accesstools', r'^AccessTools\.GetTypesFromAssembly: assembly (\S+), ', 'warn', 'loader',
         'Harmony could not read the types of {0}', 'That DLL refers to code that is not there (the error when it started '
         'names it).', 'See the error from that mod when it loaded.', mod=lambda m, l: m.group(1).rstrip(',')),
    Rule('noise.scheduler', r'^UpdateScheduler does not exist in the scene', 'noise', 'noise', 'UpdateScheduler not there yet'),
    Rule('noise.banner', r'_{6,}\s', 'noise', 'noise', 'AlHazrad mods: start-up banner'),
    Rule('noise.vfreg', r'(No ModVehicle\.\w+ were provided|A null ModVehicle\.\w+ was passed)', 'noise', 'noise',
         'Vehicle Framework registration notes'),
    Rule('noise.prefabcache', r"^Adding prefab '.+?' to cache while it is active", 'noise', 'noise', 'Prefab cached while active'),
    Rule('noise.waiter', r'^Skipping destroyed waiter', 'noise', 'noise', 'World cell waiter skipped (saving)'),
    Rule('noise.stray', r'^Registering stray entity', 'noise', 'noise', 'Stray entity registered'),
    Rule('noise.fallback', r'^Fallback handler could not load library', 'noise', 'noise', 'Mono fallback handler (normal)'),
]

# the error kinds the analyzer raises itself (one entry assembled from a header and its stack trace)
INTERNAL = {
    'oldapi': Rule('sn.oldapi', r'^(.+)$', 'error', 'mod', '{0}',
                   'The mod calls code that is not in the game or the library it was built against: it was built for an '
                   'older version (the 2025 game patch, a Nautilus update, or a library mod update).',
                   'Look for an update; until then disable it in Vortex. The pre-flight (k) finds every DLL like this.'),
    'nostart': Rule('sn.nostart', r'^(.+)$', 'error', 'mod', '{0}',
                    'The plugin threw while it started, so its items, patches or settings are not there.',
                    'Disable it in Vortex if it has no update; the other mods are not affected unless they need it.'),
    'harmony': Rule('sn.harmony', r'^(.+)$', 'error', 'mod', 'Harmony patch failed: {0}',
                    'The mod could not patch the game method it expected (the game changed, or two mods patch it).',
                    'That one feature of the mod does not work.'),
    'coroutine': Rule('sn.coroutine', r'^(.+)$', 'error', 'mod', '{0}',
                      'A loading routine of this mod stopped half way. Mods that wait for it can hang the load.',
                      'If the load hangs right after this mod\'s step, this is the cause: roll back the library it names, '
                      'or disable the mod.'),
    'exception': Rule('sn.exception', r'^(.+)$', 'error', 'mod', '{0}', 'An exception during play.',
                      'If it repeats a lot the game stutters; the mod named is the suspect.'),
    'stall': Rule('sn.stall', r'^(.+)$', 'warn', 'kb', '{0}'),
    'outdated': Rule('sn.outdated', r'^(.+)$', 'info', 'kb', '{0}', 'Find My Updates compared the plugin with its Nexus page.',
                     'Update it in Vortex.', collapse='Plugins with a newer version on Nexus'),
}
OTHER = {
    'error': Rule('sn.error', r'^(.{1,200})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('sn.warn', r'^(.{1,200})', 'warn', 'other', '{0}', source='internal'),
}
