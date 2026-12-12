"""Command line: `python -m loveless_console [--game ID] [mode]`. With no mode it opens the live console."""
import argparse, json, os, re, sys, time

from . import VERSION, BRAND, SITE, DISCORD
from .core.util import IS_WIN, level_num

# Exit codes. 0-2 belong to --check (clean / warnings / problems), so the launcher .bat closes its window on them.
# Anything the console could not do exits EXIT_ERROR, and the .bat keeps the window open so the message can be read.
EXIT_ERROR = 3


class Parser(argparse.ArgumentParser):
    """argparse exits 2 on a bad option, which is --check's "problems found": use EXIT_ERROR instead."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(EXIT_ERROR, '%s: error: %s\n' % (self.prog, message))


def base_parser(pack_cls=None):
    p = Parser(prog='loveless_console',
                                description='%s %s: live log console, pre-flight checks and crash post-mortems for modded PC games. %s'
                                            % (BRAND, VERSION, SITE))
    p.add_argument('--game', metavar='ID', help='which game (see --list); default: the one installed, or a menu')
    m = p.add_argument_group('modes (default: live console)')
    m.add_argument('--list', action='store_true', help='list the supported games and whether each was found')
    m.add_argument('--check', action='store_true', help='run the pre-flight once; exit code 2 = problems, 1 = warnings, 0 = clean (3 = the console could not run it)')
    m.add_argument('--analyze', nargs='?', const='', metavar='LOG_OR_FOLDER',
                   help='analyse the current log, a saved log, or a session folder')
    m.add_argument('--report', action='store_true', help='HTML report of the current log (+ pre-flight), then open it')
    m.add_argument('--share', nargs='?', const='', metavar='LOG_OR_FOLDER',
                   help='like --analyze, but writes a .zip with your name, PC name, Steam IDs and paths removed')
    m.add_argument('--history', action='store_true', help='list recorded runs')
    m.add_argument('--changes', action='store_true', help='what changed since the last good run')
    m.add_argument('--bless', action='store_true', help='remember the current setup as "last good"')
    m.add_argument('--dumps', action='store_true', help='triage the game\'s crash dumps')
    m.add_argument('--dump-file', metavar='DMP', help='triage one dump file (.dmp, .mdmp or a .zip holding one)')
    m.add_argument('--events', action='store_true', help='Windows events relevant to crashes (last 24 h)')
    m.add_argument('--backup-saves', action='store_true', help='back up every save now')
    m.add_argument('--ledger', action='store_true', help='measured video memory of past sessions')
    m.add_argument('--keybinds', action='store_true', help='keybind clashes, where the game supports it')
    m.add_argument('--online', action='store_true', help='allow online checks for this run (off by default)')
    m.add_argument('--tail', action='store_true', help='plain coloured feed of every log line')
    m.add_argument('--launch', action='store_true', help='start the game, then open the live console')
    m.add_argument('--version', action='version', version='%s %s' % (BRAND, VERSION))
    if pack_cls and getattr(pack_cls, 'commands', None):
        g = p.add_argument_group('%s only' % pack_cls.name)
        for name, help_ in pack_cls.commands.items():
            g.add_argument('--' + name.replace('_', '-'), dest='cmd_' + name, action='store_true', help=help_)
    t = p.add_argument_group('toggles')
    t.add_argument('--dev', action='store_true', help='Dev view: rule ids, raw messages, stack traces')
    t.add_argument('--raw', action='store_true', help='also print every raw log line')
    t.add_argument('--min-level', choices=['info', 'warn', 'error'], help='lowest level printed live (default: warn)')
    t.add_argument('--include', metavar='REGEX', help='only show problems matching')
    t.add_argument('--exclude', metavar='REGEX', help='hide problems matching')
    t.add_argument('--from-start', action='store_true', help='treat the existing log as a live session')
    t.add_argument('--json', action='store_true', help='print JSON (with --check / --analyze / --history / --list)')
    t.add_argument('--no-open', action='store_true', help='do not open reports or folders')
    t.add_argument('--no-archive', action='store_true', help='do not record sessions')
    t.add_argument('--no-saves', action='store_true', help='do not back up saves')
    t.add_argument('--no-gpu', action='store_true', help='do not measure video memory')
    t.add_argument('--no-events', action='store_true', help='do not read the Windows event log')
    t.add_argument('--no-preflight', action='store_true', help='skip the pre-flight at start')
    t.add_argument('--nocolor', action='store_true')
    t.add_argument('--data-dir', help='where the console keeps its data (default: data next to it)')
    t.add_argument('--path', action='append', default=[], metavar='KEY=DIR',
                   help='override a detected path for this run, e.g. --path game_dir=D:\\Games\\X (see i in the console)')
    return p


def pick_game(packs, wanted, data_root, interactive):
    from .core.util import load_json, save_json
    if wanted:
        w = wanted.lower()
        hit = [c for i, c in packs.items() if i == w or c.short.lower() == w or c.name.lower() == w]
        if not hit:
            hit = [c for i, c in packs.items() if w in i or w in c.name.lower()]
        if len(hit) == 1:
            return hit[0]
        sys.exit('Unknown or ambiguous game %r. Known: %s' % (wanted, ', '.join(packs)))
    from .core.config import Ctx
    installed = []
    for cls in packs.values():
        try:
            if cls(Ctx(cls, data_root)).is_installed():
                installed.append(cls)
        except Exception:
            pass
    if len(installed) == 1:
        return installed[0]
    choices = installed or list(packs.values())
    if not interactive:
        sys.exit('Several games found (%s): pick one with --game.' % ', '.join(c.id for c in choices) if installed else
                 'No supported game was found. Pick one with --game and set its folder with --path game_dir=...')
    last = (load_json(os.path.join(data_root, 'launcher.json'), {}) or {}).get('last')
    print('%s %s' % (BRAND, VERSION))
    print('Installed games:' if installed else 'No supported game was found automatically. Pick one and set its folder later:')
    for i, c in enumerate(choices, 1):
        tag = '' if c.status == 'done' else ' (%s)' % c.status
        print('  %d  %s%s%s' % (i, c.name, tag, '   <- last time' if c.id == last else ''))
    default = next((i for i, c in enumerate(choices, 1) if c.id == last), 1)
    try:
        ans = input('Number [%d]: ' % default).strip() or str(default)
    except EOFError:                 # no keyboard (stdin is NUL, which Windows reports as a terminal)
        sys.exit('No game picked: pick one with --game.')
    try:
        cls = choices[int(ans) - 1]
    except (ValueError, IndexError):
        sys.exit('No such number.')
    save_json(os.path.join(data_root, 'launcher.json'), {'last': cls.id})
    return cls


def path_overrides(items):
    paths = {}
    for kv in items or []:
        k, _, v = kv.partition('=')
        if not v:
            sys.exit('--path wants KEY=DIR, got %r' % kv)
        paths[k.strip()] = v.strip()
    return paths


def list_games(packs, data_root, as_json, paths=None):
    from .core.config import Ctx
    from .games import all_packs
    rows = []
    for cls in packs.values():
        pack = cls(Ctx(cls, data_root, {'paths': paths} if paths else None))
        found = pack.is_installed()
        rows.append({'id': cls.id, 'name': cls.name, 'status': cls.status, 'found': found, 'tied_to': cls.tied_to,
                     'paths': pack.paths if found else {}})
    if as_json:
        print(json.dumps(rows, indent=1))
        return
    for r in rows:
        print('%-10s %-40s %-12s %s' % (r['id'], r['name'], r['status'], 'found' if r['found'] else 'not found'))
        if r['tied_to']:
            print('%-10s made for %s' % ('', r['tied_to']))
    for name, err in all_packs.errors.items():
        print('%-10s failed to load: %s' % (name, err))


def files_for(pack, target):
    """--analyze target -> {source: path}. Empty target = the game's current logs."""
    if not target:
        return pack.logs()
    if os.path.isfile(target):
        return {pack.source_for(target): target}
    if os.path.isdir(target):
        d = os.path.join(target, 'logs') if os.path.isdir(os.path.join(target, 'logs')) else target
        out = {}
        for n in sorted(os.listdir(d)):
            p = os.path.join(d, n)
            if os.path.isfile(p) and re.search(r'\.(log|txt)$', n, re.I) and n.lower() not in ('summary.txt',):
                out[pack.source_for(p)] = p
        return out
    sys.exit('Not found: %s' % target)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from .games import all_packs
    from .core.config import Ctx, default_data_root
    packs = all_packs()
    first = Parser(add_help=False)
    first.add_argument('--game')
    first.add_argument('--data-dir')
    first.add_argument('--list', action='store_true')
    first.add_argument('-h', '--help', action='store_true')
    first.add_argument('--version', action='version', version='%s %s' % (BRAND, VERSION))   # no game menu first
    pre, _ = first.parse_known_args(argv)
    data_root = pre.data_dir or default_data_root()
    os.makedirs(data_root, exist_ok=True)
    if pre.list:
        a = base_parser().parse_args(argv)
        list_games(packs, data_root, a.json, path_overrides(a.path))
        return 0
    if not packs:
        sys.exit('No game packs were found. %s' % ('; '.join('%s: %s' % kv for kv in all_packs.errors.items())))
    if pre.help and not pre.game:
        base_parser().print_help()
        print('\nGames: ' + ', '.join('%s (%s)' % (c.id, c.name) for c in packs.values()))
        return 0
    cls = pick_game(packs, pre.game, data_root, interactive=sys.stdin.isatty() and not pre.help)
    a = base_parser(cls).parse_args(argv)
    ov = {'online_checks': True if a.online else None, 'paths': path_overrides(a.path) or None}
    ctx = Ctx(cls, data_root, ov)
    pack = cls(ctx)
    try:
        pack.detect()
    except Exception as e:
        sys.stderr.write('detection failed: %s\n' % e)
    return run_mode(pack, a)


