from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import j418_budget as budget


class BudgetTests(unittest.TestCase):
    def test_each_reservation_rounded_separately(self):
        pools = {"com.apple.driver.ApplePearlSEPDriver": [4096, 16384]}
        groups = {"fixed": {"a": 1024, "b": 1024}, "fallback": {"c": 4096}}
        cases = budget.reserved_scenarios({"x": [0, 8192]}, pools, groups)
        self.assertEqual(cases["fixed"]["charged"], 8192)
        self.assertTrue(cases["fixed"]["simulation"]["fits"])
        self.assertFalse(cases["fixed_and_fallback"]["simulation"]["fits"])
        self.assertEqual(pools["com.apple.driver.ApplePearlSEPDriver"][1], 16384)

    def test_text_spill_is_charged(self):
        case = budget.simulate({"a": [4, 8]}, {"bin": [0, 12]})
        self.assertEqual(case["exec_free_final"], [0])

    def test_alignment(self):
        self.assertEqual(budget.capacity(SimpleNamespace(vmaddr=1, vmsize=8192)), 4096)

    def test_code_cannot_spill_to_text(self):
        result = budget.bounds({"x": [0, 12]}, {"large_ro": [100, 8]})
        self.assertEqual(result["shortfall_lower_bound"], 4)
        self.assertFalse(result["simulation"]["fits"])

    def test_text_only_uses_remaining_capacity(self):
        pools = {"exec": [0, 12]}
        self.assertTrue(budget.simulate({"x": [4, 8]}, pools)["fits"])
        self.assertFalse(budget.simulate({"x": [5, 8]}, pools)["fits"])

    def test_total_capacity_does_not_ensure_placement(self):
        result = budget.bounds({"x": [0, 12]}, {"a": [0, 8], "b": [0, 8]})
        self.assertEqual(result["shortfall_lower_bound"], 0)
        self.assertFalse(result["simulation"]["fits"])


if __name__ == "__main__":
    unittest.main()
