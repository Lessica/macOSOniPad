"""Read-only size bounds for the project's default J418 driver set. Does not write a kernel."""
from __future__ import annotations

import ast
from collections import defaultdict
import json
from pathlib import Path
import plistlib
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from patcher import boards, config, kextport as kp

BB = {"com.apple.driver.AppleBasebandI19", "com.apple.driver.AppleConvergedIPCBBControl"}


def default_names():
    tree = ast.parse((ROOT / "patcher/kernel_patches.py").read_text())
    values = [n.value.body for n in ast.walk(tree) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Name) and t.id == "kp_names" for t in n.targets)
              and isinstance(n.value, ast.IfExp)]
    if len(values) != 1:
        raise ValueError("Review default kext selection in kernel_patches.py")
    return ast.literal_eval(values[0])


def capacity(segment):
    align = kp.ADRP_ALIGN
    first = (segment.vmaddr + align - 1) // align
    end = (segment.vmaddr + segment.vmsize) // align
    return max(0, end - first) * align


def reservations():
    """Static, deliberately pessimistic accounting for the known non-debug BB users."""
    source = ast.parse((ROOT / "patcher/kernel_patches.py").read_text())
    functions = {n.name: n for n in source.body if isinstance(n, ast.FunctionDef)}
    audit = "patch_audit_and_csrctl_cave"
    groups = {
        "fixed": [("patch_vfs_firmlinks", "volfs_budget"),
                  ("patch_amfi_xml_entitlements_cave", "xml_budget"),
                  ("patch_nullfs_and_nvram_boot_args", "cave_budget"),
                  (audit, "ext_budget"), (audit, "el0_fast_budget"),
                  (audit, "dbt_budget"), (audit, "fhm_budget")],
        "fallback": [("patch_rosetta", "code_budget"), (audit, "sdev_code_budget"),
                     ("patch_sysv_shm", "code_budget")],
    }
    result = {}
    for group, items in groups.items():
        sizes = {}
        for fn, variable in items:
            matches = [n.value for n in ast.walk(functions[fn]) if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == variable for t in n.targets)]
            if len(matches) != 1:
                raise ValueError(f"Review reservation {fn}.{variable}")
            sizes[f"{fn}.{variable}"] = ast.literal_eval(matches[0])
        result[group] = sizes
    return result


