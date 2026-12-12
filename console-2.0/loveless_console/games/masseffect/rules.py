r"""Mass Effect Legendary Edition knowledge base: what the ASI layer writes in Game\MEx\Binaries\Win64\Logs.

Ported from Mass Effect Console 1.0 (PowerShell). The games write no engine log of their own; LEBinkProxy (the ASI loader
that ME3Tweaks Mod Manager installs) and the ME3Tweaks ASIs do.
- cat 'sp':    lines that drive the session (proxy attached, hooks, autoload steps, texture overrides). The analyzer handles
               them; they never show as problems.
- cat 'kb':    a known problem, explained in full the first time it shows in a session, then counted.
- cat 'noise': routine (counted, hidden).
Lines no rule knows are judged by their level ([... error] / [... warn]) or wording.
"""
from loveless_console.core.rules import builder, Rule

RULES, rule = builder()


def kb(id, rx, level, title, explain='', fix='', source=None, mod=None, collapse=True):
    rule(id, rx, level, 'kb', title, explain, fix, source=source, mod=mod, collapse=collapse)


def sp(id, rx, title, source=None):
    rule(id, rx, 'debug', 'sp', title, source=source)


# ---- LEBinkProxy (bink2w64_proxy.log)
sp('p_attach', r'^Attached\.\.\.', 'Proxy attached', 'proxy')
sp('p_ver', r'^Version="([^"]+)"', 'Proxy version', 'proxy')
sp('p_exe', r'^\.\.Initialize: exe path = (.+)$', 'Game exe', 'proxy')
sp('p_found', r'^Found ASI: (.+)$', 'ASI found', 'proxy')
sp('p_info', r"registerLoadInfo_: provided info: '([^']+)' \(ver ([\d.]+)\) by '([^']*)'", 'ASI info', 'proxy')
sp('p_attached', r'PostLoad: OnAttach dispatch succeeded \[([^\]]+)\]', 'ASI attached', 'proxy')
sp('p_offs', r'findOffsets_: found (.+?) at ', 'Engine offset found', 'proxy')
sp('p_hook', r'HookManager\.Install: installed hook \[([^\]]+)\]', 'Core hook installed', 'proxy')
sp('p_shc', r'SharedHookMngr\.Install: created \[([^\]]+)\]', 'Hook created', 'proxy')
sp('p_she', r'SharedHookMngr\.Install: enabled \[([^\]]+)\]', 'Hook enabled', 'proxy')
sp('p_detach', r'^OnDetach: entered', 'Shutdown begun', 'proxy')
sp('p_bye', r'^OnDetach: goodbye', 'Clean teardown', 'proxy')
rule('p_spi', r'SpiSupportDecl', 'debug', 'noise', 'An ASI without SPI support (normal for AutoTOCLE)', source='proxy')
rule('p_noise', r'^(\.\.|registerLoadInfo_|directoryExists_|AsiLoaderModule|dispatchAttach_|detourOffsets_|WaitForDRM|OnAttach|'
                r'HookManager|SharedHookMngr|LEBinkProxy|Only trust|UFunctionBind|OnDetach|PostLoad)', 'debug', 'noise',
     'Proxy routine messages', source='proxy')

# ---- ME3Tweaks ASIs (AutoloadEnabler, TextureOverride, ...)
sp('a_scan', r'^Performing DLC content scan', 'DLC scan')
sp('a_found', r'^Found DLC Autoload\.ini: (.+?)[\\/]AutoLoad\.ini, mount (\d+)', 'DLC autoload')
sp('a_tfc', r'^Registering DLC mod TFCs', 'TFC registration')
sp('a_isb', r'^Registering DLC mod ISBs', 'ISB registration')
sp('a_mounting', r'^Mounting DLC mods$', 'DLC mounting')
sp('a_mountone', r'^Mounting DLC mod Autoload\.ini (.+?)[\\/]AutoLoad\.ini', 'DLC mounted')
sp('a_mountdone', r'^DLC mount complete', 'DLC mount done')
sp('a_startup', r'^Mounting startup file: (.+)$', 'Startup file')
sp('a_alldone', r'^All AutoLoaderEnabler tasks completed', 'Autoload finished')
sp('t_manifest', r'^loading manifest .*?DLC[\\/]([^\\/]+)[\\/]', 'Texture manifest')
sp('t_replace', r'^UTexture2D::Serialize: replacing (\S+) via (\S+)', 'Texture replaced')
rule('a_noise', r'^(Scanning |Found (TFC|ISB)|Registering (TFC|ISB)|Rooted |Hooks initialized|globals initialized|hooks initialized|'
                r'looking for dlc roots|TFC registration taking place|DLC content scan completed|TFC Registration complete|'
                r'ISB Registration complete|manifests loaded)', 'debug', 'noise', 'Autoload / texture routine messages')
