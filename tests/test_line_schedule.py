import subprocess
import unittest

from lab import line


class Schedule(unittest.TestCase):
    def test_continuous_day_agrees_with_original_integrator(self):
        self.assertEqual(line.scheduled_rows([]), line.rows())
        sample = dict(start=480, duration=70, mask=16)
        self.assertEqual(
            line.scheduled_rows([sample], policy=1, seed=84),
            line.rows(**sample, policy=1, seed=84),
        )

    def test_overlay_and_recovery_carry_state(self):
        events = [
            dict(start=20, duration=15, mask=2048),
            dict(start=25, duration=300, mask=16),
        ]
        trace = line.scheduled_rows(events)
        self.assertEqual(trace, line.scheduled_rows(events[::-1]))
        self.assertEqual(trace[24]["quality"], 0.78)
        self.assertEqual(trace[30]["out_m3h"], 0)
        self.assertEqual(trace[35]["quality"], 0.995)
        self.assertGreater(trace[325]["screen"], 0)
        self.assertGreater(sum(r["spill_m3"] for r in trace), 0)
        self.assertEqual(trace[325], line.rows(16, 25, 300)[325])

    def test_reject_partial_days_invalid_spans_and_masks(self):
        for event in (
            dict(start=1439, duration=2, mask=1),
            dict(start=0, duration=1, mask=True),
            dict(start=-1, duration=3, mask=1),
            dict(start=1, duration=3, mask=4096),
            {},
        ):
            with self.assertRaises(ValueError):
                line.scheduled_rows([event])
        for payload in ("9 1 0 3", "9 1 0 " + "0 " * 1440 + "1", "9 1 0 -1"):
            p = subprocess.run(
                [line.BINARY, "--schedule"],
                input=payload,
                text=True,
                capture_output=True,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(p.stdout, "")
