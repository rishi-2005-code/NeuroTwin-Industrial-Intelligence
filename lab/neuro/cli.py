"""Local experiments. Only the explicit --device option opens a serial port."""

import json
from pathlib import Path

from ..data import ROOT, parse
from ..fleet.analysis import number
from .calibrate import compare_baseline, identify
from .commission import commission, monitor
from .graph import IncompleteWindow, cypher, inspect_csv
from .study import study, sweep

SPEC = ROOT / "examples/neuro/commission.json"


def check_cases(spec):
    if not isinstance(spec, list) or not 1 <= len(spec) <= 128:
        raise ValueError("Supply 1–128 acceptance cases")
    results = []
    for case in spec:
        result = study(**case["inputs"])
        actual = result["outcome"]
        passed = actual["overflow_m3"] <= number(case["max_spill"]) and actual[
            "good_m3"
        ] >= number(case["min_accepted"])
        results.append(
            dict(
                **case,
                passed=passed,
                observed_spill=actual["overflow_m3"],
                observed_accepted=actual["good_m3"],
            )
        )
    return results


def add(subs):
    p = subs.add_parser(
        "neuro", help="NeuroTwin Industrial Intelligence virtual experiments"
    )
    p.set_defaults(handler=run)
    ops = p.add_subparsers(dest="action", required=True)
    for name in (
        "study",
        "commission",
        "monitor",
        "identify",
        "cypher",
        "diagnose",
        "incidents",
        "verify-replay",
        "sweep",
    ):
        descriptions = {
            "incidents": "Review recurring departures in paired CSVs or a synthetic day",
            "verify-replay": "Recompute a saved incident report from embedded traces",
            "identify": "Estimate motor parameters and compare matched operating points",
            "monitor": "Inspect passive ECU heartbeat records",
            "diagnose": "Inspect one 16-minute window",
        }
        q = ops.add_parser(name, help=descriptions.get(name))
        if name == "study":
            for arg, kind in [
                ("mask", int),
                ("start", int),
                ("duration", int),
                ("inflow", float),
                ("spread", float),
                ("policy", int),
                ("dc", str),
                ("capacity", float),
                ("pv", float),
                ("seed", int),
                ("repair", float),
                ("replacement", float),
                ("loss_hour", float),
            ]:
                q.add_argument("--" + arg.replace("_", "-"), type=kind)
            q.add_argument(
                "--full", action="store_true", help="Include all replay samples"
            )
        if name == "commission":
            q.add_argument("--spec", type=Path, default=SPEC)
            q.add_argument("--seed", type=int, default=31)
            q.add_argument("--device")
            q.add_argument(
                "--strict",
                action="store_true",
                help="Exit with status 1 for any missed acceptance target",
            )
        if name in ("monitor", "identify", "verify-replay"):
            q.add_argument("capture", type=Path)
        if name == "identify":
            q.add_argument(
                "--baseline", type=Path, help="Comparable healthy DC motor capture"
            )
        if name == "incidents":
            q.add_argument(
                "--export-pair",
                type=Path,
                help="New directory for two measurement-only CSVs",
            )
            q.add_argument(
                "--html",
                type=Path,
                help="New self-contained HTML replay, including samples",
            )
            source = q.add_mutually_exclusive_group(required=True)
            source.add_argument("capture", nargs="?", type=Path)
            source.add_argument(
                "--demo", action="store_true", help="Replay a multi-fault day"
            )
            source.add_argument("--schedule", type=Path, help="JSON fault schedule")
            q.add_argument(
                "--baseline", type=Path, help="Matched one-minute reference CSV"
            )
            q.add_argument(
                "--trace",
                action="store_true",
                help="Include measured and reference samples",
            )
        if name == "diagnose":
            q.add_argument("capture", type=Path)
            source = q.add_mutually_exclusive_group(required=True)
            source.add_argument("--onset", type=int)
            source.add_argument(
                "--baseline",
                type=Path,
                help="Matched reference day for automatic onset detection",
            )
            choice = q.add_mutually_exclusive_group()
            choice.add_argument("--onnx", action="store_true")
            choice.add_argument("--candidate", type=Path)
        if name == "monitor":
            q.add_argument("--approved", required=True)


def execute(a):
    if a.action == "verify-replay":
        from .evidence import load_and_verify

        return load_and_verify(a.capture)
    if a.action == "incidents":
        from .incidents import run

        return run(a)
    if a.action == "sweep":
        return sweep()
    if a.action == "diagnose":
        if not a.baseline:
            return inspect_csv(a.capture, a.onset, a.candidate, a.onnx)
        from ..pilot.onset import detect

        event = detect(a.capture, a.baseline)
        if event["onset"] is None:
            return dict(event=event, disposition="No persistent departure")
        if event["prior_minutes"] < 8 or event["onset"] > 1432:
            return dict(event=event, disposition="Insufficient context")
        try:
            window = inspect_csv(a.capture, event["onset"], a.candidate, a.onnx)
        except IncompleteWindow:
            return dict(event=event, disposition="Insufficient context")
        return dict(event=event, **window)
    if a.action == "identify":
        recording = parse(a.capture.read_text())
        fit = identify(recording)
        if a.baseline:
            baseline = parse(a.baseline.read_text())
            if a.baseline.samefile(a.capture):
                raise ValueError("Choose a separate motor baseline")
            fit["comparison"] = compare_baseline(fit, identify(baseline))
        return fit
    if a.action == "monitor":
        return monitor(json.loads(a.capture.read_text()), a.approved)
    if a.action == "commission":
        checks = check_cases(json.loads(a.spec.read_text()))
        board = commission(a.seed, a.device)
        return dict(
            scope="Simulation acceptance and isolated parser checks",
            passed=board["passed"] and all(c["passed"] for c in checks),
            cases=checks,
            firmware=board,
        )
    out = study(
        **{
            k: v
            for k, v in vars(a).items()
            if v is not None and k not in {"handler", "op", "action", "full"}
        }
    )
    if not a.full:
        out.pop("frames")
        out["motor"].pop("trace")
        out["energy"].pop("trace")
    return out


def run(a):
    if a.action == "cypher":
        print(cypher(), end="")
        return
    try:
        result = execute(a)
    except (KeyError, TypeError) as e:
        raise ValueError("Check the scenario or capture fields") from e
    print(json.dumps(result, allow_nan=False, indent=2))
    if a.action == "verify-replay" and not result["matches"]:
        raise SystemExit(1)
    if a.action == "commission" and (
        not result["firmware"]["passed"] or (a.strict and not result["passed"])
    ):
        raise SystemExit(1)