rule('a_screenshot', r'(?i)screenshot (saved|written|taken)', 'info', 'noise', 'Screenshot saved')

# ---- known problems in the ASI logs
kb('tex_missing', r'(?i)(?:could not|failed to|unable to) (?:open|find|read)\b.*?\.(tfc|btp)\b', 'error',
   'A texture file a mod needs is missing ({0})',
   'TextureOverride or the autoloader could not open a .tfc / .btp texture file. Textures from that mod show low-res or '
   'black, and a level that needs them can crash while loading.',
   'Reinstall that mod with ME3Tweaks Mod Manager. If it is ALOT, run the texture install (MEM) again.')
kb('autoload_fail', r'(?i)(?:failed|error).{0,40}\b(?:mount|autoload\.ini|startup file)', 'error',
   'The autoloader could not mount a DLC mod',
   'A DLC_MOD folder or its AutoLoad.ini is broken, so that mod is not in the game this run.',
   'ME3Tweaks Mod Manager: reinstall the mod. Press k: the pre-flight lists DLC_MOD folders without AutoLoad.ini.')

# ---- what the analyzer raises itself (boot findings and save checks)
INTERNAL = {
    'no_bind': Rule('boot.no_bind', r'^(.+)$', 'error', 'kb', 'The ASI mods are not active this run',
                    'LEBinkProxy never installed its core hook [UFunctionBind], so no ASI runs: no DLC_MOD autoload, no texture '
                    'overrides. The usual cause is a Steam update to the game exe that the proxy does not know yet.',
                    'Update ME3Tweaks Mod Manager (it updates the proxy and the ASIs). If the game was patched, let M3 '
                    'restore and reinstall.', source='internal'),
    'offsets': Rule('boot.offsets', r'^(.+)$', 'warn', 'kb', 'The proxy found only part of the engine code it hooks ({0})',
                    'Some ASI features may not work this run.', 'Update ME3Tweaks Mod Manager.', source='internal'),
    'asi_unattached': Rule('boot.asi_unattached', r'^(.+)$', 'error', 'kb', 'ASI registered but never attached: {0}',
                           'The proxy loaded this ASI and read its info, but its start-up never ran, so the feature is off.',
                           'Update or reinstall the ASI in ME3Tweaks Mod Manager (Tools > ASI Mod Manager).',
                           source='internal', collapse=False),
    'hook_off': Rule('boot.hook_off', r'^(.+)$', 'error', 'kb', 'Hook created but never enabled: {0}',
                     'That ASI feature is not active this run.', 'Update the ASI in ME3Tweaks Mod Manager.', source='internal',
                     collapse=False),
    'mount_dup': Rule('boot.mount_dup', r'^(.+)$', 'warn', 'kb', 'Two DLC mods share mount priority {0}',
                      'Where both replace the same file, which one wins is down to chance.',
                      'Tell the mod authors, or keep only one of them.', source='internal', collapse=False),
    'mount_count': Rule('boot.mount_count', r'^(.+)$', 'warn', 'kb', 'Not every DLC mod the autoloader found was mounted ({0})',
                        'The autoloader found more DLC_MOD folders than it mounted; the rest are not in the game.',
                        'ME3Tweaks Mod Manager: check the mods it lists as installed.', source='internal'),
    'save_small': Rule('save.small', r'^(.+)$', 'error', 'kb', 'Save looks truncated: {0}',
                       'A Mass Effect save is tens of KB; this one is under 1 KB.',
                       'Load an earlier save, or restore the copy from the save-backups folder (o opens the data folder).',
                       source='internal'),
}
OTHER = {
    'error': Rule('other.error', r'^(.{1,160})', 'error', 'other', '{0}', source='internal'),
    'warn': Rule('other.warn', r'^(.{1,160})', 'warn', 'other', '{0}', source='internal'),
}
EXTRA = list(INTERNAL.values()) + list(OTHER.values())

# area codes from the game's package names (BIOA_STA20_... = Citadel). Add or change names in data\levels.txt (STA=Citadel).
AREAS = {
    'ME1': {'PRO': 'Eden Prime', 'NOR': 'SSV Normandy', 'STA': 'the Citadel', 'ICE': 'Noveria', 'LAV': 'Therum',
            'FRO': 'Feros', 'JUG': 'Virmire', 'LOS': 'Ilos', 'END': 'the final battle', 'UNC': 'an uncharted world'},
    'ME2': {}, 'ME3': {},
}
