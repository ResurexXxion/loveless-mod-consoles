"""Reader for X-Ray .db archives (Anomaly 1.5.x). Read-only.

Format (xrCore LocatorAPI): a chunked file. Chunk 0x29A = [header] ltx text (entry_point),
chunk 1 = file table (flag 0x80000000 = LZHUF-compressed, first u32 = unpacked size),
chunk 0 = file data. Table entry: u16 size, u32 real, u32 compressed, u32 crc32, name, u32 offset.
File data is LZO1X-compressed when real != compressed. Verified against CRC32 on Anomaly 1.5.3.
"""
import os, struct, zlib

# ---------------- LZHUF (Okumura, as used by xrCore _decompressLZ) ----------------
_N = 4096; _F = 60; _THRESHOLD = 2
_N_CHAR = 256 - _THRESHOLD + _F
_T = _N_CHAR * 2 - 1
_R = _T - 1
_MAX_FREQ = 0x4000   # xrCore uses 0x4000 (verified on configs.db0: 0x8000 corrupts tables larger than ~60 KB)
_D_CODE = ([0] * 32 + sum(([v] * 16 for v in range(1, 4)), []) + sum(([v] * 8 for v in range(4, 12)), [])
           + sum(([v] * 4 for v in range(12, 24)), []) + sum(([v] * 2 for v in range(24, 48)), []) + list(range(48, 64)))
_D_LEN = [3] * 32 + [4] * 48 + [5] * 64 + [6] * 48 + [7] * 48 + [8] * 16


def lzhuf_decompress(src):
    textsize = struct.unpack_from('<I', src, 0)[0]
    st = {'pos': 4, 'buf': 0, 'len': 0}
    n = len(src)

    def fill():
        while st['len'] <= 8:
            p = st['pos']
            i = src[p] if p < n else 0
            st['pos'] = p + 1
            st['buf'] |= i << (8 - st['len'])
            st['len'] += 8

    def getbit():
        fill()
        i = st['buf']; st['buf'] = (i << 1) & 0xFFFF; st['len'] -= 1
        return (i >> 15) & 1

    def getbyte():
        fill()
        i = st['buf']; st['buf'] = (i << 8) & 0xFFFF; st['len'] -= 8
        return (i >> 8) & 0xFF

    freq = [0] * (_T + 1); prnt = [0] * (_T + _N_CHAR); son = [0] * _T
    for i in range(_N_CHAR):
        freq[i] = 1; son[i] = i + _T; prnt[i + _T] = i
    i = 0; j = _N_CHAR
    while j <= _R:
        freq[j] = freq[i] + freq[i + 1]; son[j] = i; prnt[i] = prnt[i + 1] = j; i += 2; j += 1
    freq[_T] = 0xFFFF; prnt[_R] = 0

    def reconst():
        j = 0
        for i in range(_T):
            if son[i] >= _T:
                freq[j] = (freq[i] + 1) // 2; son[j] = son[i]; j += 1
        i = 0; j = _N_CHAR
        while j < _T:
            f = freq[j] = freq[i] + freq[i + 1]
            k = j - 1
            while f < freq[k]:
                k -= 1
            k += 1
            freq[k + 1:j + 1] = freq[k:j]; freq[k] = f
            son[k + 1:j + 1] = son[k:j]; son[k] = i
            i += 2; j += 1
        for i in range(_T):
            k = son[i]
            if k >= _T:
                prnt[k] = i
            else:
                prnt[k] = prnt[k + 1] = i

    def update(c):
        if freq[_R] == _MAX_FREQ:
            reconst()
        c = prnt[c + _T]
        while True:
            freq[c] += 1; k = freq[c]
            l = c + 1
            if k > freq[l]:
                while k > freq[l + 1]:
                    l += 1
                freq[c] = freq[l]; freq[l] = k
                i = son[c]; prnt[i] = l
                if i < _T: prnt[i + 1] = l
                j = son[l]; son[l] = i
                prnt[j] = c
                if j < _T: prnt[j + 1] = c
                son[c] = j
                c = l
            c = prnt[c]
            if c == 0:
                break

    text = bytearray(b' ') * (_N + _F - 1)
    r = _N - _F
    out = bytearray()
    while len(out) < textsize:
        c = son[_R]
        while c < _T:
            c += getbit(); c = son[c]
        c -= _T; update(c)
        if c < 256:
            out.append(c); text[r] = c; r = (r + 1) & (_N - 1)
        else:
            i = getbyte(); cc = _D_CODE[i] << 6; jj = _D_LEN[i] - 2
            while jj:
                i = (i << 1) + getbit(); jj -= 1
            pos = cc | (i & 0x3F)
            i = (r - pos - 1) & (_N - 1); j = c - 255 + _THRESHOLD
            for k in range(j):
                c2 = text[(i + k) & (_N - 1)]; out.append(c2); text[r] = c2; r = (r + 1) & (_N - 1)
    return bytes(out[:textsize])


