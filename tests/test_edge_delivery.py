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

    def test_manual_entries_and_sensor_errors_cannot_resolve_recorder_outage(self):
        from unittest.mock import patch

        with patch("time.time", return_value=self.t):
            self.deliver(dump(dict(t=self.t, version=1, reading=point())).encode())
        with patch("time.time", return_value=self.t + 40):
            self.s.call("ingest", dict(asset="M", t=self.t + 40, reading=point()))
            self.assertEqual(self.s.tick(), 1)
        for dt in (50, 60, 70, 80, 90, 100):
            with patch("time.time", return_value=self.t + dt):
                self.deliver(
                    dump(
                        dict(
                            t=self.t + dt, version=1, reading=point(flags=int(dt == 70))
                        )
                    ).encode()
                )
                link = next(j for j in self.s.jobs() if j["source"] == "watchdog")
                self.assertEqual(link["status"], "Closed" if dt == 100 else "Review")

    def test_first_receipt_survives_ack_loss_and_rejected_intervals(self):
        from unittest.mock import patch

        def send(stamp):
            return self.deliver(
                dump(dict(t=stamp, version=1, reading=point())).encode()
            )

        with patch("time.time", return_value=self.t + 15):
            send(self.t)
        self.assertEqual(send(self.t), b"OK")
        with self.assertRaises(ValueError):
            send(self.t + 3)
        self.assertEqual(
            self.s.many("SELECT * FROM deliveries"),
            [dict(asset="M", t=self.t, received=self.t + 15)],
        )
        self.s.call("ingest", dict(asset="M", t=self.t + 10, reading=point()))
        self.assertEqual(self.s.one("SELECT count(*) n FROM deliveries")["n"], 1)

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


class Buffer(unittest.TestCase):
    def setUp(self):
        self.q = edge.Spool(":memory:")
        self.addCleanup(self.q.db.close)

    def test_batch_rollback_and_neighbors(self):
        def row(t):
            return dict(t=t, version=1, reading=point())

        self.assertEqual(self.q.put_many("D", [row(40), row(20), row(20)]), 2)
        for bad in [
            row(25),
            row(35),
            dict(row(40), version=2),
            dict(row(100), reading={}),
        ]:
            with self.assertRaises(ValueError):
                self.q.put_many("D", [row(60), bad])
            self.assertEqual(
                self.q.db.execute("SELECT COUNT(*) FROM spool").fetchone()[0], 2
            )
        self.assertEqual(self.q.put_many("D", [row(30), row(40)]), 1)
        self.assertTrue(self.q.put("E", 25, 1, point()))

    def test_per_device_backpressure_preserves_retries_and_originals(self):
        from unittest.mock import patch

        with patch.dict("os.environ", FLEET_QUEUE_MAX_ROWS="2"):
            q = edge.Spool(":memory:")
        self.addCleanup(q.db.close)
        q.put("D", 10, 1, point())
        with self.assertRaisesRegex(RuntimeError, "queue full"):
            q.put_many("D", [dict(t=t, reading=point(), version=1) for t in (20, 30)])
        self.assertTrue(q.put("D", 20, 1, point()))
        self.assertFalse(q.put("D", 10, 1, point()))
        self.assertTrue(q.put("E", 10, 1, point()))
        self.assertEqual(
            list(q.db.execute("SELECT t FROM spool WHERE device='D' ORDER BY t")),
            [(10,), (20,)],
        )
        with self.assertRaises(ValueError):
            edge.Spool(":memory:", max_pending=False)

    def test_queue_status_matches_collector_cutoffs_without_leaking_payloads(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with (
            TemporaryDirectory() as tmp,
            patch.dict("os.environ", FLEET_QUEUE_DAYS="1"),
        ):
            path = Path(tmp) / "queue #1"
            with self.assertRaises(FileNotFoundError):
                edge.queue_status(path)
            disk = edge.Spool(path)
            try:
                now = 90000
                for key, offset in [("D", -86401), ("D", 11), ("A", -86400), ("A", 10)]:
                    disk.put(key, now + offset, 1, point())
                audit = edge.queue_status(path, now=now)
                self.assertEqual(audit["pending"], 4)
                a, d = audit["devices"]
                self.assertFalse(a["blocked"])
                self.assertEqual(
                    (d["expired"], d["ahead_of_clock"], d["expires_in_s"]), (1, 1, -1)
                )
                self.assertEqual(edge.queue_status(path, "D", now=now)["devices"], [d])
                self.assertNotIn("rpm", dump(audit))
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            finally:
                disk.db.close()

    def test_writer_during_network_io_cannot_backfill_a_reserved_interval(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "q"
            a, b = edge.Spool(path), edge.Spool(path)
            try:
                a.put("D", 20, 1, point())
                a.put("D", 50, 1, point())

                def write_while_sending(*args):
                    with self.assertRaisesRegex(ValueError, "forwarding"):
                        b.put("D", 10, 1, point())
                    b.put("D", 30, 1, point())

                with patch.object(edge, "HTTPSConnection") as conn:
                    resp = conn.return_value.getresponse.return_value
                    resp.status = 200
                    resp.read.return_value = b"OK"
                    conn.return_value.request.side_effect = write_while_sending
                    self.assertEqual(
                        a.send("D", "00" * 32, "https://fixture.invalid", limit=2),
                        {"sent": 2},
                    )
                self.assertEqual(a._head("D")[0], 50)
                self.assertFalse(b.put("D", 50, 1, point()))
                with self.assertRaises(ValueError):
                    b.put("D", 55, 1, point())
            finally:
                a.db.close()
                b.db.close()

    def test_transient_retry_budget_is_shared_and_rejections_stop_immediately(self):
        from unittest.mock import Mock, patch

        for t in (10, 20):
            self.q.put("D", t, 1, point())

        def deliver():
            return self.q.send("D", "00" * 32, "https://fixture.invalid", retries=2)

        ok = Mock(status=200)
        ok.read.return_value = b"OK"
        with (
            patch.object(edge, "HTTPSConnection") as conn,
            patch.object(time, "sleep") as sleep,
        ):
            h = conn.return_value
            h.getresponse.side_effect = [
                Mock(status=503),
                TimeoutError(),
                ok,
                ConnectionResetError(),
            ]
            with self.assertRaises(ConnectionError):
                deliver()
            self.assertEqual(self.q._head("D")[0], 20)
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(h.close.call_count, 4)
            self.assertEqual(h.request.call_args_list[0], h.request.call_args_list[2])
            h.getresponse.side_effect = [Mock(status=403)]
            with self.assertRaises(RuntimeError):
                deliver()
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual(self.q._head("D")[0], 20)
