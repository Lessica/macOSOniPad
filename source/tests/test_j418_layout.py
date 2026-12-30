from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_layout as layout
import j418_identities as identities
from tempfile import TemporaryDirectory

PAGE = layout.PAGE


class LayoutTests(unittest.TestCase):
    def test_protected_and_boundary(self):
        protected = [(PAGE, 2 * PAGE, "retained")]
        layout.check_ranges([(0, PAGE, "left"), (2 * PAGE, 3 * PAGE, "right")], protected)
        with self.assertRaisesRegex(ValueError, "Protected"):
            layout.check_ranges([(0, 2 * PAGE, "collision")], protected)
        with self.assertRaisesRegex(ValueError, "Overlap"):
            layout.check_ranges([(0, 2 * PAGE, "a"), (PAGE, 3 * PAGE, "b")], [])
        with self.assertRaisesRegex(ValueError, "alignment"):
            layout.check_ranges([(1, PAGE, "unaligned")], [])

    def test_cannot_reclaim_protected_driver(self):
        for driver in layout.KEEP:
            with self.assertRaisesRegex(ValueError, "Protected driver"):
                layout.audit(None, [], [driver], [])

    def test_production_planner_respects_existing_exclusions(self):
        kernel = Obj(segments_by_name={"__PRELINK_INFO": Obj(vmaddr=0, vmsize=PAGE)},
                     entries={"test": Obj(segments={
                         "__TEXT": Obj(vmaddr=PAGE, vmsize=PAGE),
                         "__TEXT_EXEC": Obj(vmaddr=2*PAGE, vmsize=4*PAGE)})},
                     _allocated_caves=[(3*PAGE+16, 4*PAGE)])
        items = [Obj(name="a", exec_alloc_size=2*PAGE, text_alloc_size=PAGE)]
        plan = layout.kp.plan_kext_placement
        self.assertEqual(plan(kernel, items, ["test"])[0], {"a": (PAGE, 4*PAGE)})
        result, _, pools = plan(kernel, items, ["test"], reserved=[(4*PAGE, 5*PAGE)])
        self.assertIsNone(result)
        self.assertEqual([p[2] for p in pools], [0, PAGE, PAGE])
        self.assertEqual(kernel._allocated_caves, [(3*PAGE+16, 4*PAGE)])

    def test_scattered(self):
        costs = [PAGE, 2*PAGE, PAGE]
        for phase in range(len(costs)+1):
            blocks = layout.scattered(0, 8*PAGE, costs, phase)
            self.assertEqual([b-a for a,b in blocks], costs)
            self.assertLessEqual(blocks[-1][1], 8*PAGE)
            layout.check_ranges([(a,b,"block") for a,b in blocks], [])
        with self.assertRaises(ValueError):
            layout.scattered(0, PAGE, costs, 0)

    def test_identity_table_reports_only_selected_names(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "private/etc"
            folder.mkdir(parents=True)
            (folder / "passwd").write_text("# comment\nservice:*:25:25:extra\nother:*:502:25:extra\n")
            self.assertEqual(identities.table(root, "passwd"), {"25": ["service"]})


if __name__ == "__main__":
    unittest.main()
