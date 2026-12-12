"""A small reader for .NET assembly metadata (ECMA-335), pure Python, read-only.

Used by the RimWorld pre-flight to catch, before the game starts:
  * mod DLLs built for .NET 5+ (RimWorld runs Mono / .NET Framework 4.7.2: Prepatcher aborts on them and the game closes
    during loading);
  * calls from a mod DLL into game code that no longer exists in the installed Assembly-CSharp.dll (a type, method or
    field removed or changed by a game update: the mod throws TypeLoadException / MissingMethodException when that code
    runs);
  * on RimWorld 1.7 (no Unity), a mod DLL's UnityEngine references vs the replacement in UnityStubs.dll: a class built on a missing
    Unity type makes RimWorld refuse the whole DLL (check_unity);
  * the code namespaces each mod defines, so an exception's stack trace can be traced back to the mod.
Members inherited from types outside Assembly-CSharp are not checked, nor Harmony patches that look methods up by string.
Ported from the RimWorld Console 1.0 tools (rw_apicheck.py / rw_dllrefs.py), checked against a 1,535-mod install.
"""
import struct

NETCORE = ('system.runtime', 'system.collections', 'system.private.corelib', 'system.linq', 'system.console')


CODED = {
    "TypeDefOrRef": (2, [0x02, 0x01, 0x1B]),
    "HasConstant": (2, [0x04, 0x08, 0x17]),
    "HasCustomAttribute": (5, [0x06, 0x04, 0x01, 0x02, 0x08, 0x09, 0x0A, 0x00, 0x0E, 0x17, 0x14, 0x11, 0x1A, 0x1B, 0x20, 0x23, 0x26, 0x27, 0x28, 0x2A, 0x2C, 0x2B]),
    "HasFieldMarshal": (1, [0x04, 0x08]),
    "HasDeclSecurity": (2, [0x02, 0x06, 0x20]),
    "MemberRefParent": (3, [0x02, 0x01, 0x1A, 0x06, 0x1B]),
    "HasSemantics": (1, [0x14, 0x17]),
    "MethodDefOrRef": (1, [0x06, 0x0A]),
    "MemberForwarded": (1, [0x04, 0x06]),
    "Implementation": (2, [0x26, 0x23, 0x27]),
    "CustomAttributeType": (3, [0x06, 0x0A]),
    "ResolutionScope": (2, [0x00, 0x1A, 0x23, 0x01]),
    "TypeOrMethodDef": (1, [0x02, 0x06]),
}
SCHEMA = {
    0x00: [2, 's', 'g', 'g', 'g'], 0x01: ['ResolutionScope', 's', 's'],
    0x02: [4, 's', 's', 'TypeDefOrRef', ('t', 0x04), ('t', 0x06)], 0x03: [('t', 0x04)],
    0x04: [2, 's', 'b'], 0x05: [('t', 0x06)], 0x06: [4, 2, 2, 's', 'b', ('t', 0x08)], 0x07: [('t', 0x08)],
    0x08: [2, 2, 's'], 0x09: [('t', 0x02), 'TypeDefOrRef'], 0x0A: ['MemberRefParent', 's', 'b'],
    0x0B: [2, 'HasConstant', 'b'], 0x0C: ['HasCustomAttribute', 'CustomAttributeType', 'b'],
    0x0D: ['HasFieldMarshal', 'b'], 0x0E: [2, 'HasDeclSecurity', 'b'], 0x0F: [2, 4, ('t', 0x02)],
    0x10: [4, ('t', 0x04)], 0x11: ['b'], 0x12: [('t', 0x02), ('t', 0x14)], 0x13: [('t', 0x14)],
    0x14: [2, 's', 'TypeDefOrRef'], 0x15: [('t', 0x02), ('t', 0x17)], 0x16: [('t', 0x17)],
    0x17: [2, 's', 'b'], 0x18: [2, ('t', 0x06), 'HasSemantics'], 0x19: [('t', 0x02), 'MethodDefOrRef', 'MethodDefOrRef'],
    0x1A: ['s'], 0x1B: ['b'], 0x1C: [2, 'MemberForwarded', 's', ('t', 0x1A)], 0x1D: [4, ('t', 0x04)],
    0x1E: [4, 4], 0x1F: [4], 0x20: [4, 2, 2, 2, 2, 4, 'b', 's', 's'], 0x21: [4], 0x22: [4, 4, 4],
    0x23: [2, 2, 2, 2, 4, 'b', 's', 's', 'b'], 0x24: [4, ('t', 0x23)], 0x25: [4, 4, 4, ('t', 0x23)],
    0x26: [4, 's', 'b'], 0x27: [4, 4, 's', 's', 'Implementation'], 0x28: [4, 4, 's', 'Implementation'],
    0x29: [('t', 0x02), ('t', 0x02)], 0x2A: [2, 2, 'TypeOrMethodDef', 's'], 0x2B: ['MethodDefOrRef', 'b'],
    0x2C: [('t', 0x2A), 'TypeDefOrRef'],
}
PRIM = {0x01: "void", 0x02: "bool", 0x03: "char", 0x04: "sbyte", 0x05: "byte", 0x06: "short", 0x07: "ushort",
        0x08: "int", 0x09: "uint", 0x0A: "long", 0x0B: "ulong", 0x0C: "float", 0x0D: "double", 0x0E: "string",
        0x16: "typedref", 0x18: "nint", 0x19: "nuint", 0x1C: "object"}


