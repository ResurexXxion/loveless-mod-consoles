"""Pre-flight: everything that can be checked without starting the game.

Each check returns Finding dicts:
  id, level (info|warn|error), cat, title, detail, fix, items (list of str), status (confirmed|inferred), mod
Levels: error = will likely crash or break a feature; warn = worth fixing; info = good to know.
"""
import os, re, json, time, shutil, fnmatch

from loveless_console.core.util import read_text, human_size, fmt_time, level_num
from .mo2 import VFS
from .ltx import LtxTree
from .analyzer import Resolver

# ---------------------------------------------------------------------------------------------
# DirectInput key codes (what MCM stores) and the engine's k-names (what user.ltx stores)
DIK = {1: 'Esc', 2: '1', 3: '2', 4: '3', 5: '4', 6: '5', 7: '6', 8: '7', 9: '8', 10: '9', 11: '0', 12: '-', 13: '=',
       14: 'Backspace', 15: 'Tab', 16: 'Q', 17: 'W', 18: 'E', 19: 'R', 20: 'T', 21: 'Y', 22: 'U', 23: 'I', 24: 'O',
       25: 'P', 26: '[', 27: ']', 28: 'Enter', 29: 'LCtrl', 30: 'A', 31: 'S', 32: 'D', 33: 'F', 34: 'G', 35: 'H',
       36: 'J', 37: 'K', 38: 'L', 39: ';', 40: "'", 41: '`', 42: 'LShift', 43: '\\', 44: 'Z', 45: 'X', 46: 'C',
       47: 'V', 48: 'B', 49: 'N', 50: 'M', 51: ',', 52: '.', 53: '/', 54: 'RShift', 55: 'Num*', 56: 'LAlt',
       57: 'Space', 58: 'CapsLock', 59: 'F1', 60: 'F2', 61: 'F3', 62: 'F4', 63: 'F5', 64: 'F6', 65: 'F7', 66: 'F8',
       67: 'F9', 68: 'F10', 69: 'NumLock', 70: 'ScrollLock', 71: 'Num7', 72: 'Num8', 73: 'Num9', 74: 'Num-',
       75: 'Num4', 76: 'Num5', 77: 'Num6', 78: 'Num+', 79: 'Num1', 80: 'Num2', 81: 'Num3', 82: 'Num0', 83: 'Num.',
       87: 'F11', 88: 'F12', 156: 'NumEnter', 157: 'RCtrl', 181: 'Num/', 183: 'PrtSc', 184: 'RAlt', 197: 'Pause',
       199: 'Home', 200: 'Up', 201: 'PgUp', 203: 'Left', 205: 'Right', 207: 'End', 208: 'Down', 209: 'PgDn',
       210: 'Ins', 211: 'Del', 219: 'LWin', 220: 'RWin', 221: 'Menu',
       337: 'Mouse1', 338: 'Mouse2', 339: 'Mouse3', 340: 'Mouse4', 341: 'Mouse5', 342: 'Mouse6', 343: 'Mouse7',
       344: 'Mouse8', 345: 'WheelUp', 346: 'WheelDown'}
KNAME = {'kESCAPE': 1, 'kMINUS': 12, 'kEQUALS': 13, 'kBACK': 14, 'kTAB': 15, 'kLBRACKET': 26, 'kRBRACKET': 27,
         'kRETURN': 28, 'kLCONTROL': 29, 'kSEMICOLON': 39, 'kAPOSTROPHE': 40, 'kGRAVE': 41, 'kLSHIFT': 42,
         'kBACKSLASH': 43, 'kCOMMA': 51, 'kPERIOD': 52, 'kSLASH': 53, 'kRSHIFT': 54, 'kMULTIPLY': 55, 'kLMENU': 56,
         'kSPACE': 57, 'kCAPITAL': 58, 'kNUMLOCK': 69, 'kSCROLL': 70, 'kSUBTRACT': 74, 'kADD': 78, 'kDECIMAL': 83,
         'kNUMPADENTER': 156, 'kRCONTROL': 157, 'kDIVIDE': 181, 'kRMENU': 184, 'kPAUSE': 197, 'kHOME': 199, 'kUP': 200,
         'kPRIOR': 201, 'kLEFT': 203, 'kRIGHT': 205, 'kEND': 207, 'kDOWN': 208, 'kNEXT': 209, 'kINSERT': 210,
         'kDELETE': 211, 'kLWIN': 219, 'kRWIN': 220, 'kAPPS': 221,
         'mouse1': 337, 'mouse2': 338, 'mouse3': 339, 'mouse4': 340, 'mouse5': 341, 'mouse6': 342, 'mouse7': 343,
         'mouse8': 344, 'kWHEELUP': 345, 'kWHEELDOWN': 346}
for _c, _n in DIK.items():
    if len(_n) == 1 and _n.isalnum():
        KNAME['k' + _n] = _c
for _i in range(1, 13):
    KNAME['kF%d' % _i] = [k for k, v in DIK.items() if v == 'F%d' % _i][0]
for _i in range(10):
    KNAME['kNUMPAD%d' % _i] = [k for k, v in DIK.items() if v == 'Num%d' % _i][0]
MODS = {0: '', 1: 'Shift+', 2: 'Ctrl+', 3: 'Alt+'}
PRESS = {0: '', 1: 'Double ', 2: 'Hold '}

KNOWN_RANGES = {'lua_parallel_gcstep': (1, 100), 'scheduler_batch_size': (1, 4096), 'r__detail_density': (0.04, 1.0),
                'rs_vis_distance': (0.4, 1.5), 'texture_lod': (0, 4), 'snd_volume_eff': (0, 1), 'snd_volume_music': (0, 1)}
