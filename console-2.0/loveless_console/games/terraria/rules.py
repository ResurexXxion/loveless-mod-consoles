r"""tModLoader knowledge base.

client.log entries look like  [12:34:56.789] [Main Thread/INFO] [Tag]: message  and are matched as "[Tag] message".
The tag is usually the mod that wrote the line.

SPECIAL: lifecycle lines the analyzer handles in code (phases, world generation, mod load timings...).
RULES:   known issues (explained once, then counted) and routine noise (counted, hidden), plus INTERNAL rules the analyzer
         raises itself for things it assembles (caught exceptions, world-gen failures, native crashes...).
KNOWN_EXC: known exception signatures, matched against the whole entry with its stack.
"""
import re

from loveless_console.core.rules import builder

SYS_TAGS = {'tML', 'Terraria', 'FNA', 'StatusText', 'TerrariaSteamClient', 'GEN'}
SYS_NS = {'System', 'Terraria', 'Microsoft', 'MonoMod', 'ReLogic', 'DMD', 'SyncProxy', 'Hook', 'Trampoline', 'Mono', 'log4net',
          'Newtonsoft', 'Steamworks', 'Internal', 'DynamicClass', 'Hjson', 'FNA', 'ILRuntime'}

_S = [
    ('start', r'^\[tML\] Starting tModLoader (?:client|server) (?P<v>\S+)'),
    ('os', r'^\[tML\] Running on (?P<v>.+)$'),
    ('cpu', r'^\[tML\] CPU: (?P<v>.+)$'),
    ('savedir', r'^\[tML\] Saves Are Located At: (?P<v>.+)$'),
    ('quota', r'^\[Terraria\] Steam Cloud Quota: (?P<v>.+)$'),
    ('adapter', r'^\[FNA\] D3D11 Adapter: (?P<v>.+)$'),
    ('maxres', r'^\[tML\] Maximum Resolution is (?P<v>.+)$'),
    ('finding', r'^\[tML\] Finding Mods\.\.\.'),
    ('recent3', r'^\[tML\] 3 most recently changed workshop mods: (?P<v>.+)$'),
    ('selected', r'^\[tML\] Selected (?P<m>\S+) (?P<v>\S+) for tML (?P<t>\S+) from (?P<f>\w+)'),
    ('sandbox', r'^\[tML\] Sandboxing: (?P<m>\S+)(?: \((?P<d>.*)\) v(?P<v>\S+))?'),
    ('dlstart', r'^\[tML\] Attempting Download Item: (?P<n>.+)$'),
    ('dldone', r'^\[tML\] Item Download Completed'),
    ('adding', r'^\[tML\] Adding Content: (?P<m>\S+)'),
    ('finalize', r'^\[tML\] (?:Finalizing|Configuring) Content: (?P<m>\S+)'),
    ('loaddone', r'^\[tML\] Mod Load Completed in (?P<ms>\d+)ms'),
    ('disabling', r'^\[tML\] Disabling Mod: (?P<m>\S+)'),
    ('ram', r'^\[tML\] tModLoader RAM usage has increased: (?P<gb>[\d.]+) GB'),
    ('gencreate', r'^\[tML\] Creating world - Seed: (?P<seed>-?\d+), Width: (?P<w>\d+), Height: (?P<h>\d+), Evil: (?P<e>-?\d+), IsExpert: (?P<x>\w+)'),
    ('genname', r'^\[Terraria\] Generating World: (?P<n>.+)$'),
    ('gendone', r'^\[tML\] Generation of (?P<w>\d+)x(?P<h>\d+) (?P<e>\S+) world with seed (?P<seed>-?\d+) completed in (?P<t>.+)$'),
    ('genfail', r'^\[tML\] A problem was encountered during world generation'),
    ('guardgen', r'^\[WorldGenGuard\] World gen finished: blocked (?P<b>\d+) out-of-world PlaceTile calls, cut (?P<c>\d+) TileFrame calls[^,.]*'
                 r'(?:, skipped (?P<s>\d+) repeated tile checks)?(?:.*Looping tiles: (?P<lt>.+?)\.$)?'),
    ('guardloop', r'^\[WorldGenGuard\] Stopped a framing loop: (?P<t>\S+) at \((?P<x>\d+), (?P<y>\d+)\)'),
    ('guardchk', r'^\[WorldGenGuard\] Guarding mod tile checks'),
    ('awgabort', r'^\[AdvancedWorldGen\] Worldgen aborted'),
    ('awgabend', r'^\[AdvancedWorldGen\] End of abortion'),
    ('guardhook', r'^\[WorldGenGuard\] Guarding IsTileValidForEntity on (?P<n>\d+)'),
    ('guarddrop', r'^\[WorldGenGuard\] Dropped broken tile entity (?P<t>\S+) at \((?P<x>\d+), (?P<y>\d+)\)'),
    ('qwerty', r'^\[QwertyChecklistBridge\] Registered (?P<n>\d+) Qwerty entries with Boss Checklist \((?P<s>\d+) skipped\)'),
    ('saving', r'^\[StatusText\] Saving world data'),
    ('loadworld', r'^\[Terraria\] Loading World: (?P<n>.+?), IsCloud=(?P<c>\w+)'),
    ('enter', r'^\[Terraria\] Entering world with player: (?P<p>.+?), IsCloud=(?P<c>\w+)'),
    ('menuind', r'^\[BossChecklist\] Log\.Indicator\.ProgressionMode'),
    ('shutdown', r'^\[TerrariaSteamClient\] Send: shutdown'),
    ('engine', r'(?i)^\[tML\] (Main engine crash|.*unhandled exception)'),
    ('engine2', r'^\[Terraria\] (?P<x>System\.[\w.]+Exception: .*)$'),
    ('silent', r'^\[tML\] Silently Caught Exception:'),
    ('leak', r'^\[tML\] (?P<m>\S+) (AssemblyLoadContext|mod class) still using memory'),
]
SPECIAL = [(i, re.compile(rx)) for i, rx in _S]