def reserved_scenarios(demand, pools, groups):
    """Charge each item separately, as one contiguous deduction from the last candidate."""
    block = kp.ADRP_ALIGN
    donor = "com.apple.driver.ApplePearlSEPDriver"
    cases = {}
    for label, kinds in (("fixed", ("fixed",)), ("fixed_and_fallback", ("fixed", "fallback"))):
        sizes = [size for kind in kinds for size in groups[kind].values()]
        cost = sum((size + block - 1) // block * block for size in sizes)
        ro, rx = pools[donor]
        if cost > rx:
            raise ValueError("Reservation exceeds candidate pool")
        adjusted = {**pools, donor: [ro, rx - cost]}
        cases[label] = {"raw": sum(sizes), "charged": cost, "simulation": simulate(demand, adjusted)}
    return cases


def dependencies(kernel, candidate_ids):
    segment = next(s for s in kernel.segments if s.name == "__PRELINK_INFO")
    data = bytes(kernel.buf[segment.fileoff:segment.fileoff + segment.filesize]).rstrip(b"\0")
    entries = plistlib.loads(data)["_PrelinkInfoDictionary"]
    graph = {item["CFBundleIdentifier"]: sorted(item.get("OSBundleLibraries", {}))
             for item in entries if "CFBundleIdentifier" in item}
    report = {}
    for driver in sorted(BB):
        pending = list(graph[driver])
        visited = set()
        while pending:
            node = pending.pop()
            if node not in visited:
                visited.add(node)
                pending.extend(graph.get(node, []))
        report[driver] = {"direct": graph[driver], "reachable": sorted(visited),
                          "without_metadata": sorted(visited - graph.keys()),
                          "candidate_conflicts": sorted(visited.intersection(candidate_ids))}
    return report


def simulate(demand, pool):
    # Current first-fit decreasing order, without any extra cave exclusions.
    ro, rx = ([pair[i] for pair in pool.values()] for i in range(2))
    for section in (1, 0):
        bins = rx if section else ro + rx
        for name in sorted(demand, key=lambda n: -demand[n][section]):
            size = demand[name][section]
            for index, remaining in enumerate(bins):
                if remaining >= size:
                    bins[index] -= size
                    break
            else:
                return {"fits": False, "first_unplaced": name, "section": section}
    return {"fits": True, "exec_free_before_text_spill": rx, "exec_free_final": bins[len(ro):]}


def bounds(demand, pool):
    ro, rx = (sum(pair[i] for pair in pool.values()) for i in range(2))
    text, code = (sum(pair[i] for pair in demand.values()) for i in range(2))
    # __TEXT can spill into unused executable space. Executable sections cannot use RO.
    return {"capacity": [ro, rx], "demand": [text, code], "simulation": simulate(demand, pool),
            "shortfall_lower_bound": max(0, code - rx, text + code - ro - rx),
            "largest_exec_pool": max(pair[1] for pair in pool.values()),
            "largest_exec_request": max(pair[1] for pair in demand.values())}


def report():
    profile, ib, mb = config.get_release_builds(repo=ROOT)
    if (ib, mb) != ("24C101", "26C91"):
        raise ValueError("Only the 24C101 / 26C91 baseline is supported")
    paths = boards.resolve_paths(boards.get_board("j418"), config.get_scratch_dir(ROOT), profile)
    kernel = kp.FilesetKernel.from_file(paths["kernel"])
    kdk = config.discover_kdk_root(mb, ROOT)
    if mb not in str(kdk):
        raise ValueError("Require a matching KDK, no same-train fallback")
    demand = {}
    for name in default_names():
        item = kp._prepare_kext(name, kdk, defaultdict(set))
        demand[name] = [item.text_alloc_size, item.exec_alloc_size]
    prelink = next(s for s in kernel.segments if s.name == "__PRELINK_INFO")
    pools = {"prelink_less_stub": [0, prelink.vmsize - kp.ADRP_ALIGN]}
    replacements = sorted(kp.KEXT_REPLACEMENTS[n] for n in demand if n in kp.KEXT_REPLACEMENTS)
    for bid in [*replacements, *kp.EXTRA_RECLAIM_BIDS]:
        entry = kernel.entries.get(bid)
        if entry:
            pools[bid] = [capacity(entry.segments[s]) if s in entry.segments else 0
                          for s in ("__TEXT", "__TEXT_EXEC")]
    if not BB.issubset(pools):
        raise ValueError("Missing baseline baseband entries")
    protected = {k: v for k, v in pools.items() if k not in BB}
    variants = {}
    for omit in (("smbfs",), ("HFS",), ("udf", "cd9660", "webdav_fs", "PPPoE", "msdosfs")):
        subset = {k: v for k, v in demand.items() if k not in omit}
        variants[",".join(omit)] = bounds(subset, protected)
    without_smb = {k: v for k, v in demand.items() if k != "smbfs"}
    reduced_pool = {k: v for k, v in protected.items() if k != "com.apple.driver.AppleStockholmControl"}
    def metadata(name):
        path = kp._resolve_kext_dir(name, kdk) / "Contents/Info.plist"
        return plistlib.loads(path.read_bytes())

    smb_id = metadata("smbfs")["CFBundleIdentifier"]
    users = [name for name in without_smb if smb_id in metadata(name).get("OSBundleLibraries", {})]
    groups = reservations()
    return {"builds": [ib, mb], "units": "bytes [RO, executable], before exclusions unless indicated",
            "baseband_declared_dependencies": dependencies(kernel, set(reduced_pool) - {"prelink_less_stub"}),
            "known_non_debug_reservations": groups,
            "no_smbfs_preserve_stockholm_after_reservations": reserved_scenarios(without_smb, reduced_pool, groups),
            "size_only_without": variants,
            "smbfs_dependents_in_pack": users,
            "no_smbfs_preserve_stockholm": bounds(without_smb, reduced_pool),
            "requests": demand, "pools": pools, "all_candidates": bounds(demand, pools),
            "preserve_baseband": bounds(demand, protected)}


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
