"""Read-only J418 input inventory. No downloads, device probes or config shell execution."""
from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from patcher import boards, config

SUPPORT = Path("System/Library/Frameworks/CoreTelephony.framework/Support")
LIBS = ("CommCenterBase", "CommCenterCommandDrivers", "CommCenterKCommandDrivers",
        "CommCenterMCommandDrivers", "BasebandManager", "BasebandManagerICE",
        "BasebandCommandDrivers", "BasebandCommandDriversARI", "BasebandCommandDriversMIPC",
        "TelephonyBasebandDynamic", "TelephonyIOKitDynamic", "ICEClient", "ARI", "ARIServer")


def library(name, suffix):
    folder = SUPPORT if name.startswith("CommCenter") else Path("usr/lib")
    return folder / f"lib{name}.{suffix}"


def dependencies(path):
    # LC_ID_DYLIB is the library's own name, not an edge. Report strong loads only.
    result = subprocess.run(["/usr/bin/otool", "-arch", "arm64e", "-l", str(path)],
                            check=True, text=True, stdout=subprocess.PIPE)
    command = None
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == "cmd":
            command = fields[1]
        if command == "LC_LOAD_DYLIB" and fields[:1] == ["name"]:
            yield Path(fields[1]).name


def host_runtime():
    import ctypes
    import platform

    contains = ctypes.CDLL(None)._dyld_shared_cache_contains_path
    contains.argtypes = [ctypes.c_char_p]
    contains.restype = ctypes.c_bool
    build = subprocess.check_output(["sw_vers", "-buildVersion"], text=True).strip()
    print("Host only", build, platform.machine(), "exact install paths")
    for name in LIBS:
        path = Path("/") / library(name, "dylib")
        print(name, "cache" if contains(os.fsencode(path)) else "-",
              "file" if path.is_file() else "-")


def compare(xcode, symbols):
    roots = {}
    for target in ("MacOSX", "iPhoneOS"):
        path = (xcode / "Contents/Developer/Platforms" / f"{target}.platform"
                / "Developer/SDKs" / f"{target}.sdk")
        with (path / "System/Library/CoreServices/SystemVersion.plist").open("rb") as f:
            print(target, "SDK", plistlib.load(f)["ProductBuildVersion"])
        roots[target] = path
    print("SDK stubs only (not runtime availability): MacOSX iPhoneOS")
    for name in LIBS:
        print(name, *("yes" if (root / library(name, "tbd")).is_file() else "-"
                      for root in roots.values()))
    if symbols:
        if not (symbols / SUPPORT).is_dir():
            raise SystemExit("Expected a DeviceSupport Symbols root containing CoreTelephony Support")
        print("Selected arm64e LC_LOAD_DYLIB edges from supplied Symbols (not SDKs)")
        for name in LIBS:
            path = symbols / library(name, "dylib")
            if not path.is_file():
                print(name, "not in snapshot")
                continue
            edges = sorted(x for x in dependencies(path)
                           if re.search("Baseband|libARI|libICEClient|libTelephony|libCommCenter|libQMI|Mipc|MIPC", x))
            if edges:
                print(name, "->", ", ".join(edges))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--host", action="store_true", help="check local macOS dyld cache and files")
    parser.add_argument("--xcode", type=Path, help="Xcode.app with both SDKs")
    parser.add_argument("--symbols", type=Path, help="optional arm64e DeviceSupport Symbols root")
    args = parser.parse_args()
    if args.symbols and not args.xcode:
        parser.error("--symbols requires --xcode")
    if args.scratch:
        os.environ["SCRATCH_DIR"] = str(args.scratch.resolve())
    scratch = config.get_scratch_dir(ROOT)
    profile, ib, mb = config.get_release_builds(repo=ROOT)
    spec = boards.get_board("j418")
    release = boards.get_family_release(spec, profile)
    _, manifest = boards.load_release_profile(profile)
    if (ib, mb) != (manifest["families"][spec.family]["build"], manifest["macos"]["build"]):
        parser.error("Build overrides conflict with release profile IPSW names")
    print("Target:", spec.board, spec.product, spec.dt_tag, spec.iboot_tag, profile, ib, mb)
    print("Python", sys.version.split()[0])
    for pkg in ("capstone", "pyserial", "pyusb"):
        try:
            print(pkg, version(pkg))
        except PackageNotFoundError:
            print(pkg, "missing")
    for tool in ("ipsw", "irecovery", "clang", "xcrun"):
        print(tool, "on PATH" if shutil.which(tool) else "missing")
    print("File presence only, no content validation")
    paths = boards.resolve_paths(spec, scratch, profile)
    files = {key: paths[key] for key in ("kernel", "dtree", "ibss", "ibec", "gfx_fw", "sio_fw")}
    files["manifest"] = paths["manifest_dir"] / "BuildManifest.plist"
    for env, item in (("IPAD_IPSW", release), ("MAC_IPSW", release["macos"])):
        files[env] = Path(os.environ.get(env) or scratch / "ipsw" / Path(item["url"]).name)
    for name in ("iBSS", "iBEC"):
        files[name + " fallback"] = Path(os.environ.get(name.upper() + "_FALLBACK_RAW")
            or scratch / "fw/dec/ipad_22G100" / f"{name}.{spec.iboot_tag}.raw")
    files["symmap"] = config.resolve_symmap_path(paths["kernel"], ib, ROOT)
    files["macvdmtool"] = ROOT / "out/tools/macvdmtool"
    for label, path in files.items():
        print(label, path.name, "present" if path.is_file() and path.stat().st_size else "missing/empty")
    kdk = config.discover_kdk_root(mb, ROOT)
    print("KDK Extensions", ("build tag matches" if mb in str(kdk) else "verify fallback build")
          if (kdk / "Extensions").is_dir() else "missing")
    print("macOS trustcache candidates", len(list((scratch / f"fw/mac_{mb}/{mb}__MacOS/Firmware").glob("*.trustcache"))))
    if args.host:
        host_runtime()
    if args.xcode:
        compare(args.xcode, args.symbols)


if __name__ == "__main__":
    main()
