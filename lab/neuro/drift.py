"""Two-sided CUSUM watches for persistent, sub-threshold sensor movement."""

from ..pilot.onset import FIELDS, LIMIT, departures

ALLOWANCE = 0.15
THRESHOLD = 3.0
MIN_MINUTES = 12


def watches(x, reference, start):
    """Emit once per excursion and rearm on return to zero.

    Above-threshold readings belong to the incident detector. A discrete
    switch word has no meaningful signed residual and is never integrated.
    """
    if x.shape != reference.shape or x.ndim != 2 or x.shape[1] != len(FIELDS):
        raise ValueError("Drift analysis needs paired observations")
    flagged = departures(x, reference).max(axis=1) >= 1
    signed = (x[:, :-1] - reference[:, :-1]) / LIMIT[:-1]
    notices = []
    for j, signal in enumerate(FIELDS[:-1]):
        for sign in (1, -1):
            total = 0.0
            count = 0
            active = False
            for i, delta in enumerate(signed[:, j]):
                total = 0 if flagged[i] else max(0, total + sign * delta - ALLOWANCE)
                if total == 0:
                    count = 0
                    active = False
                    continue
                count += 1
                # Do not raise a new watch while the statistic is decaying.
                if (
                    not active
                    and count >= MIN_MINUTES
                    and total >= THRESHOLD
                    and sign * delta > ALLOWANCE
                ):
                    notices.append(
                        dict(
                            signal=signal,
                            direction="above" if sign > 0 else "below",
                            since=start + i - count + 1,
                            confirmed_at=start + i,
                            mean_delta=round(
                                float(
                                    (
                                        x[i - count + 1 : i + 1, j]
                                        - reference[i - count + 1 : i + 1, j]
                                    ).mean()
                                ),
                                5,
                            ),
                        )
                    )
                    active = True
    return dict(
        allowance=ALLOWANCE,
        threshold=THRESHOLD,
        min_minutes=MIN_MINUTES,
        scope="Exploratory CUSUM in tolerance units. Review calibration and the reference before attributing a fault.",
        notices=sorted(notices, key=lambda n: n["confirmed_at"]),
    )
