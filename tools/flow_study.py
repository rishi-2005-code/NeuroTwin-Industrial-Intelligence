"""Compare paired four-hour spill predictions with native simulator outcomes."""

import json
from itertools import product

import numpy as np

from lab.neuro.balance import reconcile
from lab.neuro.flow import adaptive
from lab.neuro.incidents import synthetic
from lab.pilot.onset import cascade


def summarize(results):
    errors = [
        abs(r["timing_error_min"]) for r in results if r["timing_error_min"] is not None
    ]
    return dict(
        trials=len(results),
        detected=sum(r["status"] == "Spill detected" for r in results),
        missed=sum(r["status"] == "Missed spill" for r in results),
        false_alerts=sum(r["status"] == "False alert" for r in results),
        no_spill=sum(r["status"] == "No spill" for r in results),
        timing_mae_min=round(sum(errors) / len(errors), 2) if errors else None,
    )


def compare(plan):
    samples = list(synthetic(plan))
    cutoff = plan["events"][0]["start"] + 8
    x = np.stack([r[1] for r in samples])
    window = x[cutoff - 16 : cutoff]
    alt = adaptive(window, [r[2][3] for r in samples[:cutoff]])
    flat = cascade(window)

    def check(projection):
        return reconcile(x, 0, dict(available_from=cutoff, cascade=projection))

    return check(flat), check(alt.get("cascade", flat)), alt["accepted"]


def study():
    groups = {}
    for mask in [16, 3, 12, 256]:
        baseline, alternative = [], []
        used = 0
        for start, inflow, policy in product(
            (300, 480, 800, 1050), (3, 8, 11), (0, 1, 2)
        ):
            plan = dict(
                seed=401 + start,
                policy=policy,
                inflow=inflow,
                events=[dict(mask=mask, start=start, duration=300)],
            )
            old, new, accepted = compare(plan)
            baseline.append(old)
            alternative.append(new)
            used += int(accepted)
        groups[str(mask)] = dict(
            constant=summarize(baseline),
            adaptive_with_fallback=summarize(alternative),
            accepted=used,
        )
    return dict(
        scope="144 synthetic, persistent faults at known onset. The harmonic basis shares frequencies with the simulator.",
        design="Evaluate 240 minutes after observing eight affected minutes. Timing error uses only pairs where both prediction and observation spill.",
        masks=groups,
    )


if __name__ == "__main__":
    print(json.dumps(study(), indent=2, allow_nan=False))
