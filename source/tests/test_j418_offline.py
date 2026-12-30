"""Offline regression tests. Use a temporary repository containing only stub builders."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OfflineTests(unittest.TestCase):
    def test_rebuild_forwards_board(self):
        source = (ROOT / "run.sh").read_text()
        start = source.index("cmd_rebuild() {")
        function = source[start:source.index("\n}", start) + 2]
        with TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            for name in ("build-ramdisk.sh", "build-bootset.sh"):
                stub = scripts / name
                stub.write_text('#!/bin/bash\necho "$1"\n')
                stub.chmod(0o700)
            cmd = "set -eu\ninfo(){ :; }\nverify_bootset(){ :; }\nPYTHON=echo\n" + function + "\ncmd_rebuild"
            for board in ("j417", "j418"):
                env = dict(BOARD=board, REPO=tmp, PATH="/usr/bin:/bin", RELEASE_PROFILE="macos27.3.1")
                output = subprocess.check_output(["/bin/bash", "-c", cmd], cwd=tmp, text=True, env=env)
                self.assertEqual(output.splitlines(), [
                    f"ramdisk27.3.1-{board}", f"macos27.3.1-{board}",
                    f"-m patcher.verify_static --board {board}",
                ])

    def test_inputs(self):
        with TemporaryDirectory() as tmp:
            cmd = [sys.executable, "-B", str(ROOT / "tools/j418_inventory.py"), "--scratch", tmp]
            env = dict(PATH=os.environ["PATH"], RELEASE_PROFILE="macos27.3.1")
            output = subprocess.check_output(cmd, text=True, env=env)
            self.assertIn("j418 iPad8,10 j418ap j417", output)
            self.assertIn("DeviceTree.j418ap.bin missing/empty", output)
            sample = Path(tmp) / "fw/dec/ipad_24C101/DeviceTree.j418ap.bin"
            sample.parent.mkdir(parents=True)
            sample.write_bytes(b"sample")
            self.assertIn("DeviceTree.j418ap.bin present", subprocess.check_output(cmd, text=True, env=env))
            bad = subprocess.run(cmd, env=dict(env, MAC_BUILD="other"), capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("conflict", bad.stderr)


if __name__ == "__main__":
    unittest.main()
