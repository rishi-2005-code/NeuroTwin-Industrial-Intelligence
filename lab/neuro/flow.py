"""Backtest a harmonic inlet model using only reference history through cutoff."""

import numpy as np

from ..pilot.onset import cascade


def basis(t):
    # Known angular frequencies of the demo line. Phase and amplitude are fitted.
    phase = np.outer(t, [0.009, 0.037])
    return np.column_stack([np.ones(len(t)), np.sin(phase), np.cos(phase)])


def adaptive(observed, reference_inlet):
    """Only publish an alternative when the last hour beats persistence."""
    obs = np.asarray(observed, dtype=float)
    y = np.asarray(reference_inlet, dtype=float)[-480:]
    if (
        obs.shape != (16, 10)
        or not np.isfinite(obs).all()
        or y.ndim != 1
        or not np.isfinite(y).all()
        or (y < 0).any()
    ):
        raise ValueError("Invalid flow history")
    meta = dict(history_min=len(y), validation_min=60, accepted=False)
    if len(y) < 240:
        return dict(**meta, reason="Need 240 reference minutes by cutoff")
    design = basis(np.arange(len(y) + 240))

    def predict(n, end):
        params = np.linalg.lstsq(design[:n], y[:n], rcond=None)[0]
        return design[n:end] @ params

    n = len(y) - 60
    mae = float(np.abs(predict(n, len(y)) - y[n:]).mean())
    flat = float(np.abs(y[n - 8 : n].mean() - y[n:]).mean())
    meta.update(validation_mae_m3h=round(mae, 5), flat_mae_m3h=round(flat, 5))
    if flat < 0.02 or mae > 0.8 * flat or mae > 0.05 * y[n:].mean():
        return dict(**meta, reason="Insufficient validation gain over constant inlet")
    tail = y[-8:]
    if tail.min() < 0.1:
        return dict(**meta, reason="Reference inlet near zero")
    scale = obs[-8:, 3] / tail
    factor = float(np.median(scale))
    if not 0.5 <= factor <= 2.5 or np.max(np.abs(scale - factor)) > 0.05:
        return dict(**meta, reason="Unstable or unsupported inlet shift")
    future = predict(len(y), len(design))
    if future.min() < 0 or future.max() > min(1.6 * y.max(), 1000 / factor):
        return dict(**meta, reason="Unbounded harmonic extrapolation")
    meta.update(
        accepted=True,
        observed_scale=round(factor, 5),
        cascade=cascade(obs, inlet_profile=future * factor),
        assumption="Demo inlet harmonics continue with the recent flow multiplier and fixed mean transfers.",
    )
    return meta
