import time
import unittest

from lab.fleet import edge
from lab.fleet.store import Store, dump


def point(seconds=10, **values):
    return dict(
        dict(seconds=seconds, rpm=1450, temp_c=40, kw=2, amps=5, vibration_mg=9),
        **values,
    )


class Collector(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.db.close)
        self.s.call(
            "register",
            dict(id="M", family="F", site="X", name="Drive", expected_seconds=10),
        )
        self.key = edge.pair(self.s, "D", "M", 1)
        self.t = int(time.time()) - 100

    def deliver(self, b):
        return edge.receive(self.s, "D", edge.mac(self.key, b), b)

    def test_ambiguous_signed_payloads_are_rejected_before_any_write(self):
        sample = dict(t=self.t, version=1, reading=point())
        b = dump(sample).encode()
        for raw in [
            b.replace(b'"kw":2', b'"kw":0,"kw":2'),
            b.replace(b'"version":1', b'"version":2,"version":1'),
            *[
                dump(dict(sample, **kw)).encode()
                for kw in (
                    dict(t=True),
                    dict(fetch=2),
                    dict(extra=0),
                    dict(version=False),
                )
            ],
        ]:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.deliver(raw)
        self.assertFalse(self.s.recent("M"))
        self.assertEqual(self.deliver(b), b"OK")
