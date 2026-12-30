import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_integrity as integrity


class DriverIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.kernel = integrity.stock()
        except FileNotFoundError:
            raise unittest.SkipTest("24C101 reference not locally available")
        cls.reference = integrity.snapshot(cls.kernel)

    def test_stock(self):
        self.assertEqual(integrity.compare(self.reference, integrity.snapshot(self.kernel)), {})

    def test_in_memory_byte_difference(self):
        for bid in integrity.BB:
            for name in integrity.SEGMENTS:
                offset = self.kernel.entries[bid].segments[name].fileoff
                try:
                    self.kernel.buf[offset] ^= 1
                    diff = integrity.compare(self.reference, integrity.snapshot(self.kernel))
                    self.assertEqual(diff, {bid: [name]})
                finally:
                    self.kernel.buf[offset] ^= 1

    def test_missing_or_changed_registration(self):
        for bid in integrity.BB:
            for field in ("fileset_entry", "prelink_records", *integrity.KEYS):
                altered = copy.deepcopy(self.reference)
                del altered[bid][field]
                self.assertEqual(integrity.compare(self.reference, altered), {bid: [field]})
        with self.assertRaises(ValueError):
            integrity.compare(altered, self.reference)


if __name__ == "__main__":
    unittest.main()
