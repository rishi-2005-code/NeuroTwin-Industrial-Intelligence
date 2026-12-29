import unittest

import numpy as np

from lab.neuro.drift import watches
from lab.neuro.incidents import review


class SlowChange(unittest.TestCase):
    def test_detects_sustained_bias_without_escalating_or_looking_ahead(self):
        baseline = np.tile([1, 0, 0, 0, 0, 0, 0, 2, 1, 0], (100, 1)).astype(float)
        x = baseline.copy()
        x[12:60, 8] -= 0.03
        x[18:55, 7] += 0.8
        report = review((120 + i, a, b) for i, (a, b) in enumerate(zip(x, baseline)))
        self.assertEqual(report["count"], 0)
        quality, power = report["drift"]["notices"]
        self.assertEqual(
            quality,
            dict(
                signal="quality",
                direction="below",
                since=132,
                confirmed_at=145,
                mean_delta=-0.03,
            ),
        )
        self.assertEqual(power["direction"], "above")
        self.assertEqual(watches(x[:26], baseline[:26], 120)["notices"], [quality])

    def test_resets_on_large_departure_and_ignores_noise_and_switch_words(self):
        base = np.zeros((60, 10))
        x = base.copy()
        x[::2, 7] = 0.7
        x[1::2, 7] = -0.7
        x[:, 9] = 15
        x[:10, 3] = 1.8
        x[10, 3] = 2.1
        x[11:20, 3] = 1.8
        self.assertFalse(watches(x, base, 0)["notices"])
        x[20:22, 3] = 1.8
        x[22:40, 3] = 1.8
        [notice] = watches(x, base, 0)["notices"]
        self.assertEqual((notice["since"], notice["confirmed_at"]), (11, 22))
