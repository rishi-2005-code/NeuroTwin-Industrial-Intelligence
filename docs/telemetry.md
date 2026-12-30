# Telemetry and recovery runbook

Use this guide when a fleet reading is missing, late or flagged. Coverage tells you how much time was measured. Delivery delay tells you how long the reading took to reach the collector. A complete shift can still arrive hours late.

## Rehearse an outage

After [environment setup](../README.md#start-on-macos-or-linux), run the following with an OpenSSL CLI that supports `req -addext`.

```sh
make recovery-drill
```

The [drill](../tools/recovery_drill.py) creates temporary credentials, a loopback HTTPS collector, a disk queue and a site database in SQLite WAL mode. It discards the first successful reply before the sender can delete its record, closes the queue, reopens it and drains the backlog. It rehearses an encrypted backup in memory, restores to a fresh database and compares both reports for the same hour. All files stay in a temporary directory.

| Check | Expected result |
| --- | --- |
| Immediately after interruption | 59 rows still queued, 1 already at the collector |
| After replay | 0 queued, 59 measurements, 59 first-arrival records |
| One-hour report | 3,480 valid seconds, 60 missing, 60 flagged |
| Review flags | Coverage and Delivery lag |
| Restored site | Identical time breakdown and receipt statistics, 1 disabled device, verified journal |

A discrepancy fails the command. This synthetic test exercises process recovery on one host. Separately test actual power interruption, storage limits, network faults and recovery time under supervision on the intended hardware.

## Inspect a shift

Run `python -m lab fleet demo` and open [Fleet](http://127.0.0.1:8780/fleet/) → **Telemetry**. Select **North**, then **Review M-005**. About half the six-hour window contains flagged measurements. Compare the missing and flagged totals before treating the shortfall as a communications outage. The offline demo has a fixed six-hour snapshot. Synthetic readings have no network latency estimate.

The live console offers 1, 6, 12 and 24 hours. Each strip contains 24 equal intervals, oldest first. **Export page** downloads the current page of up to 12 assets. Totals on screen cover that page only. A site filter changes the selection within an authorized database. Keep separate tenants in separate deployments.

On the trusted host, use the site's configured environment, including `NT_TENANT` when set. Substitute the real database and site ID. Omit `--site` for all sites. Use an integer UTC epoch second with `--end` to revisit a window.

```sh
python -m lab fleet --db runs/fleet.sqlite telemetry --site North --hours 6 --strict
python -m lab fleet --db runs/fleet.sqlite telemetry --hours 24 --format prometheus
```

The command reads all pages in a single transaction. It requires an existing site database. With `--strict`, a completed report exits 2 for review flags or an empty selection and 0 for a clean selection. Treat missing output or execution errors separately. For a textfile collector, write a temporary file in the destination directory and rename it only after a successful non-strict export. Check both `neurotwin_telemetry_review_required` and the age of `neurotwin_telemetry_window_end_seconds`. A stale file can still report zero issues. Unknown per-asset metrics are omitted.

API clients with viewer access can use the [fleet dispatcher](fleet.md) operation `telemetry`. Pass `hours`, optional `site` and a `limit` of 1–50. Reuse the returned `end` and pass `next_after` as `after` until it is null. This fixes the time window across requests. Backfilled readings can still change the results. Retain the exported report for review.

### Interpret the evidence

Each recorded timestamp marks the end of a measurement. The window excludes its start and includes its end. Intervals are clipped at the start. Later records cannot fill the trailing gap. A five-second reading at a one-minute cadence earns five seconds of coverage.

| Output or warning | What to check |
| --- | --- |
| Missing | No observation covers that time. Compare the longest gap with power, queue and shift logs. |
| Flagged | Review the recorder fault mask and instrument condition before using the channel. |
| Other source | Manual entries and imports can document work. Only authenticated recorder intervals count toward site coverage. |
| No cadence or outside cadence | Check the registered `expected_seconds` and the measured duration. Overlong measurements are excluded. |
| No valid data or Stale | Look for a valid interval in the window. Check the link when the last valid interval is older than three expected intervals. |
| Coverage | Valid time fell below the 99% reporting target. A negative `budget_s` is the deficit in seconds. The target describes data collection availability only. |
| Delivery lag | The nearest-rank 95th percentile exceeds one expected interval. Inspect the queue before investigating the machine. |
| Clock lead or Missing receipts | Compare collector and recorder clocks. Negative delays and legacy readings with unknown arrival times are counted separately and excluded from percentiles. |

A retransmission keeps the original receipt time. Delay statistics include flagged recorder packets, which still exercised the link. Pilot coverage averages the valid time fractions of assets with a configured cadence. Record how many assets qualified alongside that percentage.

## Drain an interrupted queue

Keep the original recording. Configure `FLEET_QUEUE_DAYS` consistently on the diagnostic host and collector (default 7, allowed 1–31). The optional `FLEET_QUEUE_MAX_ROWS` limits pending rows per device. Size it from the sampling rate, expected outage and space available for SQLite files and journals.

```sh
python -m lab fleet queue-status --queue runs/queue.sqlite --device gateway-01
python -m lab fleet forward gateway-01 "$COLLECTOR_URL" --ca runs/collector.crt \
  --queue runs/queue.sqlite --limit 250 --retries 2
python -m lab fleet queue-status --queue runs/queue.sqlite --device gateway-01
```

1. Inspect `oldest_age_s`, `expires_in_s`, `expired` and `ahead_of_clock`. These estimates use local time and retention. A packet over ten seconds ahead or beyond retention needs review. Preserve blocked records and reconcile clocks and retention with the collector operator. Never change timestamps to force acceptance.
2. Use the paired device's protected prompt and verified HTTPS collector URL. Forward up to 1,000 rows at a time, oldest first. The optional 0–5 retries are shared across the batch and default to zero. A rejected identity, malformed reply or pending firmware update requires review.
3. Confirm that pending rows decrease. An ambiguous reply leaves the record queued for exact replay. An attempted interval establishes a boundary for new inserts. Keep one forwarder per device and investigate conflicts before resuming imports.
4. Verify the recovered window in Telemetry. For a paired device, the link review requires three consecutive timely, unflagged readings from that recorder after the incident began.

For file ingestion, `python -m lab fleet spool gateway-01 runs/packets.json --queue runs/queue.sqlite` accepts a JSON array of 1–10,000 objects with exactly `t`, `version` and a [reading](fleet.md). The file limit is 16 MiB and each serialized packet is limited to 8,192 bytes. Duplicate keys, conflicts, overlaps or exceeding the queue limit roll back the whole file. Preserve the source, resolve the conflict or drain the queue, then retry. An identical packet still pending adds no row.

## Rehearse and restore a site

Use an existing site and a new archive name. Supply a separate 14–512 character passphrase through the hidden prompt. Keep it in the site's secret store. Use protected local storage with hard-link support and enough memory for multiple copies of the database. Retain the returned `journal_head` independently alongside the recovery point, tenant and archive identifier.

```sh
python -m lab fleet --db runs/fleet.sqlite backup runs/shift.enc
```

Obtain `EXPECTED_HEAD` from the independent record. The rehearsal authenticates the archive, checks its tenant, database and journal, applies recovery restrictions in memory and reports the affected inventory. It does not create a restored database. Confirm the newest sample, counts and recovery point before proceeding.

```sh
python -m lab fleet backup-check runs/shift.enc --expect-head "${EXPECTED_HEAD:?Set the retained journal head}"
```

On a separate recovery host, isolate writers and external dispatchers before restoring. Choose an unused destination with no SQLite journal, WAL or shared-memory sidecars. Do not overwrite the live database.

```sh
python -m lab fleet --db runs/recovered.sqlite restore runs/shift.enc --expect-head "${EXPECTED_HEAD:?Set the retained journal head}"
python -m lab fleet --db runs/recovered.sqlite telemetry --hours 6
```

Record the new journal head and compare the same fixed window with the archived report. Sessions and peer registrations are cleared. The installation identity changes, devices are disabled, releases are suspended and active OEM grants are revoked. Review restored accounts and privileges against current records, reissue field packs, re-pair approved devices and explicitly reauthorize integrations. Reconcile **Unconfirmed** orders with the [receiving system](fleet.md) before dispatch. Keep the old host isolated to prevent concurrent writers. Record elapsed recovery time and any measurements outside the backup window.
