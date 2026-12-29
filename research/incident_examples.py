"""Fit a compact library of matched counterexamples using the native line."""

import json
import math

import numpy as np

from lab.neuro import graph, matches

TRAIN = (7281, 0, 1499)
CALIBRATE = (7282, 1500, 2999)
DEVELOPMENT = (7283, 3000, 4499)
TEST = (8129, 3000, 4499)


def scenarios(split, count, masks=graph.MASKS):
    """Disjoint disturbance seeds for fitting, calibration and assessment."""
    random_seed, low, high = split
    rng = np.random.default_rng(random_seed)
    cases = []
    for _ in range(count):
        start = int(rng.integers(20, 1350))
        flow = round(float(rng.uniform(6, 13)), 4)
        seed = int(rng.integers(low, high + 1))
        policy = int(rng.integers(0, 3))
        cases.extend((mask, start, 90, flow, seed, policy) for mask in masks)
    return cases


def pairs(split, count, masks=graph.MASKS):
    cases = scenarios(split, count, masks)
    # Identical operating conditions across classes allow one reference per group.
    controls = [(0, *r[1:]) for r in cases[:: len(masks)]]
    reference = graph.batch(controls)[:, :16]
    observations = graph.batch(cases)[:, :16]
    for i, (case, obs) in enumerate(zip(cases, observations, strict=True)):
        yield case, obs, reference[i // len(masks)]


def radius(scores, coverage=0.9):
    k = math.ceil((len(scores) + 1) * coverage)
    if not 1 <= k <= len(scores):
        raise ValueError("Calibration split too small for the requested quantile")
    return round(math.ceil(sorted(scores)[k - 1] * 1e6) / 1e6, 6)


def fit():
    examples = []
    seen = set()
    for case, a, b in pairs(TRAIN, 48):
        vector = matches.signature(a, b).tolist()
        mask, start, duration, inflow, seed, policy = case
        key = (mask, *vector)
        if key in seen:
            continue
        seen.add(key)
        examples.append(
            dict(
                label=graph.MASKS.index(mask),
                scenario=dict(
                    mask=mask,
                    start=start,
                    duration=duration,
                    inflow=inflow,
                    seed=seed,
                    policy=policy,
                ),
                vector=vector,
            )
        )
    bank = dict(
        schema=matches.SCHEMA,
        classes=list(graph.CAUSES),
        examples=examples,
        limits=[0] * len(graph.CAUSES),
        coverage_target=0.90,
        calibration_per_class=80,
    )
    model = matches.Index(bank)
    groups = [[] for _ in graph.CAUSES]
    for case, a, b in pairs(CALIBRATE, bank["calibration_per_class"]):
        label = graph.MASKS.index(case[0])
        distances, _ = model.distances(matches.signature(a, b))
        groups[label].append(float(distances[label]))
    bank["limits"] = [radius(scores, bank["coverage_target"]) for scores in groups]
    return bank


def encode(bank):
    # One training example per line keeps the frozen data diffable.
    metadata = {k: v for k, v in bank.items() if k != "examples"}
    rows = [
        json.dumps(r, separators=(",", ":"), allow_nan=False) for r in bank["examples"]
    ]
    return (
        json.dumps(metadata, indent=2, allow_nan=False).removesuffix("\n}")
        + ',\n  "examples": [\n    '
        + ",\n    ".join(rows)
        + "\n  ]\n}\n"
    )


if __name__ == "__main__":
    matches.BANK.write_text(encode(fit()))
