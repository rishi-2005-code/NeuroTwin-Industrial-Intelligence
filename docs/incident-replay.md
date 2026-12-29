# Investigate a day of treatment-line telemetry

The incident report pairs a recording with a healthy reference for the same line. It follows every persistent departure, checks whether the tank readings agree with the metered flows, and separates early predictions from what happened later. It runs locally and never issues control commands.

## Replay the conveyor jam

After [installing the dependencies](../README.md#start-on-macos-or-linux), run `make incident-demo` from the repository root. This builds the line simulator, generates and verifies `build/incident-day.json` and writes `build/NeuroTwin-Incidents.html`. Open that HTML directly in a browser. The full `make offline` build includes it too. In the fleet demo, choose **Simulation → Download incident demo**.

1. Select **02 Conveyor jam** and **At onset**. The screen starts accumulating material at 08:00. The third consecutive departure confirms the incident at 08:02.
2. Click the outlet signal in **Signals above tolerance**. Compare observed outlet flow with the healthy reference. Use the arrow keys on the minute slider to inspect individual readings.
3. Inspect the estimates at 08:08. Only observations through 08:07 are available to the two forecasts. Fixed inflow predicts no spill within four hours. The adaptive forecast predicts one in 208 minutes. The observed spill begins in minute 204 of that horizon.
4. Expand **Test a change in inlet flow**. The slider changes the recent mean inlet by up to 30% in either direction. Each position replays four hours of storage and transfer constraints. It does not change the measured data.
5. Expand **Examine the model evidence** to compare the graph ranking, decision tree and matched simulations. Select the later pump departures to see why a persistent alert can remain unresolved diagnostically.

The [editable example](../examples/neuro/incident-day.json) contains two injected faults. The four alert intervals also reflect differences during recovery. A quiet period means signals returned within tolerance. It does not establish a repair time.

## Work with CSV files

Create a fresh directory of observation and reference CSVs, then analyse them using the same path as an imported capture.

```sh
python -m lab neuro incidents --demo --export-pair build/pair > build/demo-summary.json
python -m lab neuro incidents build/pair/observed.csv \
  --baseline build/pair/reference.csv --trace \
  --html build/review.html > build/review.json
python -m lab neuro verify-replay build/review.json
```

Choose unused paths for `--html` and `--export-pair`. Shell redirection replaces an existing JSON output. A saved HTML page, its **Export JSON** download and a CLI report with `--trace` all contain both sets of readings. Omit these options to print a summary without the full traces. Treat exported readings as potentially sensitive.

A capture can cover part of a day. Both CSV files must cover the same consecutive minutes in the same order. Use UTF-8 with one header row. Extra named columns such as controller states are ignored. Duplicate names, ragged records and non-finite readings are rejected. A matched reference should share demand, operating policy and clock alignment with the monitored line.

| Column | Meaning | Departure threshold |
|---|---|---|
| minute | Whole minute from 0 through 1439 | Exact alignment |
| wet, buffer, screen | End-of-minute storage in m³, capacities 20, 8 and 4 | 0.65, 0.4 and 0.35 m³ |
| in_m3h, pump_m3h, cut_m3h, out_m3h | Rates in m³/h | 2, 6, 7 and 7 m³/h |
| kw | Total drive power in kW | 2 kW |
| quality | Accepted fraction between 0 and 1 | 0.08 |
| levels | Switch word from −1 through 15 | Valid patterns are 0, 1, 3, 7 and 15 |

An invalid switch pattern in the healthy reference is rejected. Three consecutive minutes with any threshold crossing open an incident. Five consecutive quiet minutes close it. A separate two-sided CUSUM watches smaller persistent biases in the nine continuous signals. It uses an allowance of 0.15 tolerance units per minute, a threshold of 3 and at least 12 minutes of evidence. A threshold crossing resets the watch. Slow changes may reflect sensor drift, a different operating point or a mismatched reference.

For an alternative simulated day, copy and edit the example, then run `python -m lab neuro incidents --schedule my-day.json`. Times and durations are in whole minutes. Combine overlapping [fault masks](plant.md) by scheduling both events. The simulator combines the bits while preserving inventory and controller state between events. Only the measured columns reach the detection pipeline.

## Read an assessment

- **Insufficient context** means the capture lacks eight pre-event or eight affected minutes. The alert stays in the timeline.
- **Measurements withheld** means a tank balance or intermediate storage constraint failed in the evidence window. The two-litre allowance is specific to the demo. Overflow occurs before pumping. The initial inventory cannot itself be audited.
- **Review unknown** can indicate a weak score, disagreement, previously disturbed signals, a physical contradiction or a missing or non-unique example match. Examine individual signals before accepting a hypothesis.
- **Inspect candidate** requires agreement between the graph, decision tree and one plausible simulated case. The graph score is uncalibrated. The readers share signals and synthetic assumptions.

The adaptive inlet model fits the simulator's two frequencies over up to 480 reference minutes, using a minimum of 240. It must reduce the last hour's mean absolute error by at least 20% versus recent constant flow and pass amplitude and shift checks. These forecasts still assume recent transfer rates persist. Later observations are scored separately. Partial horizons and failed balances remain unscored.

`verify-replay` recomputes a report from the embedded measurements and installed model files. A mismatch returns exit status 1 and identifies changed sections. Input hashes cover ordered numeric readings, field names and start time. Matching results establish reproducibility on the local build. They cannot prove the source identity or sensor accuracy.

## Reproduce the experiments

```sh
make incident-eval
python -m unittest discover -s tests -p 'test_incident*.py'
```

The evaluation writes both reports under `build/`. The frozen [example bank](../research/incident-examples.json) can be regenerated with `python -m research.incident_examples` after building `build/neuro`. That command replaces the tracked bank. It fits 48 simulated cases per class before removing exact duplicate signatures, then uses 80 other examples per class to set a 90% target distance radius. Some deterministic signatures have zero radius. Even small sensor noise can therefore increase the review rate.

[Classification report](../reports/incident-evaluation.json) · [Forecast report](../reports/flow-evaluation.json)

| Synthetic test | Result |
|---|---|
| Graph alone at a supplied onset | 635 correct first choices in 800 windows, including normal operation |
| Automatic triage on 700 single faults | 495 correct candidates, 190 reviews, 2 incomplete windows and 13 missed alerts |
| 100 matched normal windows | No alert |
| 200 windows outside the eight classes | 199 reviews and 1 missed alert |
| 144 persistent-fault spill scenarios | Constant flow missed 10 spills and produced 0 false alerts. Adaptive flow missed 0 and produced 4 false alerts |

Automatic triage uses the first confirmed departure within the first 68 affected minutes. The benchmark contains 100 shared operating conditions across eight classes and 50 additional conditions across four unfamiliar masks. Known-onset and automatic results use the same 800 windows. The spill study supplies onset and holds each fault active. The harmonic model shares its frequencies with the simulator. None of these results measure field reliability, safety or independent-site performance.
