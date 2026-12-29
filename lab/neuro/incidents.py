"""Evidence-limited review of matched, one-minute treatment line captures."""

import csv
import json
from functools import lru_cache

import numpy as np

from ..data import ROOT
from ..line import scheduled_rows
from ..pilot.onset import (
    CLEAR_AFTER,
    FIELDS,
    LIMIT,
    RAISE_AFTER,
    aligned,
    episodes,
    stress_test,
)
from .balance import audit, deviations, reconcile
from .drift import watches
from .evidence import fingerprints
from .flow import adaptive
from .graph import inspect_window
from .matches import index

DEMO = json.loads(
    (ROOT / "examples/neuro/incident-day.json").read_text(encoding="utf-8")
)


def synthetic(plan):
    if (
        not isinstance(plan, dict)
        or "events" not in plan
        or set(plan) - {"inflow", "policy", "seed", "events"}
    ):
        raise ValueError("Expected a line schedule with events")
    actual = scheduled_rows(**plan)
    reference = scheduled_rows(**{**plan, "events": []})

    def vector(row):
        # Discard mask proxies, alarm states, demand and downstream labels.
        return np.array([row[field] for field in FIELDS])

    for obs, ref in zip(actual, reference, strict=True):
        yield int(obs["minute"]), vector(obs), vector(ref)


def inspect_event(alert, x, ref):
    j = alert["prior_minutes"]
    onset = alert["onset"]
    if j < 8 or j + 8 > len(x):
        return dict(
            disposition="Insufficient context",
            reasons=["Eight minutes on each side required"],
        )
    observed = x[j - 8 : j + 8]
    baseline = ref[j - 8 : j + 8]
    evidence = dict(
        available_from=onset + 8,
        observed=audit(observed, onset - 8),
        reference=audit(baseline, onset - 8),
        departures=deviations(observed[8:], baseline[8:], onset),
    )
    issues = []
    for kind in ("observed", "reference"):
        if evidence[kind]["failed"]:
            issues.append(f"Check {kind} tank balance")
    if issues:
        return dict(**evidence, disposition="Measurements withheld", reasons=issues)
    result = inspect_window(observed, onset)
    result["adaptive"] = adaptive(observed, ref[: j + 8, 3])
    result["sensitivity"] = stress_test(observed)
    if result["ambiguous"]:
        issues.append("Weak graph score")
    challenger = result["second_reader"]
    top = result["hypotheses"][0]["cause"]
    if challenger["hypothesis"] != top:
        issues.append("Readers disagree")
    if challenger["training_leaf_share"] < 0.8:
        issues.append("Mixed decision-tree leaf")
    if top == "Normal flow":
        issues.append("Normal prediction during persistent departure")
    if top == "Quality loss" and observed[8:, 6].max() <= 0.05:
        issues.append("No outlet flow to corroborate quality")
    if deviations(observed[:8], baseline[:8], onset - 8):
        issues.append("Pre-event window already disturbed")
    match = index().query(observed, baseline)
    candidates = match["candidates"]
    if not candidates and match.get("ruled_out"):
        issues.append("Measured transfers contradict simulated faults")
    elif not candidates:
        issues.append("Outside simulated examples")
    elif len(candidates) > 1:
        issues.append("Multiple plausible matches")
    elif candidates[0] != top:
        issues.append("Reference comparison disagrees")
    result.pop("source")
    result.pop("available_from")
    result["disposition"] = "Review unknown" if issues else "Inspect candidate"
    return dict(**evidence, **result, reasons=issues, comparison=match)


