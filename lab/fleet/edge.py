"""Authenticated recorder transport, durable forward queue and host-verified A/B releases."""

import hashlib
import hmac
import json
import os
import random
import secrets
import sqlite3
import time
from http.client import HTTPSConnection, IncompleteRead
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization

from ..release import verify
from .store import code, count, dump


def mac(secret, data):
    return hmac.new(bytes.fromhex(secret), data, hashlib.sha256).hexdigest()


def pair(s, device, asset, version, rotate=False):
    if s.demo:
        raise ValueError("No device connections in demo mode")
    secret = secrets.token_hex(32)
    with s.lock, s.db:
        s.sql("BEGIN IMMEDIATE")
        s.asset(asset)
        if rotate:
            old = s.one(
                "SELECT * FROM devices WHERE id=? AND asset=?", (code(device), asset)
            )
            if old["enabled"] or old["version"] > version:
                raise ValueError("Disable first and check installed version")
            s.sql("DELETE FROM releases WHERE device=?", (device,))
            s.sql("DELETE FROM devices WHERE id=?", (device,))
        s.sql(
            "INSERT INTO devices VALUES(?,?,?,?,?,?,1)",
            (code(device), asset, secret, 0, count(version), 0),
        )
        s.log("host", "pair", asset, device)
    return secret


def stage(s, device, image, sbom, key, bundle):
    with s.lock, s.db:
        s.sql("BEGIN IMMEDIATE")
        row = s.one("SELECT * FROM devices WHERE id=? AND enabled=1", (device,))
        public = serialization.load_pem_public_key(key.read_bytes())
        fields = verify(
            image,
            "wireless",
            row["version"],
            sbom,
            public,
            json.loads(bundle.read_text()),
        )
        blob = image.read_bytes()
        if (
            hashlib.sha256(blob).hexdigest() != fields["sha256"]
            or not 0 < fields["version"] <= 2147483647
            or len(blob) > 0x140000
            or blob[0] != 0xE9
        ):
            raise ValueError("Unsupported ESP32 image")
        s.sql(
            "INSERT OR REPLACE INTO releases VALUES(?,?,?,?,?,'Staged')",
            (device, fields["version"], fields["sha256"], dump(fields), blob),
        )
        s.log("host", "stage", row["asset"], fields)
    return fields


def authorize(s, device, version):
    with s.lock, s.db:
        if not s.sql(
            "UPDATE releases SET state='Approved' WHERE device=? AND state='Staged' AND version=?",
            (device, version),
        ).rowcount:
            raise ValueError("Stage this exact version first")
        s.log("host", "authorize", detail=[device, version])


def parse_json(data):
    """A repeated field could change a reading depending on the decoder."""

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Repeated recorder field")
        return obj

    try:
        return json.loads(data, object_pairs_hook=unique)
    except RecursionError as exc:
        raise ValueError("Recorder data nested too deeply") from exc


def packet(p, *, allow_fetch=False):
    from .analysis import reading

    if not isinstance(p, dict) or type(p.get("t")) is not int or not 0 < p["t"] < 2**63:
        raise ValueError("Expected a positive UTC second")
    if set(p) == {"t", "version", "reading"}:
        reading(p["reading"])
    elif allow_fetch and set(p) == {"t", "version", "fetch"}:
        if not count(p["fetch"]):
            raise ValueError("Expected a release version")
    else:
        raise ValueError("Unexpected recorder fields")
    count(p["version"])
    return p


def retention_seconds():
    days = int(os.getenv("FLEET_QUEUE_DAYS", "7"))
    if not 1 <= days <= 31:
        raise ValueError("Retention must be 1 to 31 days")
    return days * 86400


