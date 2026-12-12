"""Minidump (.dmp/.mdmp, or a .zip holding one) triage: exception, faulting module+offset, modules on the crashing thread's stack, crash family.

Reads the dump directly (no debugger needed). The "modules on the stack" list is a heuristic scan of the raw stack
memory for return addresses; it shows which DLLs were involved, not an exact call stack.
"""
import io, os, re, struct, time, zipfile

EXC = {0xC0000005: 'ACCESS_VIOLATION', 0xC00000FD: 'STACK_OVERFLOW', 0xC0000094: 'INTEGER_DIVIDE_BY_ZERO',
       0xC000001D: 'ILLEGAL_INSTRUCTION', 0xC0000409: 'STACK_BUFFER_OVERRUN (fail-fast)', 0x80000003: 'BREAKPOINT',
       0xE06D7363: 'C++ EXCEPTION', 0xC0000374: 'HEAP_CORRUPTION', 0xC0000017: 'NO_MEMORY', 0xC0000420: 'ASSERTION_FAILURE',
       0xC0000006: 'IN_PAGE_ERROR (disk/page file read failed)', 0xC000008E: 'FLOAT_DIVIDE_BY_ZERO', 0x40000015: 'FATAL_APP_EXIT',
       0xE0434352: '.NET EXCEPTION', 0x887A0005: 'DXGI_ERROR_DEVICE_REMOVED'}
AV_KIND = {0: 'read', 1: 'write', 8: 'execute'}

FAMILIES = [
    # id, test(fn on info), title, meaning, advice
    ('A', lambda d: d.get('code') == 0xC0000005 and d.get('av_kind') == 'execute' and (d.get('av_addr') or 0) < 0x10000,
     'Null function call (execute at 0x0)',
     'Code jumped to address 0: a function pointer or callback was empty, usually the game calling into something a '
     'script, plugin or object already destroyed.',
     'Note what you were doing. If it repeats at the same place, the last log lines (saved next to the dump) usually '
     'point at the mod. Remove the most recently added script or plugin mod and retest.'),
    ('B', lambda d: (d.get('module') or '').lower().startswith('vcruntime140') and d.get('code') == 0xC0000005,
     'Memory copy over-read in VCRUNTIME140 (memcpy)',
     'The engine copied memory from a buffer that was already freed or too short. Classic multi-threading race or a corrupt asset.',
     'Check that the Visual C++ 2015-2022 x64 runtime is current and verify the game files in Steam. If it repeats, note the last mod-loaded item.'),
    ('C', lambda d: d.get('code') == 0xC0000017 or d.get('code') == 0xC0000374,
     'Out of memory / heap corruption', 'The process ran out of memory or its heap was corrupted.',
     'Let Windows manage the page file and keep free space on that drive. If it goes with high video memory (key V), '
     'try fewer texture-heavy mods or lower texture settings.'),
    ('D', lambda d: (d.get('module') or '').lower().startswith(('nvwgf2umx', 'nvlddmkm', 'atidxx64', 'amdxx64', 'd3d11', 'dxgi', 'igd')),
     'Crash inside the graphics driver', 'The fault is in the GPU driver or DirectX.',
     'Update or cleanly reinstall the driver, remove GPU overclocks, check temperatures (key h shows Windows display events).'),
    ('G', lambda d: d.get('code') == 0xE0434352 or (d.get('module') or '').lower().startswith(('coreclr', 'clr.dll', 'mono')),
     'Unhandled .NET exception', 'Managed (.NET / Mono) code threw an error nobody caught. In modded Unity or tModLoader games this is usually a mod.',
     'The game\'s own log has the exception text and the mod\'s namespace just before the crash.'),
    ('H', lambda d: d.get('code') == 0xE06D7363,
     'Unhandled C++ exception', 'Native code threw an error nobody caught.',
     'The module on the stack (below) shows whose code threw it: the game, a plugin/ASI, or a library.'),
    ('E', lambda d: (d.get('module') or '').lower().startswith(('lua', 'luajit')),
     'Crash inside Lua', 'The Lua VM crashed, usually from a script error in a callback that the engine did not catch.',
     'The last Lua errors in the log name the script.'),
    ('F', lambda d: d.get('code') == 0xC00000FD, 'Stack overflow', 'Endless recursion, usually a script calling itself.',
     'The last script lines in the log usually show the loop.'),
]


