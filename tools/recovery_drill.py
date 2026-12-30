"""Exercise a lost acknowledgement, restart and recovery on a disposable TLS site."""

import json
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

from lab.fleet import edge, security, telemetry
from lab.fleet.http import server
from lab.fleet.store import Store


@contextmanager
def collector(site, root):
    cert, key = root / "test.crt", root / "test.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    context = ssl.create_default_context(cafile=str(cert))
    with server(site, 0, cert=cert, key=key) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"https://127.0.0.1:{http.server_port}/edge", context
        finally:
            http.shutdown()
            thread.join()


class LostReply(ConnectionError):
    pass


class Interrupted(edge.Spool):
    @staticmethod
    def _post(*args):
        # Inject failure only after a successful HTTPS exchange and before local deletion.
        edge.Spool._post(*args)
        raise LostReply()


def replay(site, root, secret, end):
    path = root / "queue.sqlite"
    batch = [
        dict(
            t=end - (59 - i) * 60,
            version=1,
            reading=dict(
                seconds=60,
                rpm=1480,
                temp_c=40,
                kw=2,
                amps=5,
                vibration_mg=8 + i % 3,
                flags=2 if i == 40 else 0,
            ),
        )
        for i in range(60)
        if i != 20
    ]
    with collector(site, root) as (url, tls):
        spool = Interrupted(path, max_pending=60)
        with closing(spool.db):
            spool.put_many("D1", batch)
            try:
                spool.send("D1", secret, url, tls)
            except LostReply:
                pass
            else:
                raise RuntimeError("Lost acknowledgement was not exercised")
        pending = edge.queue_status(path)["pending"]
        if pending != 59 or site.one("SELECT count(*) n FROM samples")["n"] != 1:
            raise RuntimeError("Expected one committed sample and an intact queue")
        reopened = edge.Spool(path, max_pending=60)
        with closing(reopened.db):
            sent = reopened.send("D1", secret, url, tls)["sent"]
        if sent != pending or edge.queue_status(path)["pending"]:
            raise RuntimeError("Queue did not drain after restart")


def drill():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        db, archive, recovered = (
            root / "site.sqlite",
            root / "site.enc",
            root / "fresh.sqlite",
        )
        end = int(time.time()) - 60
        password = secrets.token_urlsafe(32)
        site = Store(db)
        with closing(site.db):
            site.sql("PRAGMA journal_mode=WAL")
            site.call(
                "register",
                dict(
                    id="P1",
                    name="Fixture",
                    site="Lab",
                    family="Pump",
                    expected_seconds=60,
                ),
            )
            replay(site, root, edge.pair(site, "D1", "P1", 1), end)
            before = telemetry.site_report(db, hours=1, end=end)
            head = security.backup(site, archive, password)["journal_head"]
        check = security.check_backup(archive, password, expected_head=head)
        restored = security.restore(archive, recovered, password, expected_head=head)
        after = telemetry.site_report(recovered, hours=1, end=end)
        copy = Store(recovered)
        with closing(copy.db):
            if (
                copy.audit()["head"] != restored["journal_head"]
                or copy.one("SELECT enabled FROM devices WHERE id='D1'")["enabled"]
            ):
                raise RuntimeError("Recovery boundary failed")
        row = after["assets"][0]
        if (
            before != after
            or check["samples"] != 59
            or row["delivery"]["measured"] != 59
            or row["seconds"]
            != dict(valid=3480, missing=60, flagged=60, cadence=0, other_source=0)
            or set(row["issues"]) != {"Coverage", "Delivery lag"}
        ):
            raise RuntimeError(
                "Unexpected sample, receipt or coverage evidence after recovery"
            )
        return dict(
            synthetic=True,
            transport="HTTPS loopback",
            lost_replies=1,
            recovered_samples=check["samples"],
            disabled_devices=check["disabled_devices"],
            seconds=row["seconds"],
            issues=row["issues"],
            report_preserved=True,
        )


if __name__ == "__main__":
    print(json.dumps(drill(), indent=2))
