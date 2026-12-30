"""Audit J418 read-only and executable placements. Does not link or write kernel data."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json

from j418_budget import BB, boards, config, default_names, kp, reservations

PAGE = kp.ADRP_ALIGN
DONOR = "com.apple.driver.ApplePearlSEPDriver"
KEEP = BB | {"com.apple.driver.AppleStockholmControl"}


def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]


def scattered(first, limit, costs, phase):
    """Spread page-aligned reservations across the pool with deterministic rounding."""
    unused = (limit - first - sum(costs)) // PAGE
    if unused < 0 or not 0 <= phase <= len(costs):
        raise ValueError("Invalid reservation size or phase")
    pos = first
    result = []
    for index, cost in enumerate(costs, start=1):
        start = pos + ((unused * index + phase) // (len(costs) + 1)) * PAGE
        result.append((start, start + cost))
        pos += cost
    return result


def summarize(samples):
    successes = [case for case in samples if case is not None]
    largest = [v["largest_exec_remainder"] for v in successes]
    return {"cases": len(samples), "fits": len(successes),
            "exec_free_bytes": sorted(set(v["exec_free"] for v in successes)),
            "largest_free_block_bytes_min_max": [min(largest), max(largest)] if largest else []}


def check_ranges(ranges, blocked):
    previous = None
    for start, end, label in sorted(ranges):
        if start % PAGE or end % PAGE or start >= end:
            raise ValueError(f"Invalid alignment or size for {label}")
        if previous and start < previous[1]:
            raise ValueError(f"Overlap: {previous[2]} / {label}")
        for other in blocked:
            if overlaps((start, end), other):
                raise ValueError(f"Protected range: {label} / {other[2]}")
        previous = (start, end, label)


def audit(kernel, items, donors, reserved):
    if KEEP.intersection(donors):
        raise ValueError("Protected driver selected for reuse")
    positions, ro, rx = kp.plan_kext_placement(kernel, items, donors, reserved=reserved)
    if positions is None:
        return None
    protected = [(s.vmaddr, s.vmaddr + s.vmsize, bid) for bid, entry in kernel.entries.items()
                 if bid not in donors for s in entry.segments.values()
                 if s.name in ("__TEXT", "__TEXT_EXEC") and s.vmsize]
    prelink = kernel.segments_by_name["__PRELINK_INFO"]
    protected.append((prelink.vmaddr, prelink.vmaddr + PAGE, "prelink stub"))
    ranges = [(a, b, "reserved") for a, b in reserved]
    donor = kernel.entries[DONOR].segments["__TEXT_EXEC"]
    if any(a < donor.vmaddr or b > donor.vmaddr + donor.filesize for a, b in reserved):
        raise ValueError("Reservation outside candidate")
    usage = defaultdict(int)
    assignment = {}
    for item in items:
        assignment[item.name] = []
        for index, size in enumerate((item.text_alloc_size, item.exec_alloc_size)):
            start = positions[item.name][index]
            end = start + size
            pools = rx if index else ro + rx
            owners = [name for name, base, length in pools if base <= start and end <= base + length]
            if len(owners) != 1:
                raise ValueError(f"Not in one permitted pool: {item.name}")
            key = owners[0]
            if key == "__PRELINK_INFO_tail":
                seg = prelink
            else:
                bid, section = key.rsplit(".", 1)
                seg = kernel.entries[bid].segments[section]
            if (seg.fileoff != seg.vmaddr - kernel.base_va or start < seg.vmaddr or
                    end > seg.vmaddr + seg.filesize or end - kernel.base_va > len(kernel.buf)):
                raise ValueError(f"Outside file-backed data: {item.name}")
            ranges.append((start, end, item.name))
            usage[key] += size
            assignment[item.name].append(key)
    check_ranges(ranges, protected)
    free = []
    for name, base, length in rx:
        used = sum(b - a for a, b, _ in ranges if base <= a and b <= base + length)
        free.append(length - used)
    return {"sections_checked": 2 * len(items), "pool_usage_bytes": dict(usage),
            "assignment_ro_then_exec": assignment, "exec_free": sum(free),
            "largest_exec_remainder": max(free)}


def report():
    profile, ib, mb = config.get_release_builds()
    if (ib, mb) != ("24C101", "26C91"):
        raise ValueError("Unexpected builds")
    files = boards.resolve_paths(boards.get_board("j418"), config.get_scratch_dir(), profile)
    kdk = config.discover_kdk_root(mb)
    if mb not in str(kdk):
        raise ValueError("Require 26C91 KDK")
    kernel = kp.FilesetKernel.from_file(files["kernel"])
    before = hashlib.sha256(kernel.buf).hexdigest()
    items = [kp._prepare_kext(n, kdk, defaultdict(set)) for n in default_names()]
    reduced = [item for item in items if item.name != "smbfs"]
    donors = sorted(set(kp.KEXT_REPLACEMENTS.values())) + [DONOR]
    if audit(kernel, items, donors, []) is not None:
        raise ValueError("Unexpected baseline fit")
    if audit(kernel, reduced, donors[:-1], []) is not None:
        raise ValueError("Unexpected fit without extra pool")
    costs = [(v + PAGE - 1) // PAGE * PAGE for group in reservations().values() for v in group.values()]
    segment = kernel.entries[DONOR].segments["__TEXT_EXEC"]
    first = (segment.vmaddr + PAGE - 1) // PAGE * PAGE
    limit = (segment.vmaddr + segment.filesize) // PAGE * PAGE
    samples = []
    for start in range(first, limit - sum(costs) + 1, PAGE):
        pos = start
        reserved = []
        for size in costs:
            reserved.append((pos, pos + size))
            pos += size
        samples.append(audit(kernel, reduced, donors, reserved))
    if not samples or samples[0] is None:
        raise ValueError("Front reservation failed")
    dispersed = [audit(kernel, reduced, donors, scattered(first, limit, costs, phase))
                 for phase in range(len(costs) + 1)]
    if hashlib.sha256(kernel.buf).hexdigest() != before or kernel.patches or kernel._allocated_caves:
        raise ValueError("Planner unexpectedly changed the kernel")
    return {"builds": [ib, mb], "input_kernel_sha256": before, "readonly": True,
            "scope": "RO and executable placement only, modeled exclusions, no linking",
            "default_39_protected_fit": False, "without_pearl_38_fit": False,
            "reservations": len(costs), "reserved_bytes": sum(costs),
            "contiguous": summarize(samples), "dispersed": summarize(dispersed),
            "front_reservation": samples[0]}


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
