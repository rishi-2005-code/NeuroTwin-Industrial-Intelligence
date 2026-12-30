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


KINDS = ("valid", "missing", "flagged", "cadence", "other_source")


def timeline(store, asset, start, end):
    """Project durations onto 24 equal bins. Memory does not grow with input size."""
    width = (end - start) / 24
    bins = [dict.fromkeys(KINDS, 0) for _ in range(24)]
    totals = dict.fromkeys(KINDS, 0)
    latest = None
    worst = None
    gaps = 0
    for left, right, kind in intervals(store, asset, start, end):
        totals[kind] += right - left
        if kind == "missing":
            gaps += 1
            if worst is None or right - left > worst["seconds"]:
                worst = dict(start=left, end=right, seconds=right - left)
        if kind == "valid":
            latest = right
        first = max(0, min(23, int((left - start) // width)))
        for k in range(first, 24):
            boundary = start + (k + 1) * width if k < 23 else end
            stop = min(right, boundary)
            bins[k][kind] += stop - left
            if stop >= right:
                break
            left = stop
    return dict(
        seconds=totals, bins=bins, latest_valid=latest, longest_gap=worst, gaps=gaps
    )


def delivery(store, asset, start, end):
    """Nearest-rank delays for observed, nonnegative end-to-arrival differences."""
    # A read-only report may target a site created before arrival tracking.
    known = store.one(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deliveries'",
        required=False,
    )
    if known:
        query = """SELECT d.received-s.t AS lag FROM samples s
                 LEFT JOIN deliveries d ON d.asset=s.asset AND d.t=s.t"""
    else:
        query = "SELECT NULL AS lag FROM samples s"
    query += " WHERE s.asset=? AND s.t>? AND s.t<=? AND substr(s.source,1,5)='edge:'"
    delayed = []
    unknown = early = 0
    for r in store.sql(query, (asset["id"], start, end)):
        lag = r["lag"]
        if lag is None:
            unknown += 1
        elif lag < 0:
            early += 1
        else:
            delayed.append(lag)
    delayed.sort()
    n = len(delayed)
    cadence = asset.get("expected_seconds")
    return dict(
        measured=n,
        unknown=unknown,
        clock_ahead=early,
        late=sum(t > cadence for t in delayed) if cadence and n else None,
        median_s=delayed[(n - 1) // 2] if n else None,
        p95_s=delayed[(95 * n + 99) // 100 - 1] if n else None,
        worst_s=delayed[-1] if n else None,
    )
