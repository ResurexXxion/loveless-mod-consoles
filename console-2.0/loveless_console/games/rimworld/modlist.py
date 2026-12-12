"""RimWorld's mod list: what is installed (Core + DLCs, the local Mods folder, the Workshop), what is active
(Config\\ModsConfig.xml, which RimSort writes), and the checks the pre-flight runs over it.

Ported from the RimWorld Console 1.0 tool rw_preflight.py (checked on 2026-11-17 against a 1,535-mod install), with the
paths passed in instead of hard-coded.
"""
import glob, json, os, re, time
import xml.etree.ElementTree as ET

from . import dotnet

LP_FILE = 'Mod_3535481557_LoadingProgressMod.xml'      # the Loading Progress mod's settings: it records each load's time
SHARED_DLLS = {'0harmony.dll', '0multiplayerapi.dll', 'hugslib.dll', '0prepatcher.dll', 'system.runtime.compilerservices.unsafe.dll',
               'newtonsoft.json.dll', 'system.memory.dll', 'system.buffers.dll', 'netstandard.dll'}
# RimWorld 1.7 (Waylith, .NET 10) has Prepatcher built in (RimWorldWaylith.PrepatcherCompat.dll; RimWorld.runtimeconfig.json
# redirects 0PrepatcherAPI / PrepatcherImpl / Prestarter to it). The Prepatcher mod's root 0Harmony 2.4.2 loaded ahead of
# Harmony 3 and broke Harmony patching on 2026-12-03.
BUILTIN = {'1.7': {'zetrith.prepatcher'}}
SAME_JOB = [('unlimitedhugs.hugslib', 'worldleader.hugslib')]      # the same library under two packageIds: keep one
DEP_ALIASES = {'worldleader.hugslib': ['unlimitedhugs.hugslib'], 'unlimitedhugs.hugslib': ['worldleader.hugslib']}
SHARED_NS = {'', 'HarmonyLib', 'Multiplayer.API', 'System', 'Microsoft', 'JetBrains.Annotations', 'UnityEngine', 'Verse', 'RimWorld',
             'System.Runtime.CompilerServices', 'Microsoft.CodeAnalysis', 'Properties'}


def ci(folder, *parts):
    """folder/parts..., matched without case (mods mix About/about, Assemblies/assemblies)."""
    cur = folder
    for p in parts:
        try:
            hit = [e for e in os.listdir(cur) if e.lower() == p.lower()]
        except (OSError, TypeError):
            return None
        if not hit:
            return None
        cur = os.path.join(cur, hit[0])
    return cur


def parse(path):
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except (OSError, TypeError):
        return None
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        txt = re.sub(r'&(?!amp;|lt;|gt;|quot;|apos;|#)', '&amp;', raw.decode('utf-8', 'replace').lstrip('﻿ \r\n\t'))
        try:
            return ET.fromstring(txt)
        except ET.ParseError:
            return None


def child(n, tag):
    if n is None:
        return None
    for c in n:
        if isinstance(c.tag, str) and c.tag.lower() == tag.lower():
            return c
    return None


def lis(n, tag):
    c = child(n, tag)
    return [] if c is None else list(c.findall('li'))


def texts(n, tag):
    return [(li.text or '').strip().lower() for li in lis(n, tag) if (li.text or '').strip()]


def game_version(game_dir):
    """'1.6.4871 rev591' from Version.txt."""
    try:
        with open(os.path.join(game_dir, 'Version.txt'), encoding='utf-8', errors='replace') as fh:
            return fh.read().strip()
    except (OSError, TypeError):
        return ''


def game_asm(game_dir):
    """Assembly-CSharp.dll: in the game folder on 1.7+ (Waylith), under RimWorldWin64_Data\\Managed on 1.6 and older."""
    return ci(game_dir, 'Assembly-CSharp.dll') or ci(game_dir, 'RimWorldWin64_Data', 'Managed', 'Assembly-CSharp.dll')


def waylith(ver):
    try:
        return float(ver) >= 1.7
    except (TypeError, ValueError):
        return False


def major(ver):
    m = re.match(r'(\d+\.\d+)', ver or '')
    return m.group(1) if m else ''


def active_mods(cfg_dir):
    """packageIds in ModsConfig.xml, in load order (lower case)."""
    mc = parse(os.path.join(cfg_dir or '', 'ModsConfig.xml'))
    node = child(mc, 'activeMods') if mc is not None else None
    return [(li.text or '').strip().lower() for li in (node.findall('li') if node is not None else []) if (li.text or '').strip()]