RULES, rule = builder()
NEVER = r'(?!x)x'


def known(id, rx, title, note=''):
    rule(id, rx, 'info', 'known', title, explain=note, collapse=True, flags=0, mod=_tag)


def noise(id, rx, title):
    rule(id, rx, 'debug', 'noise', title, collapse=True, flags=0)


def _tag(m, line):
    t = re.match(r'^\[([^\]]+)\]', line)
    return t.group(1) if t and t.group(1) not in SYS_TAGS else None


# ---- known issues: harmless or handled, explained once, then counted (n = tally)
known('k_compat', r'^\[CompatChecker\]', 'CompatChecker: its web service is gone (HTTP 404)', 'It no longer does anything; you can disable it.')
known('k_qwerty', r"^\[BossChecklist\] (Call Error: Unknown Message: (AddBoss|AddEvent|AddToBossLoot)|The '(AddBoss|AddEvent|AddToBossLoot)' call is an old call)",
      'QwertyMod uses Boss Checklist 1.x calls', "Harmless: Qwerty's bosses are just missing from Boss Checklist unless a bridge mod re-registers them.")
known('k_bcname', r'^\[BossChecklist\] Call Error', 'Boss Checklist rejected a call (a boss name with spaces, e.g. AFKPETS)',
      'Harmless: that boss is just missing from the checklist.')
known('k_spear', r'^\[ThoriumMod\] CALL ERROR: A method with the name "AddSpearItemID"', 'AFKPETS calls a Thorium spear method that no longer exists',
      'Harmless. Current Thorium has no spear call at all.')
known('k_flail', r'^\[ThoriumMod\] CALL ERROR: The ID \d+: "Depth_Charge_P" already exists', 'Origins registers one flail twice with Thorium', 'Harmless.')
noise('k_thorok', r'^\[ThoriumMod\] CALL SUCCESS', 'Thorium cross-mod call succeeded (Thorium logs it at ERROR level)')
known('k_census', r'^\[Census\] Census Call Error', 'Old Census call signature (AFKPETS, LuiAFK Reborn, ThrowingClass...)',
      'Harmless: those town NPCs show no spawn condition in Census.')
