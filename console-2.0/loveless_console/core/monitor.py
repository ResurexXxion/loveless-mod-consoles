"""The engine behind the live console and the one-shot commands, the same for every game.

Ties together: log tailing + analysis, the game process, video memory, the save guard, crash dumps,
Windows events, the pre-flight (background thread), session archive, history, known-good diff and the post-mortem.
It never prints; the UI subscribes with `listeners.append(fn(kind, payload))`.
"""
import os, re, time, threading, traceback

from .util import IS_WIN, level_num, fmt_dur
from .tail import MultiTail
from .analyzer import merge_by_time
from . import archive, dumps, sysinfo, vram
from .saves import SaveGuard
from .baseline import Baseline
from .history import History, is_good_run, verdict_label, cause_text

HW_ADVICE = ('A reboot, driver reset or storage error is not caused by a mod: check hardware first '
             '(temperatures, drivers, RAM stability, RGB/fan controllers, PCIe and storage devices).')


class Monitor:
    def __init__(self, pack, opts=None):
        self.pack = pack
        self.ctx = pack.ctx
        self.o = dict(opts or {})
        self.listeners = []
        self.lock = threading.RLock()
        st = self.ctx.load_state()
        self.known = set((st.get('known') or {}).keys())
        self.dumps_seen = set(st.get('dumps_seen', []))
        self.history = History(self.ctx.file('history.json'))
        self.baseline = Baseline(self.ctx.file('lastgood.json'))
        self.ledger = vram.Ledger(self.ctx.file('vram-ledger.json'))
        self.pf = None
        self.pf_running = False
        self.pf_error = None
        self.an = self.new_analyzer()
        self.tail = MultiTail(pack.logs, from_start=True)
        self.saves = None
        if not self.o.get('no_saves'):
            self.saves = SaveGuard(pack.save_sets(), self.ctx.save_backup_dir, keep=self.ctx.settings.get('keep_save_backups', 10),
                                   backup_autosaves=self.ctx.settings.get('backup_autosaves'),
                                   enabled=self.ctx.settings.get('backup_saves', True))
        self.session = None
        self.session_saves = []
        self.proc = None
        self.proc_handle = None
        self.proc_seen = False
        self.proc_started = 0
        self.session_t0 = 0
        self.exit_code = None
        self.ram_peak = 0
        self.not_responding_since = None
        self.vram_alerted = 'green'       # highest video memory zone already announced this run
        self.hang_dump = None            # path of the dump taken of the hung game this session
        self._hang_dumped = set()        # pids already dumped (one dump per hang)
        self.gpu = None
        self.card_gb = None
        self.thresholds = None
        self.sampler = vram.Sampler(self.ctx.settings.get('gpu_poll_s', 10)) if not self.o.get('no_gpu') else None
        self.postmortem = None
        self.state = 'waiting'
        self.started = time.time()
        self.paused = False
        self._silent = False
        self._feeding = False
        self._last_watch = 0
        self._proc_first_seen = {}

    # ------------------------------------------------------------------ plumbing
    def emit(self, kind, payload=None):
        if self._silent and kind in ('phase', 'line'):
            return
        for fn in list(self.listeners):
            try:
                fn(kind, payload)
            except Exception:
                if self.o.get('dev'):
                    traceback.print_exc()

    def new_analyzer(self):
        exp = (self.pf or {}).get('expected') if isinstance(self.pf, dict) else None
        a = self.pack.analyzer(known=self.known, ignore=self.ctx.settings.get('ignore', []), expected=exp)
        # phases set while a line is fed travel inside that line's events (so they print in order with its problems);
        # phases set any other way are announced at once
        a.listeners.append(lambda k, v: None if self._feeding else self.emit('phase', v))
        # a session can begin after the pack first saw the game process (its log was rewritten a few seconds later):
        # the new analyzer must still know when the game started, or a pack's live-only checks stay off for the run
        p = getattr(self, 'proc', None)
        t0 = getattr(self, '_proc_first_seen', {}).get(p['pid']) if p else None
        if t0 and hasattr(a, 'rebase') and getattr(a, 'since', None) is None:
            a.rebase(t0)
        return a

    # ------------------------------------------------------------------ pre-flight
    def start_preflight(self):
        if self.pf_running or self.o.get('no_preflight'):
            return False
        self.pf_running = True

        def work():
            try:
                pf = self.pack.preflight(progress=lambda s: self.emit('progress', s))
                if pf is None:
                    return
                with self.lock:
                    self.pf = pf
                    self.an.expected = pf.get('expected') or {}
                    try:
                        self.an.reattribute()
                    except Exception:
                        pass
                st = self.ctx.load_state()
                st['last_preflight'] = {'when': pf['when'], 'counts': pf['counts']}
                self.ctx.save_state(st)
                self.emit('preflight', pf)
            except Exception as e:
                self.pf_error = '%s: %s' % (type(e).__name__, e)
                self.emit('error', 'pre-flight failed: ' + self.pf_error + ('\n' + traceback.format_exc() if self.o.get('dev') else ''))
            finally:
                self.pf_running = False
        threading.Thread(target=work, daemon=True).start()
        return True

    # ------------------------------------------------------------------ attaching
    def attach_existing(self):
        """At console start: is the game running (read its logs live) or is this an old session (summarise it)?"""
        self.poll_process()
        self.tail.scan(force=True)
        if not self.tail.files:
            return 'nolog'
        newest = max((os.path.getmtime(f.path) for f in self.tail.files.values() if os.path.exists(f.path)), default=0)
        if self.proc or self.o.get('from_start') or (not IS_WIN and time.time() - newest < 30):
            self.begin_session()
            return 'running'
        self._silent = True
        try:
            lines, _ = self.tail.read()
            for src, line in lines:
                self.an.feed(line, src)
        finally:
            self._silent = False
        self._feeding = False
        self._last_watch = 0
        self._proc_first_seen = {}
        self.an.finish()
        if not self.known:
            # first start: what is already in the last log becomes the baseline, so only later problems show as NEW
            st = self.ctx.load_state()
            today = time.strftime('%Y-%m-%d')
            st['known'] = {g.key: today for g in self.an.groups.values()}
            self.ctx.save_state(st)
            self.known = set(st['known'])
        self.state = 'waiting'
        return 'previous'

    FLOOR_SLACK_S = 300     # launchers and pre-launch tools may log a few minutes before the game process starts

    def run_t0(self):
        """When this run's game process started (Windows' own creation time), or None when unknown. Only the process
        start is trusted: the console may have been opened long after the game, and then reads the log from the top."""
        return getattr(self, 'run_proc_t0', None)

    def _time_floor(self):
        """Lines stamped well before this launch come from earlier runs in an appended log (2026-12-04: Kenshi's
        TownBuilder_trace.log made a 13-minute run 1h 53m long). They must not stretch this run's length."""
        t0 = self.run_t0()
        if self.an is not None and t0:
            self.an.not_before = t0 - self.FLOOR_SLACK_S

    def restart_analysis(self):
        """Same run, but read every log again from the top with a fresh analyzer (the session folder stays)."""
        self.an = self.new_analyzer()
        self._time_floor()
        self.tail = MultiTail(self.pack.logs, from_start=True)
        self.tail.scan(force=True)
        self.emit('info', 'the game started a new log: reading this run from the top')

    def begin_session(self):
        """A new game run: fresh analyzer, logs from the top, a session folder, saves copied."""
        if self.state == 'running' and self.postmortem is None:
            self.finish_session(reason='a new launch started')
        self.session_t0 = time.time()
        # a game already running belongs to this run
        self.run_proc_t0 = self.proc_handle.start_time() if (self.proc and self.proc_handle) else None
        self.an = self.new_analyzer()
        self._time_floor()
        self.postmortem = None
        self.state = 'running'
        self.exit_code = None
        self.ram_peak = 0
        self.not_responding_since = None
        self.hang_dump = None
        self.vram_alerted = 'green'
        self.session_saves = []
        self.tail = MultiTail(self.pack.logs, from_start=True)
        self.tail.scan(force=True)
        self.session = None
        if not self.o.get('no_archive'):
            self.session = archive.Session(self.ctx.sessions_dir, interval_s=self.ctx.settings.get('archive_interval_s', 30))
            for label, p in (self.pack.snapshot_files() or {}).items():
                if p and os.path.isfile(p):
                    self.session.add_file(p, 'settings')
        if self.saves and self.ctx.settings.get('backup_at_launch', True):
            try:
                n = len(self.saves.backup_all())
                if n:
                    self.emit('info', '%d save(s) copied at launch' % n)
            except Exception as e:
                self.emit('error', 'save backup at launch failed: %s' % e)
        self.emit('launch', self.tail.paths())

    # ------------------------------------------------------------------ the loop
    def tick(self):
        """Call ~4x a second. Returns [(source, line, events)]."""
        if self.paused:
            return []
        out = []
        self._watch()
        if self.state == 'waiting':
            lines, resets = self.tail.read()
            fresh = bool(resets) or (self.proc and self._logs_newer_than(self.proc_started - 2)) or \
                (not IS_WIN and lines and self._logs_newer_than(self.started)) or \
                (self.pack.session_from_process and self.proc and not self.proc_seen_done())
            if fresh:
                self.begin_session()
        if self.state == 'running':
            lines, resets = self.tail.read()
            if resets and self.an.lines and time.time() - self.session_t0 < 90:
                # the game rotated its log just after launch (tModLoader moves client.log aside a few seconds in): what was
                # read so far was the previous run's log. Start this run's analysis over instead of recording a ghost run.
                self.restart_analysis()
                lines, _ = self.tail.read()
            elif resets and self.an.lines and not self.proc_seen:
                self.finish_session(reason='log restarted')
                self.begin_session()
                lines, _ = self.tail.read()
            mk = getattr(self.an, 'merge_key', None)
            if mk and len({src for src, _ in lines}) > 1:
                lines = merge_by_time(lines, mk)
            for src, line in lines:
                out.append(self._feed_emit(src, line))
            if not lines and self.an.lines:
                r = self._feed_emit(None, None, lambda: self.an.idle(self.tail.idle_s() or 0))
                if r[2]:
                    out.append(r)
            if self.session:
                self.session.copy_logs(self.tail.paths())
            self._check_end()
        if self.saves:
            for ev in self.saves.poll():
                self.session_saves.append(ev)
                self.emit('save', ev)
                if self.state == 'running':
                    self._feed_emit(None, None, lambda: self.an.on_save(ev))
        return out

    def proc_seen_done(self):
        """True when the running game process already had its session (it is lingering after the post-mortem)."""
        return bool(self.proc) and self.proc.get('pid') == getattr(self, '_done_pid', None)

    def _watch(self):
        """Let the pack look at the game process (in this thread, so its events print in order)."""
        if time.time() - self._last_watch < 1:
            return
        self._last_watch = time.time()
        p = self.proc
        age = None
        if p:
            first = self._proc_first_seen.setdefault(p['pid'], time.time())
            age = time.time() - first
        self._feed_emit(None, None, lambda: self.pack.watch_process(p, age, self.an))

    def _feed_emit(self, src, line, call=None):
        """Feed one line (or run an analyzer call such as finish/idle) and emit its events, phases included, in order."""
        self._feeding = True
        try:
            evs = (self.an.feed(line, src) if call is None else call()) or []
        except Exception as e:
            evs = []
            self.emit('error', 'analysis error: %s' % e)
        finally:
            self._feeding = False
        if line is not None or evs:
            self.emit('line', (src, line, evs))
        return src, line, evs

    def _logs_newer_than(self, t):
        for f in self.tail.files.values():
            try:
                if os.path.getmtime(f.path) >= t:
                    return True
            except OSError:
                pass
        return False

    def _check_end(self):
        if self.postmortem is not None:
            return
        if IS_WIN and self.proc_seen:
            if self.proc is None:
                time.sleep(0.5)
                for src, line in self.tail.read()[0] + self.tail.flush():
                    self._feed_emit(src, line)
                self.finish_session(reason='the game closed')
            return
        idle = self.tail.idle_s() or 0
        if self.an.phase == 'closed' and idle > 3:
            self.finish_session(reason='the log says the game closed')
        elif self.an.phase == 'crashed' and idle > 10:
            self.finish_session(reason='fatal error in the log')
        elif not IS_WIN and idle > 180 and self.an.lines:
            self.finish_session(reason='the log went quiet')

    # ------------------------------------------------------------------ process / GPU
    def poll_process(self):
        p = sysinfo.find_process(self.pack.process_names, self.pack.cmdline_match)
        if p and (not self.proc or self.proc['pid'] != p['pid']):
            if self.proc_handle and self.proc_handle.pid == p['pid']:
                pass      # the same process seen again after it exited (Windows lists dead processes for a moment)
            else:
                self.proc_handle = sysinfo.ProcHandle(p['pid'])
                self.proc_seen = True
                self.proc_started = self.proc_handle.start_time() or time.time()   # the real launch, even if seen late
                self.run_proc_t0 = self.proc_handle.start_time()                    # None when Windows would not say
                self._time_floor()
                if self.sampler:
                    self.sampler.start(p['pid'])
                self.emit('process', p)
        if not p and self.proc:
            if self.proc_handle:
                self.exit_code = self.proc_handle.exit_code()
                self.proc_handle.close()
            if self.sampler:
                self.sampler.stop()
            self.emit('process_exit', self.exit_code)
        self.proc = p
        if p:
            if p.get('mem_mb'):
                self.ram_peak = max(self.ram_peak, p['mem_mb'])
            if not p.get('responding'):
                self.not_responding_since = self.not_responding_since or time.time()
                hung = time.time() - self.not_responding_since
                if hung > 60:
                    self.emit('hang', hung)
                self._maybe_dump_hang(p, hung)
            else:
                self.not_responding_since = None
        return p

    VRAM_MEANING = {'yellow': 'past the yellow line. Watch for slow texture loading; adding more texture mods now is risky.',
                    'red': 'near the card\'s limit. Stutter, missing textures and driver crashes follow from here: '
                           'lower texture settings or leave before a long session.'}

    def check_vram(self):
        """Announce once when the game's video memory steps up into yellow or red (the status line shows it all the time)."""
        if not (self.sampler and self.sampler.last and self.proc and self.thresholds):
            return None
        _, pb, tb = self.sampler.last
        if not (pb or tb):
            return None
        z = self.thresholds.zone(vram.gb(pb) if pb else None, vram.gb(tb) if tb else None)
        rank = {'green': 0, 'unknown': 0, 'yellow': 1, 'red': 2}
        if rank.get(z, 0) <= rank.get(self.vram_alerted, 0):
            return None
        self.vram_alerted = z
        ev = {'zone': z, 'gb': vram.gb(pb or tb), 'meaning': self.VRAM_MEANING[z]}
        self.emit('vram', ev)
        return ev

    def _maybe_dump_hang(self, p, hung):
        """Once per hang: a mini-dump of the hung game (settings hang_dump / hang_dump_after_s). Windows closes a hung
        game without a crash dump, so this is the only record of where it was stuck."""
        st = self.ctx.settings
        if not st.get('hang_dump') or hung < (st.get('hang_dump_after_s') or 30) or p['pid'] in self._hang_dumped:
            return
        if not self.session or self.o.get('no_hang_dump'):
            return
        self._hang_dumped.add(p['pid'])
        path = os.path.join(self.session.dir, 'dumps', 'hang_%s_%s.dmp' % (
            os.path.splitext(p.get('name') or 'game')[0], time.strftime('%H%M%S')))

        def work():
            ok, err = sysinfo.write_minidump(p['pid'], path)
            if ok:
                self.hang_dump = path
                self.emit('info', 'the game has not responded for %ds: wrote a dump of where it is stuck (%s)' % (
                    hung, os.path.basename(path)))
            else:
                self.emit('error', 'hang dump failed: %s' % err)
        threading.Thread(target=work, daemon=True).start()

    def hang_check(self, an, verdict, dinfo):
        """-> (seconds not responding, True if the run ended in a hang rather than a crash)."""
        nr_s = round(time.time() - self.not_responding_since) if self.not_responding_since else 0
        ec = None if self.exit_code is None else self.exit_code & 0xFFFFFFFF
        closed_hung = ec == 0xCFFFFFFF
        # an exception exit (0xC0000005 ...) after a freeze is still a crash; closing the frozen game yourself (exit 1, or
        # killed) after 20 s of "not responding" is a hang
        crashed = ec is not None and ec >= 0xC0000000 and not closed_hung
        if verdict in ('clean', 'running') or an.fatal or dinfo or crashed:
            return nr_s, False
        return nr_s, bool(closed_hung or (nr_s >= 20 and not self.proc))

    def start_background_pollers(self):
        self.card_gb = vram.card_gb() if not self.o.get('no_gpu') else None
        self.thresholds = vram.Thresholds(self.ctx.settings, self.card_gb)

        def loop():
            n = 0
            while True:
                try:
                    self.poll_process()
                    if not self.o.get('no_gpu') and n % 6 == 0:
                        self.gpu = sysinfo.gpu_status()
                    self.check_vram()
                except Exception:
                    pass
                n += 1
                time.sleep(3 if self.proc else 2)
        threading.Thread(target=loop, daemon=True).start()

    # ------------------------------------------------------------------ post-mortem
    def new_dumps(self, since):
        out = []
        for p in dumps.find_dumps(self.pack.dump_dirs(), self.pack.dump_filter):
            key = os.path.basename(p)
            if key in self.dumps_seen:
                continue
            try:
                if os.path.getmtime(p) < since - 5:
                    continue
            except OSError:
                continue
            out.append(p)
        return out

    def finish_session(self, reason=''):
        """Verdict, dumps, Windows events, archive, history, known-good. Safe to call more than once."""
        if self.postmortem is not None:
            return self.postmortem
        an = self.an
        self._feed_emit(None, None, an.finish)
        if IS_WIN:
            time.sleep(2)     # let the game or WER finish writing a dump
        start = self.session.started if self.session else self.started
        nd = self.new_dumps(start)
        dinfo, extra_dumps = one_crash_dumps(nd, [dumps.triage(p, self.pack.dump_families, self.pack.dump_notes,
                                                               self.pack.dump_readers) for p in nd])
        verdict, cause = an.verdict(process_running=bool(self.proc) if IS_WIN else None, exit_code=self.exit_code, dumps=len(dinfo))
        if dinfo and not an.fatal:
            cause = '%s Dump: %s.' % (cause, dinfo[-1].get('family_title'))
        nr_s, hang = self.hang_check(an, verdict, dinfo)
        if hang:
            cause = 'The game stopped responding%s and %s. A hang, not a crash (phase "%s").' % (
                ' for %ds' % nr_s if nr_s else '',
                'Windows closed it' if (self.exit_code or 0) & 0xFFFFFFFF == 0xCFFFFFFF else 'it was closed while hung',
                an.labels.get(an.phase, an.phase))
        events = []
        if verdict != 'clean' and self.ctx.settings.get('windows_events', True) and not self.o.get('no_events'):
            floor = min(t for t in (start, self.run_t0()) if t)
            events = events_since(sysinfo.windows_events(since_hours=max(1, (time.time() - start) / 3600 + 0.5),
                                                         game_names=self.pack.process_names,
                                                         extra_app_names=self.pack.extra_app_names), floor, slack_s=LIVE_EVENT_SLACK_S)
        vstats = self.sampler.stats() if self.sampler else {}
        run, fp = self.build_run(an, start, dinfo, verdict, cause, reason, vstats, wall_t0=self.run_t0())
        run['saves'] = [e['save'] for e in self.session_saves]
        if verdict == 'crash' and not hang:
            try:
                why = self.pack.crash_is_harmless(an, run, dinfo)
            except Exception:
                why = None
            if why:
                run['harmless_crash'] = why
        if self.not_responding_since:
            run['not_responding_s'] = nr_s
        if hang:
            run['hang'] = True
        if self.hang_dump:
            run['hang_dump'] = self.hang_dump
        if extra_dumps:
            run['extra_dumps'] = extra_dumps
        run['session_dir'] = self.session.dir if self.session else None
        s = an.summary()
        pm = {'run': run, 'analysis': s, 'dumps': dinfo, 'events': events, 'saves': self.session_saves, 'preflight': self.pf}
        pm['reading'] = self.reading(pm)
        self.postmortem = pm
        # archive
        if self.session:
            se = self.session
            se.copy_logs(self.tail.paths(), force=True)
            for p in nd:
                se.add_file(p, 'dumps')
            se.write_json('postmortem.json', pm)
            se.write_text('summary.txt', '\n'.join(postmortem_text(self.pack, pm)) + '\n')
            if verdict == 'crash':
                se.mark_crash(cause)
            try:
                from .report import render_session
                se.write_text('report.html', render_session(self.pack.name, pm, self.history.runs()))
            except Exception as e:
                self.emit('error', 'report failed: %s' % e)
            archive.rotate(self.ctx.sessions_dir, self.ctx.settings.get('keep_sessions', 40))
        # state
        st = self.ctx.load_state()
        known = st.get('known', {})
        today = time.strftime('%Y-%m-%d')
        for g in an.groups.values():
            if level_num(g.level) >= level_num('warn'):
                known.setdefault(g.key, today)
        st['known'] = known
        self.dumps_seen |= {os.path.basename(p) for p in nd}
        st['dumps_seen'] = sorted(self.dumps_seen)[-500:]
        self.ctx.save_state(st)
        self.known = set(known)
        try:
            not_good = self.pack.not_good_reason(an, run)
        except Exception:
            not_good = None
        if not_good:
            run['not_blessed'] = not_good
        if fp and not not_good and is_good_run(run, self.pack.min_ingame_s):
            self.baseline.bless(fp, reason='auto: good run %s' % run['start'])
            run['blessed'] = True
        self.history.add(run)
        if vstats.get('samples') and 'ingame' in (run.get('phases') or []):     # menu-only runs say nothing of a mod list
            self.ledger.add({'when': run['start'], 'label': st.get('ledger_label'), 'proc_peak': vstats.get('proc_peak'),
                             'total_peak': vstats.get('total_peak'), 'mods_loaded': self.pack.mods_loaded(an), 'verdict': verdict,
                             'card_gb': self.card_gb, 'source': vstats.get('source')})
        self.state = 'waiting'
        self.proc_seen = False
        self._done_pid = self.proc.get('pid') if self.proc else None
        self.tail = MultiTail(self.pack.logs, from_start=False)
        self.tail.scan(force=True)
        self.emit('postmortem', pm)
        return pm

    def build_run(self, an, start, dinfo, verdict, cause, reason='', vstats=None, wall_t0=None):
        """The one-line-per-session record (history, reports) and the setup fingerprint used for it.
        wall_t0 (live runs): when the run began by the clock; the length from the logs is never allowed past it."""
        vstats = vstats or {}
        duration = an.elapsed()
        if wall_t0:
            wall = max(0.0, time.time() - wall_t0)
            if duration is None or duration > wall + 60:
                duration = wall
        s = an.summary()
        tl = {t['phase']: t for t in s['timeline']}
        load_s = (tl['ingame']['start'] - an.first_sec) if tl.get('ingame') and tl['ingame'].get('start') and an.first_sec else None
        ingame_s = None
        if tl.get('ingame') and tl['ingame'].get('start') and an.last_sec:
            ingame_s = tl['ingame']['duration'] if tl['ingame'].get('duration') else an.last_sec - tl['ingame']['start']
        if duration is not None:     # never longer than the run itself (an inflated in-game time could bless a bad run)
            load_s = min(load_s, duration) if load_s is not None else None
            ingame_s = min(ingame_s, duration) if ingame_s is not None else None
        load_s = max(0.0, load_s) if load_s is not None else None
        ingame_s = max(0.0, ingame_s) if ingame_s is not None else None
        errs = sum(1 for g in an.groups.values() if level_num(g.level) >= level_num('error'))
        new = [g for g in an.groups.values() if g.new and level_num(g.level) >= level_num('warn')]
        run = {'start': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start)), 'ended': time.strftime('%Y-%m-%d %H:%M:%S'),
               'reason': reason, 'verdict': verdict, 'cause': cause, 'duration': duration or (time.time() - start),
               'phase': an.phase, 'phase_label': an.labels.get(an.crash_phase or an.phase), 'phases': [t['phase'] for t in s['timeline']],
               'load_s': load_s, 'ingame_s': ingame_s, 'errors': errs, 'new': len(new), 'game_version': self.pack.game_version(an),
               'exit': sysinfo.describe_exit(self.exit_code) if self.exit_code is not None else None,
               'exit_code': (self.exit_code & 0xFFFFFFFF) if self.exit_code is not None else None,
               'ram_peak_mb': self.ram_peak or None,
               'vram_peak': ('%.1f GB' % (vstats['proc_peak'] / 1024 ** 3)) if vstats.get('proc_peak') else None,
               'dumps': [{k: d.get(k) for k in ('file', 'family', 'family_title', 'signature', 'module', 'code_name')} for d in dinfo],
               'top_mods': [m for m, _ in an.by_mod('error')[:6] if m != '(unattributed)'][:5],
               }
        try:
            run['extra'] = an.cards() or {}
            run.update(an.run_extra() or {})
        except Exception as e:
            run['extra_error'] = str(e)
        fp = None
        try:
            fp = self.pack.fingerprint()
            if fp:
                old, changes = self.baseline.changes(fp)
                run['changes_since_good'] = [t for _, t in changes][:80]
                run['last_good'] = old.get('when') if old else None
        except Exception as e:
            run['changes_error'] = str(e)
        return run, fp

    def analyze_files(self, files=None, with_dumps=True):
        """One-shot analysis of logs already on disk ({source: path}; default: the game's current logs).
        Nothing is archived and history is not touched. Returns a post-mortem dict."""
        from .util import read_text
        files = files or self.pack.logs()
        an = self.new_analyzer()
        last = 0
        lines = []
        for src, p in files.items():
            try:
                txt = read_text(p)
                last = max(last, os.path.getmtime(p))
            except OSError:
                continue
            lines += [(src, line) for line in txt.splitlines()]
        mk = getattr(an, 'merge_key', None)
        if mk and len(files) > 1:
            lines = merge_by_time(lines, mk)
        for src, line in lines:
            an.feed(line, src)
        an.finish()
        start = (last - (an.elapsed() or 0) - 60) if last else time.time()
        dinfo, dpaths, extra_dumps = [], [], 0
        if with_dumps and last:
            for p in dumps.find_dumps(self.pack.dump_dirs(), self.pack.dump_filter):
                try:
                    t = os.path.getmtime(p)
                except OSError:
                    continue
                if start - 60 <= t <= last + 600:
                    dpaths.append(p)
                    dinfo.append(dumps.triage(p, self.pack.dump_families, self.pack.dump_notes, self.pack.dump_readers))
        dinfo, extra_dumps = one_crash_dumps(dpaths, dinfo)
        verdict, cause = an.verdict(process_running=None, dumps=len(dinfo))
        if dinfo and not an.fatal:
            cause = '%s Dump: %s.' % (cause, dinfo[-1].get('family_title'))
        events = []
        if verdict != 'clean' and last and self.ctx.settings.get('windows_events', True) and not self.o.get('no_events'):
            hrs = (time.time() - start) / 3600 + 0.5
            if hrs < 72:
                events = events_since(sysinfo.windows_events(since_hours=hrs, game_names=self.pack.process_names,
                                                             extra_app_names=self.pack.extra_app_names), start)
                events = [e for e in events if _event_t(e) is None or _event_t(e) <= last + 600]
        run, _ = self.build_run(an, start, dinfo, verdict, cause, reason='analysis of the log on disk')
        if extra_dumps:
            run['extra_dumps'] = extra_dumps
        run['ended'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last)) if last else None
        run['logs'] = sorted(files.values())
        pm = {'run': run, 'analysis': an.summary(), 'dumps': dinfo, 'events': events, 'saves': [], 'preflight': self.pf}
        pm['reading'] = self.reading(pm)
        self.an = an
        return pm

    def vram_reading(self):
        """One line when video memory reached red: whether the game itself or everything on the card together."""
        if not (self.thresholds and self.sampler):
            return []
        st = self.sampler.stats()
        proc, total = (st.get('proc_peak') or 0) / 1024 ** 3, (st.get('total_peak') or 0) / 1024 ** 3
        if self.thresholds.zone(proc or None, total or None) != 'red':
            return []
        return [vram_line(proc, total, self.thresholds)]

    def reading(self, pm):
        """Plain-language reading of the evidence. Inference, labelled as such in every output."""
        run, out = pm['run'], []
        hw = [e for e in pm.get('events', []) if e.get('hardware')]
        if run['verdict'] == 'clean':
            vr = self.vram_reading()
            cr = clean_reading(pm)
            if vr and cr == [NOTHING]:
                cr = ['Closed normally.']
            return cr + vr
        if hw:
            out.append('Hardware/system events were logged around the end (%s). %s' % (
                ', '.join(sorted({e['title'] for e in hw}))[:160], HW_ADVICE))
        fat = pm['analysis'].get('fatal')
        if fat and fat.get('mod'):
            out.append('The log names %s right where it stopped: first suspect. Confirm by disabling it.' % fat['mod'])
        elif fat:
            out.append('The game logged why it stopped: %s.' % fat['title'])
        elif run.get('hang'):
            out.append('The game stopped responding and was closed: a hang (a wait or loop that never ends), '
                       'not a crash, so no crash dump is written and Enable-CrashDumps.bat would not help.%s' % (
                           (' A dump of the hung game was taken: %s.' % os.path.basename(run['hang_dump'])) if run.get('hang_dump')
                           else ' With hang_dump on in settings.json the console takes a dump of where it is stuck after '
                                '%ss of "not responding".' % (self.ctx.settings.get('hang_dump_after_s') or 30)))
        elif run['verdict'] == 'crash' and not pm.get('dumps'):
            out.append('The game died without writing an error. Without a crash dump the module can\'t be named: '
                       'run Enable-CrashDumps.bat once so the next crash leaves one.')
        for d in pm.get('dumps') or []:
            out.append('Crash dump: %s.%s' % (d.get('family_title'), (' ' + d['advice']) if d.get('advice') else ''))
        if run.get('changes_since_good') and run['verdict'] in ('crash', 'problems', 'unknown') and not run.get('harmless_crash'):
            ch = run['changes_since_good']
            out.append('%d thing(s) changed since the last good run (%s): start with those. %s%s' % (
                len(ch), run.get('last_good') or '?', '; '.join(ch[:5]), (' ... %d more (u lists them).' % (len(ch) - 5)) if len(ch) > 5 else '.'))
        out.extend(self.vram_reading())
        try:
            out.extend(self.pack.reading(pm) or [])
        except Exception:
            pass
        return out or ['No clear cause in the evidence.']