KNOWN_ARGS = {'-smap1024', '-smap1536', '-smap2048', '-smap2560', '-smap3072', '-smap4096', '-smap6144', '-smap8192',
              '-dbg', '-prefetch_sounds', '-nointro', '-no_staging', '-noprefetch', '-silent_error_mode',
              '-gamma_patch', '-fsltx', '-ltx', '-start', '-load_last_save', '-nodistort', '-cpu_cores',
              '-r2', '-r2.5', '-r3', '-r4', '-dx11', '-dx10', '-dx9', '-dx8', '-mt'}


def F(id, level, cat, title, detail='', fix='', items=None, status='confirmed', mod=None):
    return {'id': id, 'level': level, 'cat': cat, 'title': title, 'detail': detail, 'fix': fix,
            'items': items or [], 'status': status, 'mod': mod}


# ---------------------------------------------------------------------------------------------
class VfsResolver(Resolver):
    real = True

    def __init__(self, vfs, ltx=None):
        self.vfs, self.ltx = vfs, ltx
        self._mcm = None

    def script_mod(self, script):
        w = self.vfs.mod_of_script(script)
        return None if w == '<base>' else (w or None)

    def file_mod(self, rel):
        rl = rel.lower().replace('/', '\\')
        if not rl.startswith('gamedata\\'):
            rl = 'gamedata\\' + rl
        w = self.vfs.winner(rl)
        return None if w == '<base>' else w

    def section_mod(self, section):
        if not self.ltx:
            return None
        s = self.ltx.sections.get(section.lower())
        if not s:
            return None
        src = s.mods[-1] if s.mods else s.src
        w = self.vfs.winner(src)
        return '<base game>' if w == '<base>' else w

    def section_origin(self, section):
        """The mod whose file defines [section] (not a DLTX edit of it), '<base game>', or None when no config read has it.
        A sound mod that DLTX-edits caffeine's use sound does not own caffeine."""
        if not self.ltx:
            return None
        s = self.ltx.sections.get(section.lower())
        if not s or not s.src:
            return None
        w = self.vfs.winner(s.src)
        return '<base game>' if w == '<base>' else w

    def mcm_mod(self, prefix):
        if self._mcm is None:
            self._mcm = {}
            for rl in self.vfs.list_dir('gamedata\\scripts', '.script'):
                if 'mcm' not in rl.rsplit('\\', 1)[-1]:
                    continue
                try:
                    txt = self.vfs.read(rl)
                except Exception:
                    continue
                i = txt.find('on_mcm_load')
                if i < 0:
                    continue
                m = re.search(r'\bid\s*=\s*["\']([\w\-.]+)["\']', txt[i:i + 4000])
                if m:
                    w = self.vfs.winner(rl)
                    self._mcm.setdefault(m.group(1).lower(), None if w == '<base>' else w)
        return self._mcm.get(prefix.lower())

    _callbacks = None

    def callback_scripts(self, name):
        """[(script, mod or None)] of the winning scripts that call RegisterScriptCallback("name", ...). Read once, on
        the first callback line, from the same virtual file system the game sees."""
        if self._callbacks is None:
            idx = {}
            rx = re.compile(r'RegisterScriptCallback\s*\(\s*["\'](\w+)["\']')
            for rl in self.vfs.list_dir('gamedata\\scripts', '.script'):
                try:
                    txt = self.vfs.read(rl)
                except Exception:
                    continue
                if 'RegisterScriptCallback' not in txt:
                    continue
                script = rl.rsplit('\\', 1)[-1][:-len('.script')]
                w = self.vfs.winner(rl)
                for cb in set(rx.findall(txt)):
                    idx.setdefault(cb.lower(), []).append((script, None if w == '<base>' else w))
            self._callbacks = idx
        return sorted(self._callbacks.get(name.lower(), []))

    def find_anywhere(self, rel):
        rl = rel.lower().replace('/', '\\')
        out = [(m, True) for m in self.vfs.providers.get(rl, []) if not m.startswith('<')]
        out += [(m, False) for m in self.vfs.disabled_files.get(rl, [])]
        if rl in self.vfs.base:
            out.append(('<base game>', True))
        return out


