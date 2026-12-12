"""Static checks on the native DLLs Kenshi loads beside its .mod files (RE_Kenshi plugins, .asi files, proxy loaders).

Nothing here runs or loads a DLL: it only reads the PE import table and searches the bytes.
- imports(path): the DLL names a PE file imports (what Windows must find before the plugin can start).
- unresolved(path, folders): imports found in none of the folders, System32, or the API-set names Windows maps itself.
- asi_loaders(game_dir): proxy DLLs in the game folder that load every *.asi there (two of them load each .asi twice).
"""
import os
import struct

# Proxy names an ASI loader is usually shipped as (Ultimate ASI Loader, kapaer's Kenshi CTD fix, others).
PROXY_NAMES = ('dinput8.dll', 'winmm.dll', 'version.dll', 'dsound.dll', 'd3d9.dll', 'd3d11.dll', 'dxgi.dll',
               'xinput1_3.dll', 'winhttp.dll', 'wininet.dll', 'binkw64.dll')


def _sections(b):
    pe = struct.unpack_from('<I', b, 0x3c)[0]
    if b[pe:pe + 4] != b'PE\0\0':
        raise ValueError('not a PE file')
    nsec = struct.unpack_from('<H', b, pe + 6)[0]
    opt = pe + 24
    magic = struct.unpack_from('<H', b, opt)[0]
    so = opt + struct.unpack_from('<H', b, pe + 20)[0]
    secs = [struct.unpack_from('<8sIIII', b, so + i * 40) for i in range(nsec)]
    dd = opt + (112 if magic == 0x20b else 96)
    return secs, dd


def _off(secs, rva):
    for _n, vsize, va, rsize, raw in secs:
        if va <= rva < va + max(vsize, rsize):
            return rva - va + raw
    return None


def _cstr(b, o):
    e = b.index(b'\0', o)
    return b[o:e].decode('ascii', 'replace')


def imports(path):
    """Imported DLL names, in table order (delay-loaded ones too). [] when the file is not a readable PE."""
    try:
        with open(path, 'rb') as fh:
            b = fh.read()
        secs, dd = _sections(b)
    except (OSError, ValueError, struct.error):
        return []
    out = []
    for slot, size in ((1, 20), (13, 32)):            # 1 = import table, 13 = delay-load import table
        rva = struct.unpack_from('<I', b, dd + slot * 8)[0]
        o = _off(secs, rva) if rva else None
        while o is not None and o + size <= len(b):
            name_rva = struct.unpack_from('<I', b, o + (12 if slot == 1 else 4))[0]
            if not name_rva:
                break
            no = _off(secs, name_rva)
            if no is None:
                break
            try:
                out.append(_cstr(b, no))
            except ValueError:
                break
            o += size
    return out


def _system_dirs():
    win = os.environ.get('SystemRoot') or os.environ.get('windir') or r'C:\Windows'
    return [os.path.join(win, 'System32'), win]


def unresolved(path, folders):
    """Imports of `path` that are in none of `folders` (searched in order) nor the Windows folders.
    api-ms-win-* / ext-ms-* are API sets Windows resolves itself."""
    look = [f for f in folders if f] + _system_dirs()
    have = {}
    for d in look:
        try:
            for f in os.listdir(d):
                have.setdefault(f.lower(), d)
        except OSError:
            pass
    out = []
    for dll in imports(path):
        low = dll.lower()
        if low.startswith(('api-ms-win-', 'ext-ms-')) or low in have:
            continue
        out.append(dll)
    return out


def asi_loaders(game_dir):
    """[file name] of proxy DLLs in the game folder whose bytes mention ".asi" (they load every .asi file there)."""
    out = []
    try:
        names = os.listdir(game_dir)
    except OSError:
        return out
    for f in names:
        if f.lower() not in PROXY_NAMES:
            continue
        try:
            with open(os.path.join(game_dir, f), 'rb') as fh:
                data = fh.read()
        except OSError:
            continue
        if b'.asi' in data.lower() or b'.\x00a\x00s\x00i\x00' in data.lower():
            out.append(f)
    return sorted(out, key=str.lower)
