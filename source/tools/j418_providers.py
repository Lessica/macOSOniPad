"""Cross-check provider names against ship-set kernel metadata in local restore archives."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
from tempfile import TemporaryDirectory
import zipfile

from j418_integrity import region, snapshot, stock, kp, config


def inspect(kernel, targets):
    pl = plistlib.loads(bytes(region(kernel, kernel.segments_by_name["__PRELINK_INFO"])).rstrip(b"\0"))
    records = pl["_PrelinkInfoDictionary"]
    identifiers = set(kernel.entries)
    classes = set()
    for item in records:
        identifiers.add(item.get("CFBundleIdentifier", ""))
        for personality in item.get("IOKitPersonalities", {}).values():
            if isinstance(personality, dict) and personality.get("IOClass"):
                classes.add(personality["IOClass"])
    return {"entries": len(kernel.entries), "prelink_records": len(records),
            "provider_classes": sorted(classes.intersection(targets)),
            "provider_name_bytes": sorted(t for t in targets if t.encode() in kernel.buf),
            "matching_ids": sorted(n for n in identifiers if "baseband" in n.lower() or "ipcbb" in n.lower())}


def report():
    ipad = stock()
    props = snapshot(ipad)["com.apple.driver.AppleConvergedIPCBBControl"]["IOKitPersonalities"]
    providers = {n: p["valid_providers"] for n, p in props.items() if "valid_providers" in p}
    targets = set().union(*providers.values())
    if "AppleBasebandI19" not in targets:
        raise ValueError("Expected I19 provider")
    scratch = config.get_scratch_dir()
    path = scratch / "ipsw/UniversalMac_27.3.1_26C91_Restore.ipsw"
    results = {}
    with zipfile.ZipFile(path) as archive, TemporaryDirectory(dir=scratch) as tmp:
        manifest = plistlib.loads(archive.read("BuildManifest.plist"))
        if manifest["ProductBuildVersion"] != "26C91":
            raise ValueError("Wrong macOS build")
        boards = defaultdict(set)
        for ident in manifest["BuildIdentities"]:
            name = ident["Manifest"].get("KernelCache", {}).get("Info", {}).get("Path")
            if name:
                boards[name].add(ident["Info"]["DeviceClass"])
        if not boards:
            raise ValueError("No manifest kernel entries")
        for name, devices in sorted(boards.items()):
            if Path(name).name != name or not name.startswith("kernelcache.release."):
                raise ValueError("Unexpected kernel name")
            src = Path(tmp) / name
            out = Path(tmp) / (name + ".decompressed")
            with archive.open(name) as stream, src.open("xb") as dest:
                shutil.copyfileobj(stream, dest, 1024*1024)
            subprocess.run(["ipsw", "kernel", "dec", str(src), "-o", tmp], check=True,
                           stdout=subprocess.DEVNULL)
            results[name] = {"board_count": len(devices), **inspect(kp.FilesetKernel.from_file(out), targets)}
            src.unlink()
            out.unlink()
    return {"ipad_24C101": inspect(ipad, targets), "valid_providers": providers, "mac_26C91": results}


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, sort_keys=True))
