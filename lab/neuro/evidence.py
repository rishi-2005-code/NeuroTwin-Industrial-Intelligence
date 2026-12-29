"""Reproduce a replay from its exported measurements. No external file references."""

import hashlib
import json

import numpy as np

from ..pilot.onset import FIELDS, SWITCHES, validate_readings
from ..works.inference import FILE
from .graph import MODEL
from .matches import BANK


def fingerprints(x, ref, start):
    def digest(values):
        # Normalise negative zero because browser JSON serialisation loses its sign.
        canonical = np.asarray(values + 0.0, dtype="<f8").tobytes()
        header = f"{start}|{'|'.join(FIELDS)}".encode("ascii")
        return hashlib.sha256(header + canonical).hexdigest()

    return dict(
        observed_sha256=digest(x),
        reference_sha256=digest(ref),
        model_sha256={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (MODEL, FILE, BANK)
        },
    )


def verify(payload):
    """Re-run local inference and compare against the bundle, including abstentions."""
    from .incidents import review

    if (
        not isinstance(payload, dict)
        or payload.get("schema") != "neurotwin.incidents.v1"
    ):
        raise ValueError("Unsupported incident report")
    start = payload.get("start")
    trace = payload.get("trace")
    if (
        not isinstance(trace, dict)
        or trace.get("fields") != list(FIELDS)
        or type(start) is not int
        or not 0 <= start < 1440
    ):
        raise ValueError(
            "Use an export containing --trace and the original column order"
        )
    arrays = []
    for key in ("observed", "reference"):
        rows = trace.get(key)
        if (
            not isinstance(rows, list)
            or not 2 <= len(rows) <= 1440 - start
            or any(
                not isinstance(row, list)
                or len(row) != len(FIELDS)
                or any(type(v) not in (float, int) or not -1 <= v <= 1000 for v in row)
                for row in rows
            )
        ):
            raise ValueError("Invalid replay samples")
        values = np.asarray(rows, dtype=float)
        validate_readings(values)
        arrays.append(values)
    x, ref = arrays
    if x.shape != ref.shape or not np.isin(ref[:, -1], SWITCHES).all():
        raise ValueError("Invalid replay reference")
    source = payload.get("source")
    if source not in ("Imported pair", "Synthetic line replay"):
        raise ValueError("Unknown source label")
    rebuilt = review(
        ((start + i, a, b) for i, (a, b) in enumerate(zip(x, ref, strict=True))), source
    )
    changed = [k for k, v in rebuilt.items() if payload.get(k) != v]
    return dict(
        matches=not changed,
        changed_sections=changed,
        count=rebuilt["count"],
        scope="Local reproducibility check. Does not authenticate the recorder or the source label.",
    )


def load_and_verify(path):
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Expected a single-day JSON export below 32 MiB")
    return verify(json.loads(path.read_text(encoding="utf-8")))
