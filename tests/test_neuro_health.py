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
