# Data dictionary

Every data file in `experiments/`: what produced it, what one row or line represents,
and what each field means. All timestamps are Unix epoch seconds (`time.time()`)
unless stated otherwise. Host and VM clocks agree to about 1.2 ms.

Run IDs encode where a row came from:

| Prefix | Source |
|---|---|
| `smoke-`, `manual-` | Part 1 setup checks and manual (manager-off) trials |
| `sweep-01` … `sweep-10` | Part 1 automated crash trials (the reported results) |
| `e1-dry-…` | Experiment 1 dry run |
| `e1-12102054-…` | Experiment 1 full run (90 trials) |
| `e1-abl-…` | Ablation: `tcp_user_timeout` only (5 trials) |
| `e2-dry-…` | Experiment 2 dry run |
| `e2-full-…` | Experiment 2 full run (20 trials) |
| `ss-check…`, `test-check` | Kernel-observation run and connectivity checks |

A full Experiment 1 run ID reads `e1-<tag>-<trial#>-<cut>-<profile>-<outage>s-r<rep>`,
for example `e1-12102054-001-drop-tuned-5s-r4`.

---

## Part 1: crash recovery

### `acknowledged.jsonl`
Written by `workload/write_client.py`. One line per write whose `COMMIT` was
confirmed. This file is the ground truth for Part 1.

| Field | Meaning |
|---|---|
| `run_id` | trial ID |
| `seq` | sequence number of the write within the trial |
| `t` / `ack_time` | when the confirmation arrived |
| `iso` | the same time as an ISO-8601 string |

1,825 lines in total; the 10 `sweep-` trials account for 1,766.

### `writer_events.jsonl`
Written by `workload/write_client.py`. One line per write **attempt**, whatever the
outcome. Used to diagnose the recovery window.

| Field | Meaning |
|---|---|
| `outcome` | `acknowledged`, `connect_failed`, `insert_failed`, or `uncertain` (see the `write_client.py` docstring) |
| `error` | error text, for failed attempts |
| `run_id`, `seq`, `t`, `iso` | as above |

### `manager.jsonl`
Written by `recovery/manager.py --mode real`. One line per manager event.

| `event` | Meaning |
|---|---|
| `probe_failed` | a `SELECT 1` probe failed; `consecutive_failures` counts them |
| `failure_declared` | threshold reached (3 failures); `vm_state` is what `virsh` reported |
| `restart_requested` | the manager ran `virsh start` |
| `service_recovered` | the first successful probe after a restart |
| `vm_running_but_database_unreachable` | VM was on but the database did not answer; **no** restart was attempted |
| `database_healthy_again` | probes recovered without a restart |
| `verify_probe` | output of `--verify-only` pre-flight check |

Simulated runs (`--mode sim`) log to `manager_sim.jsonl` instead, so they can never
mix with real results.

### `results.csv`
Written by `experiments/summarize.py`, one row per trial.

| Column | Meaning |
|---|---|
| `kind` | `manual` or `automated` |
| `stop_time` | recorded just before `virsh destroy` |
| `start_request_time` | when `virsh start` was issued |
| `detection_interval_s` | `stop_time` → manager declared failure |
| `client_visible_write_gap_s` | **incorrect (about 0.2 s); do not use.** See `summary_corrected.csv` |
| `acknowledged_writes_missing` | confirmed writes absent from the database |

### `summary_corrected.csv`
Written by `experiments/plot_results.py`. The corrected Part 1 numbers used in the
paper.

| Column | Meaning |
|---|---|
| `outage_s` | longest gap between consecutive confirmed writes around the crash |
| `detection_from_stop_s` | crash → failure declared |
| `boot_s` | restart requested → database reachable again (the earlier of the manager's first successful probe and the client's first confirmed write); covers VM boot + PostgreSQL start |
| `confirmed_writes` | confirmed writes in the trial |
| `missing_confirmed_writes` | confirmed writes absent afterwards (0 in every trial) |
| `last_write_after_stop_s` | how long after `stop_time` the last pre-crash write was confirmed (explains the original 0.2 s bug) |

### `sweep-NN.writer.log`, `sweep_verify.log`
Console output of the writer and of `verify.py` for each sweep trial. The verify log
shows `acknowledged`, `present after recovery`, and the list of missing IDs (empty in
every trial).

---

## Part 2: edge-to-cloud sync

### `edge_acks.jsonl`
Written by `workload/edge_client.py`. One line per write the **edge** database
confirmed (`run_id`, `seq`, `ack_time`). This is the ground truth that
`verify_sync.py` checks the cloud against.

### `edge_client_events.jsonl`
Written by `workload/edge_client.py`. Non-acknowledged attempts only
(`connect_failed`, `insert_failed`, `uncertain`) with the error text.

### `cuts.jsonl`
Written by `infra/cut.sh`. One line per fault-injection action.

