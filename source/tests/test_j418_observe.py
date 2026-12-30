from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools/j418_observe.sh"


class ObserverTests(unittest.TestCase):
    def snapshot(self, model="J418AP", **files):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "model").write_text(model)
            for name, data in files.items():
                (root / name).write_text(data)
            proc = subprocess.run(["/bin/bash", str(TOOL), "--fixture", tmp], capture_output=True,
                                  timeout=5, text=True)
        self.assertNotIn("PRIVATE", proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 0 if model == "J418AP" else 1)
        return dict(line.split("=", 1) for line in proc.stdout.splitlines())

    def test_unknown_and_wrong_device(self):
        self.assertEqual(self.snapshot(model="PRIVATE"), {"target": "unconfirmed"})
        self.assertEqual(self.snapshot()["loaded.AppleBasebandI19"], "unknown")
        self.assertEqual(self.snapshot(interfaces="denied")["network.pdp"], "unknown")

    def test_bluetooth_and_placeholder_are_not_baseband(self):
        s = self.snapshot(drivers="com.apple.driver.AppleConvergedPCI (1)",
                          services="baseband-pcie@0  <class IOService, PRIVATE>\n"
                                   "radio <class AppleConvergedIPCOLYBTControl, PRIVATE>",
                          interfaces="lo0 en0 utun0", volumes="PRIVATE on / (apfs)\nPRIVATE on /Volumes/Baseband Data (apfs)")
        self.assertEqual(s["pci.baseband"], "absent")
        self.assertEqual(s["service.AppleConvergedIPCICEBBControl"], "absent")
        self.assertEqual(s["volume.stock_path"], "absent")
        self.assertEqual(s["volume.desktop_path"], "present")
        self.assertEqual(s["network.pdp"], "absent")

    def test_distinct_indicators(self):
        s = self.snapshot(drivers="PRIVATE com.apple.driver.AppleBasebandI19 (1)",
                          services="baseband-pcie@0,0  <class IOPCIDevice, PRIVATE>\n"
                                   "modem <class AppleBasebandI19, PRIVATE>",
                          interfaces="lo0 en0 pdp_ip12", volumes="PRIVATE on / (apfs)\nPRIVATE on /private/var/wireless/baseband_data (apfs)")
        for name in ("loaded.AppleBasebandI19", "pci.baseband", "service.AppleBasebandI19",
                     "network.pdp", "volume.stock_path"):
            self.assertEqual(s[name], "present")
        self.assertEqual(s["service.AppleConvergedIPCPDPManager"], "absent")


if __name__ == "__main__":
    unittest.main()