def one_crash_dumps(paths, infos, window_s=30):
    """One info per crash (see dumps.crash_groups): a known family wins over 'other'. -> (kept infos, number dropped)."""
    groups = dumps.crash_groups(paths, infos, window_s)
    return [g[0][2] for g in groups], sum(len(g) - 1 for g in groups)


def _event_t(e):
    """An event's time as epoch seconds (wevtutil's text dates are local time), or None."""
    try:
        return time.mktime(time.strptime((e.get('time') or '')[:19], '%Y-%m-%dT%H:%M:%S'))
    except (ValueError, OverflowError):
        return None


LIVE_EVENT_SLACK_S = 5     # a live run knows when it started; a minute of slack let in the previous run's crash


def events_since(events, start, slack_s=60):
    """Only the Windows events of this run (one-shot analysis guesses the start, so it keeps a minute of slack)."""
    return [e for e in events if _event_t(e) is None or _event_t(e) >= start - slack_s]


def postmortem_text(pack, pm):
    run = pm['run']
    out = ['POST-MORTEM  %s  %s' % (pack.name, run.get('start')),
           'Result: %s - %s' % (verdict_label(run), cause_text(run)),
           'Reached: %s   length %s   %s' % (run.get('phase_label'), fmt_dur(run.get('duration')), run.get('exit') or '')]
    tl = pm['analysis'].get('timeline', [])
    if tl and not (run.get('duration') or 0) >= 1 and not any((t.get('duration') or 0) >= 1 for t in tl):
        # a log without timestamps read after the fact: every phase took "0s", which says nothing
        out[-1] = 'Reached: %s   %s' % (run.get('phase_label'), run.get('exit') or '')
        out.append('  phases: %s (the log has no timestamps, so no phase times)' % ' > '.join(t['label'] for t in tl))
    else:
        for t in tl:
            out.append('  %-24s %s' % (t['label'], fmt_dur(t.get('duration'))))
    if pm['analysis'].get('fatal'):
        out.append('Stopped by: %s' % pm['analysis']['fatal'].get('msg', '')[:300])
    for sec in pm['analysis'].get('sections') or []:
        out.extend(section_text(sec))
    for d in pm.get('dumps') or []:
        out.append('Dump: %s' % d.get('family_title', ''))
        out.extend('  ' + x for x in d.get('detail') or [])
    for e in pm.get('events') or []:
        out.append('Windows: %s %s' % (e['time'][:19], e['title']))
    out.append('Reading of the evidence (inferred, not proven):')
    out.extend('  - ' + x for x in pm.get('reading') or [])
    return out


