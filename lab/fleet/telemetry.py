"""Retrospective telemetry accounting, separate from machine condition."""

import json
import time
from collections import Counter
from typing import NamedTuple

from .store import code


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


TARGET = 0.99


def assess(store, asset, start, end):
    data = timeline(store, asset, start, end)
    lag = delivery(store, asset, start, end)
    cadence = asset.get("expected_seconds")
    latest = data["latest_valid"]
    age = end - latest if latest is not None else None
    coverage = data["seconds"]["valid"] / (end - start) if cadence else None
    budget = (coverage - TARGET) * (end - start) if cadence else None
    issues = []
    if not cadence:
        issues.append("No cadence")
    elif age is None:
        issues.append("No valid data")
    elif age > 3 * cadence:
        issues.append("Stale")
    if coverage is not None and coverage < TARGET:
        issues.append("Coverage")
    if lag["clock_ahead"]:
        issues.append("Clock lead")
    if lag["late"] and lag["p95_s"] > cadence:
        issues.append("Delivery lag")
    if lag["unknown"]:
        issues.append("Missing receipts")
    return dict(
        id=asset["id"],
        site=asset["site"],
        line=asset["line"],
        cadence_s=cadence,
        age_s=age,
        coverage=coverage,
        budget_s=budget,
        issues=issues,
        delivery=lag,
        **data,
    )


def report(store, params, *, now=None):
    """Return a bounded, stable page in ID order. Site is a display filter."""
    if params.keys() - {"site", "hours", "after", "limit", "end"}:
        raise ValueError("Unexpected telemetry option")
    now = int(time.time()) if now is None else now
    end = params.get("end", now)
    hours = params.get("hours", 6)
    limit = params.get("limit", 25)
    if type(hours) is not int or hours not in (1, 6, 12, 24):
        raise ValueError("Choose a 1, 6, 12 or 24 hour window")
    if type(end) is not int or not hours * 3600 <= end <= now:
        raise ValueError("Choose a past UTC end time")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Choose 1 to 50 assets per page")
    site = params.get("site", "")
    if site != "":
        code(site)
    after = params.get("after", "")
    if after != "":
        code(after)
    rows = store.many(
        """SELECT meta FROM assets WHERE id>? AND
               (?='' OR json_extract(meta,'$.site')=?) ORDER BY id LIMIT ?""",
        (after, site, site, limit + 1),
    )
    start = end - hours * 3600
    assets = [assess(store, json.loads(r["meta"]), start, end) for r in rows[:limit]]
    return dict(
        schema="neurotwin.telemetry.v1",
        synthetic=store.demo,
        start=start,
        end=end,
        site=site,
        target=TARGET,
        assets=assets,
        next_after=assets[-1]["id"] if len(rows) > limit else None,
    )


def site_report(path, site="", hours=6, end=None):
    """One read transaction for the entire export, with no schema bootstrapping."""
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    from ..pilot.tenants import identity
    from .store import Queries

    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        cfg = dict(
            db.execute(
                "SELECT name,value FROM config WHERE name IN ('origin','tenant')"
            )
        )
        if cfg.get("origin") != "site" or cfg.get("tenant") != identity().get("tenant"):
            raise ValueError("Expected this tenant's site database")
        view = Queries(db, False)
        params = dict(site=site, hours=hours, limit=50)
        if end is not None:
            params["end"] = end
        out = report(view, params)
        while out["next_after"]:
            params.update(after=out["next_after"], end=out["end"])
            page = report(view, params)
            out["assets"].extend(page["assets"])
            out["next_after"] = page["next_after"]
        return out


def needs_review(result):
    return not result["assets"] or any(a["issues"] for a in result["assets"])


def prometheus(result):
    """Prometheus text exposition for an existing scheduler or textfile collector."""
    if result["synthetic"] or result["next_after"] is not None:
        raise ValueError("Metrics require a complete site snapshot")
    lines = []

    def series(name, help_text, points):
        name = "neurotwin_telemetry_" + name
        lines.extend((f"# HELP {name} {help_text}", f"# TYPE {name} gauge"))
        for labels, value in points:
            if value is not None:
                lines.append(f"{name}{labels} {value}")

    series(
        "window_end_seconds",
        "Measurement window end in Unix seconds.",
        [("", result["end"])],
    )
    series(
        "window_seconds",
        "Observation window duration.",
        [("", result["end"] - result["start"])],
    )
    series(
        "assets", "Registered assets in this selection.", [("", len(result["assets"]))]
    )
    series(
        "review_required",
        "One if the selection is empty or any machine needs review.",
        [("", int(needs_review(result)))],
    )
    measures = [
        (
            "coverage_ratio",
            "Fraction of time with valid measurements.",
            lambda a: a["coverage"],
        ),
        (
            "age_seconds",
            "Age of the latest valid interval in this window.",
            lambda a: a["age_s"],
        ),
        (
            "missing_seconds",
            "Time with no measurements.",
            lambda a: a["seconds"]["missing"],
        ),
        (
            "flagged_seconds",
            "Time excluded due to sensor flags.",
            lambda a: a["seconds"]["flagged"],
        ),
        (
            "delivery_p95_seconds",
            "95th percentile observed delivery delay.",
            lambda a: a["delivery"]["p95_s"],
        ),
        (
            "asset_review_required",
            "One for a machine needing telemetry review.",
            lambda a: int(bool(a["issues"])),
        ),
    ]
    for name, description, value_of in measures:
        series(
            name,
            description,
            (
                (
                    '{site="' + code(a["site"]) + '",asset="' + code(a["id"]) + '"}',
                    value_of(a),
                )
                for a in result["assets"]
            ),
        )
    return "\n".join(lines) + "\n"
