import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
try:
    import j418_candidate as candidate
except ModuleNotFoundError as error:  # capstone lives in the project virtual environment
    raise unittest.SkipTest(f"patcher dependencies unavailable: {error}")

patches = candidate.kernel_patches
PEARL = "com.apple.driver.ApplePearlSEPDriver"
CONTROL = "com.apple.driver.AppleConvergedIPCBBControl"


def env(**values):
    return mock.patch.dict(os.environ, values, clear=False)


class DonorSelectionTests(unittest.TestCase):
    def test_default_build_keeps_its_donor(self):
        for kextport in ("", "0", "1", "HFS"):
            with env(MACOSONIPAD_CELLULAR="0", MACOSONIPAD_KEXTPORT=kextport):
                self.assertEqual(patches.cave_donor_bid(), CONTROL)

    def test_cellular_build_never_uses_a_modem_kext(self):
        with env(MACOSONIPAD_CELLULAR="1", MACOSONIPAD_KEXTPORT="1"):
            self.assertEqual(patches.cave_donor_bid(), PEARL)
            self.assertNotIn(patches.cave_donor_bid(), patches.CELLULAR_KEXT_BIDS)

    def test_cellular_build_without_kextport_has_no_donor(self):
        # Nothing removes the Face ID driver then, so its code must stay untouched as well.
        for kextport in ("", "0"):
            with env(MACOSONIPAD_CELLULAR="1", MACOSONIPAD_KEXTPORT=kextport):
                self.assertIsNone(patches.cave_donor_bid())
                self.assertIsNone(patches._cave_donor(SimpleNamespace(entries={PEARL: object()})))

    def test_modem_kexts_match_the_research_set(self):
        self.assertEqual(set(patches.CELLULAR_KEXT_BIDS), candidate.BB)


class AcceptanceTests(unittest.TestCase):
    def good(self):
        return {"unresolved": {}, "relocations": dict.fromkeys(candidate.BB, {}),
                "writes_into_modem_kexts": [], "cave_donor_still_registered": False,
                "modem_kexts_in_fileset": sorted(candidate.BB),
                "modem_prelink_records": dict.fromkeys(candidate.BB, 1),
                "missing_direct_dependencies": dict.fromkeys(candidate.BB, []),
                "modem_references": {"pointers_checked": 1, "into_removed_kexts": []}}

    def test_clean_report_passes(self):
        self.assertEqual(candidate.accept(self.good()), [])

    def test_each_defect_is_reported(self):
        defects = {
            "unresolved": {CONTROL: ["__TEXT_EXEC"]},
            "relocations": {CONTROL: {}},
            "writes_into_modem_kexts": [{"patch": "x"}],
            "cave_donor_still_registered": True,
            "modem_kexts_in_fileset": [CONTROL],
            "modem_prelink_records": {CONTROL: 0},
            "missing_direct_dependencies": {CONTROL: ["com.apple.iokit.IOPCIFamily"]},
            "modem_references": {"pointers_checked": 1, "into_removed_kexts": [{"pointer": "0x0"}]},
        }
        for field, value in defects.items():
            report = self.good()
            report[field] = value
            self.assertTrue(candidate.accept(report), field)

    def test_unexamined_pointers_fail(self):
        report = self.good()
        report["modem_references"] = {"pointers_checked": 0, "into_removed_kexts": []}
        self.assertTrue(candidate.accept(report))

    def test_references_into_removed_kext(self):
        import struct
        base, page = 0x10000, 0x4000
        buf = bytearray(4 * page)
        # One load command naming a fixup table at 0x100 with a single segment of one page.
        struct.pack_into("<I", buf, 16, 1)
        struct.pack_into("<III", buf, 32, candidate.kp.LC_DYLD_CHAINED_FIXUPS, 16, 0x100)
        struct.pack_into("<II", buf, 0x100, 0, 0x20)
        struct.pack_into("<II", buf, 0x120, 1, 8)
        struct.pack_into("<IHHQIH", buf, 0x128, 24, page, 8, page, 0, 1)
        struct.pack_into("<H", buf, 0x128 + 22, 0x10)
        # Two chained pointers in the kept kext's data: into the removed kext, then elsewhere.
        struct.pack_into("<Q", buf, page + 0x10, (2 << 51) | (3 * page + 8))
        struct.pack_into("<Q", buf, page + 0x18, 0x40)
        # Code of the kept kext: a call into the removed kext and a local branch.
        struct.pack_into("<II", buf, 2 * page, 0x94000000 | ((page + 0x20) // 4), 0x14000001)

        def seg(start, size=page):
            return SimpleNamespace(vmaddr=base + start, vmsize=size, fileoff=start, filesize=size)
        entries = {"keep": SimpleNamespace(segments={"__DATA": seg(page), "__TEXT_EXEC": seg(2 * page)}),
                   "gone": SimpleNamespace(segments={"__TEXT_EXEC": seg(3 * page)})}
        kernel = SimpleNamespace(buf=buf, base_va=base, entries=entries)
        found = candidate.references_into(kernel, {"keep"}, {"gone"})
        self.assertEqual(found["pointers_checked"], 2)
        self.assertEqual(found["external_branches_checked"], 1)
        self.assertEqual([sorted(h) for h in found["into_removed_kexts"]],
                         [["pointer", "target"], ["branch", "target"]])
        self.assertEqual(candidate.references_into(kernel, {"keep"}, set())["into_removed_kexts"], [])

    def test_replaced_kext_counts_as_displaced(self):
        def kernel(**kexts):
            return SimpleNamespace(entries={bid: SimpleNamespace(segments={
                "__TEXT_EXEC": SimpleNamespace(vmaddr=address, vmsize=0x1000)}) for bid, address in kexts.items()})
        stock = kernel(same=0x1000, replaced=0x2000, dropped=0x3000)
        built = kernel(same=0x1000, replaced=0x9000, added=0xa000)
        self.assertEqual(candidate.displaced(stock, built), ["dropped", "replaced"])

    def test_overlap_detection(self):
        protected = [(0x1000, 0x2000, "kext.__TEXT_EXEC")]
        record = SimpleNamespace(name="p", va=0x1ffc, after=b"\0" * 8)
        clean = SimpleNamespace(name="q", va=0x2000, after=b"\0" * 8)
        kernel = SimpleNamespace(patches=[record, clean], _allocated_caves=[(0x800, 0x1000), (0xff0, 0x1010)])
        hits = candidate.writes_into(kernel, protected)
        self.assertEqual([h.get("patch") or h["cave"] for h in hits], ["p", ["0xff0", "0x1010"]])


if __name__ == "__main__":
    unittest.main()
