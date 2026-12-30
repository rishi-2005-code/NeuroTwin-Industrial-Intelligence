import unittest

from lab.fleet.store import Store
from lab.fleet.telemetry import durations, intervals


class Accounting(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.db.close)
        self.meta = self.s.call(
            "register",
            dict(id="A", family="F", site="North", name="Line 1", expected_seconds=10),
        )

    def record(self, t, span=10, flags=0, source="edge:D"):
        with self.s.db:
            self.s.add(
                "A",
                t,
                dict(
                    rpm=1500,
                    amps=4,
                    kw=2,
                    temp_c=40,
                    vibration_mg=8,
                    seconds=span,
                    flags=flags,
                ),
                source,
                str(t),
            )

    def test_clipped_segments_distinguish_silence_from_bad_measurements(self):
        for t in (100, 110, 120):
            self.record(t)
        self.record(135, 5, flags=2)
        self.record(151, 15)
        self.record(160, 8, source="operator")
        self.record(190)
        rows = list(intervals(self.s, self.meta, 105, 170))
        self.assertEqual(
            durations(rows),
            dict(valid=15, flagged=5, cadence=15, other_source=8, missing=22),
        )
        self.assertEqual(sum(durations(rows).values()), 65)
        self.assertTrue(all(a.end == b.start for a, b in zip(rows, rows[1:])))

    def test_empty_windows_and_fractional_durations(self):
        self.assertEqual(
            durations(intervals(self.s, self.meta, 100, 201)), dict(missing=101)
        )
        self.record(121, 0.25)
        self.assertEqual(
            durations(intervals(self.s, self.meta, 120, 121)),
            dict(valid=0.25, missing=0.75),
        )
        with self.assertRaises(ValueError):
            list(intervals(self.s, self.meta, 11, 11))

    def test_short_and_unqualified_samples_never_earn_full_cadence_credit(self):
        from lab.fleet.services import pilot

        self.record(99970, 0.5)
        self.record(99980, 10, source="operator")
        self.record(99990, 10, flags=1)
        self.record(100000, 10)
        self.record(100010, 10)
        result = pilot(self.s, dict(days=1), end=100000)
        self.assertAlmostEqual(result["valid_coverage_pct"], 100 * 10.5 / 86400)
        self.assertEqual(result["assets_with_cadence"], 1)

    def test_timeline_conserves_duration_and_exposes_worst_gap(self):
        from lab.fleet.telemetry import timeline

        self.record(110)
        self.record(127, 8, flags=1)
        self.record(146, 9.25)
        data = timeline(self.s, self.meta, 101, 161)
        self.assertEqual(data["longest_gap"], dict(start=146, end=161, seconds=15))
        self.assertEqual(data["gaps"], 3)
        self.assertEqual(data["latest_valid"], 146)
        for bucket in data["bins"]:
            self.assertAlmostEqual(sum(bucket.values()), 2.5)
            self.assertGreaterEqual(min(bucket.values()), 0)
        for key, seconds in data["seconds"].items():
            self.assertAlmostEqual(sum(b[key] for b in data["bins"]), seconds)

    def test_all_missing_is_one_window_long_gap(self):
        from lab.fleet.telemetry import timeline

        data = timeline(self.s, self.meta, 100, 3700)
        self.assertEqual(data["longest_gap"]["seconds"], 3600)
        self.assertIsNone(data["latest_valid"])
        self.assertTrue(all(b["missing"] == 150 for b in data["bins"]))

    def test_delivery_percentiles_separate_missing_receipts_and_clock_leads(self):
        from lab.fleet.telemetry import delivery

        for i in range(22):
            t = 100 + 10 * i
            self.record(t)
            if i != 21:
                with self.s.db:
                    self.s.sql(
                        "INSERT INTO deliveries VALUES(?,?,?)",
                        ("A", t, t + (i + 1 if i < 20 else -2)),
                    )
        self.record(320, source="operator")
        result = delivery(self.s, self.meta, 90, 330)
        self.assertEqual(
            result,
            dict(
                measured=20,
                unknown=1,
                clock_ahead=1,
                late=10,
                median_s=10,
                p95_s=19,
                worst_s=20,
            ),
        )
        self.s.sql("DROP TABLE deliveries")
        legacy = delivery(self.s, self.meta, 90, 330)
        self.assertEqual(legacy["unknown"], 22)
        self.assertIsNone(legacy["p95_s"])
        self.assertIsNone(legacy["late"])
