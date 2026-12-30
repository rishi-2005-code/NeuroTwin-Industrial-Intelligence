import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from lab.fleet import security
from lab.fleet.store import Store

PASSWORD = "synthetic fixture only"


class Recovery(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.site = Store(self.root / "source.sqlite")
        self.addCleanup(self.site.db.close)
        self.site.sql("PRAGMA journal_mode=WAL")
        self.site.call("register", dict(id="P", name="Pump", site="X", family="Test"))
        self.dest = self.root / "restored.sqlite"
        self.archive = self.root / "snap" / "site.enc"

    def test_wal_snapshot_round_trip_does_not_modify_live_journal_mode(self):
        report = security.backup(self.site, self.archive, PASSWORD)
        self.assertEqual(self.site.sql("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(report["journal_head"], self.site.audit()["head"])
        self.assertEqual(self.archive.stat().st_mode & 0o077, 0)
        security.restore(self.archive, self.dest, PASSWORD)
        copy = Store(self.dest)
        self.addCleanup(copy.db.close)
        self.assertEqual(copy.asset("P"), self.site.asset("P"))
        self.assertEqual(copy.audit()["entries"][0]["prev"], report["journal_head"])

    def test_failed_flush_and_existing_archive_never_publish_partial_data(self):
        with (
            patch.object(security.os, "fsync", side_effect=OSError("full")),
            self.assertRaises(OSError),
        ):
            security.backup(self.site, self.archive, PASSWORD)
        self.assertEqual(list(self.archive.parent.iterdir()), [])
        self.archive.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            security.backup(self.site, self.archive, PASSWORD)
        self.assertEqual(self.archive.read_bytes(), b"keep")
        self.assertEqual(list(self.archive.parent.iterdir()), [self.archive])

    def test_uncommitted_writes_cannot_be_archived(self):
        with self.site.db:
            self.site.sql("BEGIN IMMEDIATE")
            with self.assertRaises(ValueError):
                security.backup(self.site, self.archive, PASSWORD)
        self.assertFalse(self.archive.exists())

    def test_restoration_stays_private_and_rejects_collisions_and_sidecars(self):
        security.backup(self.site, self.archive, PASSWORD)
        for suffix in ("", "-wal", "-journal", "-shm"):
            blocker = Path(str(self.dest) + suffix)
            blocker.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                security.restore(self.archive, self.dest, PASSWORD)
            self.assertEqual(blocker.read_bytes(), b"keep")
            blocker.unlink()
            self.assertFalse(self.dest.exists())
        with (
            patch.object(security.os, "link", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            security.restore(self.archive, self.dest, PASSWORD)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".neurotwin-*")))
        result = security.restore(self.archive, self.dest, PASSWORD)
        self.assertEqual(self.dest.stat().st_mode & 0o077, 0)
        restored = Store(self.dest)
        self.addCleanup(restored.db.close)
        self.assertEqual(restored.audit()["head"], result["journal_head"])

    def test_truncated_archive_never_creates_destination(self):
        self.archive.parent.mkdir()
        self.archive.write_bytes(b"ECUT1" + bytes(20))
        with self.assertRaises(ValueError):
            security.restore(self.archive, self.dest, PASSWORD)
        self.assertFalse(self.dest.exists())

    def test_rehearsal_matches_external_head_without_writing_site_or_archive(self):
        report = security.backup(self.site, self.archive, PASSWORD)
        before = self.archive.read_bytes()
        check = security.check_backup(
            self.archive, PASSWORD, expected_head=report["journal_head"]
        )
        self.assertEqual(
            (check["assets"], check["samples"], check["newest_sample"]), (1, 0, None)
        )
        self.assertTrue(check["anchor_checked"])
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(self.site.audit()["head"], report["journal_head"])
        for fn, args in [(security.check_backup, ()), (security.restore, (self.dest,))]:
            with self.assertRaisesRegex(ValueError, "journal head"):
                fn(self.archive, *args, PASSWORD, expected_head="genesis")
        self.assertFalse(self.dest.exists())
        self.archive.write_bytes(before[:-5])
        with self.assertRaises(ValueError):
            security.check_backup(self.archive, PASSWORD)

    def test_restoring_an_older_backup_cannot_reactivate_partner_access(self):
        import time

        from lab.water.access import feed

        with patch.dict("os.environ", NT_TENANT="mill"):
            s = Store()
            self.addCleanup(s.db.close)
            s.call("register", dict(id="A", site="West", family="F", name="Pump"))
            t = int(time.time()) + 3600
            s.call(
                "agreement", dict(plan="Pilot", assets=1, expires=t, reference="test")
            )
            opts = dict(
                client="OEM",
                site="West",
                assets=[dict(asset="A", external="EXT")],
                expires=t,
            )
            auth = "Bearer " + s.call("oem_grant", opts)["token"]
            security.backup(s, self.archive, PASSWORD)
            self.assertEqual(
                security.check_backup(self.archive, PASSWORD)["revoked_oem_grants"], 1
            )
            self.assertEqual(feed(s, auth)["equipment"][0]["equipment"], "EXT")
            s.call("oem_revoke", dict(client="OEM"))
            self.assertEqual(
                security.restore(self.archive, self.dest, PASSWORD)[
                    "revoked_oem_grants"
                ],
                1,
            )
            new = Store(self.dest)
            self.addCleanup(new.db.close)
            with self.assertRaises(PermissionError):
                feed(new, auth)
            self.assertTrue(new.audit()["head"])

    def test_legacy_archives_without_partner_table(self):
        self.site.sql("DROP TABLE partners")
        security.backup(self.site, self.archive, PASSWORD)
        self.assertEqual(
            security.check_backup(self.archive, PASSWORD)["revoked_oem_grants"], 0
        )
