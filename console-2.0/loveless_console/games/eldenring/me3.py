"""Reading an Elden Ring + me3 (Mod Engine 3) install: profiles, ini files, the Steam manifest, saves, DLL version strings.

Everything here only reads files. Paths in profiles are relative to the profile's own folder, as me3 reads them.
"""
import os, re, time, hashlib

APPID = '1245620'
DLC_DEPOT = '2778580'                  # Shadow of the Erdtree
# eldenring.exe file version -> patch. Only pairs confirmed from patch notes / patch tools.
EXE_TO_PATCH = {'2.7.0.0': '1.17', '2.7.1.0': '1.17.1', '2.7.2.0': '1.17.2'}
# what a Convergence release was made for: (version.txt prefix, exe version prefix, patch)
PAIRINGS = [('3.0.4', '2.7.2.', '1.17.2')]
STOCK_GAME_FILES = {'eldenring.exe', 'start_protected_game.exe', 'steam_api64.dll', 'amd_ags_x64.dll', 'bink2w64.dll',
                    'eossdk-win64-shipping.dll', 'eossdk-win64-shipping.so', 'oo2core_6_win64.dll'}
LOADER_DIRS = ('mods', 'modengine2', 'mod', 'SeamlessCoop', 'me3')


def patch_label(exe_ver):
    return ('patch %s' % EXE_TO_PATCH[exe_ver]) if exe_ver in EXE_TO_PATCH else 'patch not in the table'


def read_ini(path):
    """{ 'section.key': value } (keys without a section stay bare). Repeated keys are joined with ' | '."""
    out, sec = {}, ''
    try:
        with open(path, encoding='utf-8-sig', errors='replace') as fh:
            for line in fh:
                x = line.strip()
                if not x or x[0] in ';#':
                    continue
                m = re.match(r'^\[(.+)\]$', x)
                if m:
                    sec = m.group(1)
                    continue
                if '=' not in x or x.index('=') < 1:
                    continue
                k, v = x.split('=', 1)
                key = (sec + '.' + k.strip()) if sec else k.strip()
                v = v.strip()
                out[key] = (out[key] + ' | ' + v) if key in out else v
    except OSError:
        pass
    return out


def ini_get(ini, key):
    for k, v in ini.items():
        if k.lower() == key.lower() or k.lower().endswith('.' + key.lower()):
            return v
    return None


class Profile:
    """A me3 profile (.me3, TOML). Only what the console needs: savefile, [[natives]] paths, [[package]] paths."""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        self.savefile = ''
        self.natives, self.packages, self.keys = [], [], {}
        self.ok = False
        if not path or not os.path.isfile(path):
            return
        base, cur = os.path.dirname(path), ''
        try:
            with open(path, encoding='utf-8-sig', errors='replace') as fh:
                for line in fh:
                    x = line.strip()
                    if not x or x.startswith('#'):
                        continue
                    m = re.match(r'^\[\[\s*([\w.\-]+)\s*\]\]', x) or re.match(r'^\[\s*([\w.\-]+)\s*\]', x)
                    if m:
                        cur = m.group(1).lower()
                        continue
                    m = re.match(r'^([\w\-]+)\s*=\s*(.+?)\s*(#.*)?$', x)
                    if not m:
                        continue
                    k, v = m.group(1), m.group(2).strip().strip('"\'')
                    if not cur:
                        self.keys[k] = v
                        if k.lower() == 'savefile':
                            self.savefile = v
                    elif k.lower() == 'path':
                        full = os.path.normpath(os.path.join(base, v.replace('\\', os.sep).replace('/', os.sep)))
                        if cur == 'natives':
                            self.natives.append(full)
                        elif cur in ('package', 'packages'):
                            self.packages.append(full)
                    else:
                        self.keys[cur + '.' + k] = v
            self.ok = True
        except OSError:
            pass

    def native_names(self):
        return [os.path.basename(n) for n in self.natives]


def profile_from_cmdline(cmdline, mod_root):
    """The .me3 profile named on an me3.exe command line (launch -p ".\\me3\\x.me3" / --profile x.me3)."""
    m = re.search(r'(?:^|\s)(?:-p|--profile)\s+(?:"([^"]+\.me3)"|(\S+\.me3))', cmdline or '', re.I)
    if not m:
        return None
    p = m.group(1) or m.group(2)
    if not os.path.isabs(p) and mod_root:
        p = os.path.normpath(os.path.join(mod_root, re.sub(r'^\.[\\/]', '', p).replace('\\', os.sep)))
    return p


