import tempfile
import unittest
from pathlib import Path

from lab.pilot.onset import FIELDS, stream

HEADER = ",".join(("minute", *FIELDS))
NORMAL = "1,0,0,0,0,0,0,0,1,0"


class Captures(unittest.TestCase):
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