def section_text(sec, indent='  ', max_rows=40):
    """A pack section (see Analyzer.sections) as plain text lines."""
    out = [sec.get('title', '')]
    rows, head = sec.get('rows') or [], sec.get('head')
    if rows:
        cols = [list(map(str, r)) for r in ([head] if head else []) + rows[:max_rows]]
        w = [min(40, max(len(r[i]) if i < len(r) else 0 for r in cols)) for i in range(max(len(r) for r in cols))]
        for r in cols:
            out.append(indent + '  '.join((r[i] if i < len(r) else '')[:60].ljust(w[i]) for i in range(len(w))).rstrip())
        if len(rows) > max_rows:
            out.append(indent + '... %d more' % (len(rows) - max_rows))
    for l in sec.get('lines') or []:
        out.append(indent + str(l))
    if not rows and not sec.get('lines') and sec.get('empty'):
        out.append(indent + sec['empty'])
    return out


def vram_line(proc_gb, total_gb, th):
    """Say which limit was hit. 2026-12-09 Terraria: the game used 7.4 GB, the card was at 9.6 of 10 GB: the other
    2 GB were other programs (browser, Discord, overlays), which is a different fix from lowering game settings."""
    tail = ' Stutter, missing textures and driver crashes follow from that.'
    if proc_gb and proc_gb >= th.red:
        return 'Video memory was near the card\'s limit: the game itself used %.1f GB of %.0f GB.%s' % (proc_gb, th.card, tail)
    if proc_gb and total_gb:
        return ('Video memory was near the card\'s limit: %.1f of %.0f GB in use at the peak; the game\'s own peak was %.1f GB, so '
                'about %.1f GB was other programs (browser, Discord, overlays). Closing them may give the game room.%s' % (
                    total_gb, th.card, proc_gb, max(0.0, total_gb - proc_gb), tail))
    return 'Video memory was near the card\'s limit (%.1f of %.0f GB in use on the card).%s' % (total_gb or proc_gb, th.card, tail)


