from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPResponse
from io import BytesIO
from pathlib import Path
import sqlite3
from unittest import TestCase
from unittest.mock import Mock, patch

from cluster import MAX_REPLY_BYTES, Cluster, Conflict, Unavailable, request
from demo import lab
from node import FIELD


class ReplyTests(TestCase):
    def exchange(self, status, body, *, value=None, length=None):
        # Exercise real HTTPResponse framing without another server process.
        size = len(body) if length is None else length
        header = f"HTTP/1.1 {status} Test\r\nContent-Length: {size}\r\n\r\n"
        sock = Mock()
        sock.makefile.return_value = BytesIO(header.encode() + body)
        response = HTTPResponse(sock)
        response.begin()
        with patch("cluster.HTTPConnection") as connection:
            connection.return_value.getresponse.return_value = response
            return request(5001, "/samples/pump/1", value)

    def test_only_explicit_misses_can_trigger_repair(self):
        body = b'{"error":"missing"}'
        self.assertEqual(self.exchange(404, body), ("missing", None))
        self.assertEqual(self.exchange(404, body, value=0), ("offline", None))
        for invalid in (b"", b"<html>", b'{"error":"route"}', b'{"error":"x","error":"missing"}'):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.exchange(404, invalid), ("offline", None))

    def test_validate_status_and_complete_body_before_counting_a_reply(self):
        reading = b'{"vibration_um_s":0}'
        self.assertEqual(self.exchange(201, reading, value=0), ("stored", 0))
        self.assertEqual(self.exchange(201, reading), ("offline", None))
        self.assertEqual(self.exchange(200, reading, length=len(reading) + 1), ("offline", None))
        padded = reading.ljust(MAX_REPLY_BYTES)
        self.assertEqual(self.exchange(200, padded), ("stored", 0))
        self.assertEqual(self.exchange(200, padded + b"x"), ("offline", None))
        with self.assertRaises(Conflict):
            self.exchange(200, reading, value=1)


