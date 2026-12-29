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
        if (
            not np.isfinite(values).all()
            or np.any(values[:9] < 0)
            or np.any(values[:3] > [20, 8, 4])
            # The demo line peaks below 103 m³/h and 11 kW. Reject
            # unit errors and readings that would overflow the models.
            or np.any(values[3:8] > 1000)
            or values[8] > 1
            or values[9] not in range(-1, 16)
        ):
            raise ValueError("Invalid plant signal")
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


def cascade(rows, response_min=45):
    """Storage balance under the last eight minutes' mean rates, including downstream blocking."""
    x = np.asarray(rows)[-8:]
    if x.shape != (8, 10) or not np.isfinite(x).all():
        raise ValueError("Need eight valid stage measurements")
    wet, buffer, screen = x[-1, :3]
    inlet, pump, cut, out = x[:, 3:7].mean(0) / 60
    marks = {}
    spill = 0.0
    for minute in range(1, 241):
        wet += inlet
        if wet > 20 + 1e-8:
            marks.setdefault("Overflow", minute)
            spill += wet - 20
        wet = min(wet, 20)
        p = min(pump, wet, 8 - buffer)
        wet -= p
        buffer += p
        c = min(cut, buffer, 4 - screen)
        buffer -= c
        screen += c
        screen -= min(screen, out)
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
        horizon_min=240,
        response_margin_min=marks["Overflow"] - response_min
        if "Overflow" in marks
        else None,
        assumption="Fixed demo capacities. Recent average transfers persist subject to available storage. No recovery, safety or control decision.",
    )