class MD:
    def __init__(self, path):
        b = self.b = open(path, "rb").read()
        pe = struct.unpack_from("<I", b, 0x3C)[0]
        nsec, = struct.unpack_from("<H", b, pe + 6)
        optsz, = struct.unpack_from("<H", b, pe + 20)
        opt = pe + 24
        magic, = struct.unpack_from("<H", b, opt)
        dd = opt + (96 if magic == 0x10B else 112)
        cli_rva, _ = struct.unpack_from("<II", b, dd + 14 * 8)
        if not cli_rva:
            raise ValueError("not managed")
        secs = []
        for i in range(nsec):
            vsz, va, rawsz, rawptr = struct.unpack_from("<IIII", b, opt + optsz + i * 40 + 8)
            secs.append((va, max(vsz, rawsz), rawptr))

        def off(rva):
            for va, sz, raw in secs:
                if va <= rva < va + sz:
                    return rva - va + raw
            raise ValueError("rva")
        md_rva, _ = struct.unpack_from("<II", b, off(cli_rva) + 8)
        m = off(md_rva)
        vlen, = struct.unpack_from("<I", b, m + 12)
        p = m + 16 + vlen + 2
        n, = struct.unpack_from("<H", b, p)
        p += 2
        st = {}
        for _ in range(n):
            so, ssz = struct.unpack_from("<II", b, p)
            p += 8
            e = b.index(b"\0", p)
            st[b[p:e].decode()] = m + so
            p += ((e - p) // 4 + 1) * 4
        self.strs, self.blob = st["#Strings"], st.get("#Blob", 0)
        t = st.get("#~") or st.get("#-")
        heaps = b[t + 6]
        valid, = struct.unpack_from("<Q", b, t + 8)
        rows = {}
        q = t + 24
        for i in range(64):
            if valid >> i & 1:
                rows[i], = struct.unpack_from("<I", b, q)
                q += 4
        if heaps & 0x40:
            q += 4
        ssz, gsz, bsz = (4 if heaps & 1 else 2), (4 if heaps & 2 else 2), (4 if heaps & 4 else 2)

        def cs(k):
            if isinstance(k, int):
                return k
            if k == 's': return ssz
            if k == 'g': return gsz
            if k == 'b': return bsz
            if isinstance(k, tuple):
                return 2 if rows.get(k[1], 0) < 65536 else 4
            bits, tabs = CODED[k]
            return 2 if max(rows.get(x, 0) for x in tabs) < (1 << (16 - bits)) else 4
        self.t = {}
        for tid in range(0x2D):
            if tid not in rows:
                self.t[tid] = []
                continue
            cols = SCHEMA[tid]
            sz = [cs(k) for k in cols]
            out = []
            for _ in range(rows[tid]):
                r = []
                for k, s in zip(cols, sz):
                    v = struct.unpack_from({1: "<B", 2: "<H", 4: "<I"}[s], b, q)[0]
                    q += s
                    if isinstance(k, str) and k in CODED:
                        bits, tabs = CODED[k]
                        tag = v & ((1 << bits) - 1)
                        v = (tabs[tag] if tag < len(tabs) else -1, v >> bits)
                    r.append(v)
                out.append(r)
            self.t[tid] = out

    def s(self, i):
        e = self.b.index(b"\0", self.strs + i)
        return self.b[self.strs + i:e].decode("utf-8", "replace")

    def blobat(self, i):
        p = self.blob + i
        x = self.b[p]
        if x & 0x80 == 0:
            return self.b[p + 1:p + 1 + x]
        if x & 0xC0 == 0x80:
            n = ((x & 0x3F) << 8) | self.b[p + 1]
            return self.b[p + 2:p + 2 + n]
        n = ((x & 0x1F) << 24) | (self.b[p + 1] << 16) | (self.b[p + 2] << 8) | self.b[p + 3]
        return self.b[p + 4:p + 4 + n]

    # --- names
    def typedef_name(self, idx):  # 1-based
        if not hasattr(self, "_nest"):
            self._nest = {r[0]: r[1] for r in self.t[0x29]}
        r = self.t[0x02][idx - 1]
        nm = self.s(r[1])
        ns = self.s(r[2])
        if idx in self._nest:
            return self.typedef_name(self._nest[idx]) + "/" + nm
        return (ns + "." if ns else "") + nm

    def typeref_name(self, idx):
        r = self.t[0x01][idx - 1]
        nm, ns = self.s(r[1]), self.s(r[2])
        if r[0][0] == 0x01:
            return self.typeref_name(r[0][1]) + "/" + nm
        return (ns + "." if ns else "") + nm

    def typeref_asm(self, idx):
        r = self.t[0x01][idx - 1]
        while r[0][0] == 0x01:
            r = self.t[0x01][r[0][1] - 1]
        if r[0][0] == 0x23 and 0 < r[0][1] <= len(self.t[0x23]):
            return self.s(self.t[0x23][r[0][1] - 1][6])
        return None

    def tok_name(self, tag_tab, idx):
        if tag_tab == 0x02:
            return self.typedef_name(idx)
        if tag_tab == 0x01:
            return self.typeref_name(idx)
        if tag_tab == 0x1B:
            return "spec:" + self.sigtype(self.blobat(self.t[0x1B][idx - 1][0]), [0])
        return "?"

    # --- signatures
    @staticmethod
    def cint(b, p):
        x = b[p[0]]
        if x & 0x80 == 0:
            p[0] += 1
            return x
        if x & 0xC0 == 0x80:
            v = ((x & 0x3F) << 8) | b[p[0] + 1]
            p[0] += 2
            return v
        v = ((x & 0x1F) << 24) | (b[p[0] + 1] << 16) | (b[p[0] + 2] << 8) | b[p[0] + 3]
        p[0] += 4
        return v

    def tdor(self, b, p):
        v = self.cint(b, p)
        return self.tok_name([0x02, 0x01, 0x1B][v & 3], v >> 2)

    def sigtype(self, b, p):
        et = b[p[0]]
        p[0] += 1
        if et in PRIM:
            return PRIM[et]
        if et in (0x1F, 0x20):
            self.tdor(b, p)
            return self.sigtype(b, p)
        if et == 0x45:
            return self.sigtype(b, p)
        if et == 0x0F:
            return self.sigtype(b, p) + "*"
        if et == 0x10:
            return self.sigtype(b, p) + "&"
        if et in (0x11, 0x12):
            return self.tdor(b, p)
        if et == 0x13:
            return "!" + str(self.cint(b, p))
        if et == 0x1E:
            return "!!" + str(self.cint(b, p))
        if et == 0x1D:
            return self.sigtype(b, p) + "[]"
        if et == 0x14:
            t = self.sigtype(b, p)
            rank = self.cint(b, p)
            for _ in range(self.cint(b, p)):
                self.cint(b, p)
            for _ in range(self.cint(b, p)):
                self.cint(b, p)
            return t + "[" + "," * (rank - 1) + "]"
        if et == 0x15:
            p[0] += 1
            t = self.tdor(b, p)
            n = self.cint(b, p)
            return t + "<" + ",".join(self.sigtype(b, p) for _ in range(n)) + ">"
        if et == 0x1B:
            return "fnptr(" + self.methsig(b, p) + ")"
        if et == 0x41:
            return "..."
        raise ValueError(f"et {et:#x}")

    def methsig(self, b, p):
        cc = b[p[0]]
        p[0] += 1
        g = self.cint(b, p) if cc & 0x10 else 0
        n = self.cint(b, p)
        ret = self.sigtype(b, p)
        args = []
        for _ in range(n):
            if p[0] < len(b) and b[p[0]] == 0x41:
                p[0] += 1
            args.append(self.sigtype(b, p))
        return f"{'static ' if not cc & 0x20 else ''}{ret}`{g}({','.join(args)})"

    def sig(self, blob):
        b = self.blobat(blob)
        p = [0]
        if b[0] == 0x06:
            p[0] = 1
            return "field " + self.sigtype(b, p)
        s = self.methsig(b, p)
        return s.replace("static ", "")  # static-ness: compare loosely


def build_game_index(md):
    types = {}
    ntd = len(md.t[0x02])
    for i in range(1, ntd + 1):
        r = md.t[0x02][i - 1]
        f0 = r[4]
        m0 = r[5]
        f1 = md.t[0x02][i][4] if i < ntd else len(md.t[0x04]) + 1
        m1 = md.t[0x02][i][5] if i < ntd else len(md.t[0x06]) + 1
        mem = set()
        names = set()
        for fi in range(f0, f1):
            fr = md.t[0x04][fi - 1]
            n = md.s(fr[1])
            names.add(n)
            try:
                mem.add((n, md.sig(fr[2])))
            except Exception:
                mem.add((n, "?"))
        for mi in range(m0, m1):
            mr = md.t[0x06][mi - 1]
            n = md.s(mr[3])
            names.add(n)
            try:
                mem.add((n, md.sig(mr[4])))
            except Exception:
                mem.add((n, "?"))
        ext = r[3]
        base = md.tok_name(*ext) if ext[1] else None
        types[md.typedef_name(i)] = {"members": mem, "names": names, "base": base}
    # Type forwarders (RimWorld 1.7 forwards e.g. System.Collections.Generic.PriorityQueue`2 to the .NET runtime): the type
    # resolves at run time, but its members live outside Assembly-CSharp and cannot be checked here.
    for r in md.t.get(0x27) or []:
        try:
            ns, n = md.s(r[3]), md.s(r[2])
        except Exception:
            continue
        types.setdefault((ns + "." + n) if ns else n, {"members": set(), "names": set(), "base": None, "forwarded": True})
    return types


def lookup(types, tname, member, sig):
    seen = 0
    t = tname.split("<")[0]
    while t in types and seen < 30:
        e = types[t]
        if (member, sig) in e["members"]:
            return "ok"
        b = e["base"]
        if not b:
            break
        t = b.replace("spec:", "").split("<")[0]
        seen += 1
    if t not in types and t not in ("System.Object",) and seen > 0:
        return "external-base"
    # name exists but sig differs?
    if tname.split("<")[0] in types and member in types[tname.split("<")[0]]["names"]:
        return "sig-mismatch"
    return "missing"


def check_dll(path, game):
    md = MD(path)
    refs = [(md.s(r[6]), f"{r[0]}.{r[1]}.{r[2]}.{r[3]}") for r in md.t[0x23]]
    out = {"refs": refs, "missing_types": [], "missing_members": []}
    acs = {i + 1 for i, r in enumerate(md.t[0x01]) if md.typeref_asm(i + 1) == "Assembly-CSharp"}
    for i in acs:
        n = md.typeref_name(i)
        if n not in game:
            out["missing_types"].append(n)
    for r in md.t[0x0A]:
        tab, idx = r[0]
        if tab != 0x01 or idx not in acs:
            continue
        tname = md.typeref_name(idx)
        if tname not in game or game[tname].get("forwarded"):
            continue
        name = md.s(r[1])
        try:
            sig = md.sig(r[2])
        except Exception as e:
            continue
        res = lookup(game, tname, name, sig)
        if res in ("missing", "sig-mismatch"):
            out["missing_members"].append(f"{tname}::{name} {sig} [{res}]")
    return out


# RimWorld 1.7 (Waylith) has no Unity: mods' UnityEngine.* references resolve to these replacement assemblies.
UNITY_SHIMS = ('UnityStubs.dll', 'Waylith.UnityCompat.dll')


def build_unity_index(game_dir):
    """Merged type index of 1.7's Unity replacement assemblies, or None (1.6 and older, or not readable)."""
    import os
    types = None
    for f in UNITY_SHIMS:
        p = os.path.join(game_dir or '', f)
        if not os.path.isfile(p):
            continue
        try:
            idx = build_game_index(MD(p))
        except Exception:
            continue
        types = types or {}
        for k, v in idx.items():
            types.setdefault(k, v)
    return types


def _unity_asm(name):
    return bool(name) and (name == 'UnityEngine' or name.startswith('UnityEngine.'))


def check_unity(md, unity):
    """A mod DLL's UnityEngine references vs 1.7's Unity replacement.
    rejected: mod types whose base class or interface is missing. Type.GetTypes() fails, and RimWorld drops the whole DLL
              ("ReflectionTypeLoadException getting types in assembly"), so its Defs lose their classes (AI Advisor, 2026-12-04:
              a MainButtonDef with no worker broke the whole UI through Declutter UI).
    missing_types / missing_members: used inside method bodies; that code throws when it runs."""
    out = {"rejected": [], "missing_types": [], "missing_members": []}
    urefs = {i + 1 for i in range(len(md.t[0x01])) if _unity_asm(md.typeref_asm(i + 1))}
    if not urefs:
        return out
    missing = {i for i in urefs if md.typeref_name(i) not in unity}
    for i in sorted(missing):
        out["missing_types"].append(md.typeref_name(i))
    for i, r in enumerate(md.t[0x02]):
        if r[3][0] == 0x01 and r[3][1] in missing:
            out["rejected"].append("%s : %s" % (md.typedef_name(i + 1), md.typeref_name(r[3][1])))
    for r in md.t[0x09]:
        if r[1][0] == 0x01 and r[1][1] in missing:
            out["rejected"].append("%s : %s" % (md.typedef_name(r[0]), md.typeref_name(r[1][1])))
    for r in md.t[0x0A]:
        tab, idx = r[0]
        if tab != 0x01 or idx not in urefs or idx in missing:
            continue
        tname = md.typeref_name(idx)
        if unity[tname].get("forwarded"):
            continue
        try:
            sig = md.sig(r[2])
        except Exception:
            continue
        if lookup(unity, tname, md.s(r[1]), sig) in ("missing", "sig-mismatch"):
            out["missing_members"].append("%s::%s %s" % (tname, md.s(r[1]), sig))
    return out


def asm_refs(md):
    """[(assembly name, 'a.b.c.d')] that a DLL references."""
    return [(md.s(r[6]), '%d.%d.%d.%d' % (r[0], r[1], r[2], r[3])) for r in md.t[0x23]]


def netcore_refs(md):
    """References that only exist on .NET 5+ ('System.Runtime 6.0.0.0'), or []."""
    return ['%s %s' % (n, v) for n, v in asm_refs(md) if n.lower() in NETCORE and int(v.split('.')[0]) >= 5]


def assembly_version(md):
    """(major, minor, build, revision) of the assembly itself (0Harmony.dll: which Harmony it is)."""
    try:
        return tuple(md.t[0x20][0][1:5])
    except Exception:
        return (0, 0, 0, 0)


def namespaces(md):
    return {md.s(r[2]) for r in md.t[0x02]}