def queue_status(path, device=None, *, now=None):
    """Inspect a queue without creating it or returning any measurement values."""
    from contextlib import closing
    from pathlib import Path

    now = int(time.time()) if now is None else now
    ttl = retention_seconds()
    where = " WHERE device=?" if device is not None else ""
    args = (code(device),) if device is not None else ()
    query = (
        """SELECT device,count(*),min(t),max(t),sum(length(payload)),
             sum(t<?),sum(t>?) FROM spool"""
        + where
        + " GROUP BY device ORDER BY device"
    )
    with closing(
        sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        result = []
        for key, n, oldest, latest, size, expired, future in db.execute(
            query, (now - ttl, now + 10, *args)
        ):
            result.append(
                dict(
                    device=key,
                    pending=n,
                    payload_bytes=size,
                    oldest=oldest,
                    newest=latest,
                    oldest_age_s=now - oldest,
                    expires_in_s=oldest + ttl - now,
                    expired=expired,
                    ahead_of_clock=future,
                    blocked=bool(expired or future),
                )
            )
        return dict(
            as_of=now,
            retention_s=ttl,
            pending=sum(d["pending"] for d in result),
            devices=result,
        )


def receive(s, device, signature, body):
    """Idempotent POST. The signed timestamp is the end of a non-overlapping measurement."""
    if s.demo or len(body) > 8192:
        raise PermissionError("Collector unavailable")
    with s.lock, s.db:
        s.sql("BEGIN IMMEDIATE")
        d = s.one(
            "SELECT * FROM devices WHERE id=? AND enabled=1", (code(device),), False
        )
        if not d or not hmac.compare_digest(mac(d["secret"], body), signature):
            raise PermissionError("Unknown identity")
        p = packet(parse_json(body), allow_fetch=True)
        t = p["t"]
        now = int(time.time())
        if now - t > retention_seconds() or t > now + 10:
            raise ValueError("Clock or queue outside allowed window")
        version = count(p["version"])
        from ..water.access import guard

        guard(s, device, version, now)
        uid = hashlib.sha256(device.encode() + b":" + body).hexdigest()
        if p.get("fetch"):
            r = s.one(
                "SELECT * FROM releases WHERE device=? AND version=? AND state='Approved'",
                (device, p["fetch"]),
            )
            if version != d["version"] or version >= r["version"] or now - t > 90:
                raise PermissionError("Update unavailable")
            return r["image"]
        if t <= d["last"]:
            if s.one(
                "SELECT 1 FROM samples WHERE uid=? AND asset=? AND t=? AND source=?",
                (uid, d["asset"], t, "edge:" + device),
                False,
            ):
                return b"OK"
            raise ValueError("Old or conflicting sample")
        if version != d["version"]:
            if (
                version < d["version"]
                or not s.sql(
                    "UPDATE releases SET state='Reported' WHERE device=? AND version=? AND state='Approved'",
                    (device, version),
                ).rowcount
            ):
                raise ValueError("Review firmware identity")
            s.log(device, "firmware-reported", d["asset"], version)
        s.add(d["asset"], t, p["reading"], "edge:" + device, uid)
        s.sql(
            "INSERT INTO deliveries(asset,t,received) VALUES(?,?,?)",
            (d["asset"], t, now),
        )
        s.sql(
            "UPDATE devices SET last=?,version=?,online=? WHERE id=?",
            (t, version, now, device),
        )
        r = s.one(
            "SELECT version,digest FROM releases WHERE device=? AND state='Approved' AND version>?",
            (device, version),
            False,
        )
        if r and now - t <= 60:
            descriptor = f"{device}:{r['version']}:{r['digest']}"
            return (descriptor + ":" + mac(d["secret"], descriptor.encode())).encode()
        return b"OK"


class Spool:
    """Local disk store-and-forward for a recorder gateway. Never overwrite unacknowledged data."""

    def __init__(self, path, *, max_pending=None):
        # A deployment limit is optional for compatibility with existing queues.
        if max_pending is None and "FLEET_QUEUE_MAX_ROWS" in os.environ:
            max_pending = int(os.environ["FLEET_QUEUE_MAX_ROWS"])
        if max_pending is not None and not count(max_pending):
            raise ValueError("Expected a positive queue limit")
        self.max_pending = max_pending
        if str(path) != ":memory:":
            from pathlib import Path

            if not Path(path).exists():
                Path(path).touch(mode=0o600, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS spool(device TEXT,t INTEGER,payload BLOB,PRIMARY KEY(device,t))"
        )

        self.db.execute(
            "CREATE TABLE IF NOT EXISTS forwarding(device TEXT PRIMARY KEY, through_t INTEGER NOT NULL)"
        )

    def put(self, device, t, version, point):
        return bool(self.put_many(device, [dict(t=t, version=version, reading=point)]))

    def put_many(self, device, rows):
        """Accept the entire file or nothing, including conflicts with older batches."""
        code(device)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
            raise ValueError("Supply 1 to 10,000 interval records per batch")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            added = sum(self._insert(device, packet(row)) for row in rows)
            if added and self.max_pending is not None:
                pending = self.db.execute(
                    "SELECT count(*) FROM spool WHERE device=?", (device,)
                ).fetchone()[0]
                if pending > self.max_pending:
                    raise RuntimeError(
                        "Device queue full. Preserve the input and drain pending records first."
                    )
            return added

    def _insert(self, device, row):
        t = row["t"]
        payload = dump(row).encode()
        if len(payload) > 8192:
            raise ValueError("Packet exceeds collector limit")
        before = self.db.execute(
            "SELECT t,payload FROM spool WHERE device=? AND t<=? ORDER BY t DESC LIMIT 1",
            (device, t),
        ).fetchone()
        if before and before[0] == t:
            if before[1] != payload:
                raise ValueError("Conflicting queued snapshot")
            return 0
        boundary = self.db.execute(
            "SELECT through_t FROM forwarding WHERE device=?", (device,)
        ).fetchone()
        if boundary and t - boundary[0] + 1e-6 < row["reading"]["seconds"]:
            raise ValueError("Measurement predates or overlaps a forwarding attempt")
        after = self.db.execute(
            "SELECT t,payload FROM spool WHERE device=? AND t>? ORDER BY t LIMIT 1",
            (device, t),
        ).fetchone()
        if (before and t - before[0] + 1e-6 < row["reading"]["seconds"]) or (
            after and after[0] - t + 1e-6 < parse_json(after[1])["reading"]["seconds"]
        ):
            raise ValueError("Overlapping queued measurement")
        self.db.execute("INSERT INTO spool VALUES(?,?,?)", (device, t, payload))
        return 1

    def _head(self, device):
        # A lost reply may still mean the collector committed this interval.
        # Reserve its time before releasing the database for network I/O.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT t,payload FROM spool WHERE device=? ORDER BY t LIMIT 1",
                (device,),
            ).fetchone()
            if row:
                t, body = row
                if packet(parse_json(body))["t"] != t or len(body) > 8192:
                    raise ValueError("Queued packet does not match its record")
                self.db.execute(
                    """INSERT INTO forwarding VALUES(?,?) ON CONFLICT(device)
                    DO UPDATE SET through_t=max(through_t,excluded.through_t)""",
                    (device, t),
                )
            return row

    @staticmethod
    def _post(u, device, body, secret, context):
        h = HTTPSConnection(u.hostname, u.port or 443, timeout=10, context=context)
        try:
            h.request(
                "POST",
                u.path or "/edge",
                body,
                {
                    "X-Device": device,
                    "X-MAC": mac(secret, body),
                    "Content-Type": "application/json",
                },
            )
            r = h.getresponse()
            if r.status in (408, 429, 500, 502, 503, 504):
                raise ConnectionError(
                    f"Temporary collector status {r.status}. Kept queued."
                )
            if r.status != 200:
                raise RuntimeError("Gateway upload rejected. Kept queued.")
            if r.read(512) != b"OK":
                raise RuntimeError("Review pending device update")
        finally:
            h.close()

    def send(self, device, secret, url, context=None, limit=1000, *, retries=0):
        """Use a single retry budget across all records in the batch."""
        if count(retries) > 5 or not 1 <= count(limit) <= 1000:
            raise ValueError("Choose 1–1000 records and at most five retries")
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username is not None
            or u.password is not None
            or u.port == 0
            or u.query
            or u.fragment
        ):
            raise ValueError("Expected HTTPS collector URL")
        sent = 0
        code(device)
        for _ in range(count(limit)):
            head = self._head(device)
            if not head:
                break
            t, body = head
            attempt = 0
            while True:
                try:
                    self._post(u, device, body, secret, context)
                    break
                except (ConnectionError, TimeoutError, IncompleteRead):
                    if not retries:
                        raise
                    retries -= 1
                    time.sleep(random.uniform(0.5, 1) * 2**attempt)
                    attempt += 1
            with self.db:
                sent += self.db.execute(
                    "DELETE FROM spool WHERE device=? AND t=? AND payload=?",
                    (device, t, body),
                ).rowcount
        return dict(sent=sent)
