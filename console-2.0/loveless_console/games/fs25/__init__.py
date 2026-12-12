"""Farming Simulator 25 (Steam, Windows): mods from ModHub as zips in the profile's mods folder, staged in batches.

Ported from FS25 Console 1.x (work\\fs25-console, package fs25con). Follows log.txt in Documents\\My Games\\
FarmingSimulator2025 (rewritten at each launch; the game moves the old one to logs\\), names the mod behind each error
(the mod path in the line, or the mod frame of the Lua call stack that does the work), counts unoptimised textures per
mod, and works out when the savegame finished loading. The pre-flight reads every mod zip (modDesc.xml and what is in
it) and the savegames: broken zips, "(1)" copies, zips inside folders, packs of zips, FS22 leftovers, mods newer than
the game, duplicates, missing required mods, known conflicting pairs, mods the plan left out, savegames that use mods
you no longer have, and the graphics settings that matter for video memory. P shows modpack plan progress (when a plan is set) and M
estimates video memory per mod; the video memory ledger (V) gets the plan's batch as its label. Online checks against
ModHub, GitHub and the GIANTS patch list are opt-in. Read-only toward the game, the mods and the savegames.
"""
import json, os, re, subprocess, sys, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import human_size, gb, read_text, IS_WIN
from .rules import RULES, BATCH_TITLES, LEFT_OUT
from .analyzer import FsAnalyzer, settings_findings
from . import mods as modscan

APPID = '2300320'
EXE = 'FarmingSimulator2025Game.exe'
LAUNCHER = 'FarmingSimulator2025.exe'
PROFILE = 'FarmingSimulator2025'
DEBUG_RX = r'\[DEBUG\]|\[debug '


class FsSaveSet(SaveSet):
    """savegame1..20: only the slots that hold a game (the game creates all twenty empty folders)."""

    def scan(self):
        return {n: g for n, g in super().scan().items()
                if any(os.path.basename(f) == 'careerSavegame.xml' for f in g['files'])}