known('k_altlib', r'^\[AltLibrary\] Could not find LogAndChatAndConsoleInfoMessage', 'AltLibrary misses one world-gen IL patch', 'Worlds still generate.')
known('k_shop', r'^\[Origins\] could not find ShopHelper\._currentNPCBeingTalkedTo', 'Origins misses one shop reflection target', 'No effect seen.')
known('k_caldr', r'^\[CalamityMod\] SetDamageReductionSpecific is an invalid method name', 'Calamity rejects an old call (CalValEX)', 'Harmless.')
known('k_calval', r'^\[CalValEX\] .* not found', 'CalValEX cannot find Calamity items', 'Goes away when Calamity is enabled.')
known('k_msps', r'^\[MagicStorage\] Unable to fully patch', 'Magic Storage misses one cosmetic IL patch', 'Only the hold position of one item.')
known('k_seed', r"^\[SpiritReforged\] IL edit 'Custom World Seeds' failed", 'Spirit Reforged world-seed hook fell back to its failsafe',
      'Only matters for special seeds.')
known('k_banner', r'^\[(BannerBonanza|Bismuth)\] .*(multiple|[Bb]anner)', 'Duplicate banner registrations', 'Cosmetic.')
known('k_fnakey', r'^\[FNA\] KEY/SCANCODE MISSING', 'A media key has no XNA mapping', 'Harmless.')
known('k_vqolkey', r'^\[VanillaQoL\] Overriding localization key', 'Vanilla+ QoL overrides a few text keys', 'Harmless.')
known('k_calcd', r'^\[CalamityMod\] This mod call is deprecated', 'A mod uses a deprecated Calamity call', 'Harmless; Calamity handles it itself.')
known('k_bisban', r'^\[tML\] Bismuth: \w+\. You have set ModNPC\.Banner', 'Bismuth: two enemies have half-set banners', 'Cosmetic.')
known('k_brine', r'^\[Origins\] No brine pool surface connection generated', 'Origins: brine pool had no surface connection to make',
      'Harmless world-gen note.')
known('k_vqol', r'^\[VanillaQoL\] .*(disabled because|is loaded)', 'Vanilla+ QoL turned one feature off for compatibility', 'Intended.')
known('k_thumb', r'^\[FNA\] (Texture2D creation failed|Image loading failed: unknown image type)', 'A mod-browser preview image could not be decoded',
      'Harmless: one Workshop thumbnail in an odd format.')
known('k_rfsync', r'^\[RecipeFavoritesSync\] (Could not find|Automatic Recipe Browser page redirection unavailable)',
      'Fully Connected could not hook part of Magic Storage / Recipe Browser',
      'That one feature is off; the rest works. Usually Magic Storage or Recipe Browser updated: check for a Fully Connected update.')

# ---- routine noise: counted, never shown (v / raw shows the lines)
noise('skipped', r'^\[tML\] Skipped \S+ \S+ for tML', 'Older Workshop builds skipped')
noise('dlqueue', r'^\[tML\] (Queuing download with Steam|Download \d+% Complete|Steam Download Callback)', 'Mod browser download progress')
noise('n_web', r'^\[tML\] Web Request: ', 'Mod browser thumbnails')
noise('n_icon', r'icon_small\.png', 'Mods without a small icon')
noise('n_asset', r'spent \d+ms blocking on asset loading', 'Asset loading stalls at load time')
noise('n_reffld', r'has reference fields .* that may not be safe to share between clones', 'tML clone-safety notices')
noise('n_hook', r'^\[tML\] (IL)?Hook \S+ (added|removed) by', 'Hook registrations')
noise('n_detour', r'^\[tML\] (Detour|NativeDetour|Native Resolve|\tdelegating)', 'Detour/native resolve')
noise('n_origins', r'^\[Origins\] (using chest cache|adding \d|Saving .* to world|Added netQuest|SyncedAction|Loading reflections|Paintings:|'
                   r'BrineGen|FiberglassGen|Fiberglass Undergrowth)', 'Origins routine')
