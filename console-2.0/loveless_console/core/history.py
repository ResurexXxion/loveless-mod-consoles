"""Run history: one line per play session."""
from .util import load_json, save_json, fmt_dur


class History:
    def __init__(self, path, keep=500):
        self.path = path
        self.keep = keep

    def runs(self):
        return load_json(self.path, []) or []

    def add(self, run):
        runs = self.runs()
        runs.append(run)
        save_json(self.path, runs[-self.keep:])

    def lines(self, n=15):
        """Newest first. A crash the pack knows is harmless (it comes after the save, on the way out) shows as
        crash(ok); a run that became the known-good setup is marked with a '+'."""
        out = []
        runs = self.runs()[-n:]
        for r in reversed(runs):
            label = verdict_label(r).lower() if r.get('verdict') else '?'
            cause = r.get('cause') or ''
            if r.get('harmless_crash'):
                cause = 'harmless: %s' % r['harmless_crash']
            elif r.get('not_blessed'):
                cause = '%s [not used as known-good: %s]' % (cause, r['not_blessed'])
            out.append('%s %s %-9s %-9s reached %-16s load %-8s errors %-4s new %-3s %s' % (
                (r.get('start') or '?')[:16], '+' if r.get('blessed') else ' ', label, fmt_dur(r.get('duration')),
                (r.get('phase_label') or '?')[:16], fmt_dur(r.get('load_s')), r.get('errors', 0), r.get('new', 0),
                cause[:90]))
        if any(r.get('blessed') for r in runs):
            out.append('(+ = became the known-good setup that "changes since last good" compares against)')
        return out


def verdict_label(run):
    """What a run's result is called on screen: a hang has verdict "crash" (it failed) but is shown as HANG; a crash the
    pack knows is harmless (on the way out, after the save) is CRASH(OK). The verdict itself is not changed."""
    if run.get('hang'):
        return 'HANG'
    if run.get('verdict') == 'crash' and run.get('harmless_crash'):
        return 'CRASH(OK)'
    return (run.get('verdict') or 'unknown').upper()


def is_good_run(run, min_ingame_s=600):
    """Good = reached the game and closed cleanly, or played 10+ minutes without a crash."""
    if (run.get('verdict') == 'crash' and not run.get('harmless_crash')) or run.get('hang'):
        return False
    if 'ingame' in (run.get('phases') or []):
        return run.get('verdict') == 'clean' or bool(run.get('harmless_crash')) or (run.get('ingame_s') or 0) > min_ingame_s
    return False


def cause_text(run):
    """The run's cause, with the pack's reason when the crash is a known harmless one."""
    cause = run.get('cause') or ''
    if verdict_label(run) == 'CRASH(OK)':
        cause = '%s Harmless: %s.' % (cause, run['harmless_crash'].rstrip('.'))
    return cause.strip()