def review(samples, source="Imported pair", include_trace=False):
    # Limit to one day. Only aligned() and synthetic() supply validated rows.
    pairs = list(samples)
    if not 2 <= len(pairs) <= 1440:
        raise ValueError("Need 2 to 1440 aligned samples")
    start = pairs[0][0]
    if any(t != start + i for i, (t, _, _) in enumerate(pairs)):
        raise ValueError("Expected contiguous minutes")
    x = np.stack([r[1] for r in pairs])
    ref = np.stack([r[2] for r in pairs])
    alerts = episodes(pairs)
    for alert in alerts:
        # Recovery information and end-of-day totals never enter inference.
        alert["assessment"] = inspect_event(alert, x, ref)
        alert["hindsight"] = reconcile(x, start, alert["assessment"])
        model = alert["assessment"].get("adaptive", {})
        if model.get("accepted"):
            alert["adaptive_hindsight"] = reconcile(
                x,
                start,
                dict(
                    available_from=alert["assessment"]["available_from"],
                    cascade=model["cascade"],
                ),
            )
    result = dict(
        schema="neurotwin.incidents.v1",
        source=source,
        scope="Advisory replay of the demo line. Models trained on synthetic examples only.",
        start=start,
        end=pairs[-1][0],
        minutes=len(pairs),
        provenance=fingerprints(x, ref, start),
        rules=dict(
            open_after=RAISE_AFTER,
            clear_after=CLEAR_AFTER,
            limits=dict(zip(FIELDS, LIMIT.tolist())),
        ),
        balance=dict(observed=audit(x, start), reference=audit(ref, start)),
        drift=watches(x, ref, start),
        count=len(alerts),
        unresolved=sum(a["recovered_at"] is None for a in alerts),
        incidents=alerts,
    )
    if include_trace:
        result["trace"] = dict(
            fields=list(FIELDS), observed=x.tolist(), reference=ref.tolist()
        )
    return result


def document(report):
    """Inline only the allowlisted signals, with no source paths or remote resources."""
    if "trace" not in report:
        raise ValueError("Replay document requires a trace")
    folder = ROOT / "web" / "incidents"
    payload = json.dumps(report, separators=(",", ":"), allow_nan=False).replace(
        "<", "\\u003c"
    )
    return (
        (folder / "index.html")
        .read_text(encoding="utf-8")
        .replace("/* THEME */", (folder / "style.css").read_text(encoding="utf-8"))
        .replace(
            "/* APPLICATION */", (folder / "replay.js").read_text(encoding="utf-8")
        )
        .replace("REPORT_DATA", payload)
    )


@lru_cache(maxsize=1)
def demo_document():
    return document(review(synthetic(DEMO), "Synthetic line replay", True))


def export_pair(report, folder):
    """Publish the exact aligned matrices without controller or schedule labels."""
    trace = report["trace"]
    folder.mkdir(mode=0o700)
    for key in ("observed", "reference"):
        with (folder / (key + ".csv")).open(
            "x", newline="", encoding="utf-8"
        ) as target:
            writer = csv.writer(target)
            writer.writerow(["minute", *trace["fields"]])
            for minute, row in enumerate(trace[key], report["start"]):
                writer.writerow([minute, *row])


def run(args):
    if args.capture:
        if not args.baseline:
            raise ValueError("Pair the observation CSV with --baseline")
        samples = aligned(args.capture, args.baseline)
        label = "Imported pair"
    else:
        if args.baseline:
            raise ValueError("--baseline needs a capture CSV")
        plan = DEMO if args.demo else json.loads(args.schedule.read_text())
        samples = synthetic(plan)
        label = "Synthetic line replay"
    output = getattr(args, "html", None)
    folder = getattr(args, "export_pair", None)
    report = review(samples, label, args.trace or bool(output or folder))
    if folder and (
        folder.exists() or (output and folder.resolve() == output.resolve())
    ):
        raise ValueError("Choose a new directory for the paired CSV files")
    if output:
        if output.suffix.lower() != ".html":
            raise ValueError("Choose a new .html output file")
        page = document(report)
        with output.open("x", encoding="utf-8") as f:
            f.write(page)
    if folder:
        export_pair(report, folder)
    if not args.trace:
        report.pop("trace", None)
    return report
