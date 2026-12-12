"""Windows-side evidence: the game process and its exit code, the Windows event log, GPU, RAM, disk.

Everything degrades quietly: on another OS, without permissions or without a tool, it returns empty results.
Hardware wording is deliberately neutral: no assumptions about the player's PC.
"""
import os, re, subprocess, csv, io, shutil, json

from .util import IS_WIN

NO_WINDOW = 0x08000000 if IS_WIN else 0


def run(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        out = r.stdout
        for enc in ('utf-8', 'cp1252', 'cp850'):
            try:
                return out.decode(enc)
            except UnicodeDecodeError:
                continue
        return out.decode('utf-8', 'replace')
    except Exception:
        return ''


def powershell(script, timeout=20):
    """Run a short PowerShell snippet and return stdout (Windows PowerShell 5.1 is always present)."""
    if not IS_WIN:
        return ''
    import base64
    enc = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return run(['powershell.exe', '-NoProfile', '-NonInteractive', '-EncodedCommand', enc], timeout=timeout)


# ------------------------------------------------------------------ process
def find_process(names, cmdline_match=None):
    """-> dict(pid, name, mem_mb, responding, status[, cmdline]) for the first running game exe, or None.

    cmdline_match: optional regex; then the process must also have it in its command line (for games that run
    as a generic host such as dotnet.exe or javaw.exe).
    """
    if not IS_WIN or not names:
        return None
    want = {n.lower() for n in names}
    out = ''
    for n in names:
        out += run(['tasklist', '/v', '/fi', 'IMAGENAME eq %s' % n, '/fo', 'csv', '/nh'], timeout=10)
    rows = [r for r in csv.reader(io.StringIO(out)) if len(r) >= 6 and r[0].lower() in want]
    if not rows:
        return None
    cmdlines = {}
    if cmdline_match:
        rx = re.compile(cmdline_match, re.I)
        # '{0}|{1}': a backtick escape such as `t only works in double-quoted PowerShell strings, and this one is single-
        # quoted, so the old tab separator never appeared and no dotnet-hosted game (tModLoader) was ever found
        ps = powershell("Get-CimInstance Win32_Process -Filter \"%s\" | ForEach-Object { '{0}|{1}' -f $_.ProcessId,$_.CommandLine }"
                        % ' or '.join("Name='%s'" % n for n in names))
        for line in ps.splitlines():
            pid, sep, cl = line.partition('|')
            if sep and pid.strip().isdigit():
                cmdlines[pid.strip()] = cl
        rows = [r for r in rows if rx.search(cmdlines.get(r[1], ''))]
    for row in rows:
        mem = re.sub(r'[^\d]', '', row[4])
        status = row[5] if len(row) > 5 else ''
        p = {'pid': int(row[1]), 'name': row[0], 'mem_mb': int(mem) // 1024 if mem else None,
             'responding': status.lower() not in ('not responding', 'keine rückmeldung', 'ne répond pas', 'no responde'),
             'status': status}
        if row[1] in cmdlines:
            p['cmdline'] = cmdlines[row[1]]
        return p
    return None


class ProcHandle:
    """Keeps a handle open on the game so its exit code can still be read after it ends."""

    def __init__(self, pid):
        self.pid = pid
        self.h = None
        if IS_WIN:
            try:
                import ctypes
                # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
                self.h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)
            except Exception:
                self.h = None

    def start_time(self):
        """When the process was created, as epoch seconds (GetProcessTimes), or None."""
        if not self.h:
            return None
        try:
            import ctypes
            from ctypes import wintypes
            c, e, k, u = (wintypes.FILETIME() for _ in range(4))
            if not ctypes.windll.kernel32.GetProcessTimes(self.h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k),
                                                          ctypes.byref(u)):
                return None
            ft = (c.dwHighDateTime << 32) | c.dwLowDateTime
            return ft / 1e7 - 11644473600 if ft else None      # 100 ns ticks since 1601 -> epoch seconds
        except Exception:
            return None

    def exit_code(self):
        if not self.h:
            return None
        import ctypes
        from ctypes import wintypes
        code = wintypes.DWORD()
        if ctypes.windll.kernel32.GetExitCodeProcess(self.h, ctypes.byref(code)) and code.value != 259:  # STILL_ACTIVE
            return code.value
        return None

    def close(self):
        if self.h:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(self.h)
            self.h = None


