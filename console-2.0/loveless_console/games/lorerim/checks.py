"""LoreRim pre-flight: the 2026-12-01 audit as repeatable checks. Read-only toward C:\\LoreRim and the game folder.

Each check returns Finding dicts. The slow ones (record overrides, cell scan) only look at the plugins of mods YOU added
(settings 'user_mod_patterns', default [NoDelete]) against the whole load order.
"""
import os, re, json, collections

from loveless_console.core.pack import Finding
from loveless_console.games.gamma.mo2 import read_modlist, walk_mod
from .plugins import LoadOrder, walk_records, resolve, read_lines, FL_DELETED

FULL_LIMIT = 254          # full (non-light) plugins the engine can load, base masters included
# patcher outputs LoreRim ships pre-built; plugins added after them are not covered unless the patcher is re-run
PATCHER_MODS = ('LoreRim - Reqtificator', 'LoreRim - Synthesis Output')
# Add-on install guides (Nexus 190293, MadAborModding, read 2026-12-01): plugin -> must load right after
ADDON_ANCHORS = {
    'bsassets.esm': 'ocf.esp', 'bsheartland.esm': 'bsassets.esm', 'bs_dlc_patch.esp': 'bsheartland.esm',
    '3dnpc.esp': 'mostly treeless tundra 2.esp',
}
ADDON_BEFORE = {'3dnpcnavfix.esp': 'skyui_se.esp'}
ADDON_LAST = ('unofficial lorerim - bruma.esp', 'unofficial lorerim - 3dnpcs.esp')   # just before Synthesis - Water & Vertex.esp


def same_file(a, b, chunk=1 << 20):
    """True when two files have identical bytes."""
    try:
        with open(a, 'rb') as fa, open(b, 'rb') as fb:
            while True:
                x, y = fa.read(chunk), fb.read(chunk)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def has_version_export(path):
    """SKSE 1.6 loads only DLLs that export SKSEPlugin_Version; 1.5.97-only builds lack it ("no version data")."""
    if not path:
        return False
    try:
        with open(path, 'rb') as fh:
            return b'SKSEPlugin_Version' in fh.read()
    except OSError:
        return False


