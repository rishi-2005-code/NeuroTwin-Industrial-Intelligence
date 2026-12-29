import json
import unittest

import numpy as np

from lab.neuro import graph, matches
from research import incident_examples as research


class MatchedExamples(unittest.TestCase):
    def test_throughput_rules_out_total_outage_but_silence_proves_nothing(self):
        x = np.zeros((16, 10))
        x[:8, 4:8] = 10
        self.assertEqual(matches.contradictions(x), {})
        x[13, 5] = 16
        self.assertEqual(
            set(matches.contradictions(x)), {"Shared power loss", "Cutting loss"}
        )
        x[13, 4:7] = 1
        self.assertIn("Conveyor jam", matches.contradictions(x))
        self.assertIn("Pumping loss", matches.contradictions(x))

    def test_quality_without_product_requires_review(self):
        from lab.neuro.incidents import inspect_event

        case, a, b = next(
            (c, a, b)
            for c, a, b in research.pairs((57, 3000, 4499), 40, [2064])
            if b[8:, 6].max() == 0
            and graph.diagnose(a)["hypotheses"][0]["cause"] == "Quality loss"
        )
        result = inspect_event(dict(onset=case[1], prior_minutes=8), a, b)
        self.assertIn("No outlet flow to corroborate quality", result["reasons"])
        self.assertEqual(result["disposition"], "Review unknown")

    def test_calibration_uses_finite_sample_rank_and_separate_seeds(self):
        self.assertEqual(research.radius(range(10)), 9)
        with self.assertRaises(ValueError):
            research.radius(range(6))
        for a, b in [
            (research.TRAIN, research.CALIBRATE),
            (research.CALIBRATE, research.TEST),
        ]:
            self.assertLess(a[2], b[1])
        self.assertEqual(research.fit(), json.loads(matches.BANK.read_text()))

    def test_exact_examples_are_replayable_and_use_no_label_features(self):
        model = matches.index()
        sample = next(r for r in model.examples if r["label"] == 7)
        scenario = sample["scenario"]
        params = [
            scenario[key] for key in ("start", "duration", "inflow", "seed", "policy")
        ]
        a, b = graph.batch([(scenario["mask"], *params), (0, *params)])[:, :16]
        np.testing.assert_allclose(matches.signature(a, b), sample["vector"])
        result = model.query(a, b)
        self.assertEqual(result["candidates"], ["Quality loss"])
        self.assertEqual(result["nearest"][0]["distance"], 0.0)
        self.assertIn("Normal flow", model.query(b, b)["candidates"])
        a[:, 3] += 60
        self.assertEqual(model.query(a, b)["candidates"], [])
        with self.assertRaises(ValueError):
            model.query(a, b[:-1])

    def test_wrong_schema_or_invalid_radii_are_rejected(self):
        bank = json.loads(matches.BANK.read_text())
        for override in [
            dict(schema="other"),
            dict(limits=[-1] * 8),
            dict(examples=[]),
        ]:
            with self.assertRaises(ValueError):
                matches.Index({**bank, **override})

    def test_benchmark_is_accountable_for_abstentions_and_missed_alerts(self):
        from tools.incident_study import end_to_end, evaluate

        totals = evaluate(3)["total"]
        self.assertEqual(totals["windows"], 24)
        self.assertLessEqual(totals["singleton_correct"], totals["singleton"])
        rows = end_to_end([0, 16, 64, 512], 4, research.TEST)
        self.assertEqual(rows["Normal flow"]["no_alert"], 4)
        for row in rows.values():
            self.assertEqual(
                sum(
                    row[k] for k in ("no_alert", "insufficient", "review", "candidate")
                ),
                4,
            )
            self.assertLessEqual(row["matching_label"], row["candidate"])
