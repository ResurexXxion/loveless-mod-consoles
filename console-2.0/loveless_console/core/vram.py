"""Video memory for any GPU: live per-process sampling on Windows, thresholds, and the ledger (one row per play session).

Per-process numbers come from Windows' own GPU counters (the same ones Task Manager's "Dedicated GPU memory" column
shows), read by one long-running PowerShell Get-Counter. If that fails, nvidia-smi gives the card-wide total.
"""
import os, json, time, threading, subprocess, statistics, base64

from .util import IS_WIN, gb, load_json, save_json
from . import sysinfo

PS_SCRIPT = r'''
$ErrorActionPreference = 'SilentlyContinue'
$pidWanted = %d
$c = @('\GPU Process Memory(*)\Dedicated Usage', '\GPU Adapter Memory(*)\Dedicated Usage')
while ($true) {
  $s = (Get-Counter -Counter $c -SampleInterval %d -MaxSamples 1).CounterSamples
  if ($s) {
    $p = ($s | Where-Object { $_.Path -like ('*gpu process memory(pid_' + $pidWanted + '_*') } | Measure-Object -Property CookedValue -Sum).Sum
    $a = ($s | Where-Object { $_.Path -like '*gpu adapter memory*' } | Measure-Object -Property CookedValue -Sum).Sum
    [Console]::Out.WriteLine(('S {0} {1}' -f [int64]$p, [int64]$a))
  } else { [Console]::Out.WriteLine('E') }
  [Console]::Out.Flush()
  if (-not (Get-Process -Id $pidWanted -ErrorAction SilentlyContinue)) { break }
}
'''


def card_gb():
    """Dedicated memory of the biggest display adapter (any vendor), or None."""
    for a in sysinfo.gpu_adapters():
        if a.get('vram_bytes'):
            return round(a['vram_bytes'] / 1024 ** 3, 1)
    g = sysinfo.gpu_status()
    if g and g.get('mem_total'):
        return round(g['mem_total'] / 1024.0, 1)
    return None


class Thresholds:
    """Zones as a share of the player's own card, unless settings pin GB values."""

    def __init__(self, settings, card_gb=None):
        card = card_gb or 8.0
        self.card = card
        self.yellow = float(settings.get('vram_yellow_gb') or round(card * 0.77, 1))
        self.red = float(settings.get('vram_red_gb') or round(card * 0.87, 1))
        self.total_red = float(settings.get('vram_total_red_gb') or round(card * 0.95, 1))

    def zone(self, proc_gb, total_gb=None):
        if proc_gb is None and total_gb is None:
            return 'unknown'
        if (proc_gb or 0) >= self.red or (total_gb or 0) >= self.total_red:
            return 'red'
        if (proc_gb or 0) >= self.yellow:
            return 'yellow'
        return 'green'


class Sampler:
    """Background sampler. .last = (time, proc_bytes or None, total_bytes or None); .samples kept for the session."""

    def __init__(self, interval=5):
        self.interval = max(2, int(interval))
        self.proc = None
        self.pid = None
        self.thread = None
        self.lock = threading.Lock()
        self.samples = []
        self.last = None
        self.source = ''
        self.stop_flag = False
        self.temp_c = None

    def start(self, pid):
        self.stop()
        self.pid = pid
        self.samples = []
        self.stop_flag = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag = True
        if self.proc:
            try:
                self.proc.kill()
            except Exception:
                pass
            self.proc = None

    def _run(self):
        if IS_WIN and self._run_counters():
            return
        self.source = 'nvidia-smi (whole card)'
        while not self.stop_flag:
            g = sysinfo.gpu_status()
            if g:
                self._add(None, g['mem_used'] * 1024 ** 2, g.get('temp_c'))
            time.sleep(self.interval)

    def _run_counters(self):
        try:
            enc = base64.b64encode((PS_SCRIPT % (self.pid, self.interval)).encode('utf-16-le')).decode('ascii')
            self.proc = subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', enc],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=sysinfo.NO_WINDOW,
                                         text=True, bufsize=1)
        except Exception:
            return False
        got = False
        self.source = 'Windows GPU counters (game process) + card total'
        tick = 0
        for line in self.proc.stdout:
            if self.stop_flag:
                break
            parts = line.split()
            if len(parts) == 3 and parts[0] == 'S':
                try:
                    p, a = int(parts[1]), int(parts[2])
                except ValueError:
                    continue
                tick += 1
                temp = None
                if tick % 6 == 1:
                    g = sysinfo.gpu_status()
                    temp = g.get('temp_c') if g else None
                self._add(p or None, a or None, temp)
                got = True
        return got

    def _add(self, p, a, temp):
        with self.lock:
            if temp is not None:
                self.temp_c = temp
            self.last = (time.time(), p, a)
            self.samples.append(self.last)
            if len(self.samples) > 20000:
                self.samples = self.samples[::2]

    def peak(self):
        with self.lock:
            ps = [s[1] for s in self.samples if s[1]]
            ts = [s[2] for s in self.samples if s[2]]
        return (max(ps) if ps else None), (max(ts) if ts else None)

    def stats(self):
        with self.lock:
            ps = [s[1] for s in self.samples if s[1]]
            ts = [s[2] for s in self.samples if s[2]]
        out = {'samples': len(self.samples), 'source': self.source}
        if ps:
            out.update({'proc_peak': max(ps), 'proc_p95': sorted(ps)[int(len(ps) * 0.95) - 1 if len(ps) > 1 else 0], 'proc_median': statistics.median(ps)})
        if ts:
            out.update({'total_peak': max(ts), 'total_median': statistics.median(ts)})
        return out

    def series(self, n=120):
        with self.lock:
            s = list(self.samples)
        if len(s) <= n:
            return s
        step = len(s) / float(n)
        return [max(s[int(i * step):int((i + 1) * step)] or [s[-1]], key=lambda x: (x[1] or x[2] or 0)) for i in range(n)]


# ------------------------------------------------------------------ ledger
class Ledger:
    """One row per play session: peak video memory, mods loaded, a label ("Batch 2"). Shows what each change cost."""

    def __init__(self, path):
        self.path = path

    def rows(self):
        return load_json(self.path, []) or []

    def add(self, row):
        rows = self.rows()
        rows.append(row)
        save_json(self.path, rows[-300:])

    def lines(self, th, n=15):
        out = []
        for r in self.rows()[-n:]:
            p, t = r.get('proc_peak'), r.get('total_peak')
            z = th.zone(gb(p) if p else None, gb(t) if t else None)
            out.append('%s  %-14s %-7s game %s  card %s  %4s mods  %s%s' % (
                (r.get('when') or '?')[:16], (r.get('label') or '-')[:14], z.upper(),
                ('%.1f GB' % gb(p)) if p else '  -   ', ('%.1f GB' % gb(t)) if t else '  -   ',
                r.get('mods_loaded', '-'), (r.get('note') or '')[:28],
                ('  ' + r['verdict']) if r.get('verdict') and r['verdict'] != 'clean' else ''))
        return out
