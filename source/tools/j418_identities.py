"""Compare service identities on paired, mounted factory OS images only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import plistlib


def table(root, kind):
    names = {}
    for line in (root / "private/etc" / kind).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        cols = line.split(":")
        if len(cols) > 2 and cols[2] in ("25", "501"):
            names.setdefault(cols[2], []).append(cols[0])
    return names


def inspect(root):
    ipad, mac = root / "ipad_24C101", root / "mac_26C91"
    for volume, build in ((ipad, "24C101"), (mac, "26C91")):
        version = volume / "System/Library/CoreServices/SystemVersion.plist"
        if plistlib.loads(version.read_bytes())["ProductBuildVersion"] != build:
            raise ValueError("Wrong OS version")
    template = mac / "System/Library/Templates/Data"
    database = mac / "System/Library/DirectoryServices/DefaultLocalDB/Default"
    result = {}
    for kind, folder, field in (("passwd", "users", "uid"), ("group", "groups", "gid")):
        native, desktop = table(ipad, kind), table(template, kind)
        records = {}
        for path in sorted((database / folder).glob("*.plist")):
            entry = plistlib.loads(path.read_bytes())
            for value in entry.get(field, []):
                if str(value) in ("25", "501"):
                    records.setdefault(str(value), []).append(path.stem)
        if not native.get("25") or not records.get("25"):
            raise ValueError("No primary identity in image")
        result[folder] = {"ipad": native, "mac_data_template": desktop, "mac_directory": records}
    services = {}
    for label in ("CommCenter", "CommCenter-noncellular", "CommCenterMobileHelper",
                  "abm-helper", "WirelessRadioManager"):
        path = ipad / "System/Library/LaunchDaemons" / f"com.apple.{label}.plist"
        services[label] = plistlib.loads(path.read_bytes()).get("UserName")
    result["ipad_launch_users"] = services
    result["wireless_directory"] = {
        "ipad": (ipad / "private/var/wireless").is_dir(),
        "mac_data_template": (template / "private/var/wireless").is_dir(),
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Parent of ipad_24C101 and mac_26C91 OS mounts")
    print(json.dumps(inspect(parser.parse_args().root), indent=2))
