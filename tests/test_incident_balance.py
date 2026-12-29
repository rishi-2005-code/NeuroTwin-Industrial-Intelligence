import unittest

import numpy as np

from lab import line
from lab.neuro.balance import audit, deviations
from lab.pilot.onset import FIELDS


class Inventory(unittest.TestCase):
    def test_native_overflow_and_two_offsetting_errors(self):
        rows = line.rows(mask=16)
        x = np.array([[r[k] for k in FIELDS] for r in rows])
        checked = audit(x)
        self.assertEqual(checked["failed"], 0)
        self.assertAlmostEqual(
            checked["inferred_spill_m3"], sum(r["spill_m3"] for r in rows[1:]), places=2
        )
        x[500, :2] += [0.01, -0.01]
        bad = audit(x[490:], 490)
        self.assertEqual((bad["first_failure"], bad["failed"]), (500, 2))
        self.assertIsNone(bad["inferred_spill_m3"])

    def test_transient_capacity_violation_even_with_exact_final_balance(self):
        rows = np.array(
            [[5, 8, 0, 0, 0, 0, 0, 0, 1, 0], [4.9, 8, 0.1, 0, 6, 6, 0, 0, 1, 0]]
        )
        self.assertAlmostEqual(audit(rows)["max_error_m3"]["buffer"], 0.1)
        with self.assertRaises(ValueError):
            audit(rows[:1])

    def test_explain_named_peak_and_exclude_valid_switch_changes(self):
        a = np.ones((8, 10))
        b = a.copy()
        b[1:3, 7] = [4, 10]
        b[:, 9] = 15
        [record] = deviations(b, a, 32)
        self.assertEqual(record["signal"], "kw")
        self.assertEqual(record["peak_minute"], 34)
        self.assertEqual(record["minutes"], 2)
        self.assertEqual(record["peak_ratio"], 4.5)