| Field | Meaning |
|---|---|
| `action` | `down`, `reject`, `drop`, or `restore` |
| `t_start` | when the script started the action |
| `t_end` | when the action had been applied. Analysis uses this as the cut / restore time |

### `agent_log_snapshot.jsonl`
A copy of the sync agent's log (`~/sync_events.jsonl` on the edge), taken by the
runners. One line per agent event.

| `event` | Fields |
|---|---|
| `agent_start` | `table`, `batch_size`, `profile`, `crash_after_commit` |
| `connect_ok` | `took_s` |
| `connect_failed` | `took_s`, `error` |
| `batch_confirmed` | `n` (rows sent), `inserted` (rows the cloud stored), `already_present` (`n - inserted`: resends the primary key skipped), `sent_t`, `took_s` |
| `batch_failed` | `stage` (`insert` or `commit`), `n`, `took_s`, `error` |
| `injected_crash_after_commit` | `n`, `inserted`. Experiment 2 only: the agent exited here on purpose |
| `agent_refused_second_copy` | a second agent tried to start and was refused by the advisory lock |

### `exp1_results.csv`
Written by `experiments/run_exp1.py`. One row per trial (90 rows). The same columns
are used in `ablation_results.csv`, `exp1_dryrun.csv`, and `exp1_aborted_sleep.csv`.

| Column | Meaning |
|---|---|
| `cut` | `down`, `reject`, or `drop` |
| `profile` | `default`, `tuned`, or `usertimeout` |
| `outage_s` | planned outage length |
| `rep` | repetition number (1–5) |
| `cut_t`, `restore_t` | `t_end` of the cut and of the restore in `cuts.jsonl` |
| `outage_actual_s` | `restore_t - cut_t` |
| `noticed_s` | `cut_t` → first agent error. **Empty = the agent never noticed during the outage** |
| `first_error` | text of that first error |
| `stall_s` | `restore_t` → first `batch_confirmed` after the restore (**headline metric**) |
| `catchup_s` | `restore_t` → every record written before the restore is synced |
| `acknowledged` | records the edge confirmed in this trial |
| `lost`, `duplicates` | from `verify_sync.py` |
| `drained` | whether the backlog fully drained before verification |

### `exp1_correctness.csv`
Written by `workload/verify_sync.py`, one row per verified run. It contains the 90
Experiment 1 trials **and** the 5 ablation trials. Filter on `run_id`. The same
columns are used in `exp2_correctness.csv`, `exp1_dryrun_correctness.csv`,
`exp1_aborted_sleep_correctness.csv`, and `sync_results.csv`.

| Column | Meaning |
|---|---|
| `table` | cloud table checked |
| `acknowledged` | records confirmed by the edge (`edge_acks.jsonl`) |
| `missing_on_edge` | acknowledged but not in `edge_records` (should be 0) |
| `unsynced_on_edge` | still `synced_at IS NULL` at verification (should be 0) |
| `cloud_rows`, `cloud_distinct` | total and distinct `(run_id, seq)` rows in the cloud |
| `lost` | acknowledged but not in the cloud |
| `duplicates` | `cloud_rows - cloud_distinct` |
| `resends` | sum of `already_present` from the agent log during the run |
| `batches_confirmed`, `batches_failed`, `connects_failed` | agent-log counts during the run |
| `drained` | whether the edge backlog emptied within `--wait-drain` |
| `verified_at` | when verification ran |

### `exp2_results.csv`
Written by `experiments/run_exp2.py`. One row per trial (20 full + 2 dry-run rows;
filter on `e2-full-`).

| Column | Meaning |
|---|---|
| `table` | `cloud_records` (primary key) or `cloud_records_nouniq` (no unique key) |
| `crash_logged` | the agent logged `injected_crash_after_commit` |
| `crash_batch_n` | size of the batch committed before the crash (50) |
| `acknowledged`, `lost`, `duplicates`, `resends`, `drained` | as in the correctness files |

### `kernel_settings.txt`
Edge VM kernel version, `net.ipv4.tcp_retries2`, and the route to the cloud
(`ip route get 10.10.0.20`, which shows no custom `rto_min`).

### `ss_drop60.txt`
`ss -tni dst 10.10.0.20:5432` on the edge, once per second for 150 s during one 60 s
`drop` outage. Each snapshot starts with `=== <epoch time>`; the `rto:` and
`backoff:` fields are the kernel's retransmission timeout (ms) and consecutive
backoff count. Read by `experiments/plot_kernel.py`.

### `ss_client.out`
Console output of the edge client during the kernel observation (1,400 records
acknowledged, no failures).

### Logs
`exp1_run.log`, `exp2_run.log`, `ablation_run.log`, and `exp1_aborted_sleep.log` are
the runners' console output, one line per trial.

### Excluded runs
`exp1_aborted_sleep.*` is an Experiment 1 attempt that was stopped because the
laptop went into suspend, which would create false outages. It is kept for
transparency and is **not** part of the reported results.
