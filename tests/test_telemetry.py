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

    def test_viewer_page_is_read_only_site_scoped_and_repeatable(self):
        for key, site in (("B", "South"), ("C", "North")):
            self.s.call("register", dict(id=key, name="Bench", family="F", site=site))
        writes = self.s.db.total_changes
        params = dict(site="North", hours=1, end=10000, limit=1)
        first = self.s.call("telemetry", params, role="viewer")
        self.assertEqual(first["next_after"], "A")
        a = first["assets"][0]
        self.assertEqual(a["issues"], ["No valid data", "Coverage"])
        self.assertEqual(a["budget_s"], -3564)
        second = self.s.call("telemetry", dict(params, after="A"), role="technician")
        self.assertIsNone(second["next_after"])
        c = second["assets"][0]
        self.assertEqual(
            (c["id"], c["issues"], c["coverage"]), ("C", ["No cadence"], None)
        )
        self.assertEqual(self.s.db.total_changes, writes)
        for bad in [
            dict(hours=True),
            dict(limit=51),
            dict(end=2**62),
            dict(site=None),
            dict(target=0),
        ]:
            with self.assertRaises(ValueError):
                self.s.call("telemetry", bad, role="viewer")
        with self.assertRaises(PermissionError):
            self.s.call("telemetry", params, role="unknown")

    def test_lag_can_fail_even_with_complete_measurement_coverage(self):
        from lab.fleet.telemetry import assess

        self.record(110)
        self.record(120)
        with self.s.db:
            self.s.sql("INSERT INTO deliveries VALUES('A',110,215),('A',120,217)")
        r = assess(self.s, self.meta, 100, 120)
        self.assertEqual(r["issues"], ["Delivery lag"])
        self.assertAlmostEqual(r["budget_s"], 0.2)
        self.assertIn("Stale", assess(self.s, self.meta, 100, 151)["issues"])

    def test_host_snapshot_honors_tenant_and_keeps_database_unchanged(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from lab.fleet.telemetry import needs_review, site_report

        with TemporaryDirectory() as tmp, patch.dict("os.environ", NT_TENANT="plant"):
            path = Path(tmp) / "fleet?.db"
            with self.assertRaises(FileNotFoundError):
                site_report(path)
            db = Store(path)
            try:
                for n in range(54):
                    db.call(
                        "register",
                        dict(id=f"M{n:02}", site="West", family="F", name="motor"),
                    )
            finally:
                db.db.close()
            before = path.read_bytes()
            snapshot = site_report(path, "West")
            self.assertEqual(len(snapshot["assets"]), 54)
            self.assertIsNone(snapshot["next_after"])
            self.assertTrue(needs_review(snapshot))
            self.assertTrue(needs_review(site_report(path, "East")))
            with (
                patch.dict("os.environ", NT_TENANT="other"),
                self.assertRaises(ValueError),
            ):
                site_report(path)
            self.assertEqual(path.read_bytes(), before)

    def test_metrics_omit_unknown_values_and_reject_partial_or_synthetic_snapshots(
        self,
    ):
        from lab.fleet.telemetry import prometheus

        data = self.s.call("telemetry", dict(hours=1, end=10000))
        text = prometheus(data)
        self.assertIn(
            'neurotwin_telemetry_missing_seconds{site="North",asset="A"} 3600\n', text
        )
        self.assertIn("neurotwin_telemetry_review_required 1\n", text)
        self.assertNotIn("delivery_p95_seconds{", text)
        self.assertNotIn("None", text)
        self.assertNotIn("Line 1", text)
        for opts in (dict(synthetic=True), dict(next_after="B")):
            with self.assertRaises(ValueError):
                prometheus(dict(data, **opts))
