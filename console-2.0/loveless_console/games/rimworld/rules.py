r"""RimWorld knowledge base (Player.log).

Player.log is Unity's log: one header line per entry, often followed by detail lines (a stack trace, the file it was
loading, the folders it used). The analyzer joins them into one entry and matches the header.

Ported from RimWorld Console 1.0, where each item was checked against real Player.log files of a 1,535-mod install
(RimWorld 1.6, RimSort, Prepatcher). SPECIAL lines are handled by the analyzer (phases, the Prepatcher abort, mods that
failed to start...). cat 'kb' = a known issue: explained the first time, then counted. cat 'noise' = routine, counted.
"""
import re

from loveless_console.core.rules import Rule

SPECIAL = [
    ('prepatch_fatal', r'^Prepatcher Error: Fatal error while reloading'),
    ('prepatch_start', r'^Prepatcher: Starting\.\.\. \(vanilla load took (?P<s>[\d.]+)s\)'),
    ('prepatch_proc', r'^Prepatcher: Game processing took (?P<ms>[\d.]+)ms'),
    ('version', r'^RimWorld (?P<v>\d+\.\d+\.\d+ rev\d+)'),
    ('engine', r'^Initialize engine version: (?P<v>.+)$'),
    ('gfx', r'^(?P<api>Direct3D|OpenGL|Vulkan|Metal):\s*$'),      # its indented lines name the GPU, VRAM and driver
    ('args', r'^Command line arguments:\s*(?P<v>.*)$'),
    ('memstats', r'^Memory Statistics:'),
    ('unitycrash', r'^(Crash!!!|=+ OUTPUTTING STACK TRACE =+|Received signal SIG\w+)'),
    ('nocontent', r'^Mod (?P<m>.+) did not load any content'),
    ('audio', r'^Exception loading UnityEngine\.AudioClip from file'),
    ('instantiate', r'^Error while instantiating a mod of type (?P<c>[\w.]+)'),
    ('xmltype', r'^Could not find a type named (?P<c>[\w.]+)'),
    ('patchfail', r'^\[(?P<m>.+?)\] Patch operation .+ failed'),
    ('dupid', r'^Tried loading mod with the same packageId multiple times: (?P<p>\S+?)\.? Ignoring'),
    ('missingmeth', r'(MissingMethodException|MissingFieldException|TypeLoadException|ReflectionTypeLoadException)'),
    ('harmony', r'(HarmonyException|Patching exception in method|Exception from user .+ while patching)'),
    ('tick', r'^(Exception ticking|Exception in .+Tick|Root level exception in (OnGUI|Update))'),
    ('savefail', r'(Exception while saving|Could not save|Error while saving)'),
]
SPECIAL = [(sid, re.compile(rx, re.I)) for sid, rx in SPECIAL]
# lifecycle lines are matched before the knowledge base; the error kinds after it (a known issue wins over a generic kind)
LATE = ('instantiate', 'xmltype', 'patchfail', 'missingmeth', 'harmony', 'tick', 'savefail')

