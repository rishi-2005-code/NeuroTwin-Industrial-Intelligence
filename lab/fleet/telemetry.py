"""Retrospective telemetry accounting, separate from machine condition."""

from collections import Counter
from typing import NamedTuple


class Interval(NamedTuple):
    start: float
    end: float
    kind: str


def intervals(store, asset, start, end):
    """Partition (start, end] by actual measured duration. Do not extrapolate."""
    if end <= start:
        raise ValueError("Expected a positive observation window")
    cadence = asset.get("expected_seconds")
    cursor = start
    for row in store.sql(
        """SELECT t,source,uid,
                  json_extract(point,'$.seconds') AS span,
                  json_extract(point,'$.flags') AS flags
           FROM samples WHERE asset=? AND t>? AND t<=? ORDER BY t""",
        (asset["id"], start, end),
    ):
        t = row["t"]
        left = max(cursor, t - row["span"])
        if left > cursor:
            yield Interval(cursor, left, "missing")
        if row["flags"]:
            kind = "flagged"
        elif store.demo and row["source"] == "synthetic":
            kind = "valid"
        elif row["source"].startswith("edge:") and row["uid"] and not store.demo:
            kind = "valid"
        else:
            kind = "other_source"
        if kind == "valid" and (not cadence or row["span"] > cadence):
            kind = "cadence"
        yield Interval(left, t, kind)
        cursor = t
    if cursor < end:
        yield Interval(cursor, end, "missing")


def durations(segments):
    totals = Counter()
    for segment in segments:
        totals[segment.kind] += segment.end - segment.start
    return totals