class Preflight:
    def __init__(self, paths, progress=None, settings=None):
        self.p = paths
        self.say = progress or (lambda s: None)
        self.settings = settings or {}
        self.F = []
        self.stats = {}

    def add(self, level, title, detail='', fix='', items=None, id=None):
        self.F.append(Finding(level, title, detail, fix, items, id))

    # ------------------------------------------------------------------ run
    def run(self):
        p = self.p
        self.say('reading the MO2 mod list')
        self.mods = read_modlist(p['modlist'])
        if not self.mods:
            self.add('error', 'MO2 mod list not found', p['modlist'], 'Check the LoreRim folder and profile in settings.json.')
            return self
        pats = [re.compile(x, re.I) for x in self.settings.get('user_mod_patterns', [r'^\[NoDelete\]'])]
        self.user_mods = [m for m in self.mods if m.enabled and not m.is_separator and any(r.search(m.name) for r in pats)]
        enabled = [m for m in self.mods if m.enabled and not m.is_separator]
        self.stats.update(mods_enabled=len(enabled), user_mods=len(self.user_mods))
        self.say('reading plugins')
        self.lo = LoadOrder(self.mods, p['mods_dir'], p['data_dir'], p['profile_dir'], p.get('ccc'))
        self.user_plugins = [x for x in self.lo.order if self.lo.mod_of(x) in {m.name for m in self.user_mods}]
        for fn in (self.check_version, self.check_plugins, self.check_user_plugins, self.check_patchers, self.check_files,
                   self.check_skse, self.check_display, self.check_addons, self.check_cells):
            try:
                fn()
            except Exception as e:      # one broken check must not hide the others
                self.add('warn', 'Check %s could not run' % fn.__name__, '%s: %s' % (type(e).__name__, e))
        return self

    def winning_file(self, rel):
        """Full path of the copy of a Data-relative file the game sees: highest-priority enabled mod, else the game's Data."""
        rel = rel.replace('/', os.sep).replace('\\', os.sep)
        for m in self.mods:
            if m.enabled and not m.is_separator:
                f = os.path.join(self.p['mods_dir'], m.name, rel)
                if os.path.isfile(f):
                    return f
        f = os.path.join(self.p['data_dir'], rel)
        return f if os.path.isfile(f) else None

    def result(self):
        from loveless_console.core.pack import preflight_result
        return preflight_result(self.F, stats=self.stats)

    # ------------------------------------------------------------------ checks
    def check_version(self):
        meta = self.p.get('wabbajack_meta')
        if meta and os.path.isfile(meta):
            try:
                d = json.load(open(meta, encoding='utf-8'))
                self.stats['lorerim_version'] = d.get('version')
                self.add('info', 'LoreRim %s (list dated %s)' % (d.get('version'), (d.get('dateUpdated') or '')[:10]),
                         'From the Wabbajack download: %s' % meta,
                         'Updating = re-run the Wabbajack installer. It deletes mods that are not in the list unless their folder '
                         'name starts with [NoDelete]; saves in the profile stay.')
            except (OSError, ValueError):
                pass

    def check_plugins(self):
        lo = self.lo
        full, light = lo.counts()
        self.stats.update(plugins_active=len(lo.order), plugins_full=full, plugins_light=light)
        lvl = 'error' if full > FULL_LIMIT else 'warn' if full > FULL_LIMIT - 15 else 'info'
        self.add(lvl, 'Full plugins: %d of %d (plus %d light)' % (full, FULL_LIMIT, light),
                 'Light (ESL-flagged) plugins do not count against the limit.',
                 'Over the limit the game will not load. Flag small new plugins as ESL in SSEEdit (new game only).' if lvl != 'info' else '')
        if lo.missing:
            self.add('error', 'Active plugins with no file (%d)' % len(lo.missing), fix='Enable the mod that provides them or untick them.',
                     items=lo.missing[:40])
        missing, late = lo.master_problems()
        if missing:
            self.add('error', 'Missing masters (%d)' % len(missing), 'The game crashes at the main menu with a missing master.',
                     'Install/enable the master, or untick the plugin.', ['%s needs %s' % x for x in missing[:40]])
        if late:
            self.add('error', 'Masters loading after their plugin (%d)' % len(late), fix='Move the master above the plugin.',
                     items=['%s loads before its master %s' % x for x in late[:40]])
        if lo.inactive:
            self.add('info', 'Unticked plugins (%d)' % len(lo.inactive), items=lo.inactive[:20])

    def check_user_plugins(self):
        lo = self.lo
        if not self.user_plugins:
            return
        self.say('checking your plugins against the load order (%d)' % len(self.user_plugins))
        ov = lo.overrides(self.user_plugins)
        names = {x.lower() for x in lo.order}
        lux = 'lux.esp' in names
        for p in self.user_plugins:
            h = lo.header(p)
            if h and (h.form == 43 or (h.hedr is not None and h.hedr < 1.7)):
                self.add('warn', '%s is an Oldrim (Form 43) plugin' % p, 'Mod: %s. HEDR %s, header form %s.' % (lo.mod_of(p), h.hedr, h.form),
                         'Open it in SSEEdit (LoreRim tools) and save it once, or use the mod\'s SE version.', id='form43:' + p)
            if lux and re.search(r'\belfx\b', p, re.I):
                self.add('warn', '%s: ELFX patch on a Lux list' % p, 'LoreRim lights with Lux; an ELFX patch overrides the Lux patch for the same mod.',
                         'Untick %s (keep the Lux patch).' % lo.mod_of(p), id='elfx:' + p)
            r = ov.get(p)
            if r and r['deleted_wins']:
                nav = [k for t, k in r['deleted_wins'] if t == 'NAVM']
                refs = [k for t, k in r['deleted_wins'] if t != 'NAVM']
                if nav:
                    self.add('error', '%s deletes vanilla navmesh %s' % (p, ', '.join(nav)),
                             'A deleted navmesh that wins is a known crash cause (NPCs path into it, or the navmesh info map still points at it).',
                             'Use a copy without the deleted record, placed above the mod.',
                             id='delnav:' + p)
                if refs:
                    self.add('warn', '%s deletes %d vanilla references (they win)' % (p, len(refs)),
                             'Deleted references crash the game when another mod or script points at them.',
                             'In SSEEdit: right-click the plugin > Undelete and Disable References, save.', refs[:12], id='delref:' + p)
            if r:
                navs = sum(c.get('NAVM', 0) for c in r['loses_to'].values())
                if navs:
                    self.add('warn', '%s: %d navmesh edits are overridden by later plugins' % (p, navs),
                             'Two navmesh versions for one cell: NPCs may walk through or around the new objects.',
                             items=['%s (%d)' % (w, c['NAVM']) for w, c in r['loses_to'].items() if c.get('NAVM')], id='navlose:' + p)
        # a [NoDelete] mod providing a plugin that a list mod also provides = duplicate install
        user_names = {m.name for m in self.user_mods}
        for p in self.user_plugins:
            provs = [m.name for m in self.mods if m.enabled and not m.is_separator
                     and os.path.isfile(os.path.join(self.p['mods_dir'], m.name, p))]
            if any(n not in user_names for n in provs) and len(provs) > 1:
                self.add('warn', '%s is installed twice' % p, 'Providers (winner first): %s' % ' > '.join(provs),
                         "Keep the list's copy (its scripts are patched for LoreRim); untick yours.", id='dup:' + p)

    def check_patchers(self):
        if not self.user_plugins:
            return
        up = {x.lower() for x in self.user_plugins}
        covered = []
        for mod in PATCHER_MODS:
            d = os.path.join(self.p['mods_dir'], mod)
            for fn in (os.listdir(d) if os.path.isdir(d) else []):
                if fn.lower().endswith(('.esp', '.esm', '.esl')):
                    h = self.lo.header(fn) if fn.lower() in self.lo.owner else None
                    if h:
                        covered += [m for m in h.masters if m.lower() in up]
        if not covered:
            self.add('warn', 'Your %d added plugins are not in the Requiem patches' % len(self.user_plugins),
                     'The Reqtificator and Synthesis outputs that ship with LoreRim were built before your mods: NPCs, weapons, armor and '
                     'spells from them keep vanilla stats and miss Requiem keywords/perks.',
                     "Not decided: re-running the list's Reqtificator/Synthesis rebuilds big prebuilt patches (Synthesis - NPC.esp "
                     'already has 250 of 254 masters). Narrower option to vet: Requiem - Auto NPC Patcher (MadAborModding).',
                     id='patchers')

    def check_files(self):
        """Loose files from your mods that win over the list's copy (scripts and interface files matter most)."""
        if not self.user_mods:
            return
        self.say('comparing your mods\' files with the list')
        mine = {}
        for m in self.user_mods:
            files, _ = walk_mod(os.path.join(self.p['mods_dir'], m.name))
            for rl, info in files.items():
                mine.setdefault(rl, (m.name, info))
        prio = {m.name: i for i, m in enumerate(self.mods)}       # 0 = highest priority
        hits, dlls = collections.defaultdict(list), collections.defaultdict(list)
        user_names = {m.name for m in self.user_mods}
        wanted = {rl: v for rl, v in mine.items() if rl.endswith(('.pex', '.swf', '.dll', '.nif', '.hkx'))}
        for m in self.mods:
            if not m.enabled or m.is_separator or m.name in user_names:
                continue
            files, _ = walk_mod(os.path.join(self.p['mods_dir'], m.name))
            for rl in files.keys() & wanted.keys():
                um, uinfo = wanted[rl]
                if prio[um] >= prio[m.name]:
                    continue
                if uinfo[1] == files[rl][1] and same_file(os.path.join(self.p['mods_dir'], um, uinfo[0]),
                                                           os.path.join(self.p['mods_dir'], m.name, files[rl][0])):
                    continue                                       # byte-identical copy: nothing changes
                (dlls if rl.endswith('.dll') else hits)[um].append('%s (over %s)' % (rl, m.name))
        for um, lst in hits.items():
            iface = [x for x in lst if x.startswith('interface')]
            lvl = 'warn' if iface or any(x.startswith('scripts\\ski_') for x in lst) else 'info'
            self.add(lvl, '%s replaces %d list file(s)' % (um, len(lst)),
                     'Interface (.swf) and MCM script overrides from older mods undo the list\'s UI (Norden UI 21x9, SkyUI fixes).',
                     'Hide those files in MO2 (right-click the mod > Information > Filetree > Hide), or move the mod above the list mod.',
                     lst[:15], id='files:' + um)
        for um, lst in dlls.items():
            self.add('info', '%s replaces %d list SKSE DLL(s)' % (um, len(lst)),
                     'Your copy wins over the list\'s. Intended when it is a newer build (e.g. Dual Casting Fix 1.0.1 for 1.6.1170).',
                     'Nothing to do if it is an update; otherwise hide your copy.', lst[:15], id='dlls:' + um)

    def check_skse(self):
        log = self.p.get('skse_log')
        lines = read_lines(log) if log else []
        if not lines:
            return
        m = re.search(r'version = ([\d.]+)', lines[0])
        if m:
            self.stats['skse'] = m.group(1)
        nov = sorted({x.group(1) for l in lines for x in [re.match(r'plugin (\S+\.dll) \(00000000\s+00000000\) no version data', l)] if x}
                     - {'msdia140.dll'})
        fixed = [d for d in nov if has_version_export(self.winning_file('skse\\plugins\\' + d.lower()))]
        nov = [d for d in nov if d not in fixed]
        if fixed:
            self.add('info', 'SKSE log predates a fix: %s' % ', '.join(fixed),
                     'The last skse64.log skipped these, but the copy installed now has the version export SKSE 1.6 needs.',
                     'Confirm after the next launch: skse64.log should list them as loaded.', fixed, id='skse-fixed')
        if nov:
            self.add('warn', 'SKSE plugins that never load: %s' % ', '.join(nov),
                     'skse64.log reports "no version data": these DLLs are built for Skyrim 1.5.97 and are skipped on %s.' %
                     (self.stats.get('game') or 'this game version'),
                     'Harmless but dead weight. Replace with an AE/NG build if one exists, else untick.', nov, id='skse-nov')

    def check_display(self):
        prefs = self.p.get('skyrimprefs')
        vals = {}
        for l in read_lines(prefs) if prefs else []:
            if '=' in l:
                k, v = l.split('=', 1)
                vals[k.strip().lower()] = v.strip()
        try:
            w, h = int(vals.get('isize w', 0)), int(vals.get('isize h', 0))
        except ValueError:
            return
        if not w or not h:
            return
        ratio = w / h
        self.stats['resolution'] = '%dx%d' % (w, h)
        names = {m.name: m for m in self.mods if not m.is_separator}
        want = '21x9' if 2.2 < ratio < 2.5 else '32x9' if ratio > 3.2 else '16x9'
        wrong = [n for n, m in names.items() if m.enabled and re.search(r'\b(21|32)x9\b', n) and want not in n]
        missing = [n for n, m in names.items() if not m.enabled and want in n and want != '16x9']
        if wrong or missing:
            self.add('warn', 'Aspect-ratio mods do not match %dx%d (%s)' % (w, h, want),
                     fix='Enable the %s versions and disable the others.' % want,
                     items=['enabled but for another ratio: ' + n for n in wrong] + ['disabled: ' + n for n in missing])
        else:
            self.add('info', 'Aspect-ratio mods match %dx%d (%s)' % (w, h, want))

    def check_addons(self):
        lo = self.lo
        names = [x.lower() for x in lo.order]
        present = [p for p in list(ADDON_ANCHORS) + list(ADDON_BEFORE) + list(ADDON_LAST) if p in lo.pos]
        if not present:
            return
        bad = []
        for p, after in ADDON_ANCHORS.items():
            if p in lo.pos and after in lo.pos and lo.pos[p] != lo.pos[after] + 1:
                bad.append('%s should load directly after %s' % (p, after))
        for p, before in ADDON_BEFORE.items():
            if p in lo.pos and before in lo.pos and lo.pos[p] != lo.pos[before] - 1:
                bad.append('%s should load directly before %s' % (p, before))
        wv = lo.pos.get('synthesis - water & vertex.esp')
        for p in ADDON_LAST:
            if p in lo.pos and wv is not None and lo.pos[p] > wv:
                bad.append('%s must load before Synthesis - Water & Vertex.esp' % p)
        self.add('error' if bad else 'info', 'Bruma / Interesting NPCs add-on order: %s' % ('%d problem(s)' % len(bad) if bad else 'ok'),
                 'Order from the add-on guides (Nexus 190293).', 'Fix the order in MO2\'s plugin tab.', bad)

    def check_cells(self):
        """Cells your plugins put objects into that a list mod rebuilds (interiors) or reshapes (terrain)."""
        lo = self.lo
        if not self.user_plugins:
            return
        self.say('cell check')
        user = {x.lower() for x in self.user_plugins}
        mine = collections.defaultdict(collections.Counter)
        for p in self.user_plugins:
            h = lo.header(p)
            ml = [m.lower() for m in h.masters] if h else []
            for typ, rfl, fid, ver, cell in walk_records(lo.owner[p.lower()][1]):
                if cell is None or typ not in ('REFR', 'ACHR'):
                    continue
                key, new = resolve(fid, ml, p, h.light)
                if new:
                    mine[resolve(cell, ml, p, h.light)[0]][p] += 1
        if not mine:
            return
        land = collections.defaultdict(set)
        rebuilt = collections.defaultdict(set)
        skip = re.compile(r'^(synthesis|occlusion|dyndolod|lux|fwmf|skyrim\.esm|update\.esm|dawnguard|hearthfires|dragonborn|unofficial skyrim)', re.I)
        for p in lo.order:
            if p.lower() in user or skip.search(p):
                continue
            h = lo.header(p)
            if h is None:
                continue
            ml = [m.lower() for m in h.masters]
            newrefs = collections.Counter()
            for typ, rfl, fid, ver, cell in walk_records(lo.owner[p.lower()][1]):
                if cell is None:
                    continue
                ck = resolve(cell, ml, p, h.light)[0]
                if ck not in mine:
                    continue
                if typ == 'LAND':
                    land[ck].add(p)
                elif typ in ('REFR', 'ACHR') and resolve(fid, ml, p, h.light)[1]:
                    newrefs[ck] += 1
            for ck, n in newrefs.items():
                if n >= 20:
                    rebuilt[ck].add(p)
        per = collections.defaultdict(lambda: [0, 0, 0])
        for ck, by in mine.items():
            for p, n in by.items():
                if ck in land:
                    per[p][0] += 1
                if ck in rebuilt:
                    per[p][1] += 1
                if ck in land or ck in rebuilt:
                    per[p][2] += n
        rows = ['%s: %d objects; %d cells whose LAND a list mod overrides (height or texture) / %d cells rebuilt by a list mod' % (p, v[2], v[0], v[1])
                for p, v in sorted(per.items(), key=lambda kv: -(kv[1][0] + kv[1][1])) if v[0] or v[1]]
        if rows:
            self.add('warn', 'Your mods place objects in cells LoreRim changes (%d plugins)' % len(rows),
                     'Objects placed against vanilla terrain or vanilla interiors can float, sink or clip where LoreRim moved the '
                     'ground or rebuilt the room (JK\'s, Snazzy, SkyrimHouseRemodel, COTN, Northern Roads...).',
                     'For the exact objects that collide, run work/lorerim/tools/placement.py + placement_doc.py: it lists each one '
                     'with its room and in-game ref ID (docs/LoreRim placement check). Prefer portable/craftable versions of '
                     'storage and crafting add-ons.', rows, id='cells')
