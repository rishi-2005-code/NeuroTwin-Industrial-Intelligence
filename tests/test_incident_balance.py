import unittest

import numpy as np

from lab import line
from lab.neuro.balance import audit, deviations, reconcile
from lab.pilot.onset import FIELDS, cascade, stress_test


class Inventory(unittest.TestCase):
    def test_post_event_score_is_censored_on_short_or_inconsistent_data(self):
        assessment = dict(
            available_from=120,
            cascade=dict(horizon_min=4, minutes_to_event={"Overflow": 3}),
        )
        x = np.tile([20, 0, 0, 6, 0, 0, 0, 0, 1, 0], (5, 1)).astype(float)
        self.assertEqual(
            reconcile(x[:3], 119, assessment)["status"], "Incomplete horizon"
        )
        scored = reconcile(x, 119, assessment)
        self.assertEqual(scored["timing_error_min"], 2)
        self.assertEqual(scored["observed_spill_m3"], 0.4)
        x[:, 3] = 0
        self.assertEqual(reconcile(x, 119, assessment)["status"], "False alert")
        assessment["cascade"]["minutes_to_event"] = {}
        self.assertEqual(reconcile(x, 119, assessment)["status"], "No spill")
        x[2, 2] = 1
        self.assertEqual(reconcile(x, 119, assessment)["status"], "Balance mismatch")

    def test_stress_grid_matches_nominal_and_conserves_mass(self):
        x = [[19, 8, 4, 6, 0, 0, 0, 0, 1, 3]] * 8
        result = stress_test(x, 12)
        self.assertEqual(result["overflow_cases"], 13)
        nominal = result["trials"][6]
        self.assertEqual(nominal["overflow_min"], 11)
        self.assertEqual(nominal["response_margin_min"], -1)
        self.assertEqual(nominal["spill_m3"], 23)
        self.assertEqual(result["earliest_min"], 8)
        empty = [[0] * 10] * 8
        self.assertIsNone(stress_test(empty)["earliest_min"])
        for trial in np.random.default_rng(16).uniform(
            0, [20, 8, 4, 30, 28, 16, 17, 9, 1, 1], (20, 8, 10)
        ):
            self.assertLess(cascade(trial)["balance_error_m3"], 1e-8)
        for kwargs in [
            dict(response_min=True),
            dict(response_min=-5),
            dict(inlet_scale=float("nan")),
        ]:
            with self.assertRaises(ValueError):
                cascade(x, **kwargs)
        with self.assertRaises(ValueError):
            cascade([[-1] * 10] * 8)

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

    def test_harmonic_forecast_must_beat_holdout_and_bound_shift(self):
        from lab.neuro.flow import adaptive

        t = np.arange(360)
        flow = 10 + 2 * np.sin(0.009 * t) + 1.5 * np.cos(0.037 * t)
        x = np.zeros((16, 10))
        x[:, 3] = flow[-16:]
        r = adaptive(x, flow)
        self.assertTrue(r["accepted"])
        self.assertEqual(r["validation_mae_m3h"], 0)
        self.assertLess(r["cascade"]["balance_error_m3"], 1e-8)
        self.assertFalse(adaptive(x, flow[:239])["accepted"])
        self.assertFalse(adaptive(x, np.ones(360))["accepted"])
        x[-1, 3] *= 2
        self.assertFalse(adaptive(x, flow)["accepted"])
        for profile in [[1] * 239, [1] * 239 + [-1], [np.inf] * 240]:
            with self.assertRaises(ValueError):
                cascade(x, inlet_profile=profile)

    def test_forecast_study_reports_misses_and_false_positives(self):
        from tools.flow_study import compare, summarize

        old, new, used = compare(
            dict(seed=4, events=[dict(start=480, duration=300, mask=16)])
        )
        self.assertTrue(used)
        self.assertEqual(summarize([old])["missed"], 1)
        scores = summarize([new, dict(status="False alert", timing_error_min=None)])
        self.assertEqual(scores["detected"], 1)
        self.assertEqual(scores["false_alerts"], 1)
        self.assertEqual(scores["timing_mae_min"], 4)