def workshop_times(acf_path):
    """{Workshop id: {'timeupdated', ...}} from appworkshop_294100.acf (Steam's record of each item it downloaded)."""
    out = {}
    try:
        with open(acf_path, encoding='utf-8', errors='replace') as fh:
            txt = fh.read()
    except (OSError, TypeError):
        return out
    body = txt[txt.find('"WorkshopItemDetails"'):]
    for m in re.finditer(r'"(\d+)"\s*\{([^{}]*)\}', body):
        out[m.group(1)] = dict(re.findall(r'"(\w+)"\s*"([^"]*)"', m.group(2)))
    return out


def loading_times(cfg_dir):
    lp = parse(os.path.join(cfg_dir or '', LP_FILE))
    if lp is None:
        return []
    return [float(li.text) for li in lp.iter('li') if li.text and re.match(r'^[\d.]+$', li.text.strip())]


def _cond_ok(li, active):
    if active is None:
        return True
    for attr, want in (('IfModActive', True), ('IfModActiveAll', True), ('IfModNotActive', False)):
        val = li.get(attr)
        if val:
            ids = [x.strip().lower() for x in val.split(',') if x.strip()]
            hit = all(i in active for i in ids) if attr == 'IfModActiveAll' else any(i in active for i in ids)
            if hit != want:
                return False
    return True


def load_folders(folder, ver, active=None):
    """The folders RimWorld loads from a mod for this game version. Seen in Player.log (2026-10-16): when LoadFolders.xml
    has no entry for the running version, RimWorld uses the newest older entry."""
    lf = ci(folder, 'LoadFolders.xml')
    if lf:
        root = parse(lf)
        if root is not None:
            v = root.find('v' + ver)
            if v is None:
                older = []
                for c in root:
                    if isinstance(c.tag, str) and re.match(r'^v\d+\.\d+$', c.tag):
                        try:
                            if float(c.tag[1:]) <= float(ver):
                                older.append(c)
                        except ValueError:
                            pass
                older.sort(key=lambda c: float(c.tag[1:]))
                v = older[-1] if older else root.find('default')
            if v is not None:
                return [os.path.join(folder, (li.text or '').strip().strip('/\\')) for li in v.findall('li') if _cond_ok(li, active)]
    try:
        vers = sorted([e for e in os.listdir(folder) if re.match(r'^\d+\.\d+$', e) and float(e) <= float(ver)], key=float)
    except (OSError, ValueError):
        vers = []
    return [folder] + ([os.path.join(folder, vers[-1])] if vers else [])


def scan_installed(game_dir, workshop_dir, ver, active=()):
    """{packageId: record} for Core/DLCs, local mods and Workshop mods; plus duplicates among active ids."""
    act = set(active)
    mods, dup = {}, {}
    roots = []
    for base, src in ((os.path.join(game_dir or '', 'Data'), 'core'), (os.path.join(game_dir or '', 'Mods'), 'local'),
                      (workshop_dir, 'workshop')):
        try:
            names = sorted(os.listdir(base)) if base else []
        except OSError:
            names = []
        roots += [(os.path.join(base, d), src) for d in names if os.path.isdir(os.path.join(base, d))]
    for folder, src in roots:
        about = ci(folder, 'About', 'About.xml')
        r = parse(about) if about else None
        if r is None:
            continue
        pid = (r.findtext('packageId') or '').strip().lower()
        if src == 'core' and not pid:
            b = os.path.basename(folder).lower()
            pid = 'ludeon.rimworld' if b == 'core' else 'ludeon.rimworld.' + b
        if not pid:
            continue
        deps = []
        for li in lis(r, 'modDependencies') + lis(child(r, 'modDependenciesByVersion'), 'v' + ver):
            dp = (li.findtext('packageId') or '').strip().lower()
            if dp:
                deps.append({'id': dp, 'name': (li.findtext('displayName') or dp).strip(),
                             'alt': [(a.text or '').strip().lower() for a in lis(li, 'alternativePackageIds')]})
        rec = {'folder': folder, 'src': src, 'name': (r.findtext('name') or pid).strip(),
               'pfid': os.path.basename(folder) if src == 'workshop' else '', 'supported': texts(r, 'supportedVersions'),
               'deps': deps, 'author': (r.findtext('author') or '').strip(),
               'incompat': texts(r, 'incompatibleWith') + [(li.text or '').strip().lower() for li in
                                                           lis(child(r, 'incompatibleWithByVersion'), 'v' + ver) if (li.text or '').strip()]}
        if pid in mods and pid in act:
            dup.setdefault(pid, [mods[pid]['folder']]).append(folder)
        mods[pid] = rec
    return mods, dup


