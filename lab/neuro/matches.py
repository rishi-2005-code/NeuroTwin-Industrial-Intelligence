"""Nearest simulated cases with class-conditional split calibration."""

import json
from functools import lru_cache

import numpy as np

from ..pilot.onset import LIMIT, SWITCHES
from .graph import CAUSES, MODEL

BANK = MODEL.with_name("incident-examples.json")
SCHEMA = "paired-residuals-v1"


def signature(observed, reference):
    """Summarise signed changes in tolerance units using minutes 0 through 7 only."""
    a, b = (np.asarray(x, dtype=float) for x in (observed, reference))
    if any(x.shape != (16, 10) or not np.isfinite(x).all() for x in (a, b)):
        raise ValueError("Matching needs two aligned 16-minute windows")
    delta = (a[8:] - b[8:]) / LIMIT
    # A switch word is a bit pattern, not a continuous level.
    delta[:, -1] = 3 * (~np.isin(a[8:, -1], SWITCHES))
    return np.concatenate([delta.mean(0), delta.min(0), delta.max(0)]).round(4)


class Index:
    def __init__(self, bank):
        if bank["schema"] != SCHEMA or bank["classes"] != list(CAUSES):
            raise ValueError("Incompatible incident examples")
        self.examples = bank["examples"]
        self.tags = np.array([r["label"] for r in self.examples])
        self.matrix = np.array([r["vector"] for r in self.examples], dtype=float)
        if (
            self.matrix.shape != (len(self.tags), 30)
            or not np.isfinite(self.matrix).all()
            or set(self.tags) != set(range(len(CAUSES)))
        ):
            raise ValueError("Incomplete incident examples")
        self.groups = [np.flatnonzero(self.tags == k) for k in range(len(CAUSES))]
        self.limits = np.asarray(bank["limits"], dtype=float)
        if (
            self.limits.shape != (len(CAUSES),)
            or np.any(self.limits < 0)
            or not np.isfinite(self.limits).all()
        ):
            raise ValueError("Invalid incident calibration")

    def distances(self, vector):
        d = np.linalg.norm(self.matrix - vector, axis=1)
        nearest = np.array([ix[d[ix].argmin()] for ix in self.groups])
        return d[nearest], nearest

    def query(self, observed, reference):
        distances, ids = self.distances(signature(observed, reference))
        order = distances.argsort(kind="stable")
        matches = []
        for i in order[:3]:
            example = self.examples[ids[i]]
            matches.append(
                dict(
                    cause=CAUSES[i],
                    distance=round(float(distances[i]), 4),
                    scenario=example["scenario"],
                )
            )
        return dict(
            candidates=[CAUSES[i] for i in order if distances[i] <= self.limits[i]],
            nearest=matches,
            schema=SCHEMA,
            scope="Distances to simulated cases. Candidate limits use matched synthetic windows at known onset.",
        )


@lru_cache(maxsize=1)
def index():
    return Index(json.loads(BANK.read_text()))