class Pack(GamePack):
    id = 'fs25'
    name = 'Farming Simulator 25'
    short = 'FS25'
    version = '2.0.0'
    status = 'beta'
    tied_to = None
    steam_appid = APPID
    process_names = [EXE]
    extra_app_names = (LAUNCHER,)
    keys = {'P': ('modpack plan progress (which batch you are on)', 'plan'),
            'M': ('memory budget: estimated video memory per mod', 'budget'),
            'T': ('the live log in its own window (every line, coloured)', 'logwindow'),
            'D': ('CoursePlay / [DEBUG] lines in the raw log (r) on / off', 'debuglines')}
    commands = {'plan': 'modpack plan progress (which batch you are on)',
                'budget': 'estimated video memory per mod (worst case and in your current savegame)',
                'import_ledger': 'copy the video memory ledger of FS25 Console 1.x (work\\fs25-console\\data) into this one'}
    DEFAULT_SETTINGS = {
        'keep_save_backups': 5,        # a savegame slot is tens of MB; five copies per slot
        'gpu_poll_s': 5,
        'online_cache_hours': 12,
        'modhub_ids': {},              # {"FS25_SomeMod": 123456} when the ModHub search can't find a mod by its title
        'github_mods': {'FS25_AutoDrive': 'Stephan-S/FS25_AutoDrive',
                        'FS25_RealisticLivestockRM': 'rittermod/FS25_RealisticLivestockRM'},
        'auto_batch_label': True,      # the ledger label follows the plan's batch ("Batch 3") unless you set one with V
        'hide_debug_lines': False,     # D: hide CoursePlay's [DEBUG] lines in the raw log (remembered)
        'height_type_cap': None,       # the map's tip-heap limit (63, 127 or 255); None = just show the count
        'audit_dir': None,             # an audit folder with manifest.tsv / prior_losers.txt to check the mods folder against
    }
    rules = RULES
    Analyzer = FsAnalyzer
    min_ingame_s = 300

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._mods = None
        self._online = None
        self.responding = None       # the game window answers (from watch_process; the analyzer's live in-game guess)

    # ------------------------------------------------------------------ discovery
    def detect(self):
        o = self.ctx.path_override
        game = o('game_dir') or self._find_game()
        profile = o('profile_dir') or P.my_games_dir(PROFILE)
        mods, override = o('mods_dir'), False
        if not mods:
            mods, override = mods_dir_of(profile)
        self.paths = {'game_dir': game or '', 'profile_dir': profile, 'mods_dir': mods,
                      'old_logs': os.path.join(profile, 'logs')}
        self._mods_override = override
        return bool(game and os.path.isdir(game)) or os.path.isfile(os.path.join(profile, 'log.txt'))

    @staticmethod
    def _find_game():
        d = P.find_steam_game(APPID, ('Farming Simulator 25',))
        if d and (os.path.isfile(os.path.join(d, 'x64', EXE)) or os.path.isfile(os.path.join(d, LAUNCHER))):
            return d
        return None

    def p(self, key):
        if not self.paths:
            self.detect()
        return self.ctx.path_override(key) or self.paths.get(key)

    def log_path(self):
        return os.path.join(self.p('profile_dir') or '', 'log.txt')

    def logs(self):
        f = self.log_path()
        return {'log': f} if os.path.isfile(f) else {}

    def source_for(self, path):
        return 'log'

    def analyzer(self, known=None, ignore=None, expected=None):
        self._an = FsAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected, env=self)
        return self._an

    def installed_names(self):
        return [m.name for m in self._mods or ()]

    def slot_info(self, slot=None):
        """careerSavegame.xml of a slot (default: the one written last), without the vehicle lists."""
        dirs = modscan.savegame_dirs(self.p('profile_dir'))
        if not dirs:
            return None
        d = next((x for x in dirs if os.path.basename(x) == slot), None) if slot else None
        d = d or max(dirs, key=lambda x: _mtime(os.path.join(x, 'careerSavegame.xml')))
        return modscan.read_savegame(d, items=False)

    def watch_process(self, proc, age_s, analyzer):
        self.responding = proc.get('responding', True) if proc else None
        return []

    def mods_loaded(self, analyzer):
        return len(getattr(analyzer, 'loaded', ()) or ()) or None

    def not_good_reason(self, analyzer, run):
        """A session that hit a game limit (fill types, height types, out of memory) dropped content even if it played
        long and closed cleanly: it must not become the known-good mod set."""
        an = analyzer or self._an
        fat = [g for g in (getattr(an, 'groups', None) or {}).values() if g.level == 'fatal' and not getattr(g, 'expected', None)]
        if not fat:
            return None
        return 'fatal-level problem logged: %s' % fat[0].title

    def header_from_log(self):
        """Header facts of the current log (game version, modDesc version, card, graphics settings)."""
        an = self._an
        if an is not None and an.header.get('game_version'):
            return an.header
        a = FsAnalyzer(self.ruleset())
        try:
            with open(self.log_path(), encoding='utf-8', errors='replace') as fh:
                for i, line in enumerate(fh):
                    a.feed(line, 'log')
                    if i > 400 or not a.in_header:
                        break
        except OSError:
            pass
        return a.header

    def game_version(self, analyzer=None):
        an = analyzer or self._an
        if an is not None and an.header.get('game_version'):
            return an.header['game_version']
        return self.header_from_log().get('game_version')

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        d = self.p('profile_dir')
        # the game writes a whole slot folder per save (into tempsavegame first, then swaps it in); no minimum interval:
        # save and save-and-quit come seconds apart, and the later one is the one to keep (settling covers a slot mid-write)
        return [FsSaveSet('savegames', d, r'^savegame\d+$', folders_are_saves=True, is_auto=lambda n: False)] \
            if d else []

    def dump_dirs(self):
        out = [P.crash_dump_dir()]
        # FS25 Console 1.x's Enable-CrashDumps.bat sent this game's dumps to its own folder (a per-exe LocalDumps key)
        try:
            import winreg
            v = P._reg_value(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps\%s' % EXE,
                             'DumpFolder')
        except Exception:
            v = None
        if v:
            v = os.path.expandvars(v)
            if v not in out:
                out.append(v)
        return out

    def snapshot_files(self):
        out = {}
        for n in ('game.xml', 'gameSettings.xml'):
            p = os.path.join(self.p('profile_dir') or '', n)
            if os.path.isfile(p):
                out[n] = p
        return out

    def fingerprint(self):
        """Every mod in the mods folder with its version, the game version, and the graphics settings that cost video memory."""
        md = self.p('mods_dir')
        if not md or not os.path.isdir(md):
            return None
        mods = modscan.scan_mods(md, os.path.join(self.ctx.cache_dir, 'mods.json'))
        self._mods = mods
        h = self.header_from_log()
        sets = {k: h.get(k) for k in ('swapchain', 'dlss', 'fog', 'tex_budget', 'hw_level', 'foliage_dist', 'view_dist') if h.get(k)}
        return {'game': h.get('game_version'), 'items': {m.name: m.version or ('%s' % human_size(m.size)) for m in mods},
                'order': [], 'settings': sets, 'files': {}}

    # ------------------------------------------------------------------ pre-flight
    def scan(self, progress=None):
        self._mods = modscan.scan_mods(self.p('mods_dir'), os.path.join(self.ctx.cache_dir, 'mods.json'), progress)
        return self._mods

    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        profile, md = self.p('profile_dir'), self.p('mods_dir')
        if not profile or not os.path.isdir(profile):
            return preflight_result([Finding('error', 'FS25 profile folder not found', profile or '?',
                                             'Start the game once, or set "profile_dir" under "paths" in settings.json.')])
        F = []
        if not md or not os.path.isdir(md):
            F.append(Finding('warn', 'No mods folder', md or '?', 'The game creates it at first start; or check modsDirectoryOverride '
                                                                  'in gameSettings.xml.'))
        mods = self.scan(say)
        names = {m.name for m in mods}
        say('reading savegames')
        sgs = [modscan.read_savegame(d, names) for d in modscan.savegame_dirs(profile)]
        hdr = self.header_from_log()
        on = None
        if self.ctx.settings.get('online_checks'):
            from .online import Online
            on = Online(self.ctx, say).check(mods, hdr.get('game_version'))
            self._online = on
        card = hdr.get('vram_gb')
        for f in modscan.preflight(mods, sgs, hdr.get('moddesc'), card, settings_findings(hdr, card), on):
            F.append(Finding(f['level'], f['title'], f['detail'], f['fix'], f['items'], id=f['cat']))
        say('checking limits')
        for f in self._setup_findings(mods, sgs, md):
            F.append(Finding(f['level'], f['title'], f['detail'], f['fix'], f['items'], id=f['cat']))
        plan = modscan.plan_status(mods)
        sg = self._current_savegame(sgs)
        bud = modscan.budget(mods, sg)
        bud['savegame'] = {'name': sg['name'], 'slot': sg['slot']} if sg else None
        if plan['rows']:             # no plan in rules.PLAN (the public build): no plan finding, no batch labels
            F.append(self._plan_finding(plan))
        F.append(self._budget_finding(bud))
        if getattr(self, '_mods_override', False):
            F.append(Finding('info', 'gameSettings.xml points the game at another mods folder: %s' % md))
        exp = {}
        for m in mods:
            if m.name in LEFT_OUT:
                exp['mod:' + m.name.lower()] = 'pre-flight: left out of the plan on purpose'
        pf = preflight_result(F, exp, modscan.stats(mods, round(time.time() - t0, 1)))
        pf['plan'], pf['budget'], pf['online'] = plan, bud, on
        if plan['rows'] and self.ctx.settings.get('auto_batch_label', True):
            try:
                self._auto_label(plan)
            except Exception:
                pass
        return pf

    def _setup_findings(self, mods, sgs, md):
        """Fill-type and height-type limits, and the audit folder (setupcheck.py). Never breaks the pre-flight."""
        from . import setupcheck as sc
        out, names = [], [m.name for m in mods]
        st = self.ctx.settings
        try:
            p, sess = sc.latest_session_log(self.ctx.sessions_dir)
            if p:
                ft = sc.read_fill_types(p)
                out.append(sc.fill_type_finding(ft, sc.fill_type_estimate(ft, names), sess, modscan.finding))
        except Exception as e:
            out.append(modscan.finding('info', 'limits', 'Fill-type check failed: %s' % e))
        try:
            h = sc.height_finding(sgs, st.get('height_type_cap'), modscan.finding)
            if h:
                out.append(h)
        except Exception as e:
            out.append(modscan.finding('info', 'limits', 'Height-type check failed: %s' % e))
        try:
            ad = (st.get('paths') or {}).get('audit_dir') or st.get('audit_dir')
            out += sc.audit_findings(ad, md, names, os.path.join(self.ctx.cache_dir, 'patched_hashes.json'), modscan.finding)
        except Exception as e:
            out.append(modscan.finding('info', 'audit', 'Audit check failed: %s' % e))
        return out

    @staticmethod
    def _current_savegame(sgs):
        return max(sgs, key=lambda s: s.get('mtime', 0)) if sgs else None

    @staticmethod
    def _plan_finding(plan):
        cur = plan['current']
        b = plan['batches'].get(cur) or {}
        if plan.get('full_set'):
            older = ['%s %s (plan %s)' % (r['title'], r['installed_version'], r['plan_version'])
                     for r in plan['rows'] if r['older'] and not r.get('retired')]
            return Finding('info', 'Modpack plan finished: running the full collection (%d mods)' % plan.get('mods', 0),
                           'The staged batches are done; the setup is the whole mods folder now. Ledger rows are labelled '
                           '"Full set (N mods)", so a peak can be compared with the mod count.',
                           'P still shows the batches; V sets your own label.', older, id='plan')
        older = ['%s %s (plan %s)' % (r['title'], r['installed_version'], r['plan_version']) for r in plan['rows'] if r['older']]
        nxt = cur + 1 if (cur + 1) in plan['batches'] else None
        title = ('Modpack plan: batch %d (%s), %d/%d installed' % (cur, BATCH_TITLES.get(cur, ''), b.get('have', 0), b.get('total', 0))
                 if cur else 'Modpack plan: no batch installed yet')
        detail = ('Next: batch %d (%s). ' % (nxt, BATCH_TITLES.get(nxt, '')) if nxt else '') + \
                 ('%d mod(s) older than the plan.' % len(older) if older else '') + \
                 (' Not in the plan: %d.' % len(plan['extras']) if plan['extras'] else '')
        return Finding('info', title, detail.strip(), 'P shows each batch; add the next one only while the last session was green (V).',
                       older, id='plan')

    @staticmethod
    def _budget_finding(bud):
        sg = bud.get('savegame')
        top = ['%s (%s, %s)' % (r['name'], r['kind'], human_size(r['worst'])) for r in bud['rows'][:10] if r['worst']]
        return Finding('info', 'Memory budget (estimate): mods worst case %s%s' % (
            human_size(bud['worst_total']), (', in %s "%s" about %s' % (sg['slot'], sg['name'], human_size(bud['in_save_total'])))
            if sg and bud.get('in_save_total') is not None else ''),
            'File sizes of textures and meshes, not a measurement. The measured peak (V) is what counts.', 'M lists every mod.',
            top, id='budget')

    def _auto_label(self, plan):
        """The ledger label follows the plan ("Batch 3"). A label you set with V stays until the next batch is installed."""
        cur = plan.get('current') or 0
        auto = ('Batch %d' % cur) if cur else 'vanilla'
        if plan.get('full_set'):
            auto = 'Full set (%d mods)' % plan.get('mods', 0)
            cur = 100 + cur          # past every batch, so a label set for a batch gives way
        st = self.ctx.load_state()
        lab, last_auto = st.get('ledger_label'), st.get('fs25_auto_label')
        new = lab
        if not lab or lab == last_auto:
            new = auto
        else:
            base = st.get('fs25_label_plan')
            if base is None:
                st['fs25_label_plan'] = cur
            elif cur > base:
                new = auto
        if new == auto:
            st.pop('fs25_label_plan', None)
        st['ledger_label'], st['fs25_auto_label'] = new, auto
        self.ctx.save_state(st)

    def online_check(self):
        from .online import Online
        mods = self._mods if self._mods is not None else self.scan()
        res = Online(self.ctx).check(mods, self.game_version())
        self._online = res
        out = []
        look = [r for r in res['rows'] if r['status'] != 'up to date']
        out.append('%d mods checked against ModHub / GitHub (cached %sh), %d need a look' % (
            len(res['rows']), self.ctx.settings.get('online_cache_hours', 12), len(look)))
        for r in look:
            out.append('%-40s %-10s %-10s %s' % (r['name'][:40], r['installed'] or '-', r['latest'] or '-', r['status']))
        for f in res['findings']:
            out.append('%s %s' % (f['level'].upper(), f['title']))
            if f.get('fix'):
                out.append('    -> ' + f['fix'])
        return out

    # ------------------------------------------------------------------ post-mortem
    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        v = pm['run']['verdict']
        if v != 'clean' and an.phase == 'loading' and an.cur_mod:
            out.append('It stopped while the savegame was loading; the last mod it started was %s. Errors from that mod (x) '
                       'are the lead; otherwise test without the last batch.' % an.cur_mod)
        fat = [g for g in an.groups.values() if g.level == 'fatal' and g.cat == 'limits']
        if an.clean and fat:
            out.append('The game closed normally, but it hit a game limit: %s. Content was refused, so this mod set is not '
                       'a good one even though nothing crashed; the pre-flight (k) estimates the room left.' % fat[0].title)
        elif v != 'clean' and an.reached('ingame'):
            out.append('The savegame had loaded, so the mods loaded fine; whatever ended it happened in play '
                       '(video memory peak, a script error repeating, or hardware).')
        for lv, t in settings_findings(an.header):
            if lv == 'warn':
                out.append(t)
        tw = sorted(an.texwarn.items(), key=lambda kv: -kv[1])
        if v != 'clean' and tw and tw[0][1] >= 50:
            out.append('%s logged %d unoptimised-texture warnings: a video memory suspect.' % tw[0])
        return out

    def info_lines(self):
        md = self.p('mods_dir')
        rows = [('Game folder', self.p('game_dir')), ('Profile', self.p('profile_dir')), ('log.txt', self.log_path()),
                ('Older logs', self.p('old_logs')),
                ('Mods folder', (md or '-') + (' (modsDirectoryOverride)' if getattr(self, '_mods_override', False) else '')),
                ('Savegames', ', '.join(os.path.basename(d) for d in modscan.savegame_dirs(self.p('profile_dir'))) or '-'),
                ('Crash dumps', '; '.join(self.dump_dirs()))]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]

    # ------------------------------------------------------------------ pack keys
    def _pf(self, ui):
        pf = ui.mon.pf
        if not pf or 'plan' not in pf:
            ui.out(ui.c('dim', '\n  run the pre-flight first (K)' if not ui.mon.pf_running else '\n  the pre-flight is still running'))
            return None
        return pf

    def action_plan(self, ui):
        pf = self._pf(ui)
        if pf:
            for l in plan_lines(pf['plan'], ui.mon.ledger.rows(), ui.mon.thresholds, color=ui.c, dev=ui.dev):
                ui.out(l)

    def action_budget(self, ui):
        pf = self._pf(ui)
        if pf:
            for l in budget_lines(pf['budget'], color=ui.c):
                ui.out(l)

    def ui_start(self, ui):
        if self.ctx.settings.get('hide_debug_lines'):
            self._set_debug_hidden(ui, True)

    @staticmethod
    def _set_debug_hidden(ui, hide):
        cur = ui.exclude.pattern if ui.exclude else ''
        mine = '(?:%s)' % DEBUG_RX
        rest = cur[len(mine):].lstrip('|') if cur.startswith(mine) else cur
        if hide:
            ui.exclude = re.compile(mine + ('|' + rest if rest else ''), re.I)
        else:
            ui.exclude = re.compile(rest, re.I) if rest else None

    def action_debuglines(self, ui):
        cur = ui.exclude.pattern if ui.exclude else ''
        hide = not cur.startswith('(?:%s)' % DEBUG_RX)
        self._set_debug_hidden(ui, hide)
        self.ctx.remember('hide_debug_lines', hide)
        ui.out(ui.c('dim', '  [DEBUG] lines (CoursePlay course planning) %s (remembered for next time)' % (
            'hidden' if hide else 'shown again')))
        if not ui.raw:
            ui.out(ui.c('dim', '  (only matters while the raw log is on: r)'))

    def action_logwindow(self, ui):
        ui.out(ui.c('dim', '  ' + open_log_window(ui.exclude is not None and ui.exclude.pattern.startswith('(?:%s)' % DEBUG_RX))))

    # ------------------------------------------------------------------ command line
    def _cli_pf(self):
        return self.preflight()

    def cmd_plan(self):
        from loveless_console.core import vram
        th = vram.Thresholds(self.ctx.settings, vram.card_gb())
        return plan_lines(self._cli_pf()['plan'], vram.Ledger(self.ctx.file('vram-ledger.json')).rows(), th, dev=True)

    def cmd_budget(self):
        return budget_lines(self._cli_pf()['budget'])

    def cmd_import_ledger(self):
        from loveless_console.core.util import load_json, save_json
        from loveless_console.core.config import app_dir
        src = self.ctx.settings.get('v1_data_dir') or os.path.join(os.path.dirname(app_dir()), 'fs25-console', 'data')
        rows = load_json(os.path.join(src, 'vram_ledger.json'), None)
        if not isinstance(rows, list):
            return ['no FS25 Console 1.x ledger at %s (set "v1_data_dir" in settings.json)' % src]
        dst = self.ctx.file('vram-ledger.json')
        have = load_json(dst, []) or []
        seen = {(r.get('when') or '')[:19] for r in have}
        add = []
        for r in rows:
            if (r.get('when') or '')[:19] in seen:
                continue
            add.append({'when': (r.get('when') or '')[:19], 'label': r.get('batch') or r.get('label'), 'proc_peak': r.get('proc_peak'),
                        'total_peak': r.get('total_peak'), 'mods_loaded': r.get('mods_loaded'), 'verdict': r.get('verdict'),
                        'card_gb': r.get('card_gb'), 'note': r.get('map'), 'source': 'FS25 Console 1.x'})
        merged = sorted(have + add, key=lambda r: r.get('when') or '')
        save_json(dst, merged[-300:])
        return ['%d session(s) imported from %s (%d already there)' % (len(add), src, len(rows) - len(add)), 'ledger: ' + dst]


