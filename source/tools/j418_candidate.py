"""Build the J418 cellular candidate kernel offline and check that both modem kexts survive.

Runs the complete kernel patch set on the stock 24C101 kernel, once as the default build and
once with MACOSONIPAD_CELLULAR=1. Writes raw filesets under the scratch directory only. Nothing
here wraps, sends or boots an image.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import plistlib
import struct
import sys

from j418_budget import BB, boards, config, default_names, kp
from j418_integrity import compare, region, snapshot, stock
from j418_linkcheck import check_link

from patcher import kernel_patches

FLAGS = ("MACOSONIPAD_KEXTPORT", "MACOSONIPAD_CELLULAR", "MACOSONIPAD_DEBUG_HOTRELOAD")
GPU_CORES = 8  # A12Z, as scripts/build-bootset.sh passes for this board


@contextmanager
def build_flags(cellular):
    saved = {name: os.environ.get(name) for name in FLAGS}
    os.environ.update({"MACOSONIPAD_KEXTPORT": "1", "MACOSONIPAD_CELLULAR": "1" if cellular else "0",
                       "MACOSONIPAD_DEBUG_HOTRELOAD": "0"})
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def build(out_dir, cellular):
    """Patch the stock kernel into its own directory. Returns the in-memory result and the path."""
    paths = boards.resolve_paths(boards.get_board("j418"), config.get_scratch_dir(), "macos27.3.1")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "kernelcache.raw"
    # The patcher narrates on stdout, which this tool reserves for its JSON report.
    with build_flags(cellular), redirect_stdout(sys.stderr):
        patched = kernel_patches.apply_all_kernel_patches(
            paths["kernel"], out, single_volume=False, gpu_core_count=GPU_CORES)
    return patched, out


def spans(kernel, bids):
    return [(seg.vmaddr, seg.vmaddr + seg.vmsize, f"{bid}.{name}")
            for bid in sorted(bids) if bid in kernel.entries
            for name, seg in kernel.entries[bid].segments.items()
            if name != "__LINKEDIT" and seg.vmsize]


def writes_into(patched, protected):
    """Every recorded patch and reserved cave that overlaps a protected segment."""
    hits = []
    for rec in patched.patches:
        for lo, hi, label in protected:
            if rec.va < hi and lo < rec.va + len(rec.after):
                hits.append({"patch": rec.name, "va": hex(rec.va), "segment": label})
    for a, b in patched._allocated_caves:
        for lo, hi, label in protected:
            if a < hi and lo < b:
                hits.append({"cave": [hex(a), hex(b)], "segment": label})
    return hits


def fixup_slots(kernel):
    """Yield (slot address, target address) for every chained pointer in a raw fileset."""
    buf, base = kernel.buf, kernel.base_va
    count = struct.unpack_from("<I", buf, 16)[0]
    p, table = 32, 0
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", buf, p)
        if cmd == kp.LC_DYLD_CHAINED_FIXUPS:
            table = struct.unpack_from("<I", buf, p + 8)[0]
        p += size
    if not table:
        raise ValueError("No chained fixups")
    starts = table + struct.unpack_from("<I", buf, table + 4)[0]
    for rel in struct.unpack_from(f"<{struct.unpack_from('<I', buf, starts)[0]}I", buf, starts + 4):
        if not rel:
            continue
        seg = starts + rel
        _, page_size, fmt, seg_off, _, pages = struct.unpack_from("<IHHQIH", buf, seg)
        if fmt != 8:
            raise ValueError("Unexpected pointer format")
        for index in range(pages):
            first = struct.unpack_from("<H", buf, seg + 22 + index * 2)[0]
            if first == 0xFFFF:
                continue
            cur = seg_off + index * page_size + first
            while True:
                raw = struct.unpack_from("<Q", buf, cur)[0]
                yield base + cur, base + (raw & 0x3FFFFFFF)
                step = (raw >> 51) & 0xFFF
                if not step:
                    break
                cur += step * 4


def references_into(kernel, sources, removed):
    """Pointers and direct branches from `sources` kexts that land in `removed` kexts.

    Run on the stock kernel: the candidate keeps the source kexts byte-identical, so a hit means
    a preserved kext would call or read memory that the link stage hands to another kext.
    Address-forming instruction pairs are not decoded.
    """
    gone = spans(kernel, removed)
    own = spans(kernel, sources)
    hits = []
    slots = 0
    for slot, target in fixup_slots(kernel):
        if not any(lo <= slot < hi for lo, hi, _ in own):
            continue
        slots += 1
        hits.extend({"pointer": hex(slot), "target": label} for lo, hi, label in gone if lo <= target < hi)
    branches = 0
    for bid in sorted(sources):
        seg = kernel.entries[bid].segments["__TEXT_EXEC"]
        words = struct.unpack_from(f"<{seg.filesize // 4}I", kernel.buf, seg.fileoff)
        for index, word in enumerate(words):
            if word & 0x7C000000 != 0x14000000:
                continue
            offset = word & 0x03FFFFFF
            target = seg.vmaddr + index * 4 + ((offset - (1 << 26) if offset >> 25 else offset) << 2)
            if seg.vmaddr <= target < seg.vmaddr + seg.vmsize:
                continue
            branches += 1
            hits.extend({"branch": hex(seg.vmaddr + index * 4), "target": label}
                        for lo, hi, label in gone if lo <= target < hi)
    return {"pointers_checked": slots, "external_branches_checked": branches, "into_removed_kexts": hits}


def displaced(original, written):
    """Stock kexts whose code is gone: dropped outright, or replaced under the same bundle ID."""
    def place(kernel, bid):
        return {name: (seg.vmaddr, seg.vmsize) for name, seg in kernel.entries[bid].segments.items()
                if name in ("__TEXT", "__TEXT_EXEC")}
    return sorted(bid for bid in original.entries
                  if bid not in written.entries or place(original, bid) != place(written, bid))


def prelink_ids(kernel):
    xml = bytes(region(kernel, kernel.segments_by_name["__PRELINK_INFO"])).rstrip(b"\0")
    return [item.get("CFBundleIdentifier") for item in plistlib.loads(xml)["_PrelinkInfoDictionary"]]


def examine(original, patched, path, cellular):
    """Reparse the written file. The in-memory object is used for its patch records only."""
    written = kp.FilesetKernel.from_file(path)
    if hashlib.sha256(written.buf).digest() != hashlib.sha256(patched.buf).digest():
        raise ValueError("Written kernel differs from the patched buffer")
    names = default_names()
    if cellular:
        names.remove("smbfs")
    report = check_link(original, written, names)
    donor = kernel_patches._CELLULAR_CAVE_DONOR_BID if cellular else kernel_patches._DEFAULT_CAVE_DONOR_BID
    donor_seg = original.entries[donor].segments["__TEXT_EXEC"]
    caves = sorted((a, b) for a, b in patched._allocated_caves
                   if donor_seg.vmaddr <= a and b <= donor_seg.vmaddr + donor_seg.vmsize)
    ids = prelink_ids(written)
    report.update({
        "patch_records": len(patched.patches),
        "writes_into_modem_kexts": writes_into(patched, spans(original, BB)),
        "cave_donor": donor,
        "cave_donor_still_registered": donor in written.entries or donor in ids,
        "donor_caves": [[hex(a - donor_seg.vmaddr), hex(b - donor_seg.vmaddr)] for a, b in caves],
        "donor_cave_bytes": sum(b - a for a, b in caves),
        "modem_kexts_in_fileset": sorted(BB.intersection(written.entries)),
        "modem_prelink_records": {bid: ids.count(bid) for bid in sorted(BB)},
        "removed_kexts": displaced(original, written),
    })
    if cellular:
        report["modem_references"] = references_into(original, BB, report["removed_kexts"])
    return report


def accept(report):
    """The cellular candidate passes only if nothing but the moved link-table offsets changed."""
    problems = []
    if report["unresolved"]:
        problems.append("modem kext content or registration changed")
    if set(report["relocations"]) != BB:
        problems.append("expected exactly the link-table move in both modem kexts")
    if report["writes_into_modem_kexts"]:
        problems.append("a patch or cave overlaps a modem kext")
    if report["cave_donor_still_registered"]:
        problems.append("cave donor is still registered")
    if report["modem_kexts_in_fileset"] != sorted(BB) or set(report["modem_prelink_records"].values()) != {1}:
        problems.append("modem kext registration is incomplete")
    if any(report["missing_direct_dependencies"].get(bid) for bid in BB):
        problems.append("a direct dependency of a modem kext is missing")
    if report["modem_references"]["into_removed_kexts"]:
        problems.append("a modem kext refers to a kext that was removed")
    if not report["modem_references"]["pointers_checked"]:
        problems.append("no modem kext pointers were examined")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None, help="Output directory (default: <scratch>/o6)")
    parser.add_argument("--skip-default", action="store_true", help="Build the cellular variant only")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Do not disable the project verifier's assertions")
    out = args.out or config.get_scratch_dir() / "o6"
    original = stock()
    result = {"scope": "Kernel patch stage only. No IMG4 wrapping, device access or boot.",
              "stock_sha256": hashlib.sha256(original.buf).hexdigest()}
    for label, cellular in (("default", False), ("cellular", True)):
        if label == "default" and args.skip_default:
            continue
        patched, path = build(out / label, cellular)
        result[label] = examine(original, patched, path, cellular)
        result[label]["path"] = str(path)
    problems = accept(result["cellular"])
    result["cellular_problems"] = problems
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
