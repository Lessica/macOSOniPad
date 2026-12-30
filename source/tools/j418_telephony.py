"""Compare two offline arm64e CommCenter stacks on read-only OS and SystemOS mounts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import plistlib
import re
import subprocess

SUPPORT = "System/Library/Frameworks/CoreTelephony.framework/Support"
COMMANDS = {"LC_LOAD_DYLIB": "strong", "LC_LOAD_WEAK_DYLIB": "weak"}


def run(*args):
    return subprocess.check_output(args, text=True, errors="replace")


def normalized(path):
    # A candidate name match, not proof of ABI compatibility.
    return re.sub(r"(\.framework)/Versions/[^/]+/", r"\1/", path)


def loads(output):
    result = {kind: [] for kind in COMMANDS.values()}
    kind = None
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == "cmd":
            kind = COMMANDS.get(fields[1])
        if kind and fields[:1] == ["name"]:
            result[kind].append(line.strip()[5:].split(" (offset ", 1)[0])
    if not result["strong"]:
        raise ValueError("Cannot parse CommCenter load commands")
    return result


def cache_names(output):
    names = set()
    for line in output.splitlines():
        match = re.match(r"^\s*\d+:\s+\([^)]+\)\s+(/.*)$", line)
        if match:
            names.add(normalized(match[1]))
    if "/usr/lib/libSystem.B.dylib" not in names:
        raise ValueError("Unexpected dyld cache inventory format")
    return names


def has_file(root, path):
    # Never use host files accidentally through absolute symlinks in a mount.
    source = (root / path.lstrip("/")).resolve()
    return source.is_relative_to(root) and source.is_file()


def launch(root):
    records = {}
    for kind in ("LaunchAgents", "LaunchDaemons"):
        for path in sorted((root / "System/Library" / kind).glob("com.apple.*.plist")):
            if not re.search(r"CommCenter|abm-helper|WirelessRadioManager|carrierutilitiesd", path.name):
                continue
            item = plistlib.loads(path.read_bytes())
            entry = {k: item[k] for k in ("Label", "Program", "ProgramArguments", "UserName",
                     "_LimitLoadFromDeviceTree", "_LimitLoadToDeviceTree") if k in item}
            entry["services"] = sorted(item.get("MachServices", {}))
            records[f"{kind}/{path.name}"] = entry
    return records


def inspect(root, target, build, cache_dir):
    os_root = (root / f"{target}_{build}").resolve()
    sys_root = (root / f"{target}_{build}_sysos").resolve()
    version = plistlib.loads((os_root / "System/Library/CoreServices/SystemVersion.plist").read_bytes())
    if version["ProductBuildVersion"] != build:
        raise ValueError(f"Expected {build} OS")
    cache = sys_root / "System/Library" / cache_dir / "dyld_shared_cache_arm64e"
    names = cache_names(run("ipsw", "dyld", "info", "--dylibs", str(cache)))
    binary = os_root / SUPPORT / "CommCenter"
    libs = loads(run("otool", "-arch", "arm64e", "-l", str(binary)))
    def missing(paths):
        return sorted(p for p in paths if normalized(p) not in names and
                      not any(has_file(r, p) for r in (os_root, sys_root)))
    report = {"build": build, "launch": launch(os_root),
              "direct_count": {key: len(paths) for key, paths in libs.items()},
              "unresolved_on_self": missing(libs["strong"])}
    return report, libs, missing, cache, names


def candidates(cache):
    """Observe names and load commands separately. A string alone is not a load."""
    result = {}
    for image in ("AppleBasebandManager", "libCommCenterCommandDrivers.dylib",
                  "libBasebandManagerICE.dylib", "libCommCenterKCommandDrivers.dylib"):
        cmd = ["ipsw", "dyld", "macho", str(cache), image]
        deps = re.findall(r"LC_LOAD_DYLIB\s+(/\S+)", run(*cmd, "--loads"))
        if not deps:
            raise ValueError(f"No load commands for {image}")
        names = re.findall(r'"(/[^"]*/lib(?:BasebandManager|CommCenterKCommandDrivers)\w*\.dylib)"',
                           run(*cmd, "--strings"))
        result[image] = {"path_strings": sorted(set(names)), "strong": sorted(set(deps))}
    return result


def unmatched_graph(cache, missing, roots):
    """Stop at macOS path matches. This is a packaging comparison, not an ABI test."""
    graph = {}
    todo = set(missing(roots))
    while todo:
        image = min(todo)
        todo.remove(image)
        raw = run("ipsw", "dyld", "macho", str(cache), image, "--loads")
        if "LC_ID_DYLIB" not in raw:
            raise ValueError(f"Missing cached image: {image}")
        deps = re.findall(r"LC_LOAD_DYLIB\s+(/\S+)", raw)
        graph[image] = missing(deps)
        todo.update(path for path in graph[image] if path not in graph)
    return graph


def reachable(graph, roots):
    seen = set()
    todo = list(roots)
    while todo:
        path = todo.pop()
        if path not in seen:
            seen.add(path)
            todo.extend(graph[path])
    return seen


def compare(root):
    ipad, ilibs, _, cache, _ = inspect(root, "ipad", "24C101", "Caches/com.apple.dyld")
    mac, _, missing, _, mac_names = inspect(root, "mac", "26C91", "dyld")
    if ipad["unresolved_on_self"] or mac["unresolved_on_self"]:
        raise ValueError("Native dependency control failed. Check paired OS and SystemOS mounts")
    direct = missing(ilibs["strong"])
    selected = candidates(cache)
    optional = [p for item in selected.values() for p in item["path_strings"]
                if p.endswith(("ManagerICE.dylib", "KCommandDrivers.dylib"))]
    graph = unmatched_graph(cache, missing, direct + optional)
    base = reachable(graph, direct)
    basenames = {Path(path).name for path in graph}
    other_paths = sorted(name for name in mac_names if Path(name).name in basenames)
    markers = {}
    for image, terms in {
        "ApplePDPHelper": ["AppleConvergedIPCPDPManager", "AppleCellularDataPlane", "pdp_ip%u"],
        "libTelephonyBasebandDynamic.dylib": ["AppleBaseband", "AppleConvergedIPCICEBBControl"],
        "libIOACIPCBB.dylib": ["AppleCellularDataPlaneNotification"],
    }.items():
        strings = run("ipsw", "dyld", "macho", str(cache), image, "--strings")
        markers[image] = [term for term in terms if f'"{term}"' in strings]
    return {"ipad": ipad, "mac": mac, "ipad_strong_unmatched_on_mac": direct,
            "ipad_selected_images": selected, "hypothetical_ice_roots": optional,
            "unmatched_indirect": sorted(base - set(direct)),
            "extra_if_ice_and_k": sorted(set(graph) - base),
            "mac_other_paths_normalized": other_paths, "ipad_markers": markers,
            "unmatched_graph": graph}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Parent of ipad_24C101, mac_26C91 and their _sysos mounts")
    print(json.dumps(compare(parser.parse_args().root), indent=2, sort_keys=True))