# ---------------------------------------------------------------------------------------------------------------------
def mods_dir_of(profile):
    """-> (mods folder, True when gameSettings.xml points the game somewhere else with modsDirectoryOverride)."""
    try:
        txt = read_text(os.path.join(profile or '', 'gameSettings.xml'))
        m = re.search(r'<modsDirectoryOverride\s+active="true"\s+directory="([^"]+)"', txt)
        if m:
            return m.group(1).replace('/', os.sep), True
    except OSError:
        pass
    return os.path.join(profile or '', 'mods'), False


def _plain(_name, text):
    return text


def plan_lines(plan, ledger_rows=(), th=None, color=None, dev=False):
    c = color or _plain
    if not plan['rows']:
        return [c('bold', '\n── Modpack plan ──'),
                c('dim', '  No modpack plan is set in this build (PLAN in games\\fs25\\rules.py is empty).')]
    out = [c('bold', '\n── Modpack plan ──')]
    for b in sorted(plan['batches']):
        x = plan['batches'][b]
        done = x['have'] == x['total']
        col = 'grn' if done else ('yel' if x['have'] else 'dim')
        out.append(c(col, '  Batch %d  %-42s %2d/%d installed' % (b, BATCH_TITLES.get(b, ''), x['have'], x['total'])))
        if (x['have'] and not done) or dev or b == plan['current'] + 1:
            for r in plan['rows']:
                if r['batch'] != b:
                    continue
                if r.get('retired'):
                    out.append(c('dim', '      x %-40s dropped: %s' % (r['title'][:40], r['retired'])))
                    continue
                mark = c('grn', '✓') if r['installed'] else c('dim', '·')
                old = c('yel', '  older than planned %s' % r['plan_version']) if r['older'] else ''
                where = r['installed_version'] or c('dim', ('ModHub id %s' % r['modhub_id']) if r['modhub_id'] else 'GitHub')
                out.append('      %s %-40s %s%s' % (mark, r['title'][:40], where, old))
    if plan.get('full_set'):
        out.append(c('grn', '  Plan finished: you run the full collection, %d mods (%d outside the plan).' % (
            plan.get('mods', 0), len(plan['extras']))))
    elif plan.get('extras'):
        out.append(c('dim', '  not in the plan: ' + ', '.join(plan['extras'][:20]) + (' ...' if len(plan['extras']) > 20 else '')))
    rows = list(ledger_rows or [])
    if rows and th is not None:
        last = rows[-1]
        p, t = last.get('proc_peak'), last.get('total_peak')
        z = th.zone(gb(p) if p else None, gb(t) if t else None)
        nxt = {'green': 'Green: OK to add the next batch.', 'yellow': 'Yellow: hold here, or only add scripts (they cost about no video memory).',
               'red': 'Red: remove the last batch or the biggest content mods before playing on.'}.get(z, '')
        if plan.get('full_set'):
            nxt = {'green': 'Green: room to spare.', 'yellow': 'Yellow: near the card\'s limit; add scripts only.',
                   'red': 'Red: lower texture/shadow settings or turn on DLSS before adding anything.'}.get(z, '')
        pk = p or t
        out.append('  last session peak %s (%s). %s' % (('%.1f GB' % gb(pk)) if pk else '-', c({'red': 'red', 'yellow': 'yel'}.get(z, 'grn'), z), nxt))
    else:
        out.append(c('dim', '  no video memory measurements yet: play one session past loading with the console open.'))
    return out


