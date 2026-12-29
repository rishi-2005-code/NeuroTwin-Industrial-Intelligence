"""Recursive motor identification with independent physical checks."""

import numpy as np

from ..twin import current_window
from .graph import weights


def inputs(d):
    required = (
        "rpm",
        "duty",
        "bus_a",
        "bus_v",
        "load_ohm",
        "valid",
        "state",
        "faults",
        "target_rpm",
        "seq",
        "ms",
    )
    if not isinstance(d, dict) or not set(required) <= d.keys():
        raise ValueError("Missing motor identification signals")
    arrays = [np.asarray(d[name], dtype=float) for name in required]
    if any(
        a.ndim != 1
        or not len(a)
        or a.shape != arrays[0].shape
        or not np.isfinite(a).all()
        for a in arrays
    ):
        raise ValueError("Inconsistent or nonfinite motor signals")
    d = dict(zip(required, arrays, strict=True))
    if (
        np.any(np.diff(d["ms"]) <= 0)
        or np.any(d["load_ohm"] < 0)
        or np.any((d["duty"] < 0) | (d["duty"] > 1))
    ):
        raise ValueError("Invalid time, duty or load in motor capture")
    w = d["rpm"] * np.pi / 30
    # Applied voltage depends on the previous control cycle. Never borrow
    # the final duty at startup or carry a command through a broken frame.
    duty = np.r_[0.0, d["duty"][:-1]]
    running = (d["valid"] == 1) & (d["state"] == 1) & (d["faults"] == 0)
    i = d["bus_a"] / np.maximum(duty, 0.05)
    u = duty * d["bus_v"]
    load = 0.026**2 / (1 + d["load_ohm"])
    valid = (
        running
        & np.r_[False, running[:-1]]
        & (d["bus_v"] > 0)
        & (w > 100)
        & (i > 0.4)
        & (duty > 0.35)
        & (d["load_ohm"] > 0)
    )
    valid &= (abs(d["rpm"] - d["target_rpm"]) < 10) & (
        np.abs(np.diff(w, prepend=0)) < 1.6
    )
    valid &= (np.diff(d["seq"], prepend=0) % 256 == 1) & (
        np.abs(np.diff(d["ms"], prepend=0) - 10) < 2
    )
    valid &= np.diff(d["load_ohm"], prepend=-1) == 0
    valid = np.convolve(valid.astype(int), np.ones(30), "full")[: len(w)] == 30
    return np.column_stack([u, i, w, load * 1e4]), valid


def identify(d):
    x, valid = inputs(d)
    params = weights()["physics"]
    mu = np.array([1.4, 1.2])
    var = np.array([0.15, 0.2]) ** 2
    trace = []
    rejected = {"unsettled_or_invalid": 0, "outside_physical_limits": 0}
    for j in range(0, len(x) - 49, 50):
        if not valid[j : j + 50].all():
            rejected["unsettled_or_invalid"] += 1
            continue
        u, i, w, g = np.median(x[j : j + 50], axis=0)
        z = np.array([(u - 0.032 * w) / i, 0.032 * i / w * 1e4 - g])
        if not np.isfinite(z).all() or not (0.5 <= z[0] <= 3 and 0.2 <= z[1] <= 3.5):
            rejected["outside_physical_limits"] += 1
            continue
        # Random-walk prior, diagonal observation covariance in scaled units.
        var += np.array([0.025, 0.04]) ** 2
        k = var / (var + np.array([0.022, 0.035]) ** 2)
        mu += k * (z - mu)
        var *= 1 - k
        a = np.array([u, i, w, g])
        h = (a - params["mean"]) / params["scale"]
        for idx in [0, 2, 4]:
            h = h @ np.array(params[f"{idx}.weight"]).T + params[f"{idx}.bias"]
            if idx != 4:
                h = np.tanh(h)
        end = j + 49
        trace.append(
            dict(
                s=round(float(d["ms"][j + 49]) / 1000, 3),
                target_rpm=round(float(np.median(d["target_rpm"][j : j + 50]))),
                load_ohm=round(float(d["load_ohm"][end]), 1),
                ohm=round(float(mu[0]), 5),
                friction=round(float(mu[1] * 1e-4), 9),
                network_ohm=round(float(h[0]), 5),
                network_friction=round(float(h[1] * 1e-4), 9),
                half_width_95=(1.96 * np.sqrt(var) * [1, 1e-4]).tolist(),
            )
        )
    if len(trace) < 3:
        raise ValueError("Insufficient settled, valid motor intervals")
    age_ms = int(d["ms"][-1] - d["ms"][end])
    fresh = bool(current_window(d, end) and age_ms < 500 and valid[end:].all())
    return dict(
        trace=trace,
        excluded=sum(rejected.values()),
        exclusions=rejected,
        accepted=len(trace),
        partial_samples=len(x) % 50,
        latest=trace[-1],
        current=trace[-1] if fresh else None,
        age_ms=age_ms,
        status="Current" if fresh else "Historical only",
        assumption="Approximate posterior under fixed noise assumptions. Shadow estimates only.",
    )


def compare_baseline(result, reference):
    """Look for sustained change shared by two estimators on the same motor.

    The caller supplies a separately accepted, comparable reference. The two
    estimators share measurements, so agreement is evidence, not independence.
    """
    base = reference["trace"]
    if len(base) < 6:
        raise ValueError("Need at least six settled baseline windows")

    # Only compare like setpoints. Index once, even on long captures.
    def point(row):
        return row["target_rpm"], row["load_ohm"]

    groups = {}
    for row in base:
        groups.setdefault(point(row), []).append(row)
    needed = {point(row) for row in result["trace"]}
    if any(len(groups.get(key, [])) < 6 for key in needed):
        raise ValueError(
            "Need six baseline windows at every observed target RPM and load"
        )
    metrics = {}
    for key in ("ohm", "friction"):
        keys = (key, "network_" + key)
        centers = {}
        for operating_point in needed:
            prior = np.array(
                [[row[k] for k in keys] for row in groups[operating_point]]
            )
            center = np.median(prior, axis=0)
            low, high = np.quantile(prior, [0.1, 0.9], axis=0)
            if np.any(center <= 0) or np.any(high - low > 0.1 * center):
                raise ValueError("Baseline parameters vary too widely for comparison")
            centers[operating_point] = center
        streak = direction = 0
        first = None
        previous = None
        for row in result["trace"]:
            center = centers[point(row)]
            change = np.array([row[k] for k in keys]) / center - 1
            sign = 1 if np.all(change >= 0.15) else -1 if np.all(change <= -0.15) else 0
            # Fifty samples at 10 ms. A missing or rejected block breaks persistence.
            if (
                previous is None
                or not 0.44 <= row["s"] - previous <= 0.56
                or direction != sign
            ):
                streak = 0
            direction = sign
            streak = streak + 1 if sign else 0
            if streak == 3 and first is None:
                first = row["s"]
            previous = row["s"]
        metrics[key] = dict(
            baseline=float(center[0]),
            recursive_change_pct=round(float(change[0]) * 100, 2),
            network_change_pct=round(float(change[1]) * 100, 2),
            first_confirmed_s=first,
            status="Historical only"
            if result["current"] is None
            else ("Sustained rise" if direction > 0 else "Sustained fall")
            if streak >= 3
            else "No sustained change",
        )
    return dict(
        baseline_windows=len(base),
        matched_operating_points=len(needed),
        parameters=metrics,
        rule="Both estimates must move at least 15% in the same direction for three consecutive settled windows.",
        scope="Exploratory thresholds. Require a matched motor, target speed and comparable loads. No automatic retuning.",
    )
