"""Finding things on a stranger's PC: Steam libraries, Documents (incl. OneDrive), AppData, LocalLow.

Nothing here assumes a drive letter or a user name. Every lookup degrades to None instead of raising.
"""
import os, re

from .util import IS_WIN


# ------------------------------------------------------------------ Windows known folders
def documents_dir():
    """The real Documents folder, following OneDrive / folder redirection."""
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # CSIDL_PERSONAL = 5, SHGFP_TYPE_CURRENT = 0
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return buf.value
        except Exception:
            pass
    home = os.path.expanduser('~')
    for c in (os.path.join(home, 'Documents'), os.path.join(home, 'OneDrive', 'Documents')):
        if os.path.isdir(c):
            return c
    return os.path.join(home, 'Documents')


def my_games_dir(*parts):
    return os.path.join(documents_dir(), 'My Games', *parts)


def appdata(*parts):
    return os.path.join(os.environ.get('APPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Roaming'), *parts)


def local_appdata(*parts):
    return os.path.join(os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local'), *parts)


def locallow(*parts):
    base = os.path.join(os.path.dirname(local_appdata()), 'LocalLow')
    return os.path.join(base, *parts)


def temp_dir(*parts):
    return os.path.join(os.environ.get('TEMP') or local_appdata('Temp'), *parts)


def crash_dump_dir():
    """Where Windows Error Reporting LocalDumps writes by default."""
    return local_appdata('CrashDumps')


# ------------------------------------------------------------------ Steam
def _reg_value(root, key, name):
    if not IS_WIN:
        return None
    try:
        import winreg
        with winreg.OpenKey(root, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except Exception:
        return None


def steam_root():
    """Steam's install folder from the registry, else the usual spots. None if Steam isn't installed."""
    cands = []
    if IS_WIN:
        import winreg
        cands.append(_reg_value(winreg.HKEY_CURRENT_USER, r'Software\Valve\Steam', 'SteamPath'))
        cands.append(_reg_value(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node\Valve\Steam', 'InstallPath'))
        cands.append(_reg_value(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Valve\Steam', 'InstallPath'))
        pf86 = os.environ.get('ProgramFiles(x86)') or r'C:\Program Files (x86)'
        cands.append(os.path.join(pf86, 'Steam'))
    else:
        cands += [os.path.expanduser('~/.steam/steam'), os.path.expanduser('~/.local/share/Steam')]
    for c in cands:
        if c and os.path.isdir(c):
            return os.path.normpath(c)
    return None


def parse_vdf(text):
    """Minimal Valve KeyValues parser (enough for libraryfolders.vdf and appmanifest_*.acf)."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack = [{}]
    key = None
    for s, brace in tokens:
        if brace == '{':
            d = {}
            if key is not None:
                stack[-1][key] = d
            stack.append(d)
            key = None
        elif brace == '}':
            if len(stack) > 1:
                stack.pop()
            key = None
        else:
            s = s.replace('\\\\', '\\')
            if key is None:
                key = s
            else:
                stack[-1][key] = s
                key = None
    return stack[0]


def steam_libraries(root=None):
    """Every Steam library folder (the 'steamapps' parent), main install first."""
    root = root or steam_root()
    libs = []
    if root:
        libs.append(root)
        vdf = os.path.join(root, 'steamapps', 'libraryfolders.vdf')
        try:
            with open(vdf, encoding='utf-8', errors='replace') as fh:
                data = parse_vdf(fh.read())
            lf = data.get('libraryfolders') or data.get('LibraryFolders') or {}
            for k, v in lf.items():
                p = v.get('path') if isinstance(v, dict) else (v if k.isdigit() else None)
                if p and os.path.isdir(p):
                    libs.append(os.path.normpath(p))
        except OSError:
            pass
    out, seen = [], set()
    for l in libs:
        if l.lower() not in seen:
            seen.add(l.lower())
            out.append(l)
    return out


def find_steam_game(appid=None, folder_names=(), root=None):
    """-> install folder of a Steam game, by app id (appmanifest) or by its steamapps\\common folder name."""
    for lib in steam_libraries(root):
        sa = os.path.join(lib, 'steamapps')
        if appid:
            acf = os.path.join(sa, 'appmanifest_%s.acf' % appid)
            if os.path.isfile(acf):
                try:
                    with open(acf, encoding='utf-8', errors='replace') as fh:
                        st = parse_vdf(fh.read()).get('AppState', {})
                    d = os.path.join(sa, 'common', st.get('installdir', ''))
                    if st.get('installdir') and os.path.isdir(d):
                        return d
                except OSError:
                    pass
        for n in folder_names:
            d = os.path.join(sa, 'common', n)
            if os.path.isdir(d):
                return d
    return None


def steam_app_manifest(appid, root=None):
    """-> dict from appmanifest_<appid>.acf (buildid, LastUpdated, AutoUpdateBehavior...), or {}."""
    for lib in steam_libraries(root):
        acf = os.path.join(lib, 'steamapps', 'appmanifest_%s.acf' % appid)
        if os.path.isfile(acf):
            try:
                with open(acf, encoding='utf-8', errors='replace') as fh:
                    return parse_vdf(fh.read()).get('AppState', {})
            except OSError:
                pass
    return {}


def workshop_dir(appid, root=None):
    for lib in steam_libraries(root):
        d = os.path.join(lib, 'steamapps', 'workshop', 'content', str(appid))
        if os.path.isdir(d):
            return d
    return None


def steam_user_ids(root=None):
    """SteamID64s seen in loginusers.vdf (used only to scrub them out of shared reports)."""
    root = root or steam_root()
    ids = []
    if root:
        try:
            with open(os.path.join(root, 'config', 'loginusers.vdf'), encoding='utf-8', errors='replace') as fh:
                ids = [k for k in parse_vdf(fh.read()).get('users', {}) if k.isdigit()]
        except OSError:
            pass
    return ids


def first_existing(*cands):
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None