NOTE_RULES = [
    (('nvwgf2umx', 'nvldumdx', 'atidxx64', 'amdxx64', 'igd10', 'igd12', 'd3d11', 'd3d12', 'dxgi'), 'Graphics driver code is on the crashing thread.'),
    (('lua', 'luajit'), 'Lua is on the crashing thread: a script was running.'),
    (('coreclr', 'clrjit', 'mono'), '.NET / Mono runtime is on the crashing thread: managed (mod) code was running.'),
    (('usvfs',), 'Mod Organizer 2\'s virtual file system (usvfs) is on the crashing thread: the crash happened during a file access '
                 '(heuristic stack scan, not proof that usvfs caused it).'),
    (('steam_api', 'gameoverlayrenderer'), 'Steam\'s overlay or API is on the crashing thread.'),
]


def read_dump_bytes(path):
    """A .dmp/.mdmp file, or the first .dmp inside a .zip (Kenshi, BugSplat and some launchers zip them)."""
    if path.lower().endswith('.zip'):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(('.dmp', '.mdmp'))]
            if not names:
                raise ValueError('no .dmp inside the zip')
            return z.read(names[0]), names[0]
    with open(path, 'rb') as fh:
        return fh.read(), None


class Dump:
    """families: extra (id, test, title, meaning, advice) tried before the built-in ones.
    note_rules: extra (tuple-of-module-prefixes, note) added when those modules are on the crashing thread.
    readers: callables(dump) -> list of lines, for crashes a pack knows how to read further (the registers at the fault,
             dump.reg('r13'), and the memory the dump kept, dump.mem(addr, n)); their lines go into info['detail']."""

    REGS = {'rax': 0x78, 'rcx': 0x80, 'rdx': 0x88, 'rbx': 0x90, 'rsp': 0x98, 'rbp': 0xA0, 'rsi': 0xA8, 'rdi': 0xB0,
            'r8': 0xB8, 'r9': 0xC0, 'r10': 0xC8, 'r11': 0xD0, 'r12': 0xD8, 'r13': 0xE0, 'r14': 0xE8, 'r15': 0xF0, 'rip': 0xF8}

    def __init__(self, path, families=(), note_rules=(), readers=()):
        self.path = path
        self.families = list(families) + FAMILIES
        self.note_rules = list(note_rules) + NOTE_RULES
        self.readers = list(readers)
        self.ctx_rva = None
        self.memlist = []
        self.info = {'file': os.path.basename(path), 'size': os.path.getsize(path), 'mtime': os.path.getmtime(path)}
        self.b, inner = read_dump_bytes(path)
        if inner:
            self.info['inner'] = inner
        self._parse()

    def _u32(self, o):
        return struct.unpack_from('<I', self.b, o)[0]

    def _u64(self, o):
        return struct.unpack_from('<Q', self.b, o)[0]

    def _str(self, rva):
        n = self._u32(rva)
        return self.b[rva + 4: rva + 4 + n].decode('utf-16-le', 'replace')

    def _parse(self):
        b = self.b
        if b[:4] != b'MDMP':
            raise ValueError('not a minidump')
        nstreams, dir_rva = self._u32(8), self._u32(12)
        self.info['created'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self._u32(20)))
        streams = {}
        for i in range(nstreams):
            t, size, rva = struct.unpack_from('<III', b, dir_rva + i * 12)
            streams.setdefault(t, (size, rva))
        self.modules = []
        if 4 in streams:
            _, rva = streams[4]
            n = self._u32(rva)
            for i in range(n):
                o = rva + 4 + i * 108
                base, size = self._u64(o), self._u32(o + 8)
                ts, name_rva = self._u32(o + 16), self._u32(o + 20)
                ver = struct.unpack_from('<IIII', b, o + 24 + 8)   # dwFileVersionMS/LS, ProductMS/LS
                name = self._str(name_rva)
                self.modules.append({'name': name.split('\\')[-1], 'path': name, 'base': base, 'size': size,
                                     'version': '%d.%d.%d.%d' % (ver[0] >> 16, ver[0] & 0xFFFF, ver[1] >> 16, ver[1] & 0xFFFF),
                                     'timestamp': ts})
        if 7 in streams:
            _, rva = streams[7]
            arch, lvl, rev = struct.unpack_from('<HHH', b, rva)
            ncpu, ptype = struct.unpack_from('<BB', b, rva + 6)
            maj, mnr, build = struct.unpack_from('<III', b, rva + 8)
            self.info['os'] = 'Windows %d.%d build %d' % (maj, mnr, build)
            self.info['cpus'] = ncpu
        if 15 in streams:
            size, rva = streams[15]
            if size >= 24:
                flags, pid, ctime = self._u32(rva + 4), self._u32(rva + 8), self._u32(rva + 12)
                if flags & 2 and ctime:
                    self.info['process_started'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ctime))
                    self.info['uptime_s'] = self._u32(20) - ctime
        if 5 in streams:
            _, rva = streams[5]
            for i in range(self._u32(rva)):
                o = rva + 4 + i * 16
                self.memlist.append((self._u64(o), self._u32(o + 8), self._u32(o + 12)))
        if 6 in streams:
            _, rva = streams[6]
            csize, crva = self._u32(rva + 160), self._u32(rva + 164)
            if csize >= 0x100 and crva + 0x100 <= len(b):
                self.ctx_rva = crva
            tid = self._u32(rva)
            code, flags = self._u32(rva + 8), self._u32(rva + 12)
            addr = self._u64(rva + 24)
            nparams = self._u32(rva + 32)
            params = [self._u64(rva + 40 + 8 * i) for i in range(min(nparams, 15))]
            self.info.update({'thread': tid, 'code': code, 'code_name': EXC.get(code, '0x%08X' % code), 'address': addr})
            if code == 0xC0000005 and len(params) >= 2:
                self.info['av_kind'] = AV_KIND.get(params[0], str(params[0]))
                self.info['av_addr'] = params[1]
            m = self.module_at(addr)
            if m:
                self.info['module'] = m['name']
                self.info['offset'] = addr - m['base']
                self.info['module_version'] = m['version']
            self.info['stack_modules'] = self._scan_stack(tid, streams)
        self.info['family'], self.info['family_title'], self.info['meaning'], self.info['advice'] = self.classify()
        sm = [x.split('+')[0].lower() for x in self.info.get('stack_modules', [])[:6]]
        notes = []
        for prefixes, note in self.note_rules:
            if any(x.startswith(prefixes) for x in sm) and note not in notes:
                notes.append(note)
        self.info['notes'] = notes
        self.info['signature'] = self.signature()
        detail = []
        for fn in self.readers:
            try:
                detail += list(fn(self) or [])
            except Exception as e:          # a pack's reader must never cost the rest of the triage
                detail.append('could not read further (%s: %s)' % (type(e).__name__, e))
        if detail:
            self.info['detail'] = detail

    def reg(self, name):
        """A register at the moment of the fault (x64), or None if the dump has no thread context."""
        if self.ctx_rva is None or name.lower() not in self.REGS:
            return None
        return self._u64(self.ctx_rva + self.REGS[name.lower()])

    def mem(self, addr, n):
        """n bytes at addr from the memory the dump kept, or None if that range was not captured."""
        if addr is None:
            return None
        for start, size, rva in self.memlist:
            if start <= addr and addr + n <= start + size:
                o = rva + (addr - start)
                return bytes(self.b[o: o + n]) if o + n <= len(self.b) else None
        return None

    def module_at(self, addr):
        for m in self.modules:
            if m['base'] <= addr < m['base'] + m['size']:
                return m
        return None

    def _scan_stack(self, tid, streams, limit=20):
        if 3 not in streams:
            return []
        _, rva = streams[3]
        n = self._u32(rva)
        for i in range(n):
            o = rva + 4 + i * 48
            if self._u32(o) != tid:
                continue
            mem_size, mem_rva = self._u32(o + 32), self._u32(o + 36)
            data = self.b[mem_rva: mem_rva + min(mem_size, 256 * 1024)]
            seen, out = set(), []
            for j in range(0, len(data) - 7, 8):
                v = struct.unpack_from('<Q', data, j)[0]
                if v < 0x10000:
                    continue
                m = self.module_at(v)
                if m and v != m['base']:          # a module handle kept on the stack is not a return address
                    key = (m['name'], v - m['base'])
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append('%s+0x%x' % key)
                    if len(out) >= limit:
                        break
            return out
        return []

    def classify(self):
        d = self.info
        for fid, test, title, meaning, advice in self.families:
            try:
                if test(d):
                    return fid, title, meaning, advice
            except Exception:
                pass
        if 'code' not in d:
            return '?', 'No exception record', 'The dump has no exception stream (a manual or hang dump).', ''
        where = ('%s+0x%x' % (d['module'], d['offset'])) if d.get('module') else ('0x%x' % d.get('address', 0))
        return 'other', '%s in %s' % (d['code_name'], where), 'Not one of the known crash families.', \
               'If the same signature repeats, it is a real pattern; keep the dump and the log from that session.'

    def signature(self):
        d = self.info
        if d.get('family') in ('A',):
            return 'A:exec0'
        if d.get('module'):
            return '%s:%s+0x%x' % (d.get('family'), d['module'].lower(), d['offset'] & ~0xF)
        return '%s:%s' % (d.get('family'), d.get('code_name'))

    def summary_lines(self):
        d = self.info
        out = ['%s  (%s, %s)' % (d['file'], d.get('created', '?'), _hs(d['size']))]
        if 'code' in d:
            av = (' %s at 0x%x' % (d['av_kind'], d['av_addr'])) if d.get('av_kind') else ''
            out.append('  exception: %s%s' % (d['code_name'], av))
            out.append('  faulting:  %s' % (('%s+0x%x (v%s)' % (d['module'], d['offset'], d.get('module_version'))) if d.get('module') else '0x%x (no module)' % d['address']))
        out.append('  family %s: %s' % (d['family'], d['family_title']))
        if d.get('uptime_s'):
            out.append('  game had been running %d min' % (d['uptime_s'] // 60))
        if d.get('stack_modules'):
            out.append('  on the stack: ' + ', '.join(d['stack_modules'][:8]))
        for n in d.get('notes', []):
            out.append('  note: ' + n)
        for n in d.get('detail', []):
            out.append('  ' + n)
        return out


def _hs(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024:
            return '%d %s' % (n, u)
        n //= 1024
    return '%d TB' % n


def is_wer_name(filename):
    """Windows Error Reporting LocalDumps name the file <exe>.<pid>.dmp."""
    return bool(re.search(r'\.exe\.\d+\.dmp$', filename or '', re.I))


def crash_groups(paths, infos, window_s=30):
    """One crash often leaves two dumps (the game's own and Windows Error Reporting's, or two copies). Dumps written
    within window_s of each other are the same crash. -> [[(mtime, path, info), ...]] in time order; within a group the
    first dump with a known family (not 'other') comes first, then the rest in time order."""
    items = []
    for p, d in zip(paths, infos):
        try:
            items.append((os.path.getmtime(p), p, d))
        except OSError:
            items.append((None, p, d))
    groups = []
    for it in sorted(items, key=lambda x: (x[0] is None, x[0] or 0)):
        g = next((g for g in groups if it[0] is not None and g[0][0] is not None and abs(it[0] - g[0][0]) <= window_s), None)
        if g is None:
            groups.append([it])
        else:
            g.append(it)
    for g in groups:
        known = next((it for it in g if it[2].get('family') != 'other'), None)
        if known is not None and known is not g[0]:
            g.remove(known)
            g.insert(0, known)
    return groups


def listing(paths, families=(), note_rules=(), readers=(), dev=False):
    """The dump list for D / --dumps. A crash that left two dumps is shown once in full; the second dump gets one line
    saying whose twin it is and is not counted again.
    -> (lines, {family title: crashes}, infos) where each twin's info carries 'same_crash_as' (the main dump's file)."""
    lines, read, objs = [], [], {}
    for p in paths:
        try:
            d = Dump(p, families, note_rules, readers)
            objs[p] = d
            read.append((p, d.info))
        except Exception as e:
            lines.append('%s: unreadable (%s)' % (os.path.basename(p), e))
    kinds, infos = {}, []
    for g in crash_groups([p for p, _ in read], [i for _, i in read]):
        t0, p0, i0 = g[0]
        kinds[i0.get('family_title')] = kinds.get(i0.get('family_title'), 0) + 1
        for t, p, info in sorted(g, key=lambda it: (it[0] is None, it[0] or 0)):
            infos.append(info)
            if p is p0:
                lines.extend(objs[p].summary_lines())
                continue
            info['same_crash_as'] = i0.get('file')
            gap = ('%+d s' % round(t - t0)) if t is not None and t0 is not None else 'same time'
            lines.append('%s  (%s, %s)' % (info.get('file'), info.get('created', '?'), _hs(info.get('size') or 0)))
            lines.append('  same crash as %s (%s): a second dump of it%s, counted once' % (
                i0.get('file'), gap, ', written by Windows Error Reporting' if is_wer_name(info.get('file')) else ''))
            if dev:
                lines.extend('  ' + l for l in objs[p].summary_lines()[1:])
    return lines, kinds, infos


def find_dumps(dirs, name_filter=None):
    """Dump files in these folders, oldest first. name_filter: optional callable(filename) -> bool."""
    out = []
    for d in dirs:
        if not d:
            continue
        try:
            for f in os.listdir(d):
                if name_filter and not name_filter(f):
                    continue
                if f.lower().endswith(('.mdmp', '.dmp')) or (name_filter and f.lower().endswith('.zip')):
                    p = os.path.join(d, f)
                    out.append((os.path.getmtime(p), p))
        except OSError:
            pass
    return [p for _, p in sorted(out)]


def triage(path, families=(), note_rules=(), readers=()):
    try:
        return Dump(path, families, note_rules, readers).info
    except Exception as e:
        return {'file': os.path.basename(path), 'error': str(e), 'family': '?', 'family_title': 'unreadable dump: %s' % e,
                'mtime': os.path.getmtime(path) if os.path.exists(path) else 0}
