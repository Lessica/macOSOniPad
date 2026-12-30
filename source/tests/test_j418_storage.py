from pathlib import Path
import plistlib
import sys
from tempfile import TemporaryDirectory
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_storage as storage


class StorageTests(unittest.TestCase):
    def test_only_j418_identity_and_compare_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            firmware = root / "usr/standalone/update/ICE19.Release.bbfw"
            firmware.parent.mkdir(parents=True)
            firmware.write_bytes(b"fixture")
            entry = "Firmware/test.bbfw"
            manifest = {"ProductBuildVersion": "24C101", "BuildIdentities": [
                {"Info": {"DeviceClass": "j417ap"}, "Manifest": {}},
                {"Info": {"DeviceClass": "j418ap"},
                 "Manifest": {"BasebandFirmware": {"Info": {"Path": entry}}}},
            ]}
            ipsw = root / "test.ipsw"
            with zipfile.ZipFile(ipsw, "w") as archive:
                archive.writestr("BuildManifest.plist", plistlib.dumps(manifest))
                archive.writestr(entry, b"fixture")
            self.assertTrue(storage.compare_package(ipsw, root)["matches_os_update_copy"])
            firmware.write_bytes(b"changed")
            self.assertFalse(storage.compare_package(ipsw, root)["matches_os_update_copy"])


if __name__ == "__main__":
    unittest.main()