NOTHING = 'Closed normally. Nothing to chase.'


def clean_reading(pm, max_mods=4):
    """A clean close can still bring new problems (2026-12-11 FS25: 10 new error kinds, 5 of them from FS25_Ford5000,
    added that day, under "Nothing to chase"). Name the mods behind the new kinds, first the ones changed since the last
    good run."""
    run = pm['run']
    new = run.get('new') or 0
    if not new:
        return [NOTHING]
    changed = '\n'.join(run.get('changes_since_good') or []).lower()

    def was_changed(mod):     # the whole name, not a piece of a longer one
        return bool(re.search(r'(?<![\w.])%s(?![\w.])' % re.escape(mod.lower()), changed))
    mods = [(m, d) for m, d in (pm['analysis'].get('by_mod') or []) if d.get('new') and m != '(unattributed)']
    mods.sort(key=lambda md: (not was_changed(md[0]), -md[1]['new']))
    parts = ['%s (%d%s)' % (m, d['new'], ', changed since the last good run' if was_changed(m) else '')
             for m, d in mods[:max_mods]]
    rest = new - sum(d['new'] for _, d in mods[:max_mods])
    who = (' From: %s%s.' % (', '.join(parts), (' and %d more kind(s)' % rest) if rest > 0 else '')) if parts else ''
    return ['Closed normally, but %d problem kind(s) are new (not seen in earlier runs).%s n lists them until the next launch.' % (new, who)]
