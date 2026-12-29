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
