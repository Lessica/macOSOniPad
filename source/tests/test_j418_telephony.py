import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_telephony as t


class TelephonyTests(unittest.TestCase):
    def test_load_types(self):
        sample = """
          cmd LC_ID_DYLIB
          name /own (offset 24)
          cmd LC_LOAD_DYLIB
          name /a framework/test (offset 24)
          cmd LC_LOAD_WEAK_DYLIB
          name /optional (offset 24)
        """
        self.assertEqual(t.loads(sample), {"strong": ["/a framework/test"], "weak": ["/optional"]})
        with self.assertRaises(ValueError):
            t.loads("")

    def test_cache_versions_and_bad_input(self):
        sample = " 1: (1) /usr/lib/libSystem.B.dylib\n 2: (2) /X.framework/Versions/A/X"
        self.assertIn("/X.framework/X", t.cache_names(sample))
        with self.assertRaises(ValueError):
            t.cache_names("")

    def test_foreign_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "link").symlink_to(Path(__file__).resolve())
            self.assertFalse(t.has_file(root, "/link"))

    def test_cycle_and_stop_at_match(self):
        def mock_loads(*args):
            name = args[-2]
            self.assertIn(name, ("/a", "/b"))
            other = "/b" if name == "/a" else "/a"
            return f"LC_ID_DYLIB {name}\nLC_LOAD_DYLIB {other}\nLC_LOAD_DYLIB /known\nLC_LOAD_WEAK_DYLIB /weak"
        with patch.object(t, "run", side_effect=mock_loads):
            found = t.unmatched_graph("cache", lambda names: [x for x in names if x != "/known"], ["/a"])
        self.assertEqual(found, {"/a": ["/b"], "/b": ["/a"]})


if __name__ == "__main__":
    unittest.main()
