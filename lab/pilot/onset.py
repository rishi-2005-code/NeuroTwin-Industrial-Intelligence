"""Sequential detection on matched reference minutes. No administrative fault bits."""

import csv

import numpy as np

FIELDS = (
    "wet",
    "buffer",
    "screen",
    "in_m3h",
    "pump_m3h",
    "cut_m3h",
    "out_m3h",
    "kw",
    "quality",
    "levels",
)
# Engineering tolerances for the demo line, in the original units.
LIMIT = np.array([0.65, 0.4, 0.35, 2, 6, 7, 7, 2, 0.08, 1])


def validate_readings(values):
    """Apply the same limits to CSV records and exported replay matrices."""
    if (
        values.ndim not in (1, 2)
        or values.shape[-1] != len(FIELDS)
        or not np.isfinite(values).all()
        or np.any(values[..., :9] < 0)
        or np.any(values[..., :3] > [20, 8, 4])
        # The demo line peaks below 103 m³/h and 11 kW.
        or np.any(values[..., 3:8] > 1000)
        or np.any(values[..., 8] > 1)
        or not np.isin(values[..., 9], range(-1, 16)).all()
    ):
        raise ValueError("Invalid plant signal")


def stream(path):
    """Read named telemetry only. A duplicate column would silently shadow data."""
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            yield from _parse(csv.DictReader(f, strict=True))
    except csv.Error as exc:
        raise ValueError("Malformed line telemetry CSV") from exc


def _parse(reader):
    names = reader.fieldnames or []
    if len(names) != len(set(names)):
        raise ValueError("Duplicate line telemetry column")
    if not set(("minute", *FIELDS)) <= set(names):
        raise ValueError("Missing line telemetry columns")
    previous = None
    for row in reader:
        if None in row or None in row.values():
            raise ValueError(f"Wrong column count on line {reader.line_num}")
        try:
            t = float(row["minute"])
            values = np.array([float(row[k]) for k in FIELDS])
        except (TypeError, ValueError) as exc:
            raise ValueError("Incomplete or nonnumeric interval") from exc
        if not t.is_integer() or not 0 <= t < 1440:
            raise ValueError("Expected a whole minute within the day")
        if previous is not None and t != previous + 1:
            raise ValueError("Non-contiguous observation time")
        validate_readings(values)
        previous = int(t)
        yield previous, values


SWITCHES = (0, 1, 3, 7, 15)
RAISE_AFTER = 3
CLEAR_AFTER = 5


def departures(observed, reference):
    """Absolute residuals in tolerance units for one sample or an entire trace."""
    z = np.abs(observed - reference) / LIMIT
    # A shift in a valid switch pattern alone is not a level fault.
    z[..., -1] = ~np.isin(observed[..., -1], SWITCHES)
    return z


def aligned(path, reference):
    for (t, x), (rt, normal) in zip(stream(path), stream(reference), strict=True):
        if rt != t:
            raise ValueError("Reference and observation minutes must match")
        if normal[-1] not in SWITCHES:
            raise ValueError(f"Invalid reference level pattern at minute {t}")
        yield t, x, normal


def transitions(samples):
    """Emit immutable opening and recovery records as their evidence arrives."""
    active = False
    streak = quiet = 0
    seen = 0
    for t, x, normal in samples:
        seen += 1
        z = departures(x, normal)
        if z.max() >= 1:
            quiet = 0
            if active:
                continue
            if not streak:
                start = t
                reason = FIELDS[int(z.argmax())]
            streak += 1
            if streak == RAISE_AFTER:
                active = True
                yield dict(
                    onset=start,
                    detected_at=t,
                    first_signal=reason,
                    prior_minutes=seen - RAISE_AFTER,
                )
        else:
            streak = 0
            if active:
                quiet += 1
                if quiet == CLEAR_AFTER:
                    active = False
                    yield dict(quiet_from=t - CLEAR_AFTER + 1, recovered_at=t)
    return seen


def episodes(samples):
    """Scan the entire paired recording, retaining unresolved alerts at its end."""
    alerts = []
    for change in transitions(samples):
        if "onset" in change:
            alerts.append(dict(**change, quiet_from=None, recovered_at=None))
        else:
            alerts[-1].update(change)
    return alerts


