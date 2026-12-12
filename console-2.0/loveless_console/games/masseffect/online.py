"""Online check for Mass Effect LE (opt-in, `online_checks` in settings; key O).

- Each DLC mod ME3Tweaks Mod Manager installed carries its Nexus id in `_metacmm.txt` ([NEXUSUPDATECODE]). Nexus's public
  GraphQL API (no key) gives each page's current version and last update, so the installed version can be compared.
- ME3Tweaks Mod Manager's own version (the exe's file version) against its GitHub releases, betas included (the developer runs
  the 10.x beta).

Only public Nexus mod ids and the repository name are sent. Results are cached for `online_cache_hours` (12).
Several mods on one Nexus page (the developer's five 'Various QOL Gameplay Tweaks' mods, id 497) cannot be compared by version:
they are listed as a shared page. `online_ignore` in settings ({"<nexus id>": "why"}) turns a known false positive into a
note (2026-11-24: Morlan's Iconic Armor Shop says 1.4, its Nexus file is 1.4.7).
"""
import json, os, re, time, urllib.request

UA = 'LovelessModConsole/2.0'
GRAPHQL = 'https://api.nexusmods.com/v2/graphql'
DOMAIN = 'masseffectlegendaryedition'
M3_REPO = 'ME3Tweaks/ME3TweaksModManager'


