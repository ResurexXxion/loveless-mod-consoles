# Loveless Mod Console 2.0 (in development)

**Development preview.** It runs from source (Python 3.8+); the ready-to-run build comes with the 2.0 release. The 1.x consoles in the other folders of this repository stay the stable ones until 2.0 is out.

One console for every game: a live log window, a pre-flight check before you play, and a plain-language
post-mortem when the game crashes. One shared core (`loveless_console/core`) and a small pack per game
(`loveless_console/games/<game>`). Read-only toward your games, mods and saves: everything it writes goes
to `data\<game>\` next to it.

**Status:** GAMMA, Terraria / tModLoader, Elden Ring / Convergence and Mass Effect Legendary Edition are done (tested on real play sessions);
Kingdom Come: Deliverance II, RimWorld, Kenshi, Subnautica, Hellgate: London, Farming Simulator 25 and Sons of the Forest are in beta. The 1.x consoles stay as they are
until each game is moved over and tested.

## Run it

* Double-click `GAMMA Console.bat`, `Terraria Console.bat`, `Elden Ring Console.bat`, `Mass Effect Console.bat`, `KCD2 Console.bat`, `RimWorld Console.bat`, `Kenshi Console.bat`, `Subnautica Console.bat`, `Hellgate Console.bat`, `FS25 Console.bat` or `Sons Console.bat` (or `Loveless Console.bat` for a menu of the games it finds).
* Needs Python 3.8+ for now. A ready-to-run folder build comes with the 2.0 release.
* `Enable-CrashDumps.bat` (once, optional) makes Windows keep a small dump when a game crashes, so the console
  can name the module that crashed.
* A game that hangs leaves no crash dump: Windows closes it after it stops responding. The post-mortem calls that a
  HANG, not a crash. With `"hang_dump": true` in `data\<game>\settings.json` (on by default for Hellgate) the console
  writes a small dump of the game after `hang_dump_after_s` (30) seconds of "not responding", into the session folder.
  It only reads the game's memory.
* A crash leaves one dump line even when the game and Windows both wrote a dump, and the post-mortem lists only the
  Windows events of that run (from the moment the game started; a crash event of the run before is left out).
* A crash the game always has on the way out, after saving (Hellgate's quit crash, Kenshi's exit crash), is shown as
  `CRASH(OK)` with the reason, in green, everywhere: post-mortem, report and history.
* A clean close is not always "nothing to chase": when problems appear that no earlier run had, the reading names the
  mods behind them, the ones added or changed since the last good run first (`n` lists the new problems). After a crash
  it names the first five changes since the last good run. When video memory reached red it says whether the game
  itself used that much or other programs held part of the card (a different fix).

## Keys (the same in every game)

| | | | |
|---|---|---|---|
| `s` summary | `t` load timeline | `e` problems + what to do | `n` only NEW problems |
| `x` problems by mod | `k` pre-flight | `K` run pre-flight again | `u` changed since last good run |
| `b` remember setup as good | `d` run history | `m` crash dumps | `h` Windows events |
| `g` GPU / RAM / disk | `j` keybind clashes | `w` HTML report | `S` share for help (personal details removed) |
| `a` copy logs now | `B` back up saves | `V` video memory ledger | `O` online check (opt-in) |
| `L` launch the game | `y` Gamer / Dev view | `l` level filter | `v` routine messages |
| `r` raw lines | `p` pause | `c` clear | `f` / `z` include / exclude filter |
| `o` data folder | `i` paths | `?` help | `q` quit |

Games add only capital letters that are not taken. Keys a game can't use say so instead of doing nothing.

`r` (raw log lines) is remembered for the next start. The live view says once when the game's video memory steps up into
yellow or red (the status line shows the colour all the time). The video memory ledger (`V`) counts only runs that
reached the game, not ones that stopped at the main menu.

Run history (`d`, `--history`): a crash the game always has on the way out after saving (Hellgate's quit crash, Kenshi's
exit crash) shows as `crash(ok)` with the reason, and a `+` marks the runs that became the known-good setup. A run's
length is measured from its logs, but lines older than the game process (an appended mod log still holding the last run)
do not count, and a live run is never longer than the clock since Windows started the game. Crash dumps (`m`,
`--dumps`): a crash that left two dumps (the game's own and Windows Error Reporting's) is shown and counted once.

Terraria adds `W` world-generation attempts (seed, evil biome, the pass that failed and why), `P` mod load profiler,
`N` known issues tally, `X` caught exceptions by mod and `M` enabled mods with the version tModLoader picks.

Elden Ring adds `N` natives (the profile's DLL mods vs what is really inside the game), `W` saves and backups, and `T`
settings (graphics, DLL mod configs, Seamless Co-op, Steam updates). Elden Ring writes no log of its own, so the console
follows me3, the DLL mods, Seamless Co-op and the Convergence launcher, looks inside `eldenring.exe` to tell a modded launch
from a vanilla one, and warns in red if a modded session writes your vanilla `ER0000.sl2`. `L` starts the `Start_*.bat` that
launches the active me3 profile (never Steam's Play, which would start the vanilla game with anti-cheat).

Mass Effect adds `P` places (where you went, read from the level textures TextureOverride replaces), `A` ASI plugins and
their hooks, `M` DLC mods (mount order, mounted or not, textures each one replaced) and `T` textures by mod. The games write
no log of their own; the console follows the ASI loader and the ME3Tweaks ASIs (ME1 logs every boot step), checks the boot
(core hook, every ASI attached, every hook enabled, every DLC mod mounted, shared mount priorities), warns when the boot
stalls, times launch to mods ready against your usual, looks inside the game to tell a modded launch from a vanilla one, and
backs up each save file of all three games as it is written. It follows whichever of ME1, ME2 and ME3 is running. Name or
rename places in `data\masseffect\levels.txt` (`STA=the Citadel`, `STA20=Citadel Tower`).
The pre-flight dates the last texture install from MEM's texture map (`%LOCALAPPDATA%\MassEffectModder\mele1map.bin`) and
warns about DLC mods M3 installed or updated after it (their packages carry no installed textures, and M3 takes no texture
install until a restore: batch them into the next group run with restore-before-install). It also lists the DLC mods
installed in the last week (`M` shows each mod's install date). A new launch no longer reads the previous run's autoload and
texture logs before the game rewrites them (2026-11-26: a run "10h 13m" long and a stale "Mods ready ... 0 ASI(s)"). `O`
(opt-in) checks every M3-installed DLC mod against its Nexus page (the id M3 records in `_metacmm.txt`; Nexus's public API,
no key) and ME3Tweaks Mod Manager against its GitHub releases, betas included. Mods sharing one Nexus page are listed for a
check by hand; `"online_ignore": {"<nexus id>": "why"}` in settings quiets a page whose version never matches, and
`"nexus_ids": {"DLC_MOD_folder": id}` adds the page for a mod whose moddesc names none (Quest Tracker, `DLC_MOD_TaskObjective`).

Kingdom Come: Deliverance II adds `M` mods and load order (what the game enabled against `mod_order.txt` and the folders
on disk, and the mods the last loaded save was made with against the ones enabled now), `U` pak overlaps (the same file in
two enabled mods, and which one wins), `F` find a file inside the mods, `C` console commands the mods register, and `P`
KCSE plugins and ASIs (on disk against what KCSE loaded). It follows kcd.log and every log beside it (launcher, KCSE, the
plugin and ASI logs, logs mods write in their own folder), times the boot against your usual, warns when the game was
patched since the last run (the plugins and ASIs break first), names version-disabled mods and `not found` entries with a
case or ModId hint, keeps a hand-built merge mod (`zzz_merge_patch` by default, `merge_patch` in settings) last, and backs up
each `.whs` save as it is written (autosaves too if `backup_autosaves` is on). After a crash it reads BugSplat's own log.

RimWorld adds `M` mods (on and off, and the ones Steam updated in the last week), `T` load times and `D` the mod list and DLL
findings of the last pre-flight. It reads RimWorld 1.7 (Waylith engine: `RimWorld.exe`, `Logs\Player.log` with a level on every
line, crash reports in `LocalLow\...\Crashes`, Load Them Last's one restart) as well as 1.6; on 1.7 the pre-flight drops the
.NET 5+ check, flags the Prepatcher mod (built into 1.7) and any old `0Harmony.dll` that loads before the Harmony mod, and checks each mod DLL's Unity references against 1.7's Unity replacement (`UnityStubs.dll`): a class built on a Unity type 1.7 lacks makes RimWorld refuse the whole DLL (`unity_reject`, an error; AI Advisor on 2026-12-04, whose orphaned bottom-bar button then froze the UI through Declutter UI), other missing Unity calls are warnings (`unity_api`). It follows Player.log, joins each error with its stack trace and names the mod behind it
(a `[Mod]` prefix, a Workshop path, the code namespaces of the active mods' DLLs, the Harmony patches on a stack frame, or
an earlier `[Ref]`), catches a Prepatcher abort the moment it happens, times the load to the main menu (with the Loading
Progress mod) against your usual, and backs up each `.rws` save as it is written. The pre-flight checks the active list
against what is installed (missing mods and dependencies, incompatible pairs, a packageId installed twice, mods without
this game version, leftover Workshop folders, RimSort's No-Version-Warning and Use-This-Instead lists) and reads every
active mod's DLLs: mods built for .NET 5+ (Prepatcher aborts on them) and calls into game code that no longer exists.
`dll_checks: false` in settings skips the DLLs (they take 20 to 40 seconds with 1,500 mods).

Kenshi adds `M` mods (the load order the game used against mods.cfg, entries that never loaded, slow mods) and `F` find
(which mods name the missing meshes, skeletons and textures, like KCD2's `F`; it reads every .mod, so it is slow). It reads kenshi_info.log,
the Ogre and MyGUI logs, RE_Kenshi's log, save.log (only this run's part: the file is appended to across runs), Havok and
the plugin logs, and the logs Dust and KenshiLua write in their Workshop folders. It times Play to the main menu against
your usual, names the next mod in mods.cfg when a load dies part way, and catches RE_Kenshi's crash handler. Two known
crashes of Kenshi 1.0.65 are read from the dump itself: a character's death items (it names the character and the
position of the bad entry) and a town's trade goods while saving (it names the town). The pre-flight checks mods.cfg
against the .mod files (missing files and dependencies, a dependency that loads later, lines twice, the KCF patch not
last, one mod in two places: identical, or which files differ and that the game folder's `mods\` copy loads), mods left off
on purpose that are on again (with the reason; add your own under `"left_out"` in settings), and two editions of one mod
both on. It then merges every .mod the way the game's loader does (any record creates its id, the first record type is
kept, `REMOVED` deletes, the base files first) and reports: one id used for two kinds of record (two mods saved as
`test.mod`), death items and "all trade goods" entries that are missing or are buildings, mods that remove entries from
"all trade goods" (the 2026-10-22 save crash), the log's "modified by X does not exist" edits by mod, and list entries
pointing nowhere. On a 1,384-mod install it predicted 141 of the 142 "does not exist" lines of a real run and takes about
10 seconds (`"record_checks": false` skips it). `R` shows the last merge, `P` lists the RE_Kenshi plugin DLLs of the
enabled mods (which copy, on disk, loaded last run), and `F` now also finds any text you type. The terrain-thread crash
on the way out (after a normal shutdown) still counts as a good run; a run where RE_Kenshi caught a crash or the load did
not match mods.cfg never becomes the known-good set. Save folders are copied when written only with `"backup_saves": true`
(they are large). `--records` and `--plugins` work from the command line. Sentient Sands' `SentientSands_SDK.log` (it
appends every run and is mostly one line per fight) stays out of the main feed: `T` (or `--sidelog`) follows it in a new
Windows Terminal tab or window from this run's start, with the combat and knockout lines counted instead of shown, and at
console start a copy over 20 MB is moved to `SentientSands_SDK.log.old` (`"side_logs": false` puts it back in the feed,
`"side_log_max_mb": 0` never moves it, `"side_log_hide_events": false` shows every line). The pre-flight also flags
mods.cfg names that match a file only when capitals are ignored (the launcher matches them exactly, logs "Mod 'X' not
found" and skips the mod; the live feed shows that line as an error too), plugin DLLs and `.asi` files whose imports
are nowhere to be found (read from the import table, nothing is loaded; a mod's `PreloadPlugins` count as present),
more than one ASI loader in the game folder, a Kenshi CTD fix start that skipped or failed to rebuild the KCF patch, and
`.level` files of ON mods whose header version the game will refuse ("Invalid data file"; it names a file whose zero
bytes all became spaces, a broken upload that cannot be repaired).
"modified by X does not exist" lines the pre-flight merge predicted for mod X are marked expected and kept out of the
default feed (an unpredicted mod stays a warning); MyGUI's "duplicate resource name" lines (a UI mod redefining the core
skins, hundreds per start) are one quiet count.
At the main menu the console raises an error for any mod that loaded after the KCF patch (the launcher appends
installed mods it has not seen before when Play is pressed) and names the left-off ones among them; the pre-flight
warns about installed, switched-off mods missing from `data\__mods.list`, the ones it may append next.
`"local_ok": {"mod name": "why"}` turns a deliberate `mods\` copy that wins over its Workshop copy into a note, and an
old edition loaded before its newer edition (rules.ONE_OF pairs marked `later`) is a note instead of a warning.
Lines that carry no mod are matched to one through the pre-flight's merge (about 2 s more): a record name (squads, factions,
places, races, items: the mod that made it, or the last mod to change a base-game record; made by one mod and changed by
another, both are listed), a file the records point at
(missing skeletons, meshes, textures), a file in a mod's folder (ParticleUniverse scripts, bad textures, UI layouts), or a
mod folder in a path (unreadable `.level` files). A grouped problem then splits into one line per mod; when several mods
fit, the candidates are listed instead of a guess. Without a pre-flight (or with `record_checks` off) nothing is named, and
lines read before the pre-flight finishes (it runs in the background at console start) stay unnamed for that run.

GAMMA groups the stash loot table's "item [x] is missing info" lines into one harmless info line (those items never turn
up in stashes; the tier comes from `grok_items_tier.ltx`, so it names the mod whose copy of that file is in use rather than
the items' mods), and names the mod behind NPC loadouts (the mod whose file defines the section, not a later DLTX edit),
"function x is not loaded", and script callbacks: the winning scripts are searched for
`RegisterScriptCallback("name"`; one script names its mod, a few are listed, many are counted.

Subnautica (BepInEx + Nautilus, mods in Vortex) adds `M` mods (what Vortex deployed, mods installed or updated in the last
week, two versions of one mod, a patch whose DLL replaced the real mod's), `N` Nautilus clashes (item names, recipes and
entries two mods both register), `W` world structures (how much of each Epic Structure Loader file loaded last session),
`A` save slots and their backups, `F` find a file in `BepInEx\plugins` and the Vortex mod it came from, and `D` the DLL
check of the last pre-flight. It follows `BepInEx\LogOutput.log`, joins each entry with its stack trace and names the mod
behind it (the plugin's logger, the plugin starting at the time, or the code on the stack), lists the plugins that threw
while starting, times the start to the main menu against your usual, and when a save load stops it says which mod read its
save data last and which loading routine broke before it (the 2026-11-22 freeze: SuitLib 2.1.0 under Prototype Sub). The
pre-flight reads Vortex's deployment manifest, checks every plugin DLL against the game, Nautilus and the library mods it
calls (a library update that dropped a type shows before it hangs a load), counts the structure props that did not load,
checks the save slots for `gameinfo.json`, and lists the known problems of this build. Each save slot is copied when the
game writes it (at most once a minute). `dll_checks: false` in settings skips the DLLs.

Hellgate: London (single player, SP 1.2 + MP 2.0 patches, mods from the Revival launcher) adds `M` mods (the paks in
`Data`, which mod each one is, and the Revival launcher's last install) and `E` edit a character:
- **Edits:** palladium, stat and skill points, and attributes (add, take away or set). Level, with experience put at that level's threshold and, optionally, the level-ups' stat points. Unlocking all 11 waypoints per difficulty. Faction scores.
- **Views:** quest status per difficulty, and the inventory with quality and level.
- **Safety:** only with the game closed. The save is backed up first and read back after writing.
- **Sources:** the save format comes from Reanimator's open source. Names, the level curve and the waypoint order are read from the game's own packs at runtime; the pack cipher was taken from the game exe.

It follows the game's own day logs in
`Documents\My Games\Hellgate\Logs` (one file per kind per day, appended by every run: only the current run is read), times
the load to the menus and into the world, and catches the game's own "wrote mini-dump" line. It knows the shutdown crash that
comes two or three seconds after a character leaves the world (after the save is written), the same instruction in the DX9
and DX10 games: 59 of 69 real dumps on the install it was built from. That crash still counts as a good run. It also
knows the 64-bit pointer crash of the DX9 game while playing (`+0x1771e3`, and `+0x3783e6` after the older 3-fix patch).
The pre-flight names the installed `hellgate_sp_dx9_x64.exe` by its hash: the original, the 3-fix or the 4-fix pointer
patch, or a build it does not know. The pre-flight also checks the patches, two total conversions installed at once (Revival, Lost London, Nagahaku all
use the same slot), a hand-copied pak in that slot, the Revival launcher's output and error log, DX9 or DX10 in
`launcher.ini` against the crash dumps in `Error\`, the screen settings and the characters. `.hg1` saves are copied when
written. `L` starts the DX9 game by default.

Farming Simulator 25 (Steam, ModHub zips in the profile's `mods` folder, added in batches) adds `M` memory budget (estimated video memory per mod, worst case and for what is placed in
your savegame), `T` the live log in its own window (every line, coloured), and `D` hides CoursePlay's `[DEBUG]` lines in
the raw log (`r`; remembered, `hide_debug_lines` in settings). It follows `log.txt` in `Documents\My Games\FarmingSimulator2025`, joins each Lua error to its call
stack and names the mod whose frame does the work (a mod that only hands the call on through `Utils.lua` is not blamed),
groups missing files and unopened XML per mod, counts unoptimised textures per mod, and reads the graphics settings that
cost video memory from the log header. FS25 logs nothing when a savegame finishes loading, so "in game" is inferred: the
first save, a 40-second gap in the log's own clock after the mods loaded, or 40 quiet seconds with the game responding.
A log that stops without `#End.` after the game closed is a crash. The pre-flight reads every mod zip and the savegames:
broken zips, `(1)` copies, mods zipped inside a folder, packs of zips, FS22 leftovers, mods that need a newer patch, the
same mod twice, missing required mods, known conflicting pairs (Moisture System with Realistic Weather...), savegames that use mods you no longer have, and `modsDirectoryOverride` in `gameSettings.xml`. Each savegame slot is copied when the game writes it
(five copies per slot). `O` (opt-in) checks the mods against ModHub, AutoDrive and Realistic Livestock RM against their
GitHub releases, and the game against the GIANTS patch list. Dumps from FS25 Console 1.x's own crash-dump folder are read
too. `--budget` and `--import-ledger` (copies the 1.x video memory ledger) work from the command line.

Sons of the Forest (RedLoader 0.8.x mods) follows `_Redloader\Latest.log` and Unity's `Player.log`, lists every mod RedLoader loaded with its version (`M`), names the mod behind an exception from its [Tag] or the first stack frame in its namespace (an untagged exception is held until its stack trace is read, so repeated identical errors from different mods are counted per mod; a Harmony exception with no mod frame is named by the game method it hit, and by the one installed mod whose DLL names that method), marks the world loading from RedLoader's `=== Game Scene Initialized ===`, notes when RedLoader rebuilt its interop files, warns about settings the game refused in `SonsGameSettings.cfg`, and copies each save folder as the game writes it. The pre-flight (`D`) reads every `Mods\<Name>\manifest.json`: RedLoader files present, another loader in the folder, BepInEx-built DLLs, the same mod twice, missing dependencies, mods needing a newer RedLoader, mods that do the same job, DLLs without a manifest, and a broken settings file. Keybind clashes (`j`, `--keybinds`) compare every key setting in `UserData\*.cfg` (RedLoader, Unity KeyCode and mp3player spellings) with the game's default bindings read from `resources.assets` (cached in `data\sotf\game-binds.json`). A key used by two always-on actions is a CLASH and also a pre-flight warning; a key whose other users only act in one situation (a menu, a vehicle, build mode, near a radio) is listed as shared. Rebinds made in the game's Controls menu are not read.

## Command line

`python -m loveless_console --game gamma --check | --analyze [LOG] | --report | --share | --history | --changes | --bless | --dumps | --events | --keybinds | --tail | --list`

Exit codes: `--check` gives 0 clean, 1 warnings, 2 problems. 3 means the console could not do what was asked (unknown
game, bad option, no log, an error inside the console); the launcher `.bat` keeps its window open on 3 so the message stays
readable.

`--path KEY=DIR` overrides a detected folder for one run (for example `--path gamma_root=D:\GAMMA`, or for Terraria
`game_dir`, `user_dir`, `workshop_dir`, `logs`; for Elden Ring `mod_root`, `game_dir`, `save_dir`, `me3_logs`,
`launcher_dir`; for Mass Effect `game_dir`, `save_dir`; for KCD2 `game_dir`, `mods_dir`,
`save_dir`, `staging`; for RimWorld `game_dir`, `user_dir`, `workshop_dir`, `rimsort_dbs`; for Kenshi `game_dir`, `workshop_dir`, `save_dir`; for Subnautica `game_dir`, `user_dir`, `staging`; for Hellgate `game_dir`, `user_dir`, `revival_launcher`; for FS25 `game_dir`, `profile_dir`, `mods_dir`; for Sons `game_dir`, `user_dir`); put it under
`"paths"` in `data\<game>\settings.json` to keep it.


MIT licence. Loveless Gaming · https://lovelessgaming.com/mods/ · Discord https://discord.gg/qcmgVa2Fx6 ·
Not affiliated with any game publisher.