# ---------------- LZO1X (xrCore rtc_decompress) ----------------
def lzo1x_decompress(src):
    out = bytearray(); ip = 0

    def cp(m_pos, n):
        dist = len(out) - m_pos
        if dist >= n:
            out.extend(out[m_pos:m_pos + n])
        else:
            for k in range(n):
                out.append(out[m_pos + k])
    state = 'loop'; t = 0
    if src[0] > 17:
        t = src[0] - 17; ip = 1
        if t < 4:
            state = 'match_next'
        else:
            out += src[ip:ip + t]; ip += t; state = 'first_literal_run'
    while True:
        if state == 'loop':
            t = src[ip]; ip += 1
            if t >= 16:
                state = 'match'; continue
            if t == 0:
                while src[ip] == 0:
                    t += 255; ip += 1
                t += 15 + src[ip]; ip += 1
            out += src[ip:ip + t + 3]; ip += t + 3
            state = 'first_literal_run'; continue
        if state == 'first_literal_run':
            t = src[ip]; ip += 1
            if t >= 16:
                state = 'match'; continue
            m_pos = len(out) - (1 + 0x800) - (t >> 2) - (src[ip] << 2); ip += 1
            cp(m_pos, 3); state = 'match_done'; continue
        if state == 'match':
            if t >= 64:
                m_pos = len(out) - 1 - ((t >> 2) & 7) - (src[ip] << 3); ip += 1
                cp(m_pos, (t >> 5) + 1); state = 'match_done'; continue
            elif t >= 32:
                t &= 31
                if t == 0:
                    while src[ip] == 0:
                        t += 255; ip += 1
                    t += 31 + src[ip]; ip += 1
                m_pos = len(out) - 1 - ((src[ip] >> 2) + (src[ip + 1] << 6)); ip += 2
            elif t >= 16:
                m_pos = len(out) - ((t & 8) << 11)
                t &= 7
                if t == 0:
                    while src[ip] == 0:
                        t += 255; ip += 1
                    t += 7 + src[ip]; ip += 1
                m_pos -= (src[ip] >> 2) + (src[ip + 1] << 6); ip += 2
                if m_pos == len(out):
                    return bytes(out)
                m_pos -= 0x4000
            else:
                m_pos = len(out) - 1 - (t >> 2) - (src[ip] << 2); ip += 1
                cp(m_pos, 2); state = 'match_done'; continue
            cp(m_pos, t + 2); state = 'match_done'; continue
        if state == 'match_done':
            t = src[ip - 2] & 3
            state = 'loop' if t == 0 else 'match_next'; continue
        if state == 'match_next':
            out += src[ip:ip + t]; ip += t
            t = src[ip]; ip += 1
            state = 'match'; continue


class DbArchive:
    """One .db archive. Only the header and file table are read until read() is called."""

    def __init__(self, path):
        self.path = path
        self.entry_point = ''
        self.files = {}  # lower-case relative name -> (real, comp, crc, ptr)
        self._data_off = None
        self._load()

    def _load(self):
        with open(self.path, 'rb') as fh:
            size = os.fstat(fh.fileno()).st_size
            off = 0
            while off + 8 <= size:
                fh.seek(off)
                cid, sz = struct.unpack('<II', fh.read(8))
                cid_base = cid & 0x7FFFFFFF
                if cid_base == 0x29A:
                    txt = fh.read(sz).decode('latin-1', 'replace')
                    for line in txt.splitlines():
                        if line.strip().lower().startswith('entry_point'):
                            self.entry_point = line.split('=', 1)[1].strip()
                elif cid_base == 1:
                    raw = fh.read(sz)
                    table = lzhuf_decompress(raw) if cid & 0x80000000 else raw
                    p = 0
                    while p + 2 <= len(table):
                        bs = struct.unpack_from('<H', table, p)[0]
                        real, comp, crc = struct.unpack_from('<III', table, p + 2)
                        name = table[p + 14:p + 14 + bs - 16].decode('latin-1')
                        ptr = struct.unpack_from('<I', table, p + 14 + bs - 16)[0]
                        p += 2 + bs
                        if name.endswith('\\'):
                            continue
                        self.files[name.lower()] = (real, comp, crc, ptr)
                off += 8 + sz

    def prefix(self):
        """Path prefix below the game root that the archive mounts at (normally 'gamedata\\')."""
        ep = self.entry_point.replace('/', '\\')
        if ep.lower().startswith('$fs_root$'):
            ep = ep[len('$fs_root$'):]
        ep = ep.strip('\\')
        return (ep + '\\').lower() if ep else ''

    def read(self, name, verify=True):
        real, comp, crc, ptr = self.files[name.lower()]
        with open(self.path, 'rb') as fh:
            fh.seek(ptr)
            raw = fh.read(comp)
        data = raw if real == comp else lzo1x_decompress(raw)
        if verify and (zlib.crc32(data) & 0xFFFFFFFF) != crc:
            raise ValueError('CRC mismatch in %s : %s' % (self.path, name))
        return data


def find_archives(anomaly_root):
    db = os.path.join(anomaly_root, 'db')
    out = []
    for dirpath, dirs, files in os.walk(db):
        for f in files:
            fl = f.lower()
            if '.db' in fl and ' - copy' not in fl:
                out.append(os.path.join(dirpath, f))
    out.sort()
    return out