def steam_manifest(game_dir):
    """{'build', 'updated', 'auto_update', 'dlc'} from appmanifest_1245620.acf next to the game (empty values if not found)."""
    r = {'build': '', 'updated': '', 'auto_update': '', 'dlc': False}
    if not game_dir:
        return r
    steamapps = os.path.normpath(os.path.join(game_dir, '..', '..', '..'))
    acf = os.path.join(steamapps, 'appmanifest_%s.acf' % APPID)
    try:
        with open(acf, encoding='utf-8', errors='replace') as fh:
            txt = fh.read()
    except OSError:
        return r
    m = re.search(r'"buildid"\s+"(\d+)"', txt)
    r['build'] = m.group(1) if m else ''
    m = re.search(r'"LastUpdated"\s+"(\d+)"', txt)
    r['updated'] = time.strftime('%Y-%m-%d %H:%M', time.localtime(int(m.group(1)))) if m else ''
    m = re.search(r'"AutoUpdateBehavior"\s+"(\d+)"', txt)
    r['auto_update'] = m.group(1) if m else ''
    r['dlc'] = ('"%s"' % DLC_DEPOT) in txt
    return r


AUTO_UPDATE = {'0': 'always keep this game updated', '1': 'only update when launched', '2': 'high priority'}


def file_sig(p):
    try:
        st = os.stat(p)
        return '%d|%s' % (st.st_size, time.strftime('%Y%m%d%H%M%S', time.gmtime(st.st_mtime)))
    except OSError:
        return ''


def text_hash(p):
    try:
        with open(p, 'rb') as fh:
            return hashlib.sha1(fh.read()).hexdigest()[:12]
    except OSError:
        return ''


def dll_game_versions(path):
    """Game versions a DLL names inside itself ('2.7.2.0'...): the builds it has a table for."""
    try:
        with open(path, 'rb') as fh:
            data = fh.read()
    except OSError:
        return []
    return sorted({m.decode() for m in re.findall(rb'(?<![\d.])2\.\d{1,2}\.\d\.\d(?![\d.])', data)})


def save_class(name):
    """vanilla (.sl2), modded (ER0000.<anything else>), other."""
    if re.search(r'\.sl2(\.bak)?$', name, re.I):
        return 'vanilla'
    if re.match(r'^ER\d{4}\.', name, re.I):
        return 'modded'
    return 'other'


def save_roots(appdata_er):
    """%APPDATA%\\EldenRing\\<17-digit Steam id> folders."""
    out = []
    try:
        for d in sorted(os.listdir(appdata_er)):
            if re.fullmatch(r'\d{17}', d) and os.path.isdir(os.path.join(appdata_er, d)):
                out.append(os.path.join(appdata_er, d))
    except OSError:
        pass
    return out


def graphics_config(appdata_er):
    """Leaf elements of GraphicsConfig.xml as {name: value}."""
    p = os.path.join(appdata_er or '', 'GraphicsConfig.xml')
    out = {}
    try:
        import xml.etree.ElementTree as ET
        root = ET.parse(p).getroot()
        for el in root.iter():
            if len(el) == 0 and el is not root:
                out[el.tag] = (el.text or '').strip()
    except Exception:
        pass
    return out


def newest_files(folder, rx, n=1, max_age_days=None):
    """The n newest files in folder whose name matches rx (newest first)."""
    out = []
    try:
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            if re.search(rx, f, re.I) and os.path.isfile(p):
                out.append((os.path.getmtime(p), p))
    except OSError:
        return []
    out.sort(reverse=True)
    if max_age_days is not None:
        cut = time.time() - max_age_days * 86400
        out = [x for i, x in enumerate(out) if i == 0 or x[0] >= cut]
    return [p for _, p in out[:n]]


def me3_info_log_dirs(text):
    """Log folders named in the output of `me3.exe info`."""
    out = []
    lines = (text or '').splitlines()
    for i, l in enumerate(lines):
        if re.search(r'logs? directory', l, re.I):
            for j in (i, i + 1):
                if j < len(lines):
                    m = re.search(r'[A-Za-z]:\\[^\r\n"|]+', lines[j])
                    if m:
                        d = m.group(0).strip().rstrip('│┃ .')
                        if d not in out:
                            out.append(d)
                        break
    return out