def detect(path, reference):
    """Stop at the first confirmed opening, without reading the next sample."""
    events = transitions(aligned(path, reference))
    try:
        return next(events)
    except StopIteration as end:
        seen = end.value
    if seen < 16:
        raise ValueError("Need at least sixteen aligned minutes")
    return dict(onset=None, detected_at=None, first_signal=None, observed=seen)


def cascade(rows, response_min=45, *, inlet_scale=1.0, inlet_profile=None):
    """Storage balance under the last eight minutes' mean rates, including downstream blocking."""
    if type(response_min) is not int or not 0 <= response_min <= 240:
        raise ValueError("Response time must be a whole minute within the horizon")
    if type(inlet_scale) not in (int, float) or not 0.5 <= inlet_scale <= 1.5:
        raise ValueError("Inlet scale must be within 50% of observed flow")
    x = np.asarray(rows, dtype=float)[-8:]
    if (
        x.shape != (8, 10)
        or not np.isfinite(x).all()
        or np.any(x[:, :7] < 0)
        or np.any(x[:, :3] > [20, 8, 4])
        or np.any(x[:, 3:7] > 1000)
    ):
        raise ValueError("Need eight valid stage measurements")
    wet, buffer, screen = x[-1, :3]
    inlet, pump, cut, out = x[:, 3:7].mean(0) / 60
    rates = (
        np.full(240, inlet)
        if inlet_profile is None
        else np.asarray(inlet_profile, dtype=float) / 60
    )
    if (
        rates.shape != (240,)
        or not np.isfinite(rates).all()
        or (rates < 0).any()
        or (rates > 1000 / 60).any()
    ):
        raise ValueError("Need 240 nonnegative, bounded hourly inlet rates")
    rates = rates * inlet_scale
    initial = wet + buffer + screen
    transferred = 0.0
    marks = {}
    spill = 0.0
    for minute, inlet in enumerate(rates, 1):
        wet += inlet
        if wet > 20 + 1e-8:
            marks.setdefault("Overflow", minute)
        spill += max(0.0, wet - 20)
        wet = min(wet, 20)
        p = min(pump, wet, 8 - buffer)
        wet -= p
        buffer += p
        c = min(cut, buffer, 4 - screen)
        buffer -= c
        screen += c
        sent = min(screen, out)
        screen -= sent
        transferred += sent
        for stage, hit in (
            ("Screen high", screen >= 3.6),
            ("Buffer high", buffer >= 7.44),
            ("Wet well high", wet >= 18),
        ):
            if hit:
                marks.setdefault(stage, minute)
    return dict(
        minutes_to_event=marks,
        spill_m3=round(float(spill), 3),
        end_storage_m3=[round(float(v), 4) for v in (wet, buffer, screen)],
        throughput_m3=round(float(transferred), 4),
        balance_error_m3=float(
            abs(initial + rates.sum() - spill - transferred - wet - buffer - screen)
        ),
        horizon_min=240,
        response_margin_min=marks["Overflow"] - response_min
        if "Overflow" in marks
        else None,
        assumption="Fixed demo capacities. Recent average transfers persist subject to available storage. No recovery, safety or control decision.",
    )


def stress_test(rows, response_min=45):
    """Use an equally spaced sensitivity grid, without assigning probabilities."""
    trials = []
    for change in range(-30, 31, 5):
        projection = cascade(rows, response_min, inlet_scale=1 + change / 100)
        trials.append(
            dict(
                inlet_change_pct=change,
                overflow_min=projection["minutes_to_event"].get("Overflow"),
                spill_m3=projection["spill_m3"],
                response_margin_min=projection["response_margin_min"],
                throughput_m3=projection["throughput_m3"],
            )
        )
    times = [r["overflow_min"] for r in trials if r["overflow_min"] is not None]
    return dict(
        response_min=response_min,
        earliest_min=min(times, default=None),
        overflow_cases=len(times),
        trials=trials,
        scope="Four-hour sensitivity grid. No recovery assumed. Counts are not probabilities.",
    )