# ---------------------------------------------------------------------------------------------
class Preflight:
    def __init__(self, ctx, progress=None, dev=False, with_ltx=True):
        self.ctx = ctx
        self.progress = progress or (lambda s: None)
        self.dev = dev
        self.with_ltx = with_ltx
        self.findings = []
        self.vfs = None
        self.ltx = None
        self.resolver = Resolver()
        self.expected = {'models': {}, 'scripts': set()}
        self.stats = {}
        self.timings = {}

    def add(self, f):
        self.findings.append(f)

    def run(self):
        t0 = time.time()
        ctx = self.ctx
        if not os.path.isfile(ctx.modlist):
            self.add(F('setup.no_modlist', 'error', 'setup', 'MO2 mod list not found',
                       ctx.modlist, 'Set gamma_root (and profile) under "paths" in the console\'s settings.json (key i shows where).'))
            return self.findings
        self._step('mods', self._load_vfs)
        if self.with_ltx:
            self._step('configs', self._load_ltx)
        self.resolver = VfsResolver(self.vfs, self.ltx)
        for name, fn in [('modlist', self.check_modlist), ('launcher', self.check_launcher),
                         ('models', self.check_models), ('ltx', self.check_ltx), ('functors', self.check_functors),
                         ('shaders', self.check_shaders), ('overrides', self.check_overrides),
                         ('hidden', self.check_hidden), ('keys', self.check_keys), ('user_ltx', self.check_user_ltx),
                         ('commandline', self.check_commandline), ('overwrite', self.check_overwrite),
                         ('disk', self.check_disk), ('engine', self.check_engine)]:
            self._step(name, fn)
        self.stats['seconds'] = round(time.time() - t0, 1)
        self.findings.sort(key=lambda f: (-level_num(f['level']), f['cat'], f['title']))
        return self.findings

    def _step(self, name, fn):
        t = time.time()
        try:
            self.progress('pre-flight: ' + name)
            fn()
        except Exception as e:
            import traceback
            self.add(F('internal.' + name, 'info', 'console', 'Check "%s" could not run' % name, '%s: %s' % (type(e).__name__, e),
                       'Not a problem with your game. Run with --dev to see the traceback.',
                       items=traceback.format_exc().splitlines()[-6:] if self.dev else []))
        self.timings[name] = round(time.time() - t, 2)

    # ---------------------------------------------------------------- loading
    def _load_vfs(self):
        self.vfs = VFS(self.ctx, self.progress)
        v = self.vfs
        en = v.enabled_mods()
        self.stats.update({'mods_enabled': len(en), 'mods_total': len([m for m in v.mods if not m.is_separator]),
                           'user_mods': [m.name for m in en if m.user], 'files_virtual': len(v.providers),
                           'base_files': len(v.base), 'archives': len(v.base_archives), 'scan_s': round(v.scan_seconds, 1)})
        for e in v.errors:
            self.add(F('vfs.archive', 'warn', 'setup', 'A game archive could not be read', e, 'Verify the Anomaly folder with the GAMMA launcher (Check MD5 / Full install).'))

    def _load_ltx(self):
        self.ltx = LtxTree(self.vfs, progress=self.progress)
        self.stats['ltx_files'] = len(self.ltx.files_loaded)
        self.stats['ltx_sections'] = len(self.ltx.sections)

    def mod_of(self, rel):
        w = self.vfs.winner(rel)
        return '<base game>' if w == '<base>' else w

    # ---------------------------------------------------------------- checks
    def check_modlist(self):
        v = self.vfs
        missing = [m.name for m in v.mods if m.enabled and m.missing and not m.is_separator]
        if missing:
            self.add(F('mo2.missing_folder', 'error', 'mods', '%d enabled mod(s) have no folder' % len(missing),
                       'They are ticked in MO2 but the folder in GAMMA\\mods is gone, so nothing from them loads.',
                       'Re-run the GAMMA launcher install, or untick them in MO2.', missing))
        # mods enabled under a "do not activate" / disabled separator
        # GAMMA's own default list enables some mods that sit under these separators (e.g. 335- Auto-Stacking Items);
        # those are not a problem, so skip anything the launcher's default modlist has ticked.
        gamma_default_on = set()
        dpath = os.path.join(self.ctx.installer_dir, 'G.A.M.M.A', 'modpack_data', 'modlist.txt')
        if os.path.isfile(dpath):
            for line in read_text(dpath).splitlines():
                line = line.strip()
                if line.startswith('+'):
                    gamma_default_on.add(line[1:].strip().lower())
        bad = [m.name for m in v.mods if m.enabled and not m.is_separator and re.search(r'do not activate|disabled', m.separator, re.I)
               and not m.user and m.name.lower() not in gamma_default_on]
        if bad:
            self.add(F('mo2.do_not_activate', 'warn', 'mods', '%d mod(s) enabled under a "Disabled / DO NOT ACTIVATE" separator' % len(bad),
                       'GAMMA ships these off on purpose (incompatible, replaced or broken).',
                       'Untick them unless you enabled one deliberately and know why.', bad))
        mcm = [m.name for m in v.mods if m.enabled and re.search(r'MCM values - Rename', m.name, re.I)]
        if mcm:
            self.add(F('mo2.mcm_not_renamed', 'warn', 'settings', 'MCM settings are in a folder GAMMA can overwrite',
                       'The mod "%s" holds your MCM settings and keybinds. A launcher update can replace it.' % mcm[0],
                       'In MO2: right-click it > Rename to "[NoDelete] MCM values".', mcm))
        sep_user = {}
        for m in v.mods:
            if m.enabled and m.user and not m.is_separator:
                sep_user.setdefault(m.separator or '(top)', []).append(m.name)
        self.stats['user_mods_by_separator'] = sep_user
        nometa = [m.name for m in v.enabled_mods() if not m.missing and not m.meta and not m.user]
        if nometa and self.dev:
            self.add(F('mo2.no_meta', 'info', 'mods', '%d enabled mod(s) without meta.ini' % len(nometa),
                       'Normal for hand-made mods; for launcher mods it means MO2 cannot show versions.', '', nometa[:60]))
        empty = [m.name for m in v.enabled_mods() if m.files is not None and not m.files]
        if empty:
            self.add(F('mo2.empty', 'info', 'mods', '%d enabled mod(s) contain no files' % len(empty),
                       'An empty folder (or everything in it hidden). It does nothing.', 'Usually leftover from a failed install.', empty))
        if not v.enabled_mods():
            self.add(F('mo2.none', 'error', 'setup', 'No enabled mods found', self.ctx.modlist, 'Check the profile name.'))

    def check_launcher(self):
        d = self.ctx.installer_dir
        cur, chk = os.path.join(d, 'mods.txt'), os.path.join(d, 'mods_to_check.txt')
        if not os.path.isfile(chk):
            return
        a, b = _launcher_list(cur), _launcher_list(chk)
        names = {m.name: m for m in self.vfs.mods}
        pend = []
        for key, e in b.items():
            o = a.get(key)
            if o is None or o['file'] != e['file'] or (e['md5'] and o['md5'] and e['md5'] != o['md5']):
                m = names.get(e['folder'])
                state = 'enabled' if (m and m.enabled) else ('disabled' if m else 'not installed')
                pend.append('%s: %s -> %s (%s)' % (e['name'].strip(), o['file'] if o else 'new', e['file'], state))
        if pend:
            lvl = 'warn' if any('(enabled)' in p or 'not installed' in p for p in pend) else 'info'
            self.add(F('launcher.pending', lvl, 'mods', '%d GAMMA update(s) waiting' % len(pend),
                       'The launcher\'s latest list differs from what it last installed.',
                       'Rename the MCM values folder first (if not done), then run Update in the GAMMA launcher.', pend))
        missing = [e['folder'] for e in a.values() if e['folder'] not in names]
        if missing:
            self.add(F('launcher.missing', 'warn', 'mods', '%d mod(s) from the GAMMA list are not in MO2' % len(missing),
                       'The launcher installed these but MO2 has no such mod.', 'Run the launcher\'s install again.', missing[:50]))
        try:
            self.stats['definition'] = read_text(os.path.join(d, 'G.A.M.M.A_definition_version.txt')).strip()
            self.stats['launcher_version'] = read_text(os.path.join(d, 'version.txt')).strip()
        except OSError:
            pass

    def check_models(self):
        if not self.ltx:
            return
        missing = {}   # mesh -> [sections]
        hud_missing = []
        checked = 0
        for s in self.ltx.sections.values():
            vis = s.keys.get('visual')
            if vis:
                val = vis[0].strip().strip('"')
                if val and ' ' not in val and not val.endswith(('.anm', '.omf')) and re.match(r'^[\w\\/.\-]+$', val):
                    checked += 1
                    rel = 'gamedata\\meshes\\' + val.replace('/', '\\').lower()
                    if not rel.endswith('.ogf'):
                        rel += '.ogf'
                    if not self.vfs.exists(rel):
                        missing.setdefault(rel, []).append(s)
            hud = s.keys.get('hud')
            if hud and hud[0].strip() and re.match(r'^[\w\-.]+$', hud[0].strip()):
                h = hud[0].strip().lower()
                if h not in self.ltx.sections:
                    hud_missing.append('[%s] hud = %s (from %s)' % (s.name, h, self.mod_of(s.src) or s.src))
                else:
                    iv = self.ltx.get(h, 'item_visual')
                    if iv and iv[0].strip():
                        rel = 'gamedata\\meshes\\' + iv[0].strip().replace('/', '\\').lower()
                        if not rel.endswith('.ogf'):
                            rel += '.ogf'
                        if not self.vfs.exists(rel):
                            missing.setdefault(rel, []).append(self.ltx.sections[h])
        self.stats['visuals_checked'] = checked
        if missing:
            items, crit = [], 0
            for rel, secs in sorted(missing.items()):
                key = rel[len('gamedata\\meshes\\'):-4]
                where = self.resolver.find_anywhere(rel)
                dis = [m for m, en in where if not en]
                names = ', '.join(sorted({x.name for x in secs})[:4]) + (' +%d' % (len(secs) - 4) if len(secs) > 4 else '')
                srcmods = sorted({(self.mod_of(x.mods[-1] if x.mods else x.src) or '?') for x in secs})
                self.expected['models'][key] = names
                line = '%s  <- [%s] set by %s' % (rel[9:], names, ', '.join(srcmods[:2]))
                if dis:
                    line += '  | file exists in DISABLED: %s' % ', '.join(dis[:2])
                items.append(line)
                if any(x.name.startswith(('wpn_', 'mag_', 'ammo_', 'af_', 'itm_', 'outfit', 'helm')) for x in secs):
                    crit += 1
            self.add(F('assets.missing_models', 'error' if crit else 'warn', 'assets',
                       '%d model file(s) referenced by configs are missing' % len(missing),
                       'Spawning, dropping or seeing an item whose model is missing crashes the game with "Can\'t find model file". '
                       'Sections that exist but are never spawned are harmless, so not every entry will crash.',
                       'For files that exist in a disabled mod: copy only those files into a small [NoDelete] mod. Otherwise point the '
                       'section\'s visual at an existing model with a DLTX patch (![section] / visual = ...).', items,
                       status='confirmed (missing); crash only if spawned'))
        if hud_missing:
            self.add(F('ltx.missing_hud', 'error', 'config', '%d item(s) point at a hud section that does not exist' % len(hud_missing),
                       'Equipping such a weapon crashes or shows nothing.', 'Usually a weapon pack disabled while its patch is enabled.', hud_missing[:80]))

    def check_ltx(self):
        if not self.ltx:
            return
        mp = self.ltx.missing_parents()
        if mp:
            items = ['[%s] : %s  (from %s)' % (s.name, p, self.mod_of(s.src) or s.src) for s, p in mp[:150]]
            self.add(F('ltx.missing_parent', 'warn', 'config', '%d section(s) inherit from a section that does not exist' % len(mp),
                       'Each one loses every value it expected from its parent (the engine logs a DLTX warning).',
                       'Usually a patch for a mod you do not have. Harmless if the item is never used.', items))
        inc = [i for i in self.ltx.issues if i['kind'] == 'missing_include']
        if inc:
            self.add(F('ltx.missing_include', 'warn', 'config', '%d #include line(s) point at missing files' % len(inc), '',
                       'The included settings never load.',
                       ['%s:%s -> %s (%s)' % (i['file'], i['line'], i['detail'], self.mod_of(i['file']) or '?') for i in inc[:80]]))
        tgt = [i for i in self.ltx.issues if i['kind'] == 'dltx_missing_target']
        if tgt and self.dev:
            self.add(F('ltx.dltx_missing_target', 'info', 'config', '%d DLTX edit(s) target sections that do not exist' % len(tgt), '',
                       'Harmless; the patch is for something not installed.',
                       ['![%s] in %s (%s)' % (i['detail'], i['file'], self.mod_of(i['file']) or '?') for i in tgt[:120]]))
        dup = [i for i in self.ltx.issues if i['kind'] == 'duplicate_section']
        self.stats['duplicate_sections'] = len(dup)
        if dup and self.dev:
            self.add(F('ltx.duplicate', 'info', 'config', '%d section(s) defined twice (the later one wins)' % len(dup), '',
                       'The engine aborts on true duplicates in one file chain; DLTX setups tolerate most. Listed for developers.',
                       ['[%s] %s vs %s' % (i['detail'], i['other'], i['file']) for i in dup[:120]]))
        unr = [i for i in self.ltx.issues if i['kind'] == 'unreadable']
        if unr:
            self.add(F('ltx.unreadable', 'warn', 'config', '%d config file(s) could not be read' % len(unr), '', '',
                       ['%s: %s' % (i['file'], i['detail']) for i in unr[:40]]))

    def check_functors(self):
        """Config keys like use1_functor = some_script.func must name a script that exists."""
        if not self.ltx:
            return
        bad = {}
        for s in self.ltx.sections.values():
            for k, (v, src) in s.keys.items():
                if (k.endswith('_functor') or k in ('script_binding',)) and v:
                    m = re.match(r'^([\w]+)\.[\w.]+$', v.strip())
                    if m and not self.vfs.exists('gamedata\\scripts\\%s.script' % m.group(1).lower()):
                        bad.setdefault(m.group(1), []).append('[%s] %s (%s)' % (s.name, k, self.mod_of(src) or src))
        if bad:
            items = ['%s.script missing: %s%s' % (scr, ', '.join(v[:3]), ' +%d' % (len(v) - 3) if len(v) > 3 else '') for scr, v in sorted(bad.items())]
            for scr in bad:
                self.expected['scripts'].add(scr)
            self.add(F('ltx.functor_script', 'warn', 'config', '%d script(s) named by item configs do not exist' % len(bad),
                       'Using those items (eat, use, open) calls a script that is not there: a Lua error, sometimes a crash.',
                       'Usually an addon whose script part is disabled.', items))

    def check_shaders(self):
        v = self.vfs
        found, broken = 0, []
        for rl in list(v.providers.keys()):
            if not rl.startswith('gamedata\\shaders\\') or not rl.endswith(('.ps', '.vs', '.gs', '.cs', '.h', '.hlsl', '.hs', '.ds')):
                continue
            found += 1
            try:
                txt = v.read(rl)
            except Exception:
                continue
            d = rl.rsplit('\\', 1)[0]
            for m in re.finditer(r'^\s*#include\s+"([^"]+)"', txt, re.M):
                inc = m.group(1).replace('/', '\\').lower()
                cand = os.path.normpath(d + '\\' + inc).replace('/', '\\') if '\\' in inc else d + '\\' + inc
                cand = cand.replace('\\\\', '\\')
                if not v.exists(cand) and not v.exists(d.rsplit('\\', 1)[0] + '\\' + inc):
                    broken.append('%s includes "%s" - not found (file from %s)' % (rl[9:], m.group(1), v.winner(rl)))
        self.stats['shader_files_checked'] = found
        if broken:
            self.add(F('shaders.missing_include', 'error', 'render', '%d shader file(s) include something that does not exist' % len(broken),
                       'The game fails to compile that shader at start-up and closes (the Oct 20 "ssr.h" crash was this).',
                       'Two shader packs mixed. Hide the stale file in MO2 (right-click the mod > Information > Filetree > Hide) '
                       'rather than disabling the mod, then delete appdata\\shaders_cache\\r4 only.', broken[:60]))

    def check_overrides(self):
        """Your own mods ([NoDelete] ...) that override a file which a mod below has updated since."""
        v = self.vfs
        stale, overlaps, detail = [], {}, {}
        user = [m for m in v.enabled_mods() if m.user and m.files]
        for m in user:
            for rl, (rel, size, mt) in m.files.items():
                prov = v.providers.get(rl, [])
                if m.name not in prov:
                    continue
                i = prov.index(m.name)
                others = [p for p in prov if p != m.name]
                if rl in v.base:
                    others.append('<base>')
                if others:
                    detail.setdefault(m.name, []).append([rel, prov[0] if i != 0 else None,
                                                          [p for p in prov[i + 1:]] + (['<base>'] if rl in v.base else [])])
                if i != 0 and rl.endswith(('.script', '.ltx', '.xml')):
                    stale.append('%s: your %s is itself overridden by %s (it does nothing)' % (rel, m.name, prov[0]))
                below = [p for p in prov[i + 1:] if not p.startswith('<')]
                if not below:
                    continue
                overlaps.setdefault(m.name, []).append((rl, below[0], i == 0))
                other = v.by_name[below[0]]
                omt = other.files[rl][2] if other.files and rl in other.files else 0
                # GAMMA's launcher re-extracts its mods on every update, so their file dates say nothing
                # about content age. Only compare dates when the overridden copy is also one of your mods.
                if omt and omt > mt + 60 and other.user and rl.endswith(('.script', '.ltx', '.xml')):
                    stale.append('%s: %s overrides %s, but that mod\'s copy is newer (%s vs yours %s)'
                                 % (rel, m.name, below[0], fmt_time(omt), fmt_time(mt)))
        if stale:
            self.add(F('mo2.stale_override', 'warn', 'mods', '%d of your patch file(s) may be outdated or shadowed' % len(stale),
                       'Your patch replaces a whole file. If the original mod was updated after you made the patch, your copy '
                       'silently drops that update; if another mod wins over yours, your fix is not active.',
                       'Compare the two files (the console shows both paths with --dev), re-apply your change to the new version.',
                       stale[:60], status='inferred from file dates'))
        self.stats['user_overrides'] = {k: len(v) for k, v in overlaps.items()}
        # Every file of your mods that another mod or the base game also ships:
        # [path, mod that beats yours (None = yours wins), [copies yours replaces, highest first]]
        self.stats['user_override_detail'] = detail
        if self.dev:
            losers = {}
            for rl, prov in v.providers.items():
                real = [p for p in prov if not p.startswith('<')]
                if len(real) > 1:
                    for p in real[1:]:
                        losers.setdefault(p, 0)
                        losers[p] += 1
            top = sorted(losers.items(), key=lambda kv: -kv[1])[:30]
            self.add(F('mo2.overlaps', 'info', 'mods', 'Mods that lose the most files to mods above them',
                       '%d files are provided by more than one enabled mod.' % sum(1 for p in v.providers.values() if len([x for x in p if not x.startswith('<')]) > 1),
                       'Normal for GAMMA (later patches win by design). Listed for developers.', ['%s: %d files overridden' % kv for kv in top]))

    def check_hidden(self):
        v = self.vfs
        st = self.ctx.load_state()
        prev = set(st.get('hidden_files', []))
        now, back = set(), []
        for m in v.enabled_mods():
            for h in m.hidden or []:
                key = '%s|%s' % (m.name, h.lower())
                now.add(key)
                if m.files and h.lower() in m.files:
                    back.append('%s: %s (hidden copy and a new un-hidden copy both exist)' % (m.name, h))
        gone = sorted(prev - now)
        if back:
            self.add(F('mo2.hidden_restored', 'warn', 'mods', '%d file(s) you hid in MO2 came back' % len(back),
                       'A mod update re-added a file you had hidden (MO2 keeps your .mohidden copy, but the new file is active).',
                       'Hide it again in MO2 (Filetree > Hide) if the reason still applies.', back))
        if prev and gone:
            self.add(F('mo2.hidden_gone', 'info', 'mods', '%d previously hidden file(s) are no longer hidden' % len(gone),
                       'A mod was reinstalled or updated and lost the hide.', 'Check whether you still need them hidden.',
                       [g.replace('|', ': ') for g in gone[:40]]))
        self.stats['hidden_files'] = len(now)
        self._hidden_now = sorted(now)

    def check_keys(self):
        p = os.path.join(self.ctx.mods_dir, '')  # placeholder for clarity
        axr = self.vfs.file_path('gamedata\\configs\\axr_options.ltx')
        binds = []
        if axr and os.path.isfile(axr):
            binds = mcm_binds(read_text(axr))
            self.stats['mcm_file'] = axr
        eng = engine_binds(self.ctx.user_ltx)
        cl = find_clashes(binds, eng, self.dev)
        self.stats['mcm_binds'] = len(binds)
        self.stats['engine_binds'] = len(eng)
        w = [t for l, t in cl if l == 'warn']
        i = [t for l, t in cl if l == 'info']
        dv = [t for l, t in cl if l == 'dev']
        if w:
            self.add(F('keys.clash', 'warn', 'keys', '%d key(s) bound to two mods with the same modifier and press type' % len(w),
                       'Both actions fire on the same press, or one blocks the other.',
                       'Change one of them in MCM (Esc > Mod Configuration).', w, status='confirmed in settings; in-game effect unverified'))
        if i:
            self.add(F('keys.overlap', 'info', 'keys', '%d key(s) shared with different press types or engine custom slots' % len(i),
                       'Usually fine (a tap and a hold are different), but some mods do not tell them apart.',
                       'Move one if you notice both firing.', i, status='inferred'))
        if dv:
            self.add(F('keys.engine_shared', 'info', 'keys', '%d MCM key(s) also used by an engine action' % len(dv), '', 'Listed for developers.', dv))
        off = [b['path'] for b in binds if not b['enabled']]
        if off and self.dev:
            self.add(F('keys.disabled', 'info', 'keys', '%d keybind(s) belong to features switched off in MCM' % len(off), '', '', off))
        used = {(b['dik'], b['mod']) for b in binds} | {(d, 0) for d, _ in eng}
        free = [DIK[c] for c in (210, 211, 201, 209, 199, 207, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88, 71, 72, 73, 75, 76, 77, 79, 80, 81)
                if (c, 0) not in used]
        self.stats['free_keys'] = free

    def check_user_ltx(self):
        p = self.ctx.user_ltx
        if not os.path.isfile(p):
            self.add(F('settings.no_user_ltx', 'info', 'settings', 'user.ltx not found', p, 'Normal before the first launch.'))
            return
        vals = read_user_ltx(p)
        self.stats['user_ltx_mtime'] = fmt_time(os.path.getmtime(p))
        pins = self.ctx.settings.get('pins', {})
        drift, gone = [], []
        for k, want in pins.items():
            have = vals.get(k)
            if have is None:
                gone.append('%s (pinned to %s) is not in user.ltx' % (k, want))
            elif str(have).strip() != str(want).strip():
                drift.append('%s is %s, you chose %s' % (k, have, want))
        if gone:
            # the engine only writes commands it knows, so a missing key usually means the engine dropped it
            self.add(F('settings.pin_gone', 'info', 'settings', '%d pinned setting(s) no longer exist in user.ltx' % len(gone),
                       'The engine writes every console command it knows into user.ltx, so a missing one was most likely removed '
                       'by an engine (Modded Exes) update.',
                       'Remove the pin from the console\'s settings.json ("pins"). If the engine still has it, set it in the console (~) and quit normally.', gone))
        if drift:
            self.add(F('settings.pin_drift', 'warn', 'settings', '%d setting(s) changed from the value you chose' % len(drift),
                       'These are pinned in the console\'s settings.json ("pins"). Something (a reset, an update, a script) changed them.',
                       'Set them again in the console (~) and quit normally so user.ltx is saved. Remove the pin if you changed it on purpose.', drift))
        bad = []
        for k, (lo, hi) in KNOWN_RANGES.items():
            if k in vals:
                try:
                    x = float(vals[k].split()[0])
                    if x < lo or x > hi:
                        bad.append('%s = %s (valid %s..%s)' % (k, vals[k], lo, hi))
                except ValueError:
                    pass
        if bad:
            self.add(F('settings.out_of_range', 'warn', 'settings', '%d setting(s) are outside the range the engine accepts' % len(bad),
                       'The engine ignores them at start-up and logs "Invalid syntax".', 'Fix the value in the console.', bad))
        self.stats['user_ltx'] = {k: vals.get(k) for k in ('scheduler_batch_size', 'lua_parallel_gcstep', 'r__framelimit', 'rs_v_sync',
                                                           'r__detail_density', 'r__detail_radius', 'vid_mode', 'texture_lod',
                                                           'r2_ssao', 'snd_efx', 'mt_update_weapon_sounds', 'r__supersample') if k in vals}

    def check_commandline(self):
        rl = 'commandline.txt'
        p = self.vfs.file_path(rl) or os.path.join(self.ctx.anomaly_root, 'commandline.txt')
        if not os.path.isfile(p):
            return
        args = read_text(p).split()
        self.stats['commandline'] = args
        unk = [a for a in args if a.lower() not in KNOWN_ARGS and not a.startswith('-smap')]
        if unk:
            self.add(F('settings.cmdline_unknown', 'info', 'settings', 'Unfamiliar launch option(s): ' + ' '.join(unk),
                       'From %s. Not necessarily wrong; this console does not know them.' % p, ''))

    def check_overwrite(self):
        ow = self.vfs.overwrite_files
        real = {k: v for k, v in ow.items() if not k.startswith(('commandline.txt',))}
        if not real:
            return
        scripts = [v[0] for k, v in real.items() if k.startswith('gamedata\\')]
        self.stats['overwrite_files'] = len(real)
        if scripts:
            self.add(F('mo2.overwrite', 'info', 'mods', '%d game file(s) sit in MO2\'s overwrite folder' % len(scripts),
                       'Files there beat every mod. Tools or the game wrote them; they are easy to forget.',
                       'In MO2, right-click Overwrite > Create mod, so they are visible and can be turned off.', sorted(scripts)[:40]))

    def check_disk(self):
        for label, path in (('game drive', self.ctx.anomaly_root), ('GAMMA drive', self.ctx.gamma_root)):
            try:
                u = shutil.disk_usage(path)
            except OSError:
                continue
            self.stats['free_' + label.split()[0]] = human_size(u.free)
            if u.free < 10 * 1024 ** 3:
                self.add(F('sys.disk', 'warn', 'system', 'Low disk space on the %s (%s free)' % (label, human_size(u.free)),
                           'Saves, shader cache and the page file need room. Under ~10 GB, saving can fail or the game can crash.',
                           'Free some space.'))
        sc = os.path.join(self.ctx.appdata, 'shaders_cache')
        if os.path.isdir(sc):
            n, size = 0, 0
            for root, _, files in os.walk(sc):
                for f in files:
                    n += 1
                    try:
                        size += os.path.getsize(os.path.join(root, f))
                    except OSError:
                        pass
            self.stats['shader_cache'] = '%d files, %s' % (n, human_size(size))
        sv = self.ctx.saves_dir
        if os.path.isdir(sv):
            saves = [f for f in os.listdir(sv) if f.lower().endswith('.scop')]
            self.stats['saves'] = len(saves)
            size = sum(os.path.getsize(os.path.join(sv, f)) for f in os.listdir(sv) if os.path.isfile(os.path.join(sv, f)))
            self.stats['saves_size'] = human_size(size)
            if len(saves) > 150:
                self.add(F('saves.many', 'info', 'saves', '%d save files' % len(saves),
                           'A very long save list makes the Load menu slow to open.', 'Move old saves to a backup folder.'))

    def check_engine(self):
        st = self.ctx.load_state()
        ver = st.get('last_engine_version')
        self.stats['engine'] = ver
        if self.ctx.settings.get('online_checks'):
            try:
                import urllib.request
                req = urllib.request.Request('https://api.github.com/repos/themrdemonized/xray-monolith/releases/latest',
                                             headers={'User-Agent': 'loveless-mod-console', 'Accept': 'application/vnd.github+json'})
                with urllib.request.urlopen(req, timeout=6) as r:
                    tag = json.loads(r.read().decode('utf-8')).get('tag_name', '')
                self.stats['engine_latest'] = tag
                if ver and tag and _ver_tuple(tag) > _ver_tuple(ver):
                    self.add(F('engine.update', 'info', 'engine', 'Newer Modded Exes available: %s (you have %s)' % (tag, ver),
                               'GAMMA ships its own engine build and the launcher may put it back.',
                               'Optional. Back up Anomaly\\bin before trying it.'))
            except Exception as e:
                self.stats['engine_latest'] = 'check failed: %s' % e

    # ---------------------------------------------------------------- output
    def summary(self):
        cnt = {l: sum(1 for f in self.findings if f['level'] == l) for l in ('error', 'warn', 'info')}
        return {'counts': cnt, 'stats': self.stats, 'timings': self.timings, 'findings': self.findings,
                'expected': {'models': self.expected['models'], 'scripts': sorted(self.expected['scripts'])},
                'when': time.strftime('%Y-%m-%d %H:%M:%S')}

    def exit_code(self):
        if any(f['level'] == 'error' for f in self.findings):
            return 2
        if any(f['level'] == 'warn' for f in self.findings):
            return 1
        return 0


