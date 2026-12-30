"""Site operator identities and authenticated snapshots. Host OS protects live state."""

import hashlib
import hmac
import os
import secrets
import time
from contextlib import contextmanager
from pathlib import Path

import pyotp
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .store import ACCESS, Store, code


def derive(password, salt):
    if not isinstance(password, str) or not 14 <= len(password) <= 512:
        raise ValueError("Use a unique passphrase of 14–512 characters")
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2, dklen=32
    )


def enroll(s, user, role, password):
    code(user)
    if role not in {*ACCESS, "admin"} or s.demo:
        raise ValueError("Select a site role")
    seed = pyotp.random_base32()
    salt = os.urandom(16)
    digest = derive(password, salt)
    with s.lock, s.db:
        s.sql(
            "INSERT INTO users VALUES(?,?,?,?,?,?)",
            (user, role, salt.hex(), digest.hex(), seed, -1),
        )
        s.log("host", "enroll", detail=[user, role])
    return seed


def token_key(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login(s, user, password, otp):
    now = int(time.time())
    with s.lock, s.db:
        s.sql("BEGIN IMMEDIATE")
        # Global throttle includes unknown accounts. Local operator endpoint only.
        if (
            s.sql(
                "SELECT count(*) FROM journal WHERE action='denied' AND t>?",
                (now - 60,),
            ).fetchone()[0]
            >= 10
        ):
            raise PermissionError("Too many attempts")
        row = s.one("SELECT * FROM users WHERE name=?", (code(user),), False)
        valid = False
        try:
            k = derive(password, bytes.fromhex(row["salt"]) if row else bytes(16))
            valid = (
                row
                and hmac.compare_digest(k.hex(), row["verifier"])
                and row["last"] < now // 30
                and isinstance(otp, str)
                and otp.isdigit()
                and len(otp) == 6
                and pyotp.TOTP(row["seed"]).verify(otp, for_time=now)
            )
        except ValueError:
            pass
        if valid:
            token = secrets.token_urlsafe(32)
            s.sql("DELETE FROM sessions WHERE until<=?", (now,))
            s.sql("UPDATE users SET last=? WHERE name=?", (now // 30, user))
            s.sql(
                "INSERT INTO sessions VALUES(?,?,?)",
                (token_key(token), user, now + 1800),
            )
            s.log(user, "login")
            return dict(token=token, role=row["role"], user=user)
        s.log(user, "denied")
    raise PermissionError("Check credentials or wait for a fresh code")


def identify(s, token):
    if s.demo:
        return "demo", "admin"
    with s.lock:
        r = s.one(
            "SELECT u.name,u.role FROM users u JOIN sessions t ON t.name=u.name WHERE t.token=? AND t.until>?",
            (token_key(token), time.time()),
            False,
        )
    if not r:
        raise PermissionError("Sign in again")
    return r["name"], r["role"]


def logout(s, token):
    with s.lock, s.db:
        s.sql("DELETE FROM sessions WHERE token=?", (token_key(token),))


def _publish(dest, data):
    """Flush privately, then install a complete file without replacing an existing path."""
    from tempfile import NamedTemporaryFile

    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=dest.parent, prefix=".neurotwin-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.link(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    if os.name == "posix":
        fd = os.open(dest.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def backup(s, dest, password):
    salt, nonce = os.urandom(16), os.urandom(12)
    # Audit exactly the copy we archive, even when another process is recording.
    copy = Store()
    try:
        with s.lock:
            if s.db.in_transaction or s.demo:
                raise ValueError("Back up a committed site database")
            s.db.backup(copy.db)
        head = copy.audit()["head"]
        # SQLite cannot deserialize a WAL-mode image directly into memory.
        # Rebuild the snapshot in memory without changing the live journal mode.
        copy.sql("VACUUM")
        raw = copy.db.serialize()
    finally:
        copy.db.close()
    blob = AESGCM(derive(password, salt)).encrypt(nonce, raw, b"ECUT1")
    _publish(dest, b"ECUT1" + salt + nonce + blob)
    return {"bytes": len(blob), "journal_head": head}


@contextmanager
def _recover(source, password, expected_head):
    """Exercise the same in-memory recovery path for rehearsal and publication."""
    data = Path(source).read_bytes()
    if len(data) < 49 or data[:5] != b"ECUT1":
        raise ValueError("Unknown archive format")
    try:
        raw = AESGCM(derive(password, data[5:21])).decrypt(
            data[21:33], data[33:], data[:5]
        )
    except InvalidTag as e:
        raise ValueError("Incorrect passphrase or damaged file") from e
    src = Store()
    try:
        src.db.deserialize(raw)
        if src.sql("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Invalid snapshot")
        if src.one("SELECT value FROM config WHERE name='origin'")["value"] != "site":
            raise ValueError("Expected site archive")
        archived = src.audit()["head"]
        if expected_head is not None and expected_head != archived:
            raise ValueError("Archive does not match the supplied journal head")
        with src.db:
            from ..pilot.tenants import bind
            from .field import reset_installation

            bind(src)

            src.sql("DELETE FROM sessions")
            src.sql("DELETE FROM peers")
            reset_installation(src)
            src.sql("UPDATE devices SET enabled=0")
            src.sql("UPDATE releases SET state='Suspended'")
            src.sql("UPDATE outgoing SET state='Unconfirmed' WHERE state='Queued'")
            # Otherwise a grant revoked after backup could reappear on the restored host.
            revoked = 0
            if src.one(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='partners'",
                required=False,
            ):
                revoked = src.sql(
                    "UPDATE partners SET revoked=1 WHERE revoked=0"
                ).rowcount
            src.log("host", "restore", detail=dict(revoked_oem_grants=revoked))
        src.sql("VACUUM")
        if (
            src.sql("PRAGMA integrity_check").fetchone()[0] != "ok"
            or src.sql("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("Restored database failed consistency checks")
        yield src, archived, src.audit()["head"], revoked
    finally:
        src.db.close()


def check_backup(source, password, *, expected_head=None):
    with _recover(source, password, expected_head) as (src, archived, _, revoked):
        inventory = src.one("""SELECT (SELECT count(*) FROM assets) AS assets,
            (SELECT count(*) FROM samples) AS samples,
            (SELECT max(t) FROM samples) AS newest_sample,
            (SELECT count(*) FROM devices WHERE enabled=0) AS disabled_devices,
            (SELECT count(*) FROM outgoing WHERE state='Unconfirmed') AS orders_to_reconcile""")
        return dict(
            verified=True,
            revoked_oem_grants=revoked,
            journal_head=archived,
            anchor_checked=expected_head is not None,
            **inventory,
        )


def restore(source, dest, password, *, expected_head=None):
    with _recover(source, password, expected_head) as (src, _, head, revoked):
        # An old sidecar can replay state from another database when SQLite opens
        # the recovered file. Require an unused name, including its sidecars.
        if any(
            os.path.lexists(str(dest) + suffix)
            for suffix in ("-wal", "-journal", "-shm")
        ):
            raise FileExistsError("Choose a recovery path without SQLite sidecars")
        _publish(dest, src.db.serialize())
    return {
        "restored": str(dest),
        "journal_head": head,
        "revoked_oem_grants": revoked,
        "requires": "Re-pair devices, review OEM grants and reconcile unsent orders",
    }