noise('n_particle', r'^\[ParticleLibrary\]', 'ParticleLibrary routine')
noise('n_gensokyo', r'^\[Gensokyo\] Generated bamboo grove', 'Gensokyo bamboo grove')
noise('n_ambapi', r"^\[TerrariaAmbienceAPI\] Mod 'TerrariaAmbience'", 'Terraria Ambience API registrations')
noise('n_pegasus', r'^\[PegasusLib\]', 'PegasusLib routine')
noise('n_fna', r'^\[FNA\] ', 'FNA routine')
noise('n_steam', r'^\[TerrariaSteamClient\] (Send|Recv): ', 'Steam client chatter')
noise('n_device', r'^\[Terraria\] (Device (Created|Reset)|Steam Cloud)', 'Graphics device')
noise('n_tmlinfo', r'^\[tML\] (Log date|FrameworkDescription|Executable|Working Directory|Attempt to Port|Display DPI|High DPI|Distribution Platform|'
                   r'Process\.Start|Steam beta|SteamBackend|Current \d+ Workshop|Terraria Steam Install|Language|SSDP|Assembly Resolve|'
                   r'Loading assembly|Saves paths had)', 'tML startup facts')
noise('n_awg', r'^\[AdvancedWorldGen\] (Overhauled|Options) : ', 'AdvancedWorldGen settings dump')
noise('n_act', r'^\[AssortedCrazyThings\] (Start generating|Generate room|Successfully generated|Finish generating)',
      'AssortedCrazyThings room generation')
noise('n_status', r'^\[StatusText\] ', 'Status text')
noise('n_dpi', r"^\[TheDepths\] (Didn.t find altlib|Found List inside)", 'The Depths routine')
noise('n_ignored', NEVER, 'Hidden by settings.json "ignore"')

# ---- raised by the analyzer itself (source 'internal': never matched against log lines).
# Each takes a text the analyzer builds; the regex groups fill the title.
SHARE = 'If it repeats, press S for a share bundle (name and paths removed) and ask for help with it.'


def internal(id, rx, level, cat, title, explain='', fix='', collapse=False):
    rule(id, rx, level, cat, title, explain=explain, fix=fix, source='internal', collapse=collapse, flags=re.S)


TAGMSG = r'^\[([^\]]*)\] (.*)$'
internal('tml.error', TAGMSG, 'error', 'error', '{1}', explain='Logged by {0}.')
internal('tml.warn', TAGMSG, 'warn', 'warn', '{1}', explain='Logged by {0}.')
CAUGHT = r'^(.*?)\|(.*?)\|(.*?)\|(.*)$'      # owner|type|frame|message
internal('caught', CAUGHT, 'warn', 'caught', 'Caught exception in {0}: {1}', explain='at {2}  "{3}"', collapse=True,
         fix='tModLoader caught this, so the game kept going. If something in that mod stops working, update or disable it.')
internal('caught.load', CAUGHT, 'error', 'world', 'Caught exception WHILE LOADING THE WORLD in {0}: {1}', explain='at {2}  "{3}"',
         collapse=True, fix='This is the likely reason the world did not load. The mod named here owns the broken data.')
KNOWNX = r'^(.*?)\|(.*?)\|(.*?)\|(.*)$'      # title|note|owner|type
internal('caught.known', KNOWNX, 'info', 'known', '{0} (caught exception)', explain='{1}', collapse=True)
internal('engine', r'^(.*)$', 'fatal', 'crash', 'Engine crash: {0}',
         explain='tModLoader stopped with an unhandled error. The first mod in the stack is the suspect.', fix=SHARE)
GEN = r'^(.*?)\|(.*)$'                       # pass|cause
internal('gen.failed', GEN, 'error', 'worldgen', 'World generation failed in "{0}"', explain='{1}', fix=SHARE)
internal('gen.sots_evil', GEN, 'error', 'worldgen', 'World generation failed in "{0}": SOTS needs a vanilla evil', explain='{1}',
         fix='On the world-creation screen pick Corruption or Crimson by hand (not Random, not an Origins evil).')