def preflight_scan(p, progress=None, dll_checks=True):
    """The full check. p: {'game_dir', 'workshop_dir', 'cfg_dir', 'acf', 'rimsort_dbs'}. -> dict, saved by the pack."""
    say = progress or (lambda s: None)
    t0 = time.time()
    gv = game_version(p['game_dir'])
    ver = major(gv) or '1.6'
    wl = waylith(ver)
    builtin = set()
    for v, ids in BUILTIN.items():
        if float(ver) >= float(v):
            builtin |= ids
    say('mod list')
    active = active_mods(p['cfg_dir'])
    act = set(active)
    acf = workshop_times(p.get('acf'))
    say('installed mods (About.xml)')
    mods, dup = scan_installed(p['game_dir'], p.get('workshop_dir'), ver, active)
    issues = []

    def add(level, iid, pid, text):
        m = mods.get(pid, {})
        issues.append({'level': level, 'id': iid, 'mod': m.get('name', pid), 'pid': pid, 'pfid': m.get('pfid', ''), 'text': text})

    nvw, uti = set(), {}
    dbs = p.get('rimsort_dbs')
    if dbs:
        try:
            with open(os.path.join(dbs, 'NoVersionWarning', 'MODS.md'), encoding='utf-8') as fh:
                nvw = set(re.findall(r'id=(\d+)', fh.read()))
        except OSError:
            pass
        try:
            with open(os.path.join(dbs, 'UseThisInstead', 'replacements.json'), encoding='utf-8') as fh:
                for x in json.load(fh)['rules']:
                    uti[x['oldWorkshopId']] = x
        except (OSError, ValueError, KeyError, TypeError):
            pass
    say('dependencies and versions')
    for pid in active:
        m = mods.get(pid)
        if not m:
            add('fail', 'not_installed', pid, 'active in ModsConfig.xml but not installed (unsubscribed, or its packageId changed). '
                                              'RimWorld skips it.')
            continue
        if m['src'] == 'core':
            continue
        for d in m['deps']:
            if not any(c in act for c in [d['id']] + d['alt']):
                if d['id'] in builtin:
                    add('info', 'dep_builtin', pid, 'lists %s as a dependency; RimWorld %s has it built in (RimSort may still flag it)' % (
                        d['name'], ver))
                    continue
                alias = [a for a in DEP_ALIASES.get(d['id'], []) if a in act]
                if alias:
                    add('info', 'dep_alias', pid, 'lists %s (%s); met by %s (RimSort may still flag it)' % (
                        d['name'], d['id'], ', '.join(mods.get(a, {}).get('name', a) for a in alias)))
                    continue
                add('fail', 'missing_dep', pid, 'needs %s (%s), which is %s' % (d['name'], d['id'],
                                                                               'installed but OFF' if d['id'] in mods else 'NOT installed'))
        for o in m['incompat']:
            if o in act and o != pid:
                add('fail', 'incompatible', pid, 'its author marks it incompatible with %s (both are ON)' % mods.get(o, {}).get('name', o))
        if pid in builtin:
            add('fail', 'obsolete', pid, 'built into RimWorld %s. Its old bundled 0Harmony.dll loads ahead of Harmony and breaks '
                                         'Harmony patching (2026-12-03). Switch it OFF.' % ver)
        if ver not in m['supported']:
            if m['pfid'] in nvw:
                add('info', 'no_ver_ok', pid, 'no %s tag, but on the No-Version-Warning list (reported working)' % ver)
            else:
                add('warn', 'no_ver', pid, 'does not list %s (lists %s)' % (ver, ', '.join(m['supported']) or 'nothing'))
        u = uti.get(m['pfid'])
        if u and ver in u.get('newVersions', []):
            add('info', 'superseded', pid, 'newer version: %s (Workshop %s)' % (u.get('newName'), u.get('newWorkshopId')))
    for a, b in SAME_JOB:
        if a in act and b in act:
            add('fail', 'same_job', b, 'runs alongside %s: both are the same library; keep one' % mods.get(a, {}).get('name', a))
    ws = p.get('workshop_dir')
    try:
        ws_items = sorted(os.listdir(ws)) if ws else []
    except OSError:
        ws_items = []
    for d in ws_items:
        f = os.path.join(ws, d)
        if os.path.isdir(f) and not ci(f, 'About', 'About.xml'):
            n = sum(len(fs) for _, _, fs in os.walk(f))
            issues.append({'level': 'info', 'id': 'leftover', 'mod': 'Workshop folder ' + d, 'pid': '', 'pfid': d,
                           'text': 'has no About.xml (%d files left, usually texture-optimizer .dds files of an unsubscribed mod). '
                                   'RimWorld ignores it; safe to delete.' % n})
    for pid, folders in dup.items():
        add('fail', 'duplicate', pid, 'installed twice with the same packageId: ' + ' | '.join(folders))
    ns_owner, dlls = {}, 0
    harmony_dlls = []
    game = unity = None
    if dll_checks:
        say('mod DLLs')
        asm = game_asm(p['game_dir'])
        if asm:
            try:
                game = dotnet.build_game_index(dotnet.MD(asm))
            except Exception:
                game = None
        unity = dotnet.build_unity_index(p['game_dir']) if wl else None
        for pid in active:
            m = mods.get(pid)
            if not m or m['src'] == 'core':
                continue
            chosen = {}
            for lf in load_folders(m['folder'], ver, act):
                adir = ci(lf, 'Assemblies')
                for dll in glob.glob(os.path.join(adir, '*.dll')) if adir else []:
                    chosen[os.path.basename(dll).lower()] = dll          # one DLL per file name; a later folder wins
            if '0harmony.dll' in chosen:
                try:
                    hv = dotnet.assembly_version(dotnet.MD(chosen['0harmony.dll']))
                except Exception:
                    hv = (0, 0, 0, 0)
                harmony_dlls.append((active.index(pid), pid, os.path.relpath(chosen['0harmony.dll'], m['folder']), hv))
            for base, dll in chosen.items():
                try:
                    md = dotnet.MD(dll)
                except Exception:
                    continue
                dlls += 1
                bad = dotnet.netcore_refs(md) if not wl else []      # 1.7 runs .NET 10: a .NET 5+ build is fine there
                if bad:
                    add('fail', 'netcore', pid, '%s is built for .NET %s (%s). Prepatcher aborts on it and the game closes during '
                                               'loading.' % (os.path.relpath(dll, m['folder']), max(int(b.split()[-1].split('.')[0]) for b in bad),
                                                             ', '.join(bad)))
                if base in SHARED_DLLS:
                    continue
                if game is not None:
                    try:
                        r = dotnet.check_dll(dll, game)
                        n = len(r['missing_types']) + len(r['missing_members'])
                        if n:
                            first = (r['missing_types'] + r['missing_members'])[0]
                            add('warn', 'api', pid, '%s: %d call(s) into game code that no longer exists (first: %s)' % (
                                os.path.relpath(dll, m['folder']), n, first[:140]))
                    except Exception:
                        pass
                if unity is not None:
                    try:
                        u = dotnet.check_unity(md, unity)
                    except Exception:
                        u = None
                    rel = os.path.relpath(dll, m['folder'])
                    if u and u['rejected']:
                        add('fail', 'unity_reject', pid, "%s: %s (base class missing from 1.7's Unity replacement). RimWorld "
                                                         'drops the whole DLL at startup ("ReflectionTypeLoadException getting types '
                                                         "in assembly\"); the mod's Defs then point at classes that do not exist." % (
                                                             rel, '; '.join(u['rejected'][:3])))
                    elif u and (u['missing_types'] or u['missing_members']):
                        miss = u['missing_types'] + u['missing_members']
                        add('warn', 'unity_api', pid, '%s: %d Unity reference(s) 1.7 does not have (first: %s)' % (
                            rel, len(miss), miss[0][:140]))
                for ns in dotnet.namespaces(md):
                    if ns and ns not in SHARED_NS and not ns.startswith('<'):
                        ns_owner.setdefault(ns, set()).add(pid)
    nsmap = {ns: mods[next(iter(ps))]['name'] for ns, ps in ns_owner.items() if len(ps) == 1}
    # The first 0Harmony.dll loaded wins for the whole game: an older copy in a mod ordered before the Harmony mod breaks
    # Harmony and every mod built for the newer one (Prepatcher's 2.4.2 vs Harmony 3.0 on RimWorld 1.7, 2026-12-03).
    hm = [h for h in harmony_dlls if h[1] == 'brrainz.harmony']
    if hm:
        hpos, _, _, hver = hm[0]
        for pos, pid, rel, v in sorted(harmony_dlls):
            if pid != 'brrainz.harmony' and pos < hpos and v < hver:
                add('fail', 'harmony_order', pid, '%s is Harmony %s and loads BEFORE the Harmony mod (%s). The old copy wins: Harmony '
                                                  'and many mods\' patches fail.' % (rel, '.'.join(map(str, v)), '.'.join(map(str, hver))))
    return {
        'generated': time.strftime('%Y-%m-%d %H:%M:%S'), 'seconds': round(time.time() - t0, 1), 'game_version': gv,
        'active': len(active), 'order': active, 'installed': len([m for m in mods.values() if m['src'] != 'core']),
        'inactive_installed': len([q for q, m in mods.items() if m['src'] == 'workshop' and q not in act]),
        'issues': issues, 'dlls': dlls, 'game_index': game is not None, 'unity_index': unity is not None,
        'fingerprint': {q: [mods[q]['pfid'], int(acf.get(mods[q]['pfid'], {}).get('timeupdated', 0) or 0), mods[q]['name']]
                        for q in active if q in mods and mods[q]['src'] == 'workshop'},
        'nsmap': nsmap,
        'names': dict({q: m['name'] for q, m in mods.items()}, **{m['pfid']: m['name'] for m in mods.values() if m['pfid']}),
        'loading_times': loading_times(p['cfg_dir']),
    }
