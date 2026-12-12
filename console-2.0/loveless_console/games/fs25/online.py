"""Online checks for FS25 (opt-in): installed mods against ModHub, GitHub-only mods against their latest release, and the
game version against the GIANTS patch list.

Ported from FS25 Console 1.x (fs25con/online.py). ModHub has no API: the public mod pages
(farming-simulator.com/mod.php?mod_id=...) are read the way a browser reads them, mods without a known id are looked up
through the ModHub search, and everything is cached for `online_cache_hours`. Only mod names, titles and ids are sent.
"""
import os, re, json, time, html, urllib.request, urllib.parse

from .mods import ver_key, finding
from . import rules as kb

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) LovelessModConsole/2.0'
BASE = 'https://www.farming-simulator.com/'


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def parse_mod_page(t):
    """ModHub mod page HTML -> dict (title, filename, version, released, size, author, category), or None if it is gone."""
    if 'table-game-info' not in t:
        return None

    def cell(k):
        m = re.search(r'<b>' + k + r'</b></div>\s*<div class="table-cell">(.*?)</div>', t, re.S)
        return html.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip() if m else ''
    ti = re.search(r'<h2 class="column title-label">(.*?)</h2>', t, re.S)
    return {'title': html.unescape(ti.group(1)).strip() if ti else '', 'filename': cell('Filename'), 'version': cell('Version'),
            'released': cell('Released'), 'size': cell('Size'), 'author': cell('Author'), 'category': cell('Category')}


def parse_search(t):
    out = []
    for m in re.finditer(r'<div class="mod-item">.*?mod_id=(\d+).*?<h4>(.*?)</h4>', t, re.S):
        out.append((int(m.group(1)), html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()))
    return out


def compare(inst, latest):
    if not latest or not inst:
        return 'unknown'
    a, b = ver_key(inst), ver_key(latest)
    if a < b:
        return 'update available'
    if a > b:
        return 'newer than release'
    return 'up to date'


