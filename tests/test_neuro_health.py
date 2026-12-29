import json
import unittest

import numpy as np

from lab.data import simulate
from lab.neuro.calibrate import identify, inputs


class MotorEvidence(unittest.TestCase):
    def test_estimate_expires_after_dropout_and_survives_as_history(self):
        packet = simulate("healthy")
        result = identify(packet)
        self.assertEqual(result["latest"], result["current"])
        self.assertEqual(
            result["accepted"] + result["excluded"], len(packet["ms"]) // 50
        )
        packet["valid"][-150:] = 0
        stale = identify(packet)
        self.assertIsNone(stale["current"])
        self.assertTrue(stale["latest"])
        self.assertGreaterEqual(stale["age_ms"], 1500)
        self.assertEqual(sum(stale["exclusions"].values()), stale["excluded"])
        json.dumps(stale, allow_nan=False)

    def test_partial_tail_can_revoke_freshness_without_touching_the_fit(self):
        d = {k: v[:-1] for k, v in simulate("healthy").items()}
        before = identify(d)
        self.assertEqual(before["partial_samples"], 49)
        self.assertIsNotNone(before["current"])
        d["seq"][-1] = d["seq"][-2]
        after = identify(d)
        self.assertIsNone(after["current"])
        self.assertEqual(before["trace"], after["trace"])

    def test_invalid_calibration_data_never_reaches_inference(self):
        d = simulate("drag")
        x, _ = inputs(d)
        self.assertEqual(x[0, 0], 0)
        for change in [
            dict(duty=np.array([])),
            dict(bus_v=d["bus_v"] * np.nan),
            dict(load_ohm=-np.ones_like(d["load_ohm"])),
            dict(seq=d["seq"][:-1]),
        ]:
            with self.assertRaises(ValueError):
                identify({**d, **change})


class InflowForecast(unittest.TestCase):
    def test_prior_spill_does_not_contaminate_future_timing_or_volume(self):
        from lab.line import rows
        from lab.neuro.study import forecast

        result = forecast((16, 480, 960, 9.4, 0, 0), 800, 0.1)
        self.assertEqual(result["previous"], 688)
        self.assertGreaterEqual(result["nominal"], 800)
        truth = rows(16, 480, 960)
        for section, key in [
            (truth[:800], "previous_spill_m3"),
            (truth[800:], "nominal_additional_m3"),
        ]:
            self.assertAlmostEqual(
                sum(r["spill_m3"] for r in section), result[key], places=4
            )
        self.assertEqual(len(result["inlet_trials"]), 41)
        self.assertEqual(
            [r["change_pct"] for r in result["inlet_trials"][::20]], [-10, 0, 10]
        )
        self.assertTrue(
            all(
                v["first_spill"] is None or v["first_spill"] >= 800
                for v in result["inlet_trials"]
            )
        )


class Dispatch(unittest.TestCase):
    def test_full_precision_constraints_and_price_ties(self):
        from unittest.mock import patch

        from lab.neuro.study import strategies

        native = "\n".join(
            f"{cost} 100 10 {spill} {accepted} 32 0 0"
            for cost, spill, accepted in [
                (400, 0, 100),
                (300, 0.00002, 100),
                (305, 0, 99.99998),
                (350.004, 0, 100),
                (350.001, 0, 100),
            ]
        )
        with patch("lab.neuro.study.graph.run", return_value=native):
            plans = strategies((16, 480, 300, 9.4, 0, 0))
        self.assertEqual(
            [p["eligible"] for p in plans], [True, False, False, True, True]
        )
        self.assertEqual(plans[1]["exclusions"], ["More overflow"])
        self.assertEqual(plans[2]["exclusions"], ["Less accepted output"])
        self.assertEqual(plans[3]["cost"], plans[4]["cost"])
        self.assertTrue(plans[4]["lowest_cost_eligible"])


class MotorChange(unittest.TestCase):
    def test_baseline_requires_equivalent_operating_points(self):
        from lab.neuro.calibrate import compare_baseline

        observed = identify(simulate("healthy"))
        reference = identify(simulate("healthy", seed=417))
        self.assertEqual(
            compare_baseline(observed, reference)["matched_operating_points"], 3
        )
        for key, value in (("target_rpm", 1950), ("load_ohm", 4.7)):
            changed = {**observed["trace"][-1], key: value}
            with self.assertRaisesRegex(ValueError, "target RPM and load"):
                compare_baseline(dict(observed, trace=[changed]), reference)

    def test_shadow_fit_is_confirmed_only_after_three_adjacent_windows(self):
        from lab.neuro.study import motor

        for kind, changed in [
            ("healthy", set()),
            ("drag", {"friction"}),
            ("winding", {"ohm"}),
        ]:
            comparison = motor(kind)["comparison"]["parameters"]
            self.assertEqual(
                {k for k, v in comparison.items() if v["status"] == "Sustained rise"},
                changed,
            )
            for key in changed:
                self.assertGreater(comparison[key]["first_confirmed_s"], 18)

    def test_disagreement_gaps_and_stale_history_cannot_trigger(self):
        from lab.neuro.calibrate import compare_baseline

        healthy = identify(simulate("healthy"))
        for reason in ("gap", "stale", "mixed"):
            fit = identify(simulate("drag"))
            fit["trace"] = fit["trace"][-3:]
            if reason == "gap":
                fit["trace"][0]["s"] -= 1
            if reason == "stale":
                fit["current"] = None
            if reason == "mixed":
                fit["trace"][-1]["network_friction"] = 0.000115
            reading = compare_baseline(fit, healthy)["parameters"]["friction"]
            self.assertNotEqual(reading["status"], "Sustained rise")
        with self.assertRaises(ValueError):
            compare_baseline(healthy, identify(simulate("drag")))
