"""IDAPython: write a digest of every function in the open database.

For each function the digest lists, in address order, the strings it references and the calls it
makes, with imports named through the chained-fixups table of the input file. Virtual tables are
recovered from run-time type information, so the methods of a class can be read in slot order.
The output is <input file>.digest.txt: lines "F <address> <size> <name>", indented "S"/"CF"
(strings), "K…" (through a constant pointer), "G" (imported data), "C" (direct call), "V"
(indirect call), and "T <class> <address> <slots…>" for virtual tables.

Meant for the libraries taken out of the iPadOS shared cache with tools/uncache_g9g12.sh, whose
pointers IDA leaves in their on-disk chained-fixup form.

    idat -A -Stools/j418_digest.py <extracted dylib>
"""
import struct, re, os
import idautils, idc, ida_funcs, ida_bytes, ida_auto, ida_loader, ida_nalt, idaapi
ida_auto.auto_wait()
src = ida_nalt.get_input_file_path()
raw = open(src, "rb").read()
base = idaapi.get_imagebase()

def load_commands():
    count = struct.unpack_from("<I", raw, 16)[0]
    pos = 32
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", raw, pos)
        yield cmd, pos, size
        pos += size

imports = []
for cmd, pos, size in load_commands():
    if cmd == 0x80000034:                       # LC_DYLD_CHAINED_FIXUPS
        off = struct.unpack_from("<I", raw, pos + 8)[0]
        _, _, imp, sym, count, form, _ = struct.unpack_from("<7I", raw, off)
        step = {1: 4, 2: 8, 3: 16}[form]
        for i in range(count):
            if form == 3:
                name = struct.unpack_from("<Q", raw, off + imp + i * 16)[0] >> 32
            else:
                name = struct.unpack_from("<I", raw, off + imp + i * step)[0] >> 9
            end = raw.index(b"\0", off + sym + name)
            imports.append(raw[off + sym + name:end].decode())

seg = lambda ea: idc.get_segm_name(ea) or ""
text_lo = min(s for s in idautils.Segments() if idc.get_segm_name(s) == "__text")
text_hi = idc.get_segm_end(text_lo)

def slot(ea):
    """What the pointer stored at ea refers to: ("import", name), ("addr", ea) or None."""
    fo = ida_loader.get_fileregion_offset(ea)
    if fo < 0 or fo + 8 > len(raw):
        return None
    value = struct.unpack_from("<Q", raw, fo)[0]
    if value == 0:
        return None
    auth, bind = value >> 63, value >> 62 & 1
    if bind:
        index = value & 0xFFFFFF
        return ("import", imports[index]) if index < len(imports) else None
    target = value & 0xFFFFFFFF if auth else value & 0x7FFFFFFFFFF
    if target < base:
        target += base
    return ("addr", target)

def cstr(ea):
    v = idc.get_strlit_contents(ea, -1, idc.STRTYPE_C)
    return v.decode("utf-8", "replace") if v else None

def describe(ea, depth=0):
    s = seg(ea)
    if s in ("__cstring", "__oslogstring"):
        v = cstr(ea)
        return None if v is None else "S " + repr(v[:160])
    if s == "__cfstring":
        t = slot(idc.get_item_head(ea) + 16)
        v = cstr(t[1]) if t and t[0] == "addr" else None
        return None if v is None else "CF " + repr(v[:160])
    if "got" in s or s == "__DATA_CONST_hidden":
        t = slot(ea)
        if t and t[0] == "import":
            return "G " + t[1]
        if t and depth == 0:
            return describe(t[1], 1)
        return None
    if s in ("__const", "__data") and depth == 0:
        t = slot(ea)
        if t and t[0] == "addr" and seg(t[1]) in ("__cfstring", "__cstring"):
            d = describe(t[1], 1)
            return ("K" + d) if d else None
    return None

stub_names = {}
def stub_name(ea):
    if ea not in stub_names:
        name = None
        for item in list(idautils.FuncItems(ea))[:4] or [ea, ea + 4, ea + 8]:
            for t in idautils.DataRefsFrom(item):
                got = slot(t)
                if got and got[0] == "import":
                    name = got[1]
        stub_names[ea] = name
    return stub_names[ea]

lines = []
for fea in idautils.Functions():
    if seg(fea) != "__text":
        continue
    f = ida_funcs.get_func(fea)
    items = []
    for ea in idautils.FuncItems(fea):
        mnem = idc.print_insn_mnem(ea)
        if mnem.startswith("BL") or mnem == "B":
            targets = list(idautils.CodeRefsFrom(ea, 0))
            if targets and not (mnem == "B" and ida_funcs.func_contains(f, targets[0])):
                t = targets[0]
                if seg(t) == "__auth_stubs" or seg(t) == "__stubs":
                    items.append("C " + (stub_name(t) or "stub_%x" % t))
                else:
                    name = idc.get_name(t) or ""
                    items.append("C " + (name if name and not name.startswith(("sub_", "loc_")) else "f_%x" % t))
            elif mnem.startswith("BLR"):
                items.append("V")
            continue
        for t in idautils.DataRefsFrom(ea):
            d = describe(t)
            if d and (not items or items[-1] != d):
                items.append(d)
    name = idc.get_name(fea) or ""
    lines.append("F %x %d %s" % (fea, f.end_ea - fea, "" if name.startswith("sub_") else name))
    last = None
    for it in items:
        if it == last and it[0] in "VC":
            continue
        lines.append(" " + it); last = it

# virtual tables: typeinfo name string <- typeinfo + 8 <- vtable + 8
name_pat = re.compile(r"N?\d{1,2}[A-Za-z_][A-Za-z0-9_]*")
names = {s.ea: str(s) for s in idautils.Strings() if len(str(s)) < 120 and name_pat.fullmatch(str(s))}
pointers = {}                                  # target -> [slot addresses]
for s in idautils.Segments():
    if idc.get_segm_name(s) not in ("__const", "__data", "__DATA_CONST_hidden"):
        continue
    ea, end = s, idc.get_segm_end(s)
    while ea + 8 <= end:
        t = slot(ea)
        if t and t[0] == "addr":
            pointers.setdefault(t[1], []).append(ea)
        ea += 8
nv = 0
for sea, cname in sorted(names.items()):
    for tref in pointers.get(sea, []):
        tinfo = tref - 8
        for vref in pointers.get(tinfo, []):
            slots = []
            ea = vref + 8
            while len(slots) < 250:
                t = slot(ea)
                if not t or t[0] != "addr" or not (text_lo <= t[1] < text_hi):
                    if t and t[0] == "import":
                        slots.append(None); ea += 8; continue
                    break
                slots.append(t[1]); ea += 8
            if sum(1 for x in slots if x) >= 2:
                nv += 1
                lines.append("T %s %x %s" % (cname, vref - 8, " ".join("%x" % t if t else "imp" for t in slots)))
out = src + ".digest.txt"
open(out, "w").write("\n".join(lines) + "\n")
print(out, len(lines), "lines", nv, "vtables", len(imports), "imports")
if idaapi.cvar.batch:
    idc.qexit(0)