class Online:
    def __init__(self, ctx, progress=None, fetch=None):
        self.ctx = ctx
        self.progress = progress or (lambda s: None)
        self.fetch = fetch or _get
        self.cache_path = os.path.join(ctx.cache_dir, 'online.json')
        try:
            with open(self.cache_path, encoding='utf-8') as fh:
                self.cache = json.load(fh)
        except Exception:
            self.cache = {}
        self.max_age = float(ctx.settings.get('online_cache_hours', 12)) * 3600

    def _save(self):
        try:
            with open(self.cache_path, 'w', encoding='utf-8') as fh:
                json.dump(self.cache, fh, indent=1)
        except OSError:
            pass

    def _cached(self, key, fetch):
        c = self.cache.get(key)
        if c and time.time() - c.get('t', 0) < self.max_age:
            return c.get('v')
        v = fetch()
        self.cache[key] = {'t': time.time(), 'v': v}
        return v

    def mod_page(self, mod_id):
        def f():
            try:
                return parse_mod_page(self.fetch(BASE + 'mod.php?mod_id=%d&title=fs2025' % int(mod_id)))
            except Exception as e:
                return {'error': str(e)}
        return self._cached('mod:%s' % mod_id, f)

    def search(self, text):
        def f():
            try:
                return parse_search(self.fetch(BASE + 'mods.php?' + urllib.parse.urlencode({'title': 'fs2025', 'searchMod': text[:60]})))
            except Exception as e:
                return {'error': str(e)}
        return self._cached('search:%s' % text.lower(), f)

    def github_latest(self, repo):
        def f():
            try:
                d = json.loads(self.fetch('https://api.github.com/repos/%s/releases/latest' % repo))
                return {'tag': d.get('tag_name', ''), 'name': d.get('name', ''), 'date': (d.get('published_at') or '')[:10],
                        'url': d.get('html_url', '')}
            except Exception as e:
                return {'error': str(e)}
        return self._cached('gh:%s' % repo, f)

    def latest_patch(self):
        def f():
            try:
                t = self.fetch(BASE + 'changelogs/fs25.php')
                vs = re.findall(r'(?:Patch|Update|Version)\s*(\d+\.\d+\.\d+(?:\.\d+)?)', t)
                return {'version': max(vs, key=ver_key) if vs else ''}
            except Exception as e:
                return {'error': str(e)}
        return self._cached('patch', f)

    def check(self, mods, game_version=None):
        res = {'rows': [], 'findings': [], 'when': time.strftime('%Y-%m-%d %H:%M'), 'errors': 0}
        ids = dict(kb.KNOWN_IDS)
        ids.update(self.ctx.settings.get('modhub_ids') or {})
        gh = self.ctx.settings.get('github_mods') or {}
        updates, gone, notfound, newer = [], [], [], []
        for i, m in enumerate(mods):
            if not m.is_zip or not m.has_moddesc:
                continue
            self.progress('online %d/%d %s' % (i + 1, len(mods), m.name[:30]))
            row = {'name': m.name, 'installed': m.version, 'source': '', 'latest': '', 'released': '', 'id': None, 'status': ''}
            if m.name in gh:
                r = self.github_latest(gh[m.name])
                row['source'] = 'GitHub ' + gh[m.name]
                if r.get('error'):
                    row['status'] = 'check failed'
                    res['errors'] += 1
                else:
                    row['latest'] = re.sub(r'^[vV]', '', r.get('tag', ''))
                    row['released'] = r.get('date', '')
                    row['status'] = compare(m.version, row['latest'])
            else:
                mid = ids.get(m.name)
                if not mid and m.title:
                    hits = self.search(m.title)
                    if isinstance(hits, list):
                        for hid, _ in hits[:6]:
                            pg = self.mod_page(hid)
                            if pg and not pg.get('error') and pg.get('filename', '').lower() == (m.name + '.zip').lower():
                                mid = hid
                                break
                    else:
                        res['errors'] += 1
                if mid:
                    pg = self.mod_page(mid)
                    row['id'] = mid
                    row['source'] = 'ModHub'
                    if pg is None:
                        row['status'] = 'gone from ModHub'
                    elif pg.get('error'):
                        row['status'] = 'check failed'
                        res['errors'] += 1
                    else:
                        row['latest'], row['released'] = pg.get('version', ''), pg.get('released', '')
                        row['status'] = compare(m.version, row['latest'])
                else:
                    row['status'] = 'not found on ModHub'
            res['rows'].append(row)
            if row['status'] == 'update available':
                updates.append('%s %s -> %s (%s %s)' % (m.name, m.version, row['latest'], row['source'], row['released']))
            elif row['status'] == 'gone from ModHub':
                gone.append('%s (ModHub id %s)' % (m.name, row['id']))
            elif row['status'] == 'not found on ModHub':
                notfound.append(m.name)
            elif row['status'] == 'newer than release':
                newer.append('%s %s (release %s)' % (m.name, m.version, row['latest']))
        if updates:
            res['findings'].append(finding('warn', 'online', '%d mod update(s) available' % len(updates), updates, '',
                                           'Update one batch at a time, then play and check the log.'))
        if gone:
            res['findings'].append(finding('warn', 'online', 'Mods removed from ModHub', gone,
                                           'Removed mods get no fixes for future patches; often pulled for a reason.'))
        if notfound:
            res['findings'].append(finding('info', 'online', '%d mod(s) not matched to ModHub or GitHub' % len(notfound), notfound,
                                           'Third-party downloads can\'t be version-checked. Add {"FS25_Name": modhub_id} to '
                                           'modhub_ids in settings.json if it is on ModHub.'))
        if newer:
            res['findings'].append(finding('info', 'online', 'Installed builds newer than the release', newer, 'Beta or dev builds.'))
        if game_version:
            p = self.latest_patch()
            if p and p.get('version') and ver_key(p['version']) > ver_key(game_version):
                res['findings'].append(finding('warn', 'online', 'Game patch %s is out (you have %s)' % (p['version'], game_version), [],
                                               'Steam usually updates by itself. Mods often need a day or two to catch up.'))
            res['patch'] = p
        if res['errors']:
            res['findings'].append(finding('info', 'online', 'Some online checks failed (%d)' % res['errors'], [],
                                           'No internet, or the site changed. Nothing else is affected.'))
        self._save()
        return res
