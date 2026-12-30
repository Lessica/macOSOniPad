"""Read-only comparison of stock iPadOS resources and the project's split-volume model."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from patcher import boards, config
from patcher.devicetree_patch import parse_adt, patch_devicetree_for_macos


def tree_summary(tree):
    def text(node, prop):
        return node.get_prop(prop).value.rstrip(b"\0").decode("ascii")

    fstab = tree.resolve("/filesystems/fstab")
    bb = tree.resolve("/filesystems/fstab/baseband-vol")
    hw = tree.resolve("/baseband")
    return {"volumes": [node.name for node in fstab.children],
            "baseband": text(hw, "compatible") if hw else None,
            "persistence": None if not bb else {
                "mount": text(bb, "vol.fs_file"), "mode": text(bb, "vol.fs_type"),
                "role": int.from_bytes(bb.get_prop("vol.fs_role").value, "little"),
                "options": text(bb, "vol.fs_mntopts")}}


def compare_tree(path):
    before = path.read_bytes()
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "model.bin"
        # Synthetic volume names. No hardware discovery, installation or persistent boot files.
        patch_devicetree_for_macos(path, output, single_volume=False, system_spec="fixture-system",
                                   data_spec="fixture-data", preboot_spec="fixture-preboot",
                                   vm_spec="fixture-vm", enable_aop=True, enable_macaudio=True)
        split = tree_summary(parse_adt(output.read_bytes()))
    return {"stock": tree_summary(parse_adt(before)), "split_model": split}


def compare_package(ipsw, os_root):
    with zipfile.ZipFile(ipsw) as z:
        manifest = plistlib.loads(z.read("BuildManifest.plist"))
        if manifest["ProductBuildVersion"] != "24C101":
            raise ValueError("Expected iPadOS 24C101")
        names = {ident["Manifest"]["BasebandFirmware"]["Info"]["Path"]
                 for ident in manifest["BuildIdentities"] if ident["Info"]["DeviceClass"] == "j418ap"}
        if len(names) != 1:
            raise ValueError("Review J418 BasebandFirmware identities")
        name = names.pop()
        contents = z.read(name)
    copy = os_root / "usr/standalone/update/ICE19.Release.bbfw"
    return {"manifest_entry": name, "size": len(contents),
            "sha256": hashlib.sha256(contents).hexdigest(), "matches_os_update_copy": copy.read_bytes() == contents}


def inspect(root):
    scratch = config.get_scratch_dir(ROOT)
    spec = boards.get_board("j418")
    profile = "macos27.3.1"
    dt = boards.resolve_paths(spec, scratch, profile)["dtree"]
    os_root = root / "ipad_24C101"
    system = plistlib.loads((os_root / "System/Library/CoreServices/SystemVersion.plist").read_bytes())
    if system["ProductBuildVersion"] != "24C101":
        raise ValueError("Mismatched OS mount")
    cache = root / "ipad_24C101_sysos/System/Library/Caches/com.apple.dyld/dyld_shared_cache_arm64e"
    ipsw = scratch / "ipsw" / Path(boards.get_family_release(spec, profile)["url"]).name
    markers = {}
    for image, terms in {
        "libBBUpdaterDynamic.dylib": ["/private/var/wireless/baseband_data", "/var/wireless/baseband_data/bbfs/",
                                     "/usr/standalone/firmware/Baseband/", "failed changing owner of bbfs directory"],
        "libBasebandManagerICE.dylib": ["Baseband Firmware Path Not Found", "Failed to get mount point",
                                        "firmwareDataFolder", "Successfully received ping response from baseband"],
    }.items():
        output = subprocess.check_output(["ipsw", "dyld", "macho", str(cache), image, "--strings"], text=True)
        markers[image] = [term for term in terms if term in output]
    return {"device_tree": compare_tree(dt), "package": compare_package(ipsw, os_root),
            "os_directories": {p: (os_root / p).is_dir() for p in
                               ("usr/standalone/firmware/Baseband", "private/var/wireless/baseband_data")},
            "string_markers_only": markers}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Directory containing ipad_24C101 and ipad_24C101_sysos mounts")
    print(json.dumps(inspect(parser.parse_args().root), indent=2))