def _post(url, body, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(body).encode('utf-8'),
                                 headers={'User-Agent': UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def ver_key(v):
    """'1.4.7' -> (1, 4, 7); 'v2.0b' -> (2, 0); text without numbers sorts first."""
    return tuple(int(x) for x in re.findall(r'\d+', v or '')[:4])


def newer(latest, installed):
    a, b = ver_key(latest), ver_key(installed)
    if not a or not b:
        return (latest or '').strip().lower() != (installed or '').strip().lower() and bool(latest)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def read_meta(folder):
    """_metacmm.txt -> {'name', 'ver', 'nexus'} (nexus id as int, or None)."""
    try:
        with open(os.path.join(folder, '_metacmm.txt'), encoding='utf-8-sig', errors='replace') as fh:
            ls = fh.read().splitlines()
    except OSError:
        return None
    out = {'name': ls[0].strip() if ls else '', 'ver': ls[1].strip() if len(ls) > 1 else '', 'nexus': None}
    for l in ls:
        m = re.match(r'^\[NEXUSUPDATECODE\]\s*(\d+)', l.strip())
        if m and int(m.group(1)) > 0:
            out['nexus'] = int(m.group(1))
    return out


class Online:
    def __init__(self, ctx, progress=None, post=None, get=None):
        self.ctx = ctx
        self.progress = progress or (lambda s: None)
        self.post = post or _post
        self.get = get or _get
        self.cache_path = os.path.join(ctx.cache_dir, 'online.json')
        try:
            with open(self.cache_path, encoding='utf-8') as fh:
                self.cache = json.load(fh)
        except Exception:
            self.cache = {}
        self.max_age = float(ctx.settings.get('online_cache_hours', 12)) * 3600

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            with open(self.cache_path, 'w', encoding='utf-8') as fh:
                json.dump(self.cache, fh, indent=1)
        except OSError:
            pass

    def nexus(self, ids):
        """{id: {'name', 'version', 'updated'}} for the Nexus ids (cached per id); an id Nexus does not know is left out."""
        now = time.time()
        out, need = {}, []
        for i in sorted(set(ids)):
            c = self.cache.get('nx:%d' % i)
            if c and now - c.get('t', 0) < self.max_age:
                if c.get('v'):
                    out[i] = c['v']
            else:
                need.append(i)
        err = None
        for k in range(0, len(need), 20):          # the API answers at most 20 mods per query
            chunk = need[k:k + 20]
            q = '{ legacyModsByDomain(ids: [%s]) { nodes { modId name version updatedAt } } }' % ', '.join(
                '{gameDomain: "%s", modId: %d}' % (DOMAIN, i) for i in chunk)
            self.progress('Nexus: %d of %d' % (min(k + 20, len(need)), len(need)))
            try:
                d = json.loads(self.post(GRAPHQL, {'query': q}))
                nodes = ((d.get('data') or {}).get('legacyModsByDomain') or {}).get('nodes') or []
            except Exception as e:
                err = str(e)
                continue
            got = {}
            for n in nodes:
                got[int(n['modId'])] = {'name': n.get('name') or '', 'version': n.get('version') or '',
                                        'updated': (n.get('updatedAt') or '')[:10]}
            for i in chunk:
                self.cache['nx:%d' % i] = {'t': now, 'v': got.get(i)}
                if i in got:
                    out[i] = got[i]
        self._save()
        return out, err

    def m3_latest(self):
        c = self.cache.get('m3')
        if c and time.time() - c.get('t', 0) < self.max_age:
            return c['v']
        try:
            rel = json.loads(self.get('https://api.github.com/repos/%s/releases?per_page=10' % M3_REPO))
            best = max(rel, key=lambda r: ver_key(r.get('tag_name')))
            v = {'tag': best.get('tag_name', ''), 'name': best.get('name', ''), 'beta': bool(best.get('prerelease')),
                 'date': (best.get('published_at') or '')[:10]}
        except Exception as e:
            return {'error': str(e)}
        self.cache['m3'] = {'t': time.time(), 'v': v}
        self._save()
        return v

    def check(self, mods, m3_version=None):
        """mods: {DLC folder: read_meta(...)} (all three games). -> {'rows', 'findings', 'error'}"""
        ignore = {str(k): v for k, v in (self.ctx.settings.get('online_ignore') or {}).items()}
        by_id = {}
        for n, m in mods.items():
            if m and m.get('nexus'):
                by_id.setdefault(m['nexus'], []).append(n)
        pages, err = self.nexus(by_id)
        rows, F = [], []
        for i, folders in sorted(by_id.items(), key=lambda kv: mods[kv[1][0]]['name'].lower()):
            p = pages.get(i)
            for n in folders:
                m = mods[n]
                row = {'folder': n, 'name': m['name'] or n, 'installed': m['ver'], 'nexus': i,
                       'latest': p['version'] if p else '', 'updated': p['updated'] if p else '', 'status': 'up to date'}
                if not p:
                    row['status'] = 'not on Nexus (or hidden)' if not err else 'not checked'
                elif str(i) in ignore:
                    row['status'] = 'ignored: %s' % ignore[str(i)]
                elif len(folders) > 1:
                    row['status'] = 'shared page (%d mods): compare by hand' % len(folders) if newer(p['version'], m['ver']) \
                        else 'up to date'
                elif newer(p['version'], m['ver']):
                    row['status'] = 'update on Nexus'
                rows.append(row)
        upd = [r for r in rows if r['status'] == 'update on Nexus']
        if upd:
            F.append({'level': 'warn', 'title': '%d DLC mod(s) have a newer version on Nexus' % len(upd),
                      'detail': 'On a game with MEM textures, an update to a content mod means the whole M3 group run '
                                'again with restore-before-install.',
                      'fix': 'Download them in M3 (or from Nexus and drag into M3), then re-run the group once for all of them.',
                      'items': ['%s %s -> %s (%s)' % (r['name'], r['installed'], r['latest'], r['updated']) for r in upd]})
        if err:
            F.append({'level': 'info', 'title': 'Nexus could not be reached: %s' % err, 'detail': '', 'fix': '', 'items': []})
        if m3_version:
            lat = self.m3_latest()
            if lat.get('error'):
                F.append({'level': 'info', 'title': 'GitHub could not be reached for M3: %s' % lat['error'],
                          'detail': '', 'fix': '', 'items': []})
            elif newer(lat['tag'], m3_version):
                F.append({'level': 'info', 'title': 'ME3Tweaks Mod Manager %s is out (%s%s); this PC has %s' % (
                    lat['tag'], lat['date'], ', beta' if lat['beta'] else '', m3_version),
                    'detail': '', 'fix': 'M3 offers it at start; or Help > Check for updates.', 'items': []})
            else:
                F.append({'level': 'info', 'title': 'ME3Tweaks Mod Manager %s is current (newest release %s)' % (
                    m3_version, lat['tag']), 'detail': '', 'fix': '', 'items': []})
        return {'rows': rows, 'findings': F, 'error': err}