class ReplicaTests(TestCase):
    def test_inspection_leaves_a_partial_write_untouched_after_restart(self):
        with lab() as group:
            client = group.client()
            group.stop("b")
            group.stop("c")
            with self.assertRaises(Unavailable):
                client.write("fan", 7, 0)
            with self.assertRaises(Unavailable):
                client.read("fan", 7, repair=False)
            group.start("b")
            group.start("c")
            client = group.client()
            observed = client.read("fan", 7, repair=False)
            self.assertEqual(observed.value, 0)
            self.assertEqual(observed.copies, ("a",))
            self.assertEqual(observed.missing, ("b", "c"))
            self.assertEqual(observed.repaired, ())
            self.assertEqual(observed.offline, ())
            for name in "bc":
                self.assertEqual(request(group.ports[name], "/samples/fan/7")[0], "missing")
            self.assertEqual(client.read("fan", 7).repaired, ("b", "c"))
            self.assertEqual(len(client.read("fan", 7, repair=False).copies), 3)

    def test_inspection_requires_a_boolean_and_rejects_conflicts(self):
        db = Cluster({"a": 5001, "b": 5002, "c": 5003})
        answers = {5001: ("stored", 3), 5002: ("stored", 4), 5003: ("missing", None)}
        with patch("cluster.request", side_effect=lambda port, path, value: answers[port]) as contact:
            with self.assertRaises(ValueError):
                db.read("fan", 1, repair="false")
            contact.assert_not_called()
            with self.assertRaises(Conflict):
                db.read("fan", 1, repair=False)
            self.assertEqual(contact.call_count, 3)
            self.assertTrue(all(call.args[2] is None for call in contact.call_args_list))

    def test_restart_repair_and_disk_persistence(self):
        with lab() as group:
            db = group.client()
            group.stop("b")
            self.assertEqual(db.write("pump", 42, 0).offline, ("b",))
            group.start("b")
            recovered = group.client()
            self.assertEqual(recovered.read("pump", 42).repaired, ("b",))
            self.assertEqual(recovered.read("pump", 42).repaired, ())
            for name in "abc":
                group.stop(name)
                group.start(name)
            self.assertEqual(len(group.client().read("pump", 42).copies), 3)

    def test_unknown_and_unavailable_are_distinct(self):
        with lab() as group:
            db = group.client()
            self.assertIsNone(db.read("fan", 7).value)
            group.stop("a")
            group.stop("c")
            with self.assertRaises(Unavailable):
                db.read("fan", 7)
            with self.assertRaises(Unavailable):
                db.write("fan", 7, 1)
            # A failed write may be present. Retrying the same value is safe.
            group.start("c")
            self.assertEqual(len(group.client().write("fan", 7, 1).copies), 2)
            group.start("a")
            self.assertEqual(group.client().read("fan", 7).repaired, ("a",))

    def test_concurrent_retries_leave_one_row_per_replica(self):
        with lab() as group:
            db = group.client()
            with ThreadPoolExecutor(max_workers=4) as pool:
                reports = list(pool.map(lambda _: db.write("pump", 1, 720), range(24)))
            self.assertTrue(all(len(r.copies) == 3 for r in reports))
            for name in "abc":
                path = Path(group.directory, name + ".sqlite")
                conn = sqlite3.connect(path)
                try:
                    self.assertEqual(conn.execute("SELECT * FROM samples").fetchall(), [("pump", 1, 720)])
                finally:
                    conn.close()

    def test_conflicting_retry_does_not_overwrite(self):
        with lab() as group:
            db = group.client()
            db.write("fan", 1, 7)
            with self.assertRaises(Conflict):
                db.write("fan", 1, 8)
            self.assertEqual(db.read("fan", 1).value, 7)

    def test_divergence_blocks_repair_even_with_one_missing(self):
        with lab() as group:
            path = "/samples/x/1"
            request(group.ports["a"], path, 3)
            request(group.ports["b"], path, 4)
            with self.assertRaises(Conflict):
                group.client().read("x", 1)
            self.assertEqual(request(group.ports["c"], path)[0], "missing")

    def test_repair_failure_is_visible(self):
        db = Cluster({"a": 5001, "b": 5002, "c": 5003})

        def respond(port, path, value):
            if port == 5001:
                return ("missing" if value is None else "offline"), None
            return "stored", 14

        with patch("cluster.request", side_effect=respond):
            result = db.read("sensor", 8)
            self.assertEqual(result.value, 14)
            self.assertEqual(result.repaired, ())
            self.assertEqual(result.missing, ("a",))

    def test_expansion_only_moves_keys_to_new_node(self):
        ports = dict(zip("abcde", range(5000, 5005)))
        bigger = Cluster(ports)
        smaller = Cluster({n: ports[n] for n in "abcd"})
        reverse = Cluster(dict(reversed(list(ports.items()))))
        moved = 0
        for seq in range(2000):
            old = smaller.owners("x", seq)
            new = bigger.owners("x", seq)
            self.assertEqual(new, reverse.owners("x", seq))
            self.assertEqual(len(set(new)), 3)
            self.assertEqual(tuple(n for n in new if n != "e"), old[:3 - int("e" in new)])
            moved += new != old
        self.assertTrue(0 < moved < 2000)

    def test_only_three_owners_receive_the_sample(self):
        with lab("abcde") as group:
            db = group.client()
            active = db.owners("fan", 1)
            self.assertEqual(db.write("fan", 1, 16).copies, active)
            for n, port in group.ports.items():
                state, _ = request(port, "/samples/fan/1")
                self.assertEqual(state, "stored" if n in active else "missing")

    def test_node_validation(self):
        with lab("a") as group:
            for body, code in [('{"extra":1}', 400), ('bad', 400),
                               ('{"vibration_um_s":2,"vibration_um_s":3}', 400),
                               ('{"' + FIELD + '":true}', 400), ('x' * 257, 413)]:
                conn = HTTPConnection("127.0.0.1", group.ports["a"], timeout=2)
                try:
                    conn.request("PUT", "/samples/fan/1", body)
                    self.assertEqual(conn.getresponse().status, code)
                finally:
                    conn.close()
            self.assertEqual(request(group.ports["a"], "/samples/fan/1")[0], "missing")

    def test_reject_invalid_placement_and_samples(self):
        for ports in [{"x": 1}, {"a": 1, "b": 1, "c": 2}, {"x": 0, "y": 1, "z": 2}]:
            with self.assertRaises(ValueError):
                Cluster(ports)
        db = Cluster(dict(a=1,b=2,c=3))
        for key in [("fan", -1), ("", 2), ("fan", True), ("fan/7", 1)]:
            with self.assertRaises(ValueError):
                db.owners(*key)
        for value in [None, True, -1, 2.5, 10**12]:
            with self.assertRaises(ValueError):
                db.write("fan", 1, value)
