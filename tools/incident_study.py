"""Separate known-onset model performance from actual end-to-end alerting."""

import json
from collections import Counter

from lab.neuro import graph, incidents, matches
from lab.pilot.onset import episodes
from research.incident_examples import TEST, pairs, scenarios


def evaluate(count=100):
    by_class = {label: Counter() for label in graph.CAUSES}
    model = matches.index()
    # Preserve counts so readers can choose their own error/abstention tradeoff.
    for case, a, b in pairs(TEST, count):
        label = graph.CAUSES[graph.MASKS.index(case[0])]
        row = by_class[label]
        top = graph.diagnose(a)["hypotheses"][0]["cause"]
        result = model.query(a, b)
        candidates = result["candidates"]
        row["windows"] += 1
        row["graph_correct"] += int(top == label)
        row["radius_contains_label"] += int(label in result["within_radius"])
        row["set_contains_label"] += int(label in candidates)
        row["candidate_count"] += len(candidates)
        row["empty"] += int(not candidates)
        row["singleton"] += int(len(candidates) == 1)
        row["singleton_correct"] += int(candidates == [label])
    total = {
        k: sum(r[k] for r in by_class.values()) for k in next(iter(by_class.values()))
    }
    return dict(total=total, by_class=by_class)


def end_to_end(masks, count, split):
    """Start at the detected departure. Future data only resolves late alarms."""
    specs = scenarios(split, count, masks)
    controls = [(0, *case[1:]) for case in specs[:: len(masks)]]
    healthy = graph.batch(controls)
    results = {}
    for i, (case, obs) in enumerate(zip(specs, graph.batch(specs), strict=True)):
        ref = healthy[i // len(masks)]
        mask, start = case[:2]
        label = (
            graph.CAUSES[graph.MASKS.index(mask)]
            if mask in graph.MASKS
            else f"mask {mask}"
        )
        row = results.setdefault(
            label,
            dict(
                windows=0,
                no_alert=0,
                insufficient=0,
                review=0,
                candidate=0,
                matching_label=0,
                delay_min_sum=0,
                max_delay_min=None,
            ),
        )
        row["windows"] += 1
        alerts = episodes(
            (start - 8 + j, x, y) for j, (x, y) in enumerate(zip(obs, ref, strict=True))
        )
        if not alerts:
            row["no_alert"] += 1
            continue
        event = alerts[0]
        delay = event["detected_at"] - start
        row["delay_min_sum"] += delay
        row["max_delay_min"] = max(delay, row["max_delay_min"] or 0)
        assessment = incidents.inspect_event(event, obs, ref)
        if assessment["disposition"] == "Insufficient context":
            row["insufficient"] += 1
        elif assessment["disposition"] == "Review unknown":
            row["review"] += 1
        elif assessment["disposition"] == "Inspect candidate":
            row["candidate"] += 1
            row["matching_label"] += int(assessment["hypotheses"][0]["cause"] == label)
        else:
            raise ValueError("Unexpected measurement failure in simulator")
    return results


def report():
    return dict(
        scope="Synthetic. Each class shares reference conditions per trial. Known-onset scores do not measure detection.",
        method="First confirmed alert in 68 affected minutes. Delays include persistence. Candidate means three readers agreed with no review flags.",
        limits="Exact matched controls, deterministic sensors, continuous faults. Unknown masks have no exact training label. No field guarantees.",
        splits=dict(in_class=TEST, outside=(8130, 4500, 5000)),
        known_onset=evaluate(),
        automatic=end_to_end(graph.MASKS, 100, TEST),
        outside_classes=end_to_end(
            (512, 1024, 16 | 2048, 32 | 64), 50, (8130, 4500, 5000)
        ),
    )


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, allow_nan=False))