# ---------------------------------------------------------------------------------------------
def _ver_tuple(s):
    return tuple(int(x) for x in re.findall(r'\d+', s)[:4])


def _launcher_list(path):
    out = {}
    try:
        lines = read_text(path).splitlines()
    except OSError:
        return out
    for n, line in enumerate(lines, 1):
        f = line.split('\t')
        if len(f) < 4:
            continue
        name, author = f[3], f[2]
        out[name.strip().lower()] = {'n': n, 'name': name, 'author': author, 'folder': '%d-%s%s' % (n, name, author),
                                     'file': f[5].strip() if len(f) > 5 else '', 'md5': f[6].strip() if len(f) > 6 else ''}
    return out


def read_user_ltx(path):
    vals = {}
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line or line.startswith(('bind ', 'bind_sec', 'unbindall', 'cfg_load')):
            continue
        k, _, v = line.partition(' ')
        vals[k] = v.strip()
    return vals


def engine_binds(user_ltx):
    out = []
    try:
        text = read_text(user_ltx)
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r'^bind(?:_sec)?\s+(\S+)\s+(\S+)', line.strip())
        if m and m.group(2) in KNAME:
            out.append((KNAME[m.group(2)], m.group(1)))
    return out


def mcm_binds(text):
    """Pull keybinds out of axr_options.ltx [mcm]. Returns dicts: path, dik, mod (0-3), press (0-2), enabled."""
    vals = {}
    for line in text.splitlines():
        if '=' not in line:
            continue
        k, v = line.split('=', 1)
        k, v = k.strip(), v.strip()
        if '/' in k:
            vals[k] = v
    out = []
    skip = re.compile(r'^(modifier|second_key|modk|mode|enable|enabled|flag|use_|blacklist)|(^|_)(modifier\w*|second_key\w*|modk\w*|mode|enable|enabled|flag|toggle)$')
    for k, v in vals.items():
        d, _, leaf = k.rpartition('/')
        ll = leaf.lower()
        if not re.search(r'key|bind|hotkey', ll) or skip.search(ll) or 'record_on' in ll:
            continue
        if not re.match(r'^-?\d+$', v):
            continue
        dik = int(v)
        if dik <= 0 or dik not in DIK:
            continue
        sfx = ''
        m = re.match(r'^(?:keybind|key_bind|bind|key|hotkey)(_.+)$', ll)
        if m:
            sfx = m.group(1)
        stem = re.sub(r'_?(keybind|key_bind|bind|key|hotkey)$', '', ll)
        plain = ll in ('keybind', 'key', 'bind', 'hotkey', 'key_bind')

        def first(*names):
            for n in names:
                if n is None:
                    continue
                x = vals.get(d + '/' + n)
                if x is not None and re.match(r'^\d+$', x):
                    return int(x)
            return None
        mod = first('modifier' + sfx, 'modk' + sfx, stem + '_modifier' if stem else None, stem + '_modk' if stem else None,
                    'modifier', 'modk')
        press = first('second_key' + sfx, stem + '_second_key' if stem else None, stem + '_mode' if stem else None,
                      'second_key' if (plain or sfx) else None, 'mode' if plain else None)
        en = vals.get(d + '/enable', vals.get(d + '/enabled', 'true')).lower() not in ('false', '0')
        out.append({'path': k, 'dik': dik, 'mod': mod if mod in MODS else 0, 'press': press if press in PRESS else 0, 'enabled': en})
    return out