def write_minidump(pid, path):
    """Mini-dump of a running process (threads, stacks, loaded modules; no full memory), the same as Task Manager's
    "Create memory dump file" but small. Reads the process only. -> (ok, error text or None)."""
    if not IS_WIN:
        return False, 'Windows only'
    import ctypes, msvcrt
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    dbg = ctypes.WinDLL('dbghelp', use_last_error=True)
    k32.OpenProcess.restype, k32.OpenProcess.argtypes = W.HANDLE, (W.DWORD, W.BOOL, W.DWORD)
    k32.CloseHandle.argtypes = (W.HANDLE,)
    dbg.MiniDumpWriteDump.restype = W.BOOL
    dbg.MiniDumpWriteDump.argtypes = (W.HANDLE, W.DWORD, W.HANDLE, W.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
    hp = k32.OpenProcess(0x0400 | 0x0010, False, pid)        # QUERY_INFORMATION | VM_READ
    if not hp:
        return False, 'could not open the process (error %d)' % ctypes.get_last_error()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # HandleData | IndirectlyReferencedMemory | UnloadedModules | ProcessThreadData | ThreadInfo
        flags = 0x4 | 0x40 | 0x20 | 0x100 | 0x1000
        with open(path, 'wb') as f:
            ok = dbg.MiniDumpWriteDump(hp, pid, msvcrt.get_osfhandle(f.fileno()), flags, None, None, None)
            err = ctypes.get_last_error()
        if not ok:
            try:
                os.remove(path)
            except OSError:
                pass
            return False, 'MiniDumpWriteDump failed (error 0x%x)' % (err & 0xFFFFFFFF)
        return True, None
    finally:
        k32.CloseHandle(hp)


# One table for every game. 0xE06D7363 is a C++ exception, 0xE0434352 a .NET one: earlier consoles had them swapped.
EXIT_CODES = {
    0: 'normal exit',
    1: 'exit code 1 (the game\'s own error exit, or an error dialog was closed)',
    3: 'abort() was called',
    0xC0000005: 'ACCESS_VIOLATION (hard crash)',
    0xC0000409: 'STACK_BUFFER_OVERRUN / fail-fast',
    0xC00000FD: 'STACK_OVERFLOW',
    0xC0000374: 'HEAP_CORRUPTION',
    0xC0000017: 'NO_MEMORY',
    0xC0000001: 'UNSUCCESSFUL (generic failure)',
    0xC0000028: 'BAD_STACK',
    0xC0000142: 'DLL_INIT_FAILED (a DLL failed to start, often an injected overlay or ASI)',
    0xC0000135: 'DLL_NOT_FOUND (a required DLL is missing)',
    0xC000001D: 'ILLEGAL_INSTRUCTION',
    0xC0000094: 'INTEGER_DIVIDE_BY_ZERO',
    0xC0000006: 'IN_PAGE_ERROR (reading from disk or the page file failed)',
    0xC000013A: 'closed with Ctrl+C or the console window',
    0x40010004: 'killed (Task Manager or another program ended it)',
    0xCFFFFFFF: 'ended by Windows after it hung',
    0xE06D7363: 'unhandled C++ exception',
    0xE0434352: 'unhandled .NET exception',
    0x80000003: 'BREAKPOINT',
    0x887A0005: 'DXGI_ERROR_DEVICE_REMOVED (graphics driver reset)',
    0x887A0006: 'DXGI_ERROR_DEVICE_HUNG (a GPU job did not finish: a driver timeout)',
    0x887A0007: 'DXGI_ERROR_DEVICE_RESET (the graphics device was reset)',
    0xC000007B: 'BAD_IMAGE_FORMAT (a 32-bit DLL in a 64-bit game, or a damaged DLL)',
    0xC000041D: 'unhandled exception in a user callback',
}


def describe_exit(code):
    if code is None:
        return 'exit code unknown'
    code &= 0xFFFFFFFF
    return '%s (0x%08X)' % (EXIT_CODES.get(code, 'exit code %d' % code), code)


# ------------------------------------------------------------------ GPU
def gpu_status():
    """NVIDIA only (temperature, load, memory) via nvidia-smi; None elsewhere. Memory for any GPU: see vram.py."""
    if not IS_WIN and not shutil.which('nvidia-smi'):
        return None
    out = run(['nvidia-smi', '--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total,clocks.gr,power.draw,driver_version',
               '--format=csv,noheader,nounits'], timeout=8)
    line = out.strip().splitlines()[0] if out.strip() else ''
    p = [x.strip() for x in line.split(',')]
    if len(p) < 8:
        return None
    try:
        return {'name': p[0], 'temp_c': int(float(p[1])), 'util': int(float(p[2])), 'mem_used': int(float(p[3])),
                'mem_total': int(float(p[4])), 'clock': p[5], 'power_w': p[6], 'driver': p[7]}
    except ValueError:
        return None


def gpu_adapters():
    """Every display adapter with its dedicated memory, from the registry (works for NVIDIA, AMD and Intel)."""
    out = []
    if not IS_WIN:
        return out
    try:
        import winreg
        base = r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(k, sub) as a:
                        def val(n):
                            try:
                                return winreg.QueryValueEx(a, n)[0]
                            except OSError:
                                return None
                        name = val('DriverDesc')
                        mem = val('HardwareInformation.qwMemorySize') or val('HardwareInformation.MemorySize')
                        if isinstance(mem, bytes):
                            mem = int.from_bytes(mem[:8], 'little')
                        if name:
                            out.append({'name': name, 'vram_bytes': int(mem) if mem else None,
                                        'driver': val('DriverVersion'), 'driver_date': val('DriverDate')})
                except OSError:
                    continue
    except Exception:
        pass
    # the biggest card first (laptops list the integrated GPU too)
    out.sort(key=lambda a: a.get('vram_bytes') or 0, reverse=True)
    return out


# ------------------------------------------------------------------ Windows events
EVENT_QUERIES = [
    ('System', "*[System[(EventID=41) and Provider[@Name='Microsoft-Windows-Kernel-Power']]]", 'power',
     'Unexpected shutdown/reboot (Kernel-Power 41)',
     'The PC lost power or hard-reset. Mods cannot do that: check the PSU, temperatures, overclocks and drivers.'),
    ('System', "*[System[(EventID=1001) and Provider[@Name='Microsoft-Windows-WER-SystemErrorReporting']]]", 'bugcheck',
     'Blue screen (bugcheck)', 'Windows itself crashed. The stop code in the details points at a driver or hardware.'),
    ('System', "*[System[Provider[@Name='Microsoft-Windows-WHEA-Logger']]]", 'hardware',
     'Hardware error (WHEA)', 'The CPU, RAM or PCIe reported an error. Unstable XMP/overclock or failing hardware.'),
    ('System', "*[System[(EventID=4101) or Provider[@Name='nvlddmkm'] or Provider[@Name='amdkmdag'] or Provider[@Name='igfx']]]", 'gpu',
     'Graphics driver stopped responding', 'GPU driver reset (TDR). Driver version, overclock, heat or power.'),
    ('System', "*[System[(EventID=7 or EventID=11 or EventID=51 or EventID=153 or EventID=129) and (Provider[@Name='disk'] or Provider[@Name='stornvme'] or Provider[@Name='storahci'] or Provider[@Name='Ntfs'])]]", 'disk',
     'Disk / storage error', 'The drive reported read/write problems. Can corrupt saves or game files.'),
    ('Application', "*[System[(EventID=1000 or EventID=1002)]]", 'app', 'Application crash / hang', ''),
    ('System', "*[System[(EventID=2004) and Provider[@Name='Microsoft-Windows-Resource-Exhaustion-Detector']]]", 'memory',
     'Windows ran low on virtual memory', 'RAM + page file were nearly full. Let Windows manage the page file, close background apps.'),
]
HARDWARE_CATS = ('power', 'bugcheck', 'hardware', 'gpu', 'disk', 'memory')


def windows_events(since_hours=24, game_names=None, extra_app_names=(), limit=12):
    """Recent relevant events. Application crash events are filtered to the game (+ extra_app_names, e.g. a mod manager)."""
    if not IS_WIN:
        return []
    ms = int(since_hours * 3600 * 1000)
    out = []
    names = [n.lower() for n in (game_names or [])] + [n.lower() for n in extra_app_names]
    for log, q, cat, title, meaning in EVENT_QUERIES:
        txt = run(['wevtutil', 'qe', log, '/q:' + _with_time(q, ms), '/f:text', '/c:%d' % limit, '/rd:true'], timeout=20)
        for ev in _split_events(txt):
            if cat == 'app':
                body = ev.get('description', '').lower()
                if not any(n in body for n in names):
                    continue
                t = ('Application hang: ' if ev.get('event id') == '1002' else 'Application crash: ') + _app_name(ev.get('description', ''))
                m = 'Windows recorded it (faulting module and exception code are in the details).'
            else:
                t, m = title, meaning
            out.append({'time': ev.get('date', ''), 'cat': cat, 'title': t, 'meaning': m, 'id': ev.get('event id', ''),
                        'source': ev.get('source', ''), 'detail': ' '.join(ev.get('description', '').split())[:400],
                        'hardware': cat in HARDWARE_CATS})
    out.sort(key=lambda e: e['time'], reverse=True)
    return out


def _with_time(q, ms):
    i = q.find('System[')
    if i < 0:
        return q
    j = i + len('System[')
    depth, k = 1, j
    while k < len(q) and depth:          # the System[...] block's closing bracket
        depth += {'[': 1, ']': -1}.get(q[k], 0)
        k += 1
    if depth:
        return q
    # the old condition goes in parentheses: "time and A or B" would let B through at any age
    return q[:j] + 'TimeCreated[timediff(@SystemTime) <= %d] and (%s)' % (ms, q[j:k - 1]) + q[k - 1:]


def _split_events(txt):
    evs, cur, key = [], None, None
    for line in txt.splitlines():
        if line.startswith('Event['):
            if cur:
                evs.append(cur)
            cur, key = {}, None
            continue
        if cur is None:
            continue
        m = re.match(r'^\s{2}([A-Za-z ]+):\s?(.*)$', line)
        if m and m.group(1).strip().lower() in ('log name', 'source', 'date', 'event id', 'task', 'level', 'opcode',
                                                 'keyword', 'user', 'user name', 'computer', 'description'):
            key = m.group(1).strip().lower()
            cur[key] = m.group(2)
        elif key == 'description':
            cur['description'] = cur.get('description', '') + '\n' + line
    if cur:
        evs.append(cur)
    return evs


def _app_name(desc):
    m = re.search(r'(?:Faulting application name|Name der fehlerhaften Anwendung|The program)\s*:?\s*([^,\s]+)', desc)
    mm = re.search(r'(?:Faulting module name):\s*([^,\s]+)', desc)
    c = re.search(r'(?:Exception code):\s*(0x[0-9a-fA-F]+)', desc)
    s = m.group(1) if m else 'unknown app'
    if mm:
        s += ' in ' + mm.group(1)
    if c:
        s += ' (' + c.group(1) + ')'
    return s


# ------------------------------------------------------------------ machine
def machine_info():
    info = {}
    if not IS_WIN:
        return info
    try:
        import ctypes

        class MEMSTAT(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                        ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                        ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                        ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
        st = MEMSTAT()
        st.dwLength = ctypes.sizeof(MEMSTAT)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        info['ram_total_gb'] = round(st.ullTotalPhys / 1024 ** 3, 1)
        info['ram_free_gb'] = round(st.ullAvailPhys / 1024 ** 3, 1)
        info['commit_limit_gb'] = round(st.ullTotalPageFile / 1024 ** 3, 1)
        info['commit_free_gb'] = round(st.ullAvailPageFile / 1024 ** 3, 1)
    except Exception:
        pass
    return info


def disk_free(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def windows_version():
    if not IS_WIN:
        return None
    try:
        import sys
        v = sys.getwindowsversion()
        return 'Windows %s build %d' % ('11' if v.build >= 22000 else '10', v.build)
    except Exception:
        return None


# ------------------------------------------------------------------ inside a process
def process_modules(pid):
    """Full paths of the DLLs loaded in a running process ([] when not allowed or not on Windows).

    Used to tell a modded launch from a vanilla one (is the mod loader's DLL inside the game?)."""
    if not IS_WIN or not pid:
        return []
    try:
        import ctypes
        from ctypes import wintypes
        # own WinDLL objects with full signatures: without them ctypes passes ints as 32-bit, and a 64-bit module address
        # (0x7FF6...) makes every GetModuleFileNameExW call raise, so the list came back empty
        k32, psapi = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.WinDLL('psapi', use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        psapi.EnumProcessModulesEx.restype = wintypes.BOOL
        psapi.EnumProcessModulesEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD,
                                               ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        psapi.GetModuleFileNameExW.restype = wintypes.DWORD
        psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        h = k32.OpenProcess(0x0400 | 0x0010, False, int(pid))      # QUERY_INFORMATION | VM_READ
        if not h:
            return []
        try:
            n = 1024
            while True:
                arr = (wintypes.HMODULE * n)()
                need = wintypes.DWORD()
                if not psapi.EnumProcessModulesEx(h, arr, ctypes.sizeof(arr), ctypes.byref(need), 0x03):   # LIST_MODULES_ALL
                    return []
                if need.value <= ctypes.sizeof(arr):
                    break
                n = need.value // ctypes.sizeof(wintypes.HMODULE) + 16
            out, buf = [], ctypes.create_unicode_buffer(1024)
            for i in range(need.value // ctypes.sizeof(wintypes.HMODULE)):
                if psapi.GetModuleFileNameExW(h, arr[i], buf, 1024):
                    out.append(buf.value)
            return out
        finally:
            k32.CloseHandle(h)
    except Exception:
        return []


def process_cmdline(pid):
    if not IS_WIN or not pid:
        return ''
    return powershell("(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % int(pid), timeout=10).strip()


def file_version(path):
    """'2.7.2.0' from a Windows .exe/.dll version resource, or '' (works on any OS: it reads the file)."""
    if not path or not os.path.isfile(path):
        return ''
    if IS_WIN:
        try:
            import ctypes
            ver = ctypes.windll.version
            size = ver.GetFileVersionInfoSizeW(path, None)
            if size:
                buf = ctypes.create_string_buffer(size)
                if ver.GetFileVersionInfoW(path, 0, size, buf):
                    p, n = ctypes.c_void_p(), ctypes.c_uint()
                    if ver.VerQueryValueW(buf, '\\', ctypes.byref(p), ctypes.byref(n)) and n.value >= 52:
                        import struct
                        raw = ctypes.string_at(p.value, 52)
                        ms, ls = struct.unpack_from('<II', raw, 8)
                        return '%d.%d.%d.%d' % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
        except Exception:
            pass
    # VS_FIXEDFILEINFO starts with the signature 0xFEEF04BD; the resource sits near the end of the file
    import struct
    sig = b'\xbd\x04\xef\xfe'
    try:
        with open(path, 'rb') as fh:
            size = os.path.getsize(path)
            for start in (max(0, size - (16 << 20)), 0):
                fh.seek(start)
                data = fh.read() if start == 0 or size < (64 << 20) else fh.read(16 << 20)
                i = data.find(sig)
                if i >= 0 and i + 16 <= len(data):
                    ms, ls = struct.unpack_from('<II', data, i + 8)
                    return '%d.%d.%d.%d' % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
                if start == 0:
                    break
    except OSError:
        pass
    return ''