internal('gen.bismuth', GEN, 'error', 'worldgen', 'World generation failed in "{0}": Bismuth placed a tile outside the map', explain='{1}',
         fix='Try another seed, or generate the world without Bismuth and enable it afterwards.')
internal('gen.previewer', GEN, 'error', 'worldgen', 'World generation failed in "{0}": WorldGenPreviewer', explain='{1}',
         fix='Disable WorldGenPreviewer: it touches the UI from the world-generation thread.')
internal('gen.shadowwall', GEN, 'error', 'worldgen', 'World generation failed in "{0}": Homeward Journey Shadow Wall loop', explain='{1}',
         fix='Try another seed or a smaller world. The Shadow Wall pass ("Forming the Barrier") normally takes about a second.')
internal('gen.aborted', GEN, 'warn', 'worldgen', 'World generation aborted in "{0}"', explain='{1}')
internal('gen.stall', r'^(.*)$', 'warn', 'worldgen', 'World generation has logged no new step for 90 s', explain='{0}')
internal('gen.loop', r'^(.*)$', 'warn', 'worldgen', 'World Gen Guard stopped a framing loop: {0}',
         explain='A tile could not be removed and kept being re-checked. Without the guard this step never ends.')
internal('guard.drop', r'^(.*)$', 'warn', 'world', 'World Gen Guard dropped a broken tile entity: {0}',
         explain='Without it this world would fail to load.')
WLOAD = r'^(.*?)\|(.*)$'                     # world|reason
internal('world.loadfail', WLOAD, 'error', 'world', 'World failed to load: {0}', explain='{1}',
         fix='Your world and player files are copied in save-backups (key B copies them now). The caught exception above names the mod.')
internal('mod.disabled', r'^(.*)$', 'warn', 'load', 'tModLoader disabled {0} during this load',
         fix='It failed to load. Its own error is in the lines above; update it or leave it off.')
internal('reload', r'^(.*)$', 'warn', 'load', 'Mods were reloaded in game (reload #{0})',
         explain='Each in-game reload leaks memory.', fix='Quit and relaunch instead of reloading mods in game.')
internal('reload.leak', r'^(.*)$', 'warn', 'load', 'After the reload some mods are still held in memory ({0} and others)',
         explain='RAM grows with every in-game reload.', fix='Quit and relaunch.')
internal('dl.notloaded', r'^(.*)$', 'warn', 'load', 'Downloaded but NOT loaded: {0}',
         explain='It was downloaded from the mod browser this launch but is not enabled (or was already installed and is off).',
         fix='Enable it in Mods, then quit and relaunch.')
internal('ram.high', r'^(.*)$', 'warn', 'memory', 'tModLoader RAM {0} GB', fix='Relaunch before a long session; in-game mod reloads make it worse.')
internal('qwerty.skipped', r'^(.*)$', 'warn', 'load', 'Qwerty bridge skipped entries: {0}')
internal('native.crash', r'^(.*)$', 'fatal', 'crash', 'Native crash: {0}',
         explain='Natives.log recorded it. That kills the game before client.log can write anything; the mod frames in the summary name the code '
                 'that was running.', fix=SHARE)
internal('steam.lost', r'^(.*)$', 'error', 'crash', 'tModLoader died without shutting down',
         explain='terrariasteamclient.log: {0}')

