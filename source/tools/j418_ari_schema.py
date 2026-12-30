"""IDAPython: extract the wire layout of every ARI message class from libARI.

Each AriSdk::<Message>_SDK class has a constructor that passes the message id to
AriSdk::MsgBase::MsgBase, a pack() that calls AriMsg::pack(tag, pointer, size, flag) once per
field, and an unpack() that calls AriMsg::unpack(tag, buffer, size, ...). This script reads the
immediate arguments of those calls and writes <input file>.ari.json:

    {"ARI_IBINetAttachReq_V1": {"gmid": "0x...", "pack": [[tag, size, member offset], ...],
                                "unpack": [[tag, size], ...]}, ...}

A size of null means it is computed at run time (a variable-length field). The member offset is
where the class keeps the pointer to the field's value.

    idat -A -Stools/j418_ari_schema.py <libARI.dylib taken out of the shared cache>
"""
import json, re
import idautils, idc, ida_auto, ida_bytes, ida_funcs, ida_nalt, idaapi

ida_auto.auto_wait()


def immediate(word):
    """(register, value, keep mask) for MOVZ/MOVN/MOVK, else None."""
    op = word & 0x7F800000
    if op not in (0x52800000, 0x72800000, 0x12800000):
        return None
    shift = (word >> 21 & 3) * 16
    value = (word >> 5 & 0xFFFF) << shift
    if op == 0x72800000:                       # MOVK keeps the other bits
        return word & 31, value, ~(0xFFFF << shift)
    if op == 0x12800000:                       # MOVN
        value = ~value & (0xFFFFFFFFFFFFFFFF if word >> 31 else 0xFFFFFFFF)
    return word & 31, value, 0


def calls(function, wanted):
    """For each call in function whose target name contains wanted: (registers, member offset)."""
    registers, offset, found = {}, None, []
    for ea in idautils.FuncItems(function):
        mnem = idc.print_insn_mnem(ea)
        if mnem == "BL":
            target = next(iter(idautils.CodeRefsFrom(ea, 0)), None)
            name = idc.get_name(target) if target is not None else ""
            if wanted in (name or ""):
                found.append((dict(registers), offset))
            registers, offset = {}, None
            continue
        # IDA shows MOVZ+MOVK as one two-word item, so decode every word of the item.
        moves = [immediate(ida_bytes.get_dword(word)) for word in range(ea, ea + idc.get_item_size(ea), 4)]
        if all(moves):
            for register, value, keep in moves:
                registers[register] = (registers.get(register) or 0) & keep | value
            continue
        if mnem in ("LDR", "LDP") and idc.print_operand(ea, 0) == "X2":
            operand = 2 if mnem == "LDP" else 1
            if idc.get_operand_type(ea, operand) == idc.o_displ:
                offset = idc.get_operand_value(ea, operand)
            registers.pop(2, None); registers.pop(3, None)
        elif mnem not in ("CBZ", "CBNZ", "CMP", "CCMP", "MOV", "STR", "STRB", "ADD", "TBZ", "TBNZ") or \
                idc.print_operand(ea, 0) in ("X3", "W3"):
            # anything else that writes W3 makes the size a run-time value
            if idc.print_operand(ea, 0) in ("X3", "W3"):
                registers[3] = None
    return found


schema = {}
pattern = re.compile(r"__ZNK?6AriSdk\d+(ARI_\w+?)_SDK(C2Ev|4packEPP6AriMsg|6unpackEv)$")
for ea in idautils.Functions():
    match = pattern.match(idc.get_name(ea) or "")
    if not match:
        continue
    entry = schema.setdefault(match.group(1), {"gmid": None, "pack": [], "unpack": []})
    kind = match.group(2)
    if kind == "C2Ev":
        for registers, _ in calls(ea, "MsgBaseC"):
            if registers.get(1) is not None:
                entry["gmid"] = "0x%08x" % registers[1]
    elif kind.startswith("4pack"):
        entry["pack"] = [[registers.get(1), registers.get(3), offset] for registers, offset in calls(ea, "AriMsg4pack")]
    else:
        entry["unpack"] = [[registers.get(1), registers.get(3)] for registers, _ in calls(ea, "AriMsg6unpack")]

out = ida_nalt.get_input_file_path() + ".ari.json"
with open(out, "w") as handle:
    json.dump(schema, handle, indent=0, sort_keys=True)
missing = sum(1 for e in schema.values() if e["gmid"] is None)
print(out, len(schema), "messages,", missing, "without a message id")
if idaapi.cvar.batch:
    idc.qexit(0)