RULES = [
    # RimWorld 1.7 (Waylith) additions, from the first 1.7 launches on 2026-12-03
    Rule('fieldinj', r'^Field injection: skipped ', 'warn', 'kb', 'Field injection skipped (a mod field the game could not set)',
         'Waylith reports a mod field it could not inject; the mod usually still runs. Many at once with "0Harmony, Version=2" '
         'means an old Harmony loaded first.', collapse=True),
    Rule('modlistcfg', r'^\[ModlistConfigurator\] \[[^\]]+ (3WAY|APPLY)\]', 'noise', 'noise', 'Auto Mod Config applying the pack settings'),
    Rule('staticctor', r'^Type \S+ probably needs a StaticConstructorOnStartup attribute', 'noise', 'noise',
         'StaticConstructorOnStartup hint (mod code style)'),
    Rule('keybind', r'^Key binding conflict:', 'noise', 'noise', 'Key binding conflict between two mods'),
    Rule('xmlextdetail', r'^(\[[^\]]+\] )?[\w.]*PatchOperation\w*\(.*\): Failed to find a node', 'noise', 'noise',
         'XML patch failed: XML Extensions detail (the same failure is counted under XML patch failed)'),
    Rule('munitions_dup', r'^Adding duplicate PipeSystem\.ProcessDef name: SEX_MakeInFactory_', 'warn', 'kb',
         'Munitions Industries factory processes added twice',
         "Munitions Industries for VFE - Factory re-adds its factory processes each time Nuff's CE auto-patcher re-runs "
         '(422 per run on 1.6 and 1.7). Harmless.', collapse=True),
    Rule('vaccine_factory', r'^\[Medical Expansion - Vaccines\] Could not add VFE Factory process', 'warn', 'kb',
         'Medical Expansion - Vaccines: VFE factory recipes not added',
         'Its factory versions of the vaccine recipes use an ingredient filter VFE Factory does not support (neutroamine) on '
         'RimWorld 1.7 (2026-12-03). The normal vaccine recipes still work.', 'Wait for a mod update.', collapse=True),
    Rule('defof_missing', r'^Failed to find [\w.]+ named \S+\. There are \d+ defs', 'warn', 'kb', 'DefOf points at a def that is not loaded',
         "A mod's code expects a def another mod (or another version of it) defines; on 2026-12-03 ReGrowth 2 wanted RG_HotSpring "
         'from ReGrowth: Boiling.', collapse=True),
    Rule('matnull', r'^(Material .+ has no texture|Tried to create a material from a null texture|Could not get material|MatFrom with null sourceTex)', 'warn', 'kb',
         'Material without a texture', 'Follows a missing-texture error just before it (a pink square). Cosmetic.', collapse=True),
    Rule('depurl', r'dependency \(.+\) needs to have <downloadUrl> and/or <steamWorkshopUrl> specified', 'noise', 'noise',
         'Mod metadata: a dependency without a Workshop link (harmless; the dependency is installed)'),
    Rule('fallback', r'^Fallback handler could not load library', 'noise', 'noise', 'Mono fallback handler (normal)'),
    Rule('amc_old', r'Error while instantiating a mod of type ModlistConfigurator', 'error', 'kb', 'The OLD Auto Mod Config is loaded',
         "Garethp's original Auto Mod Config (Workshop 3009304695) is broken on RimWorld 1.6.4871: its settings code calls a "
         'game method that no longer exists.', 'Use Auto Mod Config (Continued), Workshop 3586136174, and check RimSort for a '
         'second copy of the old one.', mod=lambda m, l: 'Auto Mod Config (old)'),
    Rule('emptycoll', r'^Getting random element from empty collection', 'warn', 'kb', 'A mod picked a random item from an empty list',
         'Seen on 2026-11-17 together with Music Manager having no playable song.', 'Look at the error right after it.', collapse=True),
    Rule('defof', r'^Tried to use an uninitialized DefOf', 'warn', 'kb', 'Uninitialized DefOf',
         'Seen when a load is cut short (for example Prepatcher aborted). After a full load it points at a mod using a DefOf too early.', collapse=True),
    Rule('nolang', r'^No active language!', 'warn', 'kb', 'No active language', 'Follows an aborted load; harmless by itself.', collapse=True),
    Rule('texture', r'^(Failed to find any textures at|Could not load Texture2D at|Texture .+ is not readable)', 'warn', 'kb',
         'Missing or unreadable texture', 'Cosmetic: a mod points at a texture that is not there (a pink square in game).',
         'If it started after a texture conversion, run RimSort\'s texture optimizer again.', collapse='Missing or unreadable textures'),
    Rule('crossref', r'^Could not resolve cross-reference', 'warn', 'kb', 'XML cross-reference to a def that does not exist',
         'Usually a patch for a mod that is not active, or a removed def.', 'Harmless unless an item or recipe is missing in game.',
         collapse='XML cross-references to missing defs'),
    Rule('configerr', r'^Config error in (\S+)', 'warn', 'kb', 'Def config error in {0}', 'A def has a bad field. Usually cosmetic; the def still loads.'),
    Rule('xmlerror', r'^XML error:', 'warn', 'kb', 'XML error in a mod',
         'A field the game no longer knows (often a 1.5 field in a 1.6 def). Usually harmless.', collapse='XML errors in mods'),
    Rule('duplicate', r'^(Found duplicate|Duplicate) .+ (def|key|defName)', 'warn', 'kb', 'Two mods define the same def',
         'The later one in the load order wins.', collapse='Duplicate defs'),
    Rule('loadfail', r'(Exception loading list element|Could not load reference|Exception while loading game)', 'warn', 'kb',
         'Save load warning', "Usually a removed mod's item in the save; the game drops it. Expected after mods are switched off.", collapse=True),
]

