import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from lab.neuro import cli, graph
from lab.pilot.onset import FIELDS, stream

HEADER = ",".join(("minute", *FIELDS))
NORMAL = "1,0,0,0,0,0,0,0,1,0"


class Captures(unittest.TestCase):
    def test_measurement_export_and_import_are_lossless_and_never_clobber(self):
        from lab.neuro.incidents import run

        folder = self.path.parent / "pair"
        args = SimpleNamespace(
            demo=True, capture=None, baseline=None, export_pair=folder, trace=False
        )
        demo = run(args)
        self.assertNotIn("trace", demo)
        with self.assertRaises(ValueError):
            run(args)
        for name in ("observed.csv", "reference.csv"):
            self.assertEqual((folder / name).read_text().splitlines()[0], HEADER)
        imported = run(
            SimpleNamespace(
                capture=folder / "observed.csv",
                baseline=folder / "reference.csv",
                trace=False,
            )
        )
        for key in ("incidents", "drift", "balance", "provenance"):
            self.assertEqual(demo[key], imported[key])

    def test_report_preserves_existing_files_and_escapes_markup(self):
        from lab.neuro.incidents import document, review, run
        from lab.pilot.onset import aligned

        self.samples(18)
        args = SimpleNamespace(
            capture=self.path,
            baseline=self.base,
            trace=False,
            html=self.path.with_suffix(".html"),
        )
        result = run(args)
        page = args.html.read_text()
        self.assertNotIn("trace", result)
        self.assertIn('"observed":[[', page)
        self.assertNotIn("REPORT_DATA", page)
        self.assertNotIn(str(self.path), page)
        with self.assertRaises(FileExistsError):
            run(args)
        report = review(
            aligned(self.path, self.base), "</script><script>alert(1)", True
        )
        self.assertNotIn("</script><script>", document(report))
        args.html = self.base
        with self.assertRaises(ValueError):
            run(args)

    def test_short_capture_keeps_detection_without_guessing(self):
        self.samples(20, range(17, 20))
        args = SimpleNamespace(
            action="diagnose",
            capture=self.path,
            baseline=self.base,
            candidate=None,
            onnx=False,
        )
        result = cli.execute(args)
        self.assertEqual(result["event"]["onset"], 17)
        self.assertEqual(result["disposition"], "Insufficient context")
        with self.assertRaises(graph.IncompleteWindow):
            graph.inspect_csv(self.path, 17)

    def test_conflicting_reader_forces_review(self):
        rows = graph.batch([(16, 480, 300, 9.4, 0, 0)])[0]
        with patch("lab.works.inference.read", return_value=np.eye(8)[1]):
            result = graph.inspect_window(rows[:16], 480)
        self.assertFalse(result["ambiguous"])
        self.assertEqual(result["disposition"], "Review unknown")
        with self.assertRaises(ValueError):
            graph.inspect_window(rows, 480)
        with self.assertRaises(ValueError):
            graph.rank(np.ones(8), np.ones(4))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "record.csv"
        self.base = self.path.with_name("base.csv")

    def samples(self, count, faults=(), start=0):
        self.base.write_text(
            HEADER
            + "\n"
            + "".join(f"{t},{NORMAL}\n" for t in range(start, start + count))
        )
        rows = self.base.read_text().splitlines()
        for t in faults:
            rows[t - start + 1] = f"{t},{NORMAL[:-3]}0.5,0"
        self.path.write_text("\n".join(rows) + "\n")

    def test_reject_shadowed_ragged_or_malformed_rows(self):
        for suffix, data in [
            (",quality", NORMAL + ",1"),
            (",tag", NORMAL),
            ("", NORMAL + ",2"),
            ("", NORMAL + ',"'),
            ("", NORMAL.replace(",0,", ",1e90,", 1)),
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.path.write_text(f"{HEADER}{suffix}\n0,{data}\n")
                list(stream(self.path))

    def test_excel_bom_and_additional_metadata(self):
        self.path.write_text(f"\ufeff{HEADER},annotation\n34,{NORMAL},test\n")
        [(t, row)] = stream(self.path)
        self.assertEqual((t, len(row)), (34, len(FIELDS)))

    def test_multiple_departures_and_recovery_hysteresis(self):
        from lab.pilot.onset import aligned, detect, episodes

        self.samples(
            32, [101, 102, 105, 106, 107, 112, 118, 119, 120, 129, 130, 131], start=100
        )
        events = episodes(aligned(self.path, self.base))
        self.assertEqual([e["onset"] for e in events], [105, 118, 129])
        self.assertEqual([e["recovered_at"] for e in events], [117, 125, None])
        self.assertEqual(events[0]["quiet_from"], 113)
        first = detect(self.path, self.base)
        self.assertEqual(
            first,
            dict(onset=105, detected_at=107, prior_minutes=5, first_signal="quality"),
        )

    def test_first_alert_is_causal_full_replay_checks_tail(self):
        from lab.pilot.onset import aligned, detect, episodes

        self.samples(18, range(9, 16))
        with self.path.open("a") as out:
            out.write(f"18,{NORMAL}\n")
        self.assertEqual(detect(self.path, self.base)["detected_at"], 11)
        with self.assertRaises(ValueError):
            episodes(aligned(self.path, self.base))
        self.base.write_text(self.base.read_text().replace(",1,0\n", ",1,-1\n"))
        with self.assertRaisesRegex(ValueError, "reference level"):
            detect(self.path, self.base)

    def test_paired_cli_reports_short_and_open_events(self):
        from lab.neuro.incidents import run

        self.samples(50, [0, 1, 2, *range(17, 25), 47, 48, 49])
        args = SimpleNamespace(capture=self.path, baseline=self.base, trace=False)
        result = run(args)
        self.assertEqual((result["count"], result["unresolved"]), (3, 1))
        self.assertNotIn("trace", result)
        first, middle, last = [a["assessment"] for a in result["incidents"]]
        for r in first, last:
            self.assertNotIn("hypotheses", r)
            self.assertEqual(r["disposition"], "Insufficient context")
        self.assertEqual(middle["available_from"], 25)
        args.baseline = None
        with self.assertRaises(ValueError):
            run(args)

    def test_inconsistent_tanks_withhold_both_prediction_and_projection(self):
        from lab.neuro.incidents import review
        from lab.pilot.onset import aligned

        self.samples(50, range(20, 30))
        self.path.write_text(self.path.read_text().replace("\n24,1,", "\n24,2,"))
        r = review(aligned(self.path, self.base))["incidents"][0]["assessment"]
        self.assertNotIn("cascade", r)
        self.assertNotIn("hypotheses", r)
        self.assertEqual(r["observed"]["first_failure"], 24)

    def test_full_day_does_not_backfill_evidence(self):
        from lab.neuro.incidents import DEMO, review, synthetic

        pairs = list(synthetic(DEMO))
        full = review(pairs, include_trace=True)
        self.assertEqual(full["balance"]["observed"]["failed"], 0)
        self.assertEqual(len(full["trace"]["reference"]), 1440)
        first, jam = full["incidents"][:2]
        self.assertEqual((first["onset"], jam["onset"]), (180, 480))
        self.assertEqual(jam["assessment"]["hypotheses"][0]["cause"], "Conveyor jam")
        short = review(pairs[:488])["incidents"][1]
        self.assertIsNone(short["recovered_at"])
        self.assertEqual(short["assessment"], jam["assessment"])
        self.assertEqual(short["hindsight"]["status"], "Incomplete horizon")
        self.assertEqual(jam["hindsight"]["status"], "Missed spill")
        self.assertEqual(jam["adaptive_hindsight"]["status"], "Spill detected")
        self.assertLessEqual(abs(jam["adaptive_hindsight"]["timing_error_min"]), 5)
        self.assertNotIn("mask", full["trace"]["fields"])
        self.assertEqual(
            jam["assessment"]["comparison"]["candidates"], ["Conveyor jam"]
        )
        self.assertEqual(jam["assessment"]["disposition"], "Inspect candidate")

    def test_nearest_example_cannot_overrule_disagreement(self):
        from lab.neuro.incidents import DEMO, review, synthetic

        pairs = list(synthetic(DEMO))[:200]
        cases = [
            ([], "Outside simulated examples"),
            (["Conveyor jam"], "Reference comparison disagrees"),
            (["Quality loss", "Pumping loss"], "Multiple plausible matches"),
        ]
        for choices, reason in cases:
            with patch("lab.neuro.incidents.index") as mock:
                mock.return_value.query.return_value = {"candidates": choices}
                result = review(pairs)["incidents"][0]["assessment"]
            self.assertEqual(result["disposition"], "Review unknown")
            self.assertIn(reason, result["reasons"])

    def test_recompute_export_and_detect_changes_to_results_or_samples(self):
        import json

        from lab.neuro.evidence import verify
        from lab.neuro.incidents import review
        from lab.pilot.onset import aligned

        self.samples(50, range(15, 25))
        obj = json.loads(
            json.dumps(review(aligned(self.path, self.base), include_trace=True))
        )
        self.assertTrue(verify(obj)["matches"])
        obj["incidents"][0]["assessment"]["disposition"] = "ok"
        self.assertEqual(verify(obj)["changed_sections"], ["incidents"])
        obj["trace"]["observed"][40][7] = 1
        self.assertIn("provenance", verify(obj)["changed_sections"])
        for invalid in [True, -3, None, "1", float("nan")]:
            obj["trace"]["reference"][30][1] = invalid
            with self.assertRaises(ValueError):
                verify(obj)
