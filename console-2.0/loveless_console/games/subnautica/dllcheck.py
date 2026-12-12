"""Plugin DLLs against the code they call, before the game starts (read-only).

A Subnautica plugin calls into the game (Assembly-CSharp, Assembly-CSharp-firstpass), into Nautilus and often into other
plugins (SuitLib, ECCLibrary, a library mod). When one of those is updated and drops a type or changes a method, the plugin
throws TypeLoadException / MissingMethodException when that code runs: at start-up (the plugin does not start) or, worse,
inside a loading routine (the save load hangs). This reads every plugin's references and looks each one up in the
assembly it names, so those breaks show before launch. Uses the RimWorld pack's ECMA-335 reader.

Not checked: members inherited from Unity or .NET types, generic instantiations, Harmony patches that find methods by name.
"""
import collections, os

from loveless_console.games.rimworld import dotnet

GAME_ASMS = ('Assembly-CSharp', 'Assembly-CSharp-firstpass')


def asm_name(md):
    """The assembly's own name ('Nautilus'), or ''."""
    try:
        return md.s(md.t[0x20][0][7]) if md.t.get(0x20) else ''
    except (IndexError, KeyError, ValueError):
        return ''


def _dlls(folder):
    out = []
    for root, dirs, files in os.walk(folder or ''):
        dirs[:] = [d for d in dirs if not d.startswith('.')]
        for f in files:
            if f.lower().endswith('.dll'):
                out.append(os.path.join(root, f))
    return sorted(out)


def _names_in(folder):
    try:
        return {f[:-4].lower() for f in os.listdir(folder or '') if f.lower().endswith('.dll')}
    except OSError:
        return set()


def scan(game_dir, plugins_dir, progress=None, owner_of=None):
    """-> {'dlls': n, 'plugins': {path: info}, 'missing_types': [...], 'missing_members': [...], 'missing_asms': [...],
          'nsmap': {namespace: owner}, 'unreadable': [...], 'game_index': bool}.
    owner_of(path) -> a display name (the Vortex mod the file came from); default: the folder under plugins."""
    say = progress or (lambda s: None)
    owner_of = owner_of or (lambda p: _top(plugins_dir, p))
    managed = os.path.join(game_dir or '', 'Subnautica_Data', 'Managed')
    known = _names_in(managed) | _names_in(os.path.join(game_dir or '', 'BepInEx', 'core')) | \
        _names_in(os.path.join(game_dir or '', 'BepInEx', 'patchers'))
    out = {'dlls': 0, 'missing_types': [], 'missing_members': [], 'missing_asms': [], 'nsmap': {}, 'unreadable': [],
           'game_index': False, 'by_asm': {}}
    mds, by_name = {}, {}
    files = _dlls(plugins_dir)
    say('reading %d plugin DLLs' % len(files))
    for f in files:
        try:
            md = dotnet.MD(f)
        except Exception:
            # native DLLs (no CLI header) sit next to some plugins; anything else unreadable is worth a line
            if not _native(f):
                out['unreadable'].append(_rel(plugins_dir, f))
            continue
        mds[f] = md
        n = asm_name(md)
        if n:
            by_name.setdefault(n.lower(), f)
    out['dlls'] = len(mds)
    known |= set(by_name)
    # which assemblies anyone calls into: index those (the game's two, Nautilus, library plugins)
    wanted = set()
    for md in mds.values():
        for n, _ in dotnet.asm_refs(md):
            wanted.add(n)
    idx = {}
    for g in GAME_ASMS:
        p = os.path.join(managed, g + '.dll')
        if os.path.isfile(p) and g in wanted:
            say('indexing %s' % g)
            try:
                idx[g] = dotnet.build_game_index(dotnet.MD(p))
            except Exception:
                pass
    out['game_index'] = 'Assembly-CSharp' in idx
    for n in sorted(wanted):
        f = by_name.get(n.lower())
        if f and n not in idx:
            try:
                idx[n] = dotnet.build_game_index(mds[f])
            except Exception:
                pass
    merged = {}
    for n in list(GAME_ASMS) + sorted(k for k in idx if k not in GAME_ASMS):
        for t, v in idx.get(n, {}).items():
            merged.setdefault(t, v)
    ns_owner = collections.defaultdict(set)
    say('checking references')
    for f, md in mds.items():
        who = owner_of(f)
        rel = _rel(plugins_dir, f)
        for ns in dotnet.namespaces(md):
            if ns:
                ns_owner[ns].add(who)
        for n, v in dotnet.asm_refs(md):
            if n.lower() not in known and not n.lower().startswith(('system', 'microsoft', 'mscorlib', 'netstandard')):
                out['missing_asms'].append({'mod': who, 'file': rel, 'asm': n, 'ver': v})
        r = check(md, idx, merged)
        for asm, t in r['types']:
            out['missing_types'].append({'mod': who, 'file': rel, 'asm': asm, 'what': t})
        for asm, m in r['members']:
            out['missing_members'].append({'mod': who, 'file': rel, 'asm': asm, 'what': m})
    out['nsmap'] = {ns: next(iter(o)) for ns, o in ns_owner.items() if len(o) == 1}
    return out


def check(md, idx, merged=None):
    """References from one DLL into the indexed assemblies that are not there. -> {'types': [(asm, name)], 'members': [...]}"""
    merged = merged if merged is not None else {}
    out = {'types': [], 'members': []}
    asm_of = {}
    for i in range(1, len(md.t[0x01]) + 1):
        a = md.typeref_asm(i)
        if a in idx:
            asm_of[i] = a
            n = md.typeref_name(i)
            if n not in idx[a]:
                out['types'].append((a, n))
    missing = {n for _, n in out['types']}
    seen = set()
    for r in md.t[0x0A]:
        tab, i = r[0]
        if tab != 0x01 or i not in asm_of:
            continue
        a = asm_of[i]
        tname = md.typeref_name(i)
        if tname in missing:
            continue
        name = md.s(r[1])
        try:
            sig = md.sig(r[2])
        except Exception:
            continue
        res = dotnet.lookup(collections.ChainMap(idx[a], merged), tname, name, sig)
        if res in ('missing', 'sig-mismatch'):
            k = '%s::%s %s%s' % (tname, name, sig, ' [signature changed]' if res == 'sig-mismatch' else '')
            if k not in seen:
                seen.add(k)
                out['members'].append((a, k))
    return out


def _native(path):
    try:
        with open(path, 'rb') as fh:
            return fh.read(2) == b'MZ'
    except OSError:
        return False


def _rel(base, p):
    try:
        return os.path.relpath(p, base)
    except ValueError:
        return p


def _top(plugins_dir, p):
    r = _rel(plugins_dir, p).replace('/', '\\')
    return r.split('\\')[0] if '\\' in r else os.path.basename(r)[:-4]