HARMONY_OLD_RULE = Rule('rw.harmony_old', r'^(.*)$', 'error', 'kb', 'An old 0Harmony {0} loaded before the Harmony mod',
                        'The first 0Harmony.dll loaded wins for the whole game. A mod ordered before Harmony shipped an older copy, '
                        'so Harmony itself and the mods built for the new Harmony fail (on 2026-12-03 it was the Prepatcher mod, '
                        'which RimWorld 1.7 has built in).', 'Run the pre-flight (k): it names the mod under "old Harmony loads '
                        'first". Switch it off (or move it below Harmony) and launch again.', source='internal', collapse=True)
_I = lambda id, level, title, explain='', fix='', cat='kb': Rule(id, r'^(.+)$', level, cat, title, explain, fix, source='internal')
INTERNAL = {
    'prepatch': Rule('rw.prepatcher', r'^(.*)$', 'fatal', 'kb', 'Prepatcher aborted on {0}: the game closes during loading',
                     'Prepatcher reloads the game with patched assemblies; a mod DLL it cannot load makes it give up, and the game '
                     'closes. Seen with mods built for .NET 5+ (RimWorld 1.6 runs .NET Framework 4.7.2): Polyamory Trait '
                     '(2026-10-16), Animal Biosculpter and Progression: Verticality (2026-11-17).',
                     'Switch that mod OFF in RimSort and launch again; k finds the others before you launch.', source='internal'),
    'engine': _I('rw.engine', 'fatal', 'Unity engine crash: {0}', 'The game engine itself crashed.',
                 'The crash folder has error.log and a dump; the last errors before it name the code that was running.'),
    'audio': Rule('rw.audio', r'^(.+)$', 'warn', 'kb', 'Sound files the game cannot read: {0}',
                  "Cosmetic: the mod's .wav files use a format Unity cannot load (Hamster did this on 2026-10-17).",
                  'Tell the mod author, or ignore it.', source='internal', collapse=True),
    'instantiate': _I('rw.start', 'error', "A mod's main class failed to start: {0}",
                      'Its settings / start-up code will not run. A MissingMethodException means it was built for another game version.',
                      "Check the mod's Workshop page for an update for this game version.", cat='mod'),
    'xmltype': _I('rw.xmltype', 'error', 'XML refers to a C# class that is not loaded: {0}',
                  "The mod's DLL did not load (look for an error just before) or the XML is for another version.", cat='mod'),
    'patchfail': Rule('rw.patch', r'^(.+)$', 'warn', 'kb', 'XML patch failed: {0}', 'A patch for a mod or def that is not there. Usually harmless.',
                      source='internal', collapse=True),
    'dupid': _I('rw.dupid', 'warn', 'The same mod is installed twice: {0}',
                'Two folders have one packageId (Combat Extended had this on 2026-10-16). RimWorld uses one of them.',
                'Unsubscribe the other copy; the folders are listed with it.'),
    'missingmeth': _I('rw.version', 'error', 'Mod built for another game version: {0}',
                      'A type, method or field it uses is not in this game version.',
                      "Check the mod's Workshop page; switch it off if it repeats.", cat='mod'),
    'harmony': _I('rw.harmony', 'error', 'Harmony patch failed: {0}', 'A mod could not patch the game code it expected.',
                  'Usually a mod for another game version, or two mods patching the same method.', cat='mod'),
    'tick': _I('rw.tick', 'error', 'Exception during play: {0}', 'Something threw while the game ran (a tick, the UI).',
               'If it repeats every tick the game slows down; the mod named is the suspect.', cat='mod'),
    'savefail': _I('rw.savefail', 'error', 'Saving failed: {0}', 'The save may be missing or cut off.',
                   "Your last good save is in the console's save-backups folder (o opens the data folder).", cat='mod'),
    'save_small': _I('rw.save_small', 'error', 'Save looks truncated: {0}', 'A RimWorld save is at least several kilobytes.',
                     'Do not load it; use an earlier copy from save-backups (o).'),
    'stall': _I('rw.stall', 'info', '{0}', cat='kb'),
    'harmony_old': HARMONY_OLD_RULE,
}
OTHER = {
    'error': Rule('rw.error', r'^(.{1,200})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('rw.warn', r'^(.{1,200})', 'warn', 'other', '{0}', source='internal'),
}
