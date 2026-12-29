"""Audit one-minute, end-of-step inventory readings against the demo line."""

import numpy as np

from ..pilot.onset import FIELDS, LIMIT, departures

TOLERANCE_M3 = 0.002  # Allow two litres for recording and rounding per stage.
STAGES = ("wet", "buffer", "screen")


def audit(samples, start=0):
    """Check individual tanks, including overflow *before* pumping.

    Summing storage alone would hide equal and opposite sensor errors. The
    first sample supplies initial inventory and cannot itself be audited.
    """
    x = np.asarray(samples, dtype=float)
    if (
        x.ndim != 2
        or x.shape[1] != len(FIELDS)
        or len(x) < 2
        or not np.isfinite(x).all()
    ):
        raise ValueError("Balance audit needs consecutive plant samples")
    inlet, pump, cut, out = x[1:, 3:7].T / 60
    wet, buffer, screen = x[:-1, :3].T
    spill = np.maximum(0, wet + inlet - 20)
    expected = np.column_stack(
        (
            wet + inlet - spill - pump,
            buffer + pump - cut,
            screen + cut - out,
        )
    )
    error = np.abs(expected - x[1:, :3])
    # Transfer into a tank must fit before the next downstream step.
    blocked = np.column_stack((np.zeros_like(wet), buffer + pump - 8, screen + cut - 4))
    residual = np.maximum(error, blocked)
    fault = residual > TOLERANCE_M3
    invalid = np.flatnonzero(fault.any(axis=1))
    return dict(
        checked=len(x) - 1,
        failed=len(invalid),
        first_failure=start + 1 + int(invalid[0]) if len(invalid) else None,
        max_error_m3=dict(zip(STAGES, residual.max(axis=0).round(6).tolist())),
        tolerance_m3=TOLERANCE_M3,
        inferred_spill_m3=None if len(invalid) else round(float(spill.sum()), 5),
    )


def deviations(observed, reference, start):
    """Explain exceedances in native units, without implying feature attribution."""
    ratios = departures(observed, reference)
    records = []
    for j, name in enumerate(FIELDS):
        i = int(np.argmax(ratios[:, j]))
        if ratios[i, j] < 1:
            continue
        records.append(
            dict(
                signal=name,
                peak_minute=start + i,
                observed=float(observed[i, j]),
                reference=float(reference[i, j]),
                peak_ratio=round(float(ratios[i, j]), 3),
                minutes=int(np.count_nonzero(ratios[:, j] >= 1)),
                tolerance=float(LIMIT[j]),
            )
        )
    return sorted(records, key=lambda r: -r["peak_ratio"])