def _label(b, press=None):
    p = b['press'] if press is None else press
    return '%s%s%s' % (PRESS.get(p, ''), MODS.get(b['mod'], ''), DIK.get(b['dik'], str(b['dik'])))


def find_clashes(binds, engine, dev=False):
    """-> list of (level, text). warn: same key+modifier+press in two mods. info: single vs hold/double on the same
    key, or an MCM key on an engine 'custom' slot. dev only: MCM key shared with a normal engine action."""
    eng = {}
    for dik, action in engine:
        eng.setdefault(dik, []).append(action)
    groups = {}
    for b in binds:
        if b['enabled']:
            groups.setdefault((b['dik'], b['mod']), []).append(b)
    out = []
    for (dik, mod), bs in sorted(groups.items()):
        owners = {x['path'].split('/')[0] for x in bs}
        e = eng.get(dik, []) if mod == 0 else []
        etxt = ('  (engine: %s)' % ', '.join(e)) if e else ''
        by_press = {}
        for b in bs:
            by_press.setdefault(b['press'], []).append(b)
        done = False
        for press, same in sorted(by_press.items()):
            if len({x['path'].split('/')[0] for x in same}) > 1:
                out.append(('warn', '%s: %s%s' % (_label(same[0]), ', '.join(x['path'] for x in same), etxt)))
                done = True
        if not done and len(owners) > 1:
            out.append(('info', '%s on %s: %s (different press types; may still overlap)%s' % (
                MODS.get(mod, ''), DIK.get(dik), ', '.join('%s %s' % (x['path'], (PRESS.get(x['press']) or 'single ').strip()) for x in bs), etxt)))
        if mod == 0 and e and 0 in by_press:
            custom = [a for a in e if a.startswith('custom')]
            for b in by_press[0]:
                if custom and dev:
                    out.append(('dev', '%s: %s and engine slot %s' % (DIK.get(dik), b['path'], ', '.join(custom))))
                elif dev:
                    out.append(('dev', '%s: %s shares the key with engine action %s (usually by design)' % (DIK.get(dik), b['path'], ', '.join(e))))
    return out
