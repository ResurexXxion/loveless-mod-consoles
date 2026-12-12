"""Terraria with tModLoader (Steam, Workshop mods).

Read-only toward the game, the Workshop folder, the Mods folder and the saves. tModLoader runs as dotnet.exe.
"""
import os, re, time

from loveless_console.core.pack import GamePack, Finding, preflight_result
from loveless_console.core.saves import SaveSet
from loveless_console.core import paths as P
from loveless_console.core.util import IS_WIN, read_text, fmt_dur
from .rules import RULES
from .analyzer import TmlAnalyzer
from . import mods as M

APPID = '1281930'


class Pack(GamePack):
    id = 'terraria'
    name = 'Terraria (tModLoader)'
    short = 'Terraria'
    version = '2.0.0'
    status = 'done'           # ran on the developer's PC 2026-11-21 with the game (see the pack notes); no open bugs
    steam_appid = APPID
    process_names = ['dotnet.exe', 'tModLoader.exe']
    # the game itself, not the Steam helper (-terrariasteamclient) or a dedicated server
    cmdline_match = r'^(?!.*-terrariasteamclient)(?!.*\s-server\b).*tModLoader\.(dll|exe)'
    keys = {'W': ('world generation attempts', 'worldgen'),
            'P': ('mod load profiler (slowest mods)', 'loadprof'),
            'N': ('known issues tally', 'known'),
            'X': ('caught exceptions by mod', 'caught'),
            'M': ('enabled mods with versions', 'mods')}
    DEFAULT_SETTINGS = {
        'key_clash_ignore': [],      # key names or "ActionA+ActionB" not to warn about
        'pins': {},                  # {"SomeMod_Config.json": {"Setting": value}}: warn when a mod config drifts
    }
    rules = RULES
    Analyzer = TmlAnalyzer
    dump_notes = [(('fna3d', 'sdl2', 'faudio', 'libtheorafile'),
                   "FNA (Terraria's graphics / input / audio layer) is on the crashing thread: usually the GPU driver, an overlay, "
                   'or a mod drawing something invalid.')]
    min_ingame_s = 600

    def __init__(self, ctx):
        super().__init__(ctx)
        self._an = None
        self._mods = None

    # ------------------------------------------------------------------ discovery
    def detect(self):
        tml = self.ctx.path_override('game_dir')
        if not tml:
            tml = P.find_steam_game(APPID, ('tModLoader',)) or ''
            if tml and not os.path.isfile(os.path.join(tml, 'tModLoader.dll')):
                tml = ''
        user = self.ctx.path_override('user_dir')
        if not user:
            user = P.my_games_dir('Terraria', 'tModLoader') if IS_WIN else \
                os.path.join(os.path.expanduser('~'), '.local', 'share', 'Terraria', 'tModLoader')
        ws = self.ctx.path_override('workshop_dir')
        if not ws and tml:
            c = os.path.normpath(os.path.join(tml, '..', '..', 'workshop', 'content', APPID))
            ws = c if os.path.isdir(c) else (P.workshop_dir(APPID) or '')
        cloud = self.ctx.path_override('cloud_dir') or ''
        if not cloud and tml:
            ud = os.path.normpath(os.path.join(tml, '..', '..', '..', 'userdata'))
            try:
                for u in sorted(os.listdir(ud)):
                    c = os.path.join(ud, u, '105600', 'remote', 'tModLoader')
                    if os.path.isdir(c):
                        cloud = c
                        break
            except OSError:
                pass
        logs = self.ctx.path_override('logs') or (os.path.join(tml, 'tModLoader-Logs') if tml else '')
        self.paths = {'game_dir': tml, 'user_dir': user, 'workshop_dir': ws or '', 'cloud_dir': cloud, 'logs': logs}
        return bool(tml or (logs and os.path.isfile(os.path.join(logs, 'client.log'))))

    def p(self, key):
        if not self.paths:
            self.detect()
        return super().p(key)

    def logs(self):
        d = self.p('logs')
        out = {}
        for src, n in (('client', 'client.log'), ('natives', 'Natives.log'), ('steam', 'terrariasteamclient.log')):
            f = os.path.join(d or '', n)
            if d and os.path.isfile(f):
                out[src] = f
        return out

    def source_for(self, path):
        n = os.path.basename(path).lower()
        if 'natives' in n:
            return 'natives'
        if 'steamclient' in n:
            return 'steam'
        return 'client'

    # ------------------------------------------------------------------ mods on disk
    def enabled(self):
        return M.read_enabled(self.p('user_dir'))

    def tml_version(self):
        return M.tml_version(self.p('game_dir'), self.logs().get('client'))

    def installed(self, info=False):
        return M.installed_mods(self.p('workshop_dir'), self.p('user_dir'), self.tml_version(), info)

    def analyzer(self, known=None, ignore=None, expected=None):
        from loveless_console.core.history import History
        prev = [r.get('mod_load_s') for r in History(self.ctx.file('history.json')).runs()[-10:] if r.get('mod_load_s')]
        self._an = TmlAnalyzer(self.ruleset(), known=known, ignore=ignore, expected=expected,
                               enabled=self.enabled() or (), prev_loads=prev)
        return self._an

    def mods_loaded(self, analyzer):
        return (analyzer.mods_n or analyzer.sandboxed or None) if analyzer is not None else None

    def game_version(self, analyzer=None):
        an = analyzer if analyzer is not None else self._an
        v = ((getattr(an, 'header', None) or {}).get('tModLoader') or '').split('+')[-1] or self.tml_version()
        st = self.ctx.load_state()
        if v and st.get('last_tml') != v:
            st['last_tml'] = v
            self.ctx.save_state(st)
        return v or st.get('last_tml')

    # ------------------------------------------------------------------ evidence
    def save_sets(self):
        out = []
        for root, label in ((self.p('user_dir'), ''), (self.p('cloud_dir'), 'cloud ')):
            if not root:
                continue
            out.append(SaveSet(label + 'worlds', os.path.join(root, 'Worlds'), r'\.(wld|twld)$', is_auto=lambda n: False, min_bytes=1024))
            out.append(SaveSet(label + 'players', os.path.join(root, 'Players'), r'\.(plr|tplr)$', is_auto=lambda n: False, min_bytes=256))
        return out

    def dump_dirs(self):
        return [P.crash_dump_dir()] + ([self.p('game_dir')] if self.p('game_dir') else [])

    def dump_filter(self, filename):
        f = filename.lower()
        return f.endswith(('.dmp', '.mdmp')) and f.startswith(('dotnet', 'tmodloader'))

    def snapshot_files(self):
        u = self.p('user_dir') or ''
        return {'enabled.json': os.path.join(u, 'Mods', 'enabled.json'), 'input profiles.json': os.path.join(u, 'input profiles.json'),
                'config.json': os.path.join(u, 'config.json')}

    def fingerprint(self):
        en = self.enabled()
        if en is None:
            return None
        mods = self.installed()
        items = {e: (mods[e]['ver'] if e in mods else '(missing)') for e in en}
        return {'game': self.tml_version() or None, 'items': items, 'order': [],
                'files': M.config_sigs(self.p('user_dir')), 'off': sorted(m for m in mods if m not in set(en))}

    # ------------------------------------------------------------------ pre-flight
    def preflight(self, progress=None):
        t0 = time.time()
        say = progress or (lambda s: None)
        F, exp = [], {}
        user = self.p('user_dir')
        say('reading enabled.json')
        en = self.enabled()
        if en is None:
            F.append(Finding('error', 'enabled.json not found or unreadable', os.path.join(user or '?', 'Mods', 'enabled.json'),
                             'Start tModLoader once, or set "user_dir" under "paths" in settings.json.'))
            return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1)})
        ens = set(en)
        say('reading mod headers')
        mods = self.installed(info=True)
        tml = self.tml_version()
        F.append(Finding('info', 'tModLoader %s: %d mods enabled, %d installed' % (tml or '?', len(en), len(mods))))
        missing = [e for e in en if e not in mods]
        if missing:
            F.append(Finding('error', '%d enabled mod(s) are not installed' % len(missing),
                             'Unsubscribed, or the Workshop has no build for this tModLoader version.', 'Re-subscribe, or disable them in Mods.',
                             items=missing))
        need_off, need_gone = [], []
        for e in en:
            for r in (mods.get(e) or {}).get('refs', []):
                rn = r.split('@')[0]
                if rn not in mods:
                    need_gone.append('%s needs %s' % (e, rn))
                elif rn not in ens:
                    need_off.append('%s needs %s' % (e, rn))
        if need_gone:
            F.append(Finding('error', 'Missing dependencies', 'These mods need a mod that is not installed.', 'Subscribe to the missing mods.',
                             items=need_gone))
        if need_off:
            F.append(Finding('warn', 'Dependencies installed but not enabled', 'tModLoader usually enables them itself.',
                             'Enable them in Mods to be sure.', items=need_off))
        if 'WorldGenPreviewer' in ens:
            F.append(Finding('error', 'WorldGenPreviewer is enabled', 'It touches the UI from the world-generation thread; with a large mod list '
                             'that crashes world creation ("Collection was modified").', 'Disable it.'))
            exp['gen.previewer'] = 'the pre-flight warned: WorldGenPreviewer is enabled'
        if 'CompatChecker' in ens:
            F.append(Finding('warn', 'CompatChecker is enabled', 'Its web service is gone (HTTP 404), so it does nothing.', 'Disable it.'))
        if 'SOTS' in ens and 'Origins' in ens:
            F.append(Finding('warn', 'SOTS + Origins: choose the world evil by hand',
                             'With an Origins evil (or Random) SOTS fails at "SOTS: Structures": it only finds vanilla Corruption/Crimson.',
                             'On the world-creation screen pick Corruption or Crimson.'))
            exp['gen.sots_evil'] = 'the pre-flight warned: SOTS + Origins'
        if 'WorldGenGuard' in ens and 'WorldGenGuard' in mods:
            F.append(Finding('info', 'World Gen Guard %s enabled (off-map tiles, TileFrame chains, broken tile entities)' % mods['WorldGenGuard']['ver']))
        else:
            risky = [n for n, why in (('Bismuth', 'can place tiles outside the map'),
                                      ('ContinentOfJourney', 'Homeward Journey: its Shadow Wall pass can loop'),
                                      ('CalamityMod', 'its lab hologram projector can lose its tile and stop a world loading')) if n in ens]
            if risky:
                F.append(Finding('info', 'Mods with known world-generation hazards are enabled: ' + ', '.join(risky),
                                 'If world creation fails or hangs, W shows the failing pass and the likely cause.'))
        if 'QwertyMod' in ens and 'QwertyChecklistBridge' not in ens:
            F.append(Finding('info', "Qwerty's bosses will be missing from Boss Checklist",
                             'QwertyMod still uses the old Boss Checklist calls (harmless).'))
        # installed but switched off, new since the last good run (or the last 7 days): the mod-browser trap
        say('checking new downloads')
        from loveless_console.core.baseline import Baseline
        old = Baseline(self.ctx.file('lastgood.json')).last_good() or {}
        since = time.time() - 7 * 86400
        if old.get('off') is not None:
            fresh = [m for n, m in mods.items() if n not in ens and n not in old['off'] and n not in old.get('items', {})]
        else:
            fresh = [m for n, m in mods.items() if n not in ens and (m.get('mtime') or 0) >= since]
        if fresh:
            items = []
            for m in sorted(fresh, key=lambda m: m.get('mtime') or 0):
                need = [r.split('@')[0] for r in m.get('refs', []) if r.split('@')[0] not in mods]
                disp = M.norm_display(m.get('disp'))
                items.append('%s %s%s%s' % (m['name'], m['ver'], (' ("%s")' % disp[:60]) if disp and disp != m['name'] else '',
                                            ('  needs ' + ', '.join(need) + ' (not installed)') if need else ''))
            F.append(Finding('warn', '%d new mod(s) downloaded but NOT enabled' % len(fresh),
                             'Installed since the last good run (or this week) but switched off, so they do not load.',
                             'Enable them in Mods, then quit and relaunch.', items=items))
        say('keybinds')
        for lv, key, acts in self._clashes():
            if lv == 'warn':
                F.append(Finding('warn', 'Key clash: %s is bound to %s' % (key, ' AND '.join(acts)), fix='Rebind one in Controls (j lists all).'))
        drift = M.check_pins(user, self.ctx.settings.get('pins'))
        if drift:
            F.append(Finding('warn', 'Mod config drifted from your pins', items=drift, fix='Set them again in the mod config, or update the pin.'))
        if user:
            from loveless_console.core.sysinfo import disk_free
            try:
                free = disk_free(user)
                if free is not None and free < 5 * 1024 ** 3:
                    F.append(Finding('warn', 'Only %.1f GB free on the save drive' % (free / 1024 ** 3),
                                     fix='Free some space: tModLoader writes world backups on every save.'))
            except Exception:
                pass
            wd = os.path.join(user, 'Worlds')
            if os.path.isdir(wd):
                n = len([f for f in os.listdir(wd) if f.endswith('.wld')])
                F.append(Finding('info', 'local worlds: %d   Steam Cloud folder: %s' % (n, 'found' if self.p('cloud_dir') else 'none found')))
        if self.ctx.settings.get('online_checks'):
            say('Workshop check')
            try:
                for lv, t in M.workshop_findings(mods, en):
                    F.append(Finding(lv, t))
            except Exception as e:
                F.append(Finding('info', 'Workshop check skipped: %s' % e))
        self._mods = mods
        return preflight_result(F, exp, {'seconds': round(time.time() - t0, 1), 'enabled': len(en), 'installed': len(mods)})

    # ------------------------------------------------------------------ optional features
    def _clashes(self):
        kb = M.keybinds(self.p('user_dir'))
        if not kb:
            return []
        return M.key_clashes(kb[1], self.ctx.settings.get('key_clash_ignore'))

    def keybind_clashes(self):
        kb = M.keybinds(self.p('user_dir'))
        if not kb:
            return ['input profiles.json not found or unreadable']
        prof, binds = kb
        out = ['profile "%s": %d mod keys in the file' % (prof, sum(1 for b in binds if b[2]))]
        cl = M.key_clashes(binds, self.ctx.settings.get('key_clash_ignore'))
        if not cl:
            out.append('no key is shared between a mod action and another action')
        for lv, key, acts in cl:
            out.append('%s  %-16s %s' % ('CLASH ' if lv == 'warn' else 'shared', key, '  AND  '.join(acts)))
        out.append('mod keys:')
        out += ['  %-44s %s' % (a, k) for a, k, is_mod in sorted(binds) if is_mod]
        out.append('"shared" = a mod key also used by a vanilla action (often on purpose). Keys never changed in Controls may not be in the file.')
        out.append('To silence one, add the key or "ActionA+ActionB" to "key_clash_ignore" in settings.json.')
        return out

    def online_check(self):
        en = self.enabled() or []
        return ['%s %s' % ('!' if lv == 'warn' else '-', t) for lv, t in M.workshop_findings(self.installed(), en)]

    def reading(self, pm):
        an = self._an
        out = []
        if an is None:
            return out
        if an.native_summary():
            out.append('Natives.log recorded a native crash (%s). The mod frames in its summary name the code that was running.' % an.native['kind'])
        g = an.gen
        if g and g['result'] in ('', 'CRASHED') and pm['run']['verdict'] != 'clean':
            out.append('It died during world generation, in or right after the pass "%s". Passes run in order; the mod that owns that pass '
                       '(or the next one) is the suspect.' % g['pass'])
        if an.steam_lost and not an.shutdown:
            out.append('terrariasteamclient.log: the connection to tModLoader closed unexpectedly, which confirms an abnormal end.')
        if pm.get('dumps'):
            out.append('Mods are .NET code loaded from memory, so they never show up as modules in a dump; Natives.log and client.log name them.')
        if an.in_world and pm['run']['verdict'] != 'clean':
            out.append('You were in %s. World and player copies are in the save-backups folder (o opens the data folder).' % an.in_world)
        return out

    def info_lines(self):
        self.p('game_dir')
        rows = [('tModLoader', self.p('game_dir')), ('Logs', self.p('logs')), ('User folder', self.p('user_dir')),
                ('Workshop', self.p('workshop_dir')), ('Steam Cloud', self.p('cloud_dir') or '(none found)')]
        return ['%-12s %s' % (k, v or '-') for k, v in rows]

    def scrub_words(self):
        an = self._an
        if an is None:
            return ()
        return tuple({w['player'] for w in an.worlds if w.get('player')} | ({an.player} if an.player else set()))

    # ------------------------------------------------------------------ pack keys
    def _show(self, ui, sid):
        ui.show_section(ui.mon.an.section(sid))

    def action_worldgen(self, ui):
        self._show(ui, 'worldgen')
        an = ui.mon.an
        if an.worlds:
            self._show(ui, 'worlds')

    def action_loadprof(self, ui):
        self._show(ui, 'loadprof')

    def action_known(self, ui):
        self._show(ui, 'known')

    def action_caught(self, ui):
        sec = ui.mon.an.section('caught')
        ui.show_section(sec or {'title': 'Caught exceptions by mod', 'lines': ['none']})

    def action_mods(self, ui):
        en = self.enabled()
        if en is None:
            ui.out('  enabled.json not found')
            return
        mods = self._mods or self.installed()
        times = getattr(ui.mon.an, 'add_times', {})
        ui.head('Enabled mods: version tModLoader picks, build, load seconds, source (%d)' % len(en))
        for e in sorted(en, key=str.lower):
            m = mods.get(e)
            if not m:
                ui.out(ui.c('red', '  %-34s NOT INSTALLED' % e[:34]))
                continue
            line = '  %-34s %-14s %-8s %6s %s' % (e[:34], m['ver'][:14], m['built'], ('%.0fs' % times[e]) if e in times else '', m['from'])
            ui.out(ui.c('dim', line) if re.match(r'^202[0-3]', m['built'] or '') else line)
        ui.out(ui.c('dim', '  (dim = built for a tModLoader from 2023 or older: it loads, but nobody has rebuilt it lately)'))
