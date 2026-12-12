"""What skse64.log, EngineFixes.log and a Crash Logger report mean (Skyrim SE 1.6.1170, LoreRim 5.0.x).

Crash readings come from the developer's own three crash logs (2026-07-11, 08-15, 10-16) plus well-known Crash Logger
signatures. They are hints: Crash Logger names the code that crashed, not always the mod that caused it."""
from loveless_console.core.rules import builder

RULES, rule = builder()

# ---------------------------------------------------------------- crash (assembled by the analyzer from the report)
rule('crash.scn', r'ShadowSceneNode', 'fatal', 'crash', 'Crash in ShadowSceneNode (lights/shadows on cell load)',
     explain='One of the most common Skyrim crashes: a light or shadow node is torn down while a cell loads or unloads.',
     fix='Shadow Scene Node Crash Fix (Nexus 193863) targets exactly this; the LoreRim author says it is safe to add. '
         'Installed 2026-12-01 as [NoDelete] Shadow Scene Node Crash Fix; make sure it is ticked.', source='crash')
rule('crash.magic_apply', r'MagicCaster::PostCreationCallback|MagicTarget::.*AddTarget|PeakValueModifierEffect', 'fatal', 'crash',
     'Crash while a spell effect was applied',
     explain='A magic effect was being added to an actor (often an ability a survival/needs mod adds every few seconds). '
             'The DLL or plugin listed under "mod" put it there.',
     fix='If it repeats with the same effect, check that mod\'s settings (e.g. needs/thirst stages) and its LoreRim patch. '
         'Do not remove survival mods mid-save.', source='crash')
rule('crash.trap', r'TrapTargetEntry|TrapEntry|TESTrapListener', 'fatal', 'crash', 'Crash in trap physics (Havok)',
     explain='A trap hit an object that was already unloaded. Vanilla engine bug; it happens near swinging/spike traps, '
             'usually when a lot is going on in combat.',
     fix='Load the last save; it rarely repeats at the same spot. Nothing to change in the mod list.', source='crash')
rule('crash.stats_av', r'StatsMenu|ActorValueOwner::GetActorValue', 'fatal', 'crash', 'Crash reading an actor value (skills/perk menu)',
     explain='The skills menu asked for an actor value that does not exist. Custom skill/perk-tree mods cause this when a '
             'skill list does not match the save.',
     fix='Re-open the menu after a save/reload; if it repeats, check custom skill mods (Experience, perk trees) for an update.',
     source='crash')
rule('crash.null_call', r'Tried to execute memory at 0x0+\b|RIP = 0x0', 'fatal', 'crash', 'Crash: null function pointer called',
     explain='Code jumped to address 0, usually a hook in an SKSE plugin calling something that was already gone.',
     fix='Look at the first DLL in the call stack (shown as the mod).', source='crash')
rule('crash.generic', r'Unhandled exception', 'fatal', 'crash', 'Crash: {0}', source='crash')

# ---------------------------------------------------------------- skse64.log
rule('skse.msdia', r'plugin msdia140\.dll', 'noise', 'skse', source='skse')
rule('skse.noversion', r'plugin (\S+\.dll) \(00000000\s+00000000\) no version data', 'warn', 'skse',
     'SKSE plugin skipped: {0} (no version data)',
     explain='Built for Skyrim 1.5.97 (old SKSE plugin format); SKSE for 1.6 skips it, so it does nothing.',
     fix='Find an AE / NG build of the mod or untick it.', mod=0, source='skse')
rule('skse.incompatible', r'(\S+\.dll).*(disabled|incompatible|couldn\'t load|could not load|failed)', 'error', 'skse',
     'SKSE plugin did not load: {0}', explain='{1}', fix='Update the mod for this game version, or untick it.', mod=0, source='skse')
rule('skse.loaded', r'loaded correctly', 'noise', 'skse', source='skse')

# ---------------------------------------------------------------- EngineFixes.log
rule('ef.dds', r'texture load failed due to invalid DDS file - file path (\S+)', 'warn', 'textures', 'Invalid DDS texture',
     explain='Engine Fixes stopped a texture that would have crashed the renderer. Lines written in the same second as a crash '
             'are a side effect of the shutdown, not the cause.',
     fix='Check the file in a DDS viewer; MO2 > Data tab shows which mod provides it.', collapse='Invalid DDS textures',
     source='enginefixes')