# ---- known exception signatures: regex over the entry and its stack -> (title, note, gen-failure rule id or None)
KNOWN_EXC = [(re.compile(rx, re.S), t, n) for rx, t, n in [
    (r'FlattenEvilBiome', 'SOTS world-gen failure (same as the world-gen report)', 'SOTS needs vanilla Corruption or Crimson.'),
    (r'AdvancedWorldGen\.BetterVanillaWorldGen\.Replacer\.ChangeWeights', 'AdvancedWorldGen passing on a failed world-gen pass',
     'The real cause is the pass named in the world-gen report.'),
    (r'IndexOutOfRange.*PyramidGenSystem\.OnPlaceTile|PyramidGenSystem\.OnPlaceTile.*Bismuth', "Off-map tile placement passing through Fargo's hook (Bismuth)",
     'Absorbed by a world-gen guard mod if you have one; otherwise it can fail the world.'),
    (r'Collection was modified.*UIList\.RecalculateChildren', 'A UI list changed while being drawn (the WorldGenPreviewer crash pattern)',
     'Keep WorldGenPreviewer disabled; if it is already off, a new mod is drawing UI from another thread.'),
    (r'TerrariaAmbience\.Sounds\.SoundFilters', 'Terraria Ambience sound filter traced past the world edge', 'Harmless; it catches it itself.'),
    (r'FargoEnemyModifiers\.EnemyModifiersServerConfig\.getDefaultNPCBlacklist', "Fargo's Enemy Modifiers: default blacklist lookup",
     'Harmless; check its blacklist in the config if a modifier lands on a boss it should not.'),
    (r'CheatHotkeys\.CheatHotkeysSystem\.PostUpdateInput', 'CheatHotkeys index error while reading keys', 'Harmless.'),
    (r'TELabHologramProjector\.IsTileValidForEntity', 'Calamity lab hologram projector lost its tile during world gen',
     'Without a mod that drops broken tile entities, this exact exception makes the world fail to load ("No backup found").'),
    (r'CollectionConverter cannot convert|List`1\[\[Terraria\.ModLoader\.Config\.ItemDefinition', 'A config default could not be converted',
     'Harmless; tML falls back to the default.'),
    (r'Census\.CensusSystem\.Call', 'Old Census call (stack of the Census error above)', 'Harmless.'),
    (r'LocalizedText\.Format', 'Boss Checklist localisation format (AFKPETS entry)', 'Harmless.'),
    (r'WorldGenPreviewer', 'WorldGenPreviewer touched the UI from the world-gen thread',
     'This is the "Collection was modified" crash. Keep WorldGenPreviewer disabled.'),
    (r'WorldGenGuard\.GuardSystem\.HookTileEntities', 'World Gen Guard skipped mod types that cannot load (their optional partner mod is absent)',
     'Expected. It still guards every tile entity type it can see.'),
    (r'SocialBrowserException.*missing required metadata', 'A Workshop listing in the mod browser is missing metadata',
     "Harmless: someone else's broken upload; it only drops out of the browser list."),
    (r'Texture2D creation failed', 'A mod-browser preview image could not be decoded', 'Harmless.'),
]]


def match_known_exc(text):
    for rx, t, n in KNOWN_EXC:
        if rx.search(text):
            return t, n
    return None


EVIL_PASS = {
    'Making the world evil': 'Corruption',
    'Making the world bloody': 'Crimson',
    'Blue Lobsterating': 'Riven Hive (Origins)',
    'Defiledifying': 'Defiled Wastelands (Origins)',
    'Spreading the Contagion': 'Contagion (Avalon)',
}

HEAD_RE = re.compile(r'^\[(\d\d):(\d\d):(\d\d)(?:\.(\d+))?\] \[([^\]]*)/(\w+)\] \[([^\]]*)\]: ?(.*)$')
FRAME_RE = re.compile(r'^\s*at (?:DMD<)*(?:Hook<)?(?:DynamicClass\.)?(?P<full>(?P<ns>[A-Za-z_]\w*)[\w.`<>+\[\]]*)')
NATIVE_FRAME_RE = re.compile(r'^\s*at (?:DynamicClass\.)?(?:DMD<)*(?:Hook<)?(?:SyncProxy<)?(?:System\.\w+ )?(?P<full>(?P<ns>[A-Za-z_]\w*)[\w.`+<>]*)')
EXC_RE = re.compile(r'^([\w.]+(?:Exception|Error))(?::|\s|$)')
SRC_RE = re.compile(r' in (?P<f>[^:]+):line (?P<n>\d+)')
VANILLA_SRC = re.compile(r'^(WorldGen|Main|Player|NPC|Projectile|Item|Recipe|TileLoader|WorldFile|WorldIO|TileIO).*\.cs$|\.TML\.cs$')