def budget_lines(b, color=None):
    c = color or _plain
    sg = b.get('savegame')
    out = [c('bold', '\n── Memory budget by mod (estimate) %s──' % (('for %s "%s" ' % (sg['slot'], sg['name'])) if sg else '')),
           c('dim', '  worst case = all textures and meshes of the mod in view at once; "in save" = scaled by the items you placed. Scripts ~0.')]
    for r in b['rows'][:25]:
        if not r['worst']:
            continue
        ins = human_size(r['in_save']) if b.get('in_save_total') is not None else '-'
        out.append('  %-44s %-7s %10s %10s %s' % (r['name'][:44], r['kind'], human_size(r['worst']), ins,
                                                 c('dim', '%d placed' % r['items_in_save']) if r['items_in_save'] else ''))
    out.append('  total worst case %s%s' % (human_size(b['worst_total']), (', in this save about %s' % human_size(b['in_save_total']))
                                            if b.get('in_save_total') is not None else ''))
    out.append(c('dim', '  File-size estimates. What counts is the measured peak (V).'))
    return out


def open_log_window(hide_debug=False):
    """A second console window running --tail for this game (every log.txt line, coloured; it survives game restarts)."""
    from loveless_console.core.config import app_dir
    if getattr(sys, 'frozen', False):
        args = [sys.executable]
    else:
        args = [sys.executable, '-m', 'loveless_console']
    args += ['--game', 'fs25', '--tail', '--dev'] + (['--exclude', DEBUG_RX] if hide_debug else [])
    if not IS_WIN:
        return 'run: %s' % ' '.join(args)
    try:
        subprocess.Popen(args, cwd=app_dir(), creationflags=getattr(subprocess, 'CREATE_NEW_CONSOLE', 0x10))
        return 'opened the live log in its own window'
    except Exception as e:
        return 'could not open the live log window: %s' % e


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0