def run(argv=None):
    """Entry point: main() with every failure turned into EXIT_ERROR. sys.exit('message') and an uncaught exception
    both exit 1 in Python, which is --check's "warnings" code, so a double-clicked .bat would close before the message
    could be read."""
    try:
        return main(argv)
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return e.code or 0
        sys.stderr.write('%s\n' % e.code)
        return EXIT_ERROR
    except Exception:
        import traceback
        traceback.print_exc()
        sys.stderr.write('\nThe console stopped on an error (above). Help: %s\n' % DISCORD)
        return EXIT_ERROR


def run_mode(pack, a):
    from .core.monitor import Monitor, postmortem_text
    from .core.ui import ConsoleUI, enable_vt, open_path, make_share_bundle
    from .core import dumps, sysinfo, report, vram
    ctx = pack.ctx
    opts = {k: getattr(a, k) for k in ('dev', 'raw', 'min_level', 'include', 'exclude', 'from_start', 'no_archive', 'no_saves',
                                        'no_gpu', 'no_events', 'no_preflight', 'nocolor')}
    enable_vt('%s: %s' % (pack.short, BRAND))
    color = not a.nocolor and (IS_WIN or sys.stdout.isatty())

    def say(text=''):
        print(text)

    def progress(s):
        if not a.json and sys.stderr.isatty():
            sys.stderr.write('\r' + s[:100].ljust(100) + '\r')
            sys.stderr.flush()

    def oneshot_monitor():
        return Monitor(pack, dict(opts, no_saves=True, no_gpu=True, no_archive=True))

    def show(path):
        if not a.no_open:
            open_path(path)

    # ---- pack-specific commands
    for name in (getattr(pack, 'commands', None) or {}):
        if getattr(a, 'cmd_' + name, False):
            res = getattr(pack, 'cmd_' + name)()
            if a.json:
                print(json.dumps(res, indent=1, default=str))
            else:
                for l in (res if isinstance(res, list) else [json.dumps(res, indent=1, default=str)]):
                    say(l)
            return 0

    if a.check:
        pf = pack.preflight(progress=progress)
        if pf is None:
            sys.exit('%s has no pre-flight.' % pack.name)
        if a.json:
            print(json.dumps(pf, indent=1, default=str))
        else:
            for f in pf['findings']:
                say('%-5s %s' % (f['level'].upper(), f['title']))
                for it in (f.get('items') or [])[:8]:
                    say('      - ' + str(it)[:200])
                if len(f.get('items') or []) > 8:
                    say('      ... %d more (see the report)' % (len(f['items']) - 8))
                if f.get('fix'):
                    say('      -> ' + f['fix'])
            p = ctx.file('preflight.html')
            with open(p, 'w', encoding='utf-8') as fh:
                fh.write(report.render_preflight(pack.name, pf))
            say('report: ' + p)
        c = pf['counts']
        return 2 if c['error'] else (1 if c['warn'] else 0)

    if a.analyze is not None or a.report or a.share is not None:
        target = a.analyze if a.analyze is not None else (a.share or '')
        files = files_for(pack, target)
        if not files:
            sys.exit('No log found for %s. Start the game once, or give a log file.' % pack.name)
        mon = oneshot_monitor()
        if a.report and not a.no_preflight:
            try:
                mon.pf = pack.preflight(progress=progress)
            except Exception as e:
                sys.stderr.write('pre-flight failed: %s\n' % e)
        pm = mon.analyze_files(files)
        if a.share is not None:
            z = make_share_bundle(mon, pm, logs=files)
            say('Shareable copy (personal details removed): ' + z)
            say('Skim report.html inside before posting it. Help: ' + DISCORD)
            show(os.path.dirname(z))
            return 0
        if a.json:
            print(json.dumps(pm, indent=1, default=str))
            return 0
        for l in postmortem_text(pack, pm):
            say(l)
        groups = mon.an.top_groups('warn', 15)
        if groups:
            say('Top problems:')
            for g in groups:
                say('  %-5s x%-4d %s%s%s' % (g.level, g.count, g.title[:100], ' NEW' if g.new else '', (' [%s]' % g.mod) if g.mod else ''))
        p = ctx.file('report.html')
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(report.render_session(pack.name, pm, mon.history.runs()))
        say('report: ' + p)
        if a.report:
            show(p)
        return 0

    if a.history:
        mon = oneshot_monitor()
        if a.json:
            print(json.dumps(mon.history.runs(), indent=1, default=str))
        else:
            for l in mon.history.lines(40) or ['(no runs recorded yet)']:
                say(l)
        return 0

    if a.changes or a.bless:
        fp = pack.fingerprint()
        if not fp:
            sys.exit('%s has no known-good tracking, or its setup could not be read.' % pack.name)
        mon = oneshot_monitor()
        if a.bless:
            mon.baseline.bless(fp, reason='manual (--bless)')
            say('Current setup remembered as "last good".')
            return 0
        old, ch = mon.baseline.changes(fp)
        if not old:
            say('No "last good" setup yet (saved after a good run, or with --bless).')
        else:
            say('Changed since %s:' % old.get('when'))
            for _, t in ch or [('', 'nothing')]:
                say('  ' + t)
        return 0

    if a.dumps or a.dump_file:
        ps = [a.dump_file] if a.dump_file else dumps.find_dumps(pack.dump_dirs(), pack.dump_filter)
        lines, kinds, infos = dumps.listing(ps[-30:], pack.dump_families, pack.dump_notes, pack.dump_readers)
        if a.json:
            for info in infos:
                print(json.dumps(info, indent=1, default=str))
        else:
            for l in lines:
                say(l)
            if kinds:
                say('by kind: ' + ', '.join('%s x%d' % kv for kv in sorted(kinds.items(), key=lambda kv: -kv[1])))
        if not ps:
            say('No crash dumps found.')
        return 0

    if a.events:
        evs = sysinfo.windows_events(24, pack.process_names, pack.extra_app_names)
        for e in evs:
            say('%s %s' % (e['time'][:19], e['title']))
            if e.get('meaning'):
                say('    ' + e['meaning'])
        if not evs:
            say('None found.' + ('' if IS_WIN else ' (Windows only)'))
        return 0

    if a.backup_saves:
        from .core.saves import SaveGuard
        sg = SaveGuard(pack.save_sets(), ctx.save_backup_dir, keep=ctx.settings.get('keep_save_backups', 10))
        done = sg.backup_all(include_auto=True)
        say('%d save(s) copied to %s' % (len(done), ctx.save_backup_dir))
        return 0

    if a.ledger:
        th = vram.Thresholds(ctx.settings, vram.card_gb())
        for l in vram.Ledger(ctx.file('vram-ledger.json')).lines(th, 40) or ['(no sessions measured yet)']:
            say(l)
        return 0

    if a.keybinds:
        res = pack.keybind_clashes()
        for l in (res or ['No clashes found.']) if res is not None else ['%s has no keybind check.' % pack.name]:
            say(l)
        return 0

    if a.tail:
        return tail_mode(pack, a, color)

    if a.launch:
        t = pack.launch_target()
        if t:
            open_path(t)
        else:
            say('%s cannot be started from here; start it as usual.' % pack.name)
    mon = Monitor(pack, opts)
    ConsoleUI(mon, opts).run()
    return 0


def tail_mode(pack, a, color):
    """Every log line, coloured by what the rules make of it. Ctrl+C stops."""
    from .core.tail import MultiTail
    from .core.ui import C, LVL_C
    rs = pack.ruleset()
    t = MultiTail(pack.logs, from_start=False)
    inc = re.compile(a.include, re.I) if a.include else None
    exc = re.compile(a.exclude, re.I) if a.exclude else None
    multi = None
    print('Following %s logs. Ctrl+C stops.' % pack.name)
    try:
        while True:
            lines, resets = t.read()
            for src in resets:
                print('── %s restarted ──' % src)
            if multi is None and t.files:
                multi = len(t.files) > 1
            for src, line in lines:
                if (inc and not inc.search(line)) or (exc and exc.search(line)):
                    continue
                rule, _ = rs.classify(line, src)
                lvl = rule.level if rule else None
                if lvl in ('noise',) and not a.dev:
                    continue
                text = (('[%s] ' % src) if multi else '') + line
                if color and lvl:
                    text = C[LVL_C.get(lvl, 'wht')] + text + C['reset']
                print(text)
            time.sleep(0.25)
    except KeyboardInterrupt:
        return 0
