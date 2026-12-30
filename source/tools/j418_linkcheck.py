"""Offline, memory-only comparison of the stock and J418 KDK driver link stages."""
from __future__ import annotations

import hashlib
import json
import plistlib
import struct
from pathlib import Path

from j418_budget import BB, config, default_names, kp, reservations
from j418_integrity import compare, region, snapshot, stock
from j418_layout import DONOR, KEEP, PAGE, scattered


def verify_move(original, linked, bid):
    """Independently account for the five 24C101 fields referencing the moved link data."""
    old, new = (kernel.entries[bid] for kernel in (original, linked))
    old_table, new_table = (kernel.segments_by_name["__LINKEDIT"] for kernel in (original, linked))
    delta = new_table.fileoff - old_table.fileoff
    if delta <= 0 or delta != new_table.vmaddr - old_table.vmaddr:
        raise ValueError("Unexpected outer link table movement")
    before, after = old.segments["__LINKEDIT"], new.segments["__LINKEDIT"]
    if (before.fileoff + delta != after.fileoff or before.vmaddr + delta != after.vmaddr
            or before.filesize != after.filesize or before.vmsize != after.vmsize
            or region(original, before) != region(linked, after)):
        raise ValueError(f"{bid}: link payload mismatch")
    for inner, outer in ((before, old_table), (after, new_table)):
        if (inner.fileoff < outer.fileoff or inner.fileoff + inner.filesize > outer.fileoff + outer.filesize
                or inner.fileoff - outer.fileoff != inner.vmaddr - outer.vmaddr):
            raise ValueError("Driver link table outside enclosing segment")

    old_text, new_text = old.segments["__TEXT"], new.segments["__TEXT"]
    if old_text != new_text or old_text.fileoff != old.fileoff or old.fileoff != new.fileoff:
        raise ValueError("Driver text layout changed")
    expected = bytearray(region(original, old_text))
    actual = region(linked, new_text)
    count, size = struct.unpack_from("<II", expected, 16)
    p = 32
    fields = []
    for _ in range(count):
        cmd, length = struct.unpack_from("<II", expected, p)
        if length < 8 or p + length > 32 + size:
            raise ValueError("Malformed original command")
        if cmd == kp.LC_SEGMENT_64 and expected[p+8:p+24].rstrip(b"\0") == b"__LINKEDIT":
            fields.extend([(p+24, "<Q", before.vmaddr), (p+40, "<Q", before.fileoff)])
        elif cmd == kp.LC_SYMTAB:
            fields.extend([(p+8, "<I", None), (p+16, "<I", None)])
        elif cmd == kp.LC_FUNCTION_STARTS:
            fields.append((p+8, "<I", None))
        p += length
    if p != 32 + size or len(fields) != 5:
        raise ValueError("Unexpected 24C101 header layout")
    changed = sum(a != b for a, b in zip(expected, actual))
    for offset, fmt, required in fields:
        value = struct.unpack_from(fmt, expected, offset)[0]
        if required is not None and value != required:
            raise ValueError("Inconsistent stock segment")
        if required is None and not before.fileoff <= value < before.fileoff + before.filesize:
            raise ValueError("Offset outside original link table")
        struct.pack_into(fmt, expected, offset, value + delta)
    if expected != actual:
        raise ValueError(f"{bid}: unexpected text difference")
    return {"changed_bytes": changed, "relocated_fields": len(fields), "link_payload_unchanged": True}


def check_link(original, linked, names):
    result = kp.verify_kextport(linked, names)
    if not linked.verify_corecrypto_fips():
        raise ValueError("Existing integrity check failed")
    result["raw_differences"] = compare(snapshot(original), snapshot(linked))
    result["relocations"] = {}
    result["unresolved"] = {}
    for bid, changed in result["raw_differences"].items():
        if changed == ["__TEXT"]:
            result["relocations"][bid] = verify_move(original, linked, bid)
        else:
            result["unresolved"][bid] = changed
    xml = bytes(region(linked, linked.segments_by_name["__PRELINK_INFO"])).rstrip(b"\0")
    metadata = plistlib.loads(xml)["_PrelinkInfoDictionary"]
    present = {x.get("CFBundleIdentifier") for x in metadata}
    result["missing_direct_dependencies"] = {
        x["CFBundleIdentifier"]: sorted(set(x["OSBundleLibraries"]) - present)
        for x in metadata if x.get("CFBundleIdentifier") in BB
    }
    result["ported_count"] = len(names)
    result["sha256"] = hashlib.sha256(linked.buf).hexdigest()
    return result


def run_case(original, kdk, symmap, mode):
    kernel = stock()
    names = default_names()
    protected = frozenset()
    if mode != "default":
        names.remove("smbfs")
        protected = frozenset(KEEP)
        donor = kernel.entries[DONOR].segments["__TEXT_EXEC"]
        first = (donor.vmaddr + PAGE-1) // PAGE * PAGE
        limit = (donor.vmaddr + donor.filesize) // PAGE * PAGE
        costs = [(size + PAGE-1) // PAGE * PAGE for group in reservations().values() for size in group.values()]
        if mode == "contiguous":
            holds = [(first, first + sum(costs))]
        elif mode == "scattered":
            holds = scattered(first, limit, costs, 0)
        else:
            raise ValueError(mode)
        kernel._allocated_caves.extend(holds)
    linked = kp.port_kexts(kernel, names, symmap_path=symmap, kdk_root=kdk,
                           preserve_bids=protected, verbose=False)
    # Reparse serialized bytes, without trusting the linker's in-memory object graph.
    parsed = kp.FilesetKernel(bytes(kernel.buf))
    report = check_link(original, parsed, names)
    report["reclaimed"] = linked["reclaimed"]
    if protected:
        for a, b in holds:
            if original.read_bytes(a, b-a) != parsed.read_bytes(a, b-a):
                raise ValueError("Reserved area changed")
        if (protected.intersection(linked["reclaimed"]) or not protected.issubset(parsed.entries)
                or report["unresolved"] or any(report["missing_direct_dependencies"].values())):
            raise ValueError("Preservation check failed")
        report["reserved_unchanged_bytes"] = sum(b-a for a,b in holds)
    return report


def main():
    if not __debug__:
        raise RuntimeError("Do not disable the project verifier's assertions")
    ref = stock()
    kdk = config.discover_kdk_root("26C91")
    symmap = config.resolve_symmap_path(ref.source_path)
    if "26C91" not in str(kdk) or not symmap.is_file() or "24C101" not in symmap.name:
        raise ValueError("Require matching 26C91 KDK and cached 24C101 symbols")
    report = {"scope": "KDK link stage only. No full kernel build, device access or boot output.",
              "symbols": len(json.loads(symmap.read_text())["symbols"])}
    for case in ("default", "contiguous", "scattered"):
        report[case] = run_case(ref, kdk, symmap, case)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
