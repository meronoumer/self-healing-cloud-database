# When Rebooting Isn't Enough

**Crash recovery and edge-to-cloud synchronization under network failures**

Meron Oumer · CSC 262: Operating Systems, Smith College · December 2026

This repository contains the code, raw data, and analysis scripts for a two-part
systems project:

1. **Part 1: Crash recovery.** PostgreSQL runs inside a virtual machine (VM). A
   recovery manager on the host detects when the VM has stopped and restarts it.
   The question: is any confirmed write lost, and how long is the service down?
2. **Part 2: Edge-to-cloud sync.** An "edge" database keeps accepting writes while
   its network link is down, and a sync agent forwards those writes to a "cloud"
   database when the link returns. The questions: does every record reach the cloud
   exactly once, and how long after the network comes back does syncing resume?

Everything runs on one Linux laptop using KVM/QEMU VMs, so every experiment can be
reproduced without cloud accounts or special hardware.

---

## Contents

- [Key results](#key-results)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Test environment](#test-environment)
- [Setup from scratch](#setup-from-scratch)
- [Reproducing Part 1: crash recovery](#reproducing-part-1-crash-recovery)
- [Reproducing Part 2: edge-to-cloud sync](#reproducing-part-2-edge-to-cloud-sync)
- [Regenerating the figures](#regenerating-the-figures)
- [How the sync protocol works](#how-the-sync-protocol-works)
- [Metrics and definitions](#metrics-and-definitions)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [References](#references)

Further documentation:

| Document | What it covers |
|---|---|
| [`docs/DATA.md`](docs/DATA.md) | Every data file in `experiments/`: what produced it and what each column means |
| [`RUNBOOK.md`](RUNBOOK.md) | Step-by-step procedure for the Part 1 crash trials |
| [`build_guide.md`](build_guide.md) | The original Part 1 build plan: VM creation, PostgreSQL setup, first code |

---

## Key results

### Part 1: crash recovery (10 trials)

| Measure | Result |
|---|---|
| Confirmed writes | 1,766 |
| Confirmed writes lost | **0** |
| Median client-visible outage | **25.9 s** (range 23.2 to 31.2 s) |
| Share of outage spent booting the VM and starting PostgreSQL | about 71% (17 to 19 s) |
| Detection time (3 failed probes) | about 6.5 s or 8.8 s (two clusters) |

![Part 1 outage breakdown](experiments/figures/1_outage_breakdown.png)

### Part 2, Experiment 1: network failures (90 trials)

Three kinds of failure (`reject`, `drop`, `down`) × three outage lengths (5, 20,
60 s) × two settings profiles (`default`, `tuned`) × 5 repetitions, in shuffled order.

- **Correctness:** 43,501 records confirmed on the edge; **0 lost, 0 duplicated**.
- **Recovery time:** depends on whether the failure is *loud* or *silent*.

Median seconds that syncing stays stuck **after** the link is restored:

| Failure | Settings | Noticed (s) | 5 s outage | 20 s outage | 60 s outage |
|---|---|---|---|---|---|
| reject (loud) | default | 0.1 | 0.7 | 0.5 | 0.4 |
| reject (loud) | tuned | 0.1 | 0.7 | 0.6 | 0.3 |
| drop (silent) | default | never | 1.2 | 6.2 | **46.0** |
| drop (silent) | tuned | 3.5 | 0.2 | 1.8 | 0.6 |
| down (silent) | default | never | 0.6 | 5.9 | **47.4** |
| down (silent) | tuned | 3.5 | 0.0 | 0.1 | 0.2 |

![Experiment 1 stall times](experiments/figures/exp1_stall.png)

### Kernel observation: why the silent stall happens

During one 60-second `drop` outage, `ss -tni` was sampled on the edge every second.
The kernel's TCP retransmission timeout (RTO) doubled on every retry, from 203 ms to
51.968 s (= 203 ms × 2⁸). That 52-second wait began about 8 s before the network was
restored, so the connection stayed stuck for about **44.5 s** after the restore.

![Kernel retry timer](experiments/figures/kernel_rto.png)

### Ablation: which setting fixes it

With **only** `tcp_user_timeout=3000` set (5 trials, `drop`, 60 s): outage noticed
after about 3.5 s, median stall **0.9 s** (range 0.3 to 1.0), 0 lost, 0 duplicates.
That one setting is enough.

### Experiment 2: forced resend at the worst moment (20 trials)

The agent was made to exit right after the cloud committed a 50-record batch,
**before** the edge marked it synced, so the batch was always sent again.

| Cloud table | Trials | Lost | Resends ignored | Duplicates stored |
|---|---|---|---|---|
| `cloud_records` (primary key) | 10 | 0 | 50 per trial | **0** |
| `cloud_records_nouniq` (no unique key) | 10 | 0 | 0 | **50 per trial** |

**Takeaway:** "confirm, then mark" prevents loss by sometimes sending twice; the
primary key plus `ON CONFLICT DO NOTHING` makes sending twice harmless. Being
*correct* after a failure and *recovering quickly* from it are separate properties,
and the second often comes down to defaults nobody chose on purpose.

---

## Architecture

<img width="1140" height="536" alt="Architecture diagram" src="https://github.com/user-attachments/assets/b832d9e4-31ef-4103-86bb-cd9feac4cb23" />

### Part 1

```
 Laptop (host)                                   VM: pg-recovery-test
 ┌──────────────────────────────┐                ┌─────────────────────┐
 │ write_client.py ── writes ───┼── NAT network ─▶ PostgreSQL          │
 │ manager.py ── SELECT 1 /s ───┼────────────────▶  (table: writes)    │
 │      └─ after 3 failures:    │                └─────────────────────┘
 │         virsh start          │
 │ verify.py (after each trial) │
 └──────────────────────────────┘
```

### Part 2

```
 Laptop (host)
 ┌─────────────────────────────────────────────────────────────┐
 │ edge_client.py   writes 10 records/s to the edge            │
 │ cut.sh           breaks / restores the edge↔cloud link      │
 │ agent.sh         starts / stops the sync agent over SSH     │
 │ run_exp1.py / run_exp2.py   run the trials                  │
 │ verify_sync.py   checks every confirmed record              │
 └──────────┬──────────────────────────────────────────┬───────┘
            │ default NAT (192.168.122.0/24)           │ (SSH for cut.sh)
            ▼                                          ▼
 ┌──────────────────────────┐   "wan" network    ┌──────────────────────────┐
 │ EDGE  pg-recovery-test   │   10.10.0.0/24     │ CLOUD  pg-cloud          │
 │ 192.168.122.92           │◀──────────────────▶│ 10.10.0.20               │
 │ 10.10.0.10               │   (this link is    │ PostgreSQL               │
 │ PostgreSQL: edge_records │    the one we cut) │  cloud_records           │
 │ sync_agent.py            │                    │  cloud_records_nouniq    │
 └──────────────────────────┘                    └──────────────────────────┘
```

The laptop-to-edge path is never cut, so the edge client keeps writing through
every outage. Only the edge-to-cloud link on the isolated `wan` network is broken.

---

## Repository layout

```
.
├── README.md                 this file
├── RUNBOOK.md                Part 1 trial procedure (manual and automated)
├── build_guide.md            Part 1 build plan and starter code
├── requirements.txt          Python packages for the laptop
├── docs/
│   └── DATA.md               data dictionary for every file in experiments/
├── notes/
│   └── plan.md               base configuration (durability settings, host specs)
├── infra/                    virtual network, connection settings, fault injection
│   ├── wan.xml               libvirt definition of the isolated 10.10.0.0/24 network
│   ├── env.example.sh        template for infra/env.sh (connection strings)
│   ├── schema_edge.sql       table definitions on the edge database
│   ├── schema_cloud.sql      table definitions on the cloud database
│   ├── cut.sh                down | reject | drop | restore the edge↔cloud link
│   └── agent.sh              start | stop | status the sync agent on the edge
├── recovery/
│   └── manager.py            Part 1 recovery manager (probe, detect, restart)
├── workload/
│   ├── write_client.py       Part 1 continuous writer (logs confirmed writes)
│   ├── verify.py             Part 1 verifier (confirmed writes vs. database)
│   ├── edge_client.py        Part 2 writer to the edge database
│   ├── sync_agent.py         Part 2 edge→cloud sync agent (runs on the edge VM)
│   └── verify_sync.py        Part 2 verifier (lost / duplicates / resends)
└── experiments/
    ├── run_exp1.py           Experiment 1 runner (network failures)
    ├── run_exp2.py           Experiment 2 runner (forced resend)
    ├── summarize.py          Part 1 per-trial summary (original; see note below)
    ├── plot_results.py       Part 1 figures + corrected summary
    ├── plot_exp1.py          Figure: Experiment 1 stall times
    ├── plot_kernel.py        Figure: kernel retry timer
    ├── figures/              all generated figures
    └── *.csv, *.jsonl, *.log, *.txt   raw data (see docs/DATA.md)
```

`infra/env.sh` holds the real connection strings and is deliberately listed in
`.gitignore`. Copy `infra/env.example.sh` to create it.

---

## Test environment

| Component | Details |
|---|---|
| Host | Dell Latitude 7380, Intel Core i5-7300U (2 cores), 14 GB RAM, Ubuntu Linux |
| Virtualization | KVM/QEMU managed with libvirt (`qemu:///system`) |
| VM disks | qcow2, default (writeback) cache |
| Guest OS | Ubuntu Server, Linux kernel 7.0 |
| Database | PostgreSQL with `fsync=on`, `synchronous_commit=on` (defaults) |
| Edge VM | `pg-recovery-test`: 192.168.122.92 (NAT), 10.10.0.10 (wan) |
| Cloud VM | `pg-cloud`: 10.10.0.20 (wan), created by cloning the edge VM |
| Guest TCP settings | `net.ipv4.tcp_retries2 = 15`, no custom minimum RTO on the route |
| Clock offset edge↔cloud | about 1.2 ms (measured with database `clock_timestamp()`) |

Fault scope for Part 1: `virsh destroy` kills the VM process, but the host OS and its
page cache survive. It is a VM crash, not a power-loss test.

---

## Setup from scratch

These steps rebuild the testbed on a fresh Ubuntu laptop. Part 1 needs only the
edge VM; Part 2 needs both VMs and the `wan` network.

### 1. Host prerequisites

Enable hardware virtualization (Intel VT-x / AMD-V) in the BIOS, then:

```bash
sudo apt install qemu-kvm libvirt-daemon-system libvirt-clients virtinst \
                 virt-manager libguestfs-tools postgresql-client python3-venv
sudo usermod -aG libvirt "$USER"        # log out and back in afterwards
virsh -c qemu:///system list --all      # should run without errors

git clone https://github.com/meronoumer/self-healing-cloud-database.git
cd self-healing-cloud-database
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

> Run `virt-manager` / `virt-clone` with the venv **deactivated**. Inside the venv
> they fail with `No module named 'gi'`.

### 2. Create the edge VM

Create an Ubuntu Server VM named `pg-recovery-test` on libvirt's default NAT
network ([`build_guide.md`](build_guide.md), section C, has exact commands). Inside
the VM:

```bash
sudo apt install postgresql python3-psycopg
sudo -u postgres createuser --pwprompt lab
sudo -u postgres createdb -O lab failure_lab
```

Allow connections from the host network: set `listen_addresses = '*'` in
`postgresql.conf`, add a `host failure_lab lab 192.168.122.0/24 scram-sha-256` line
(and `10.10.0.0/24` for Part 2) to `pg_hba.conf`, open port 5432 if `ufw` is on, and
restart PostgreSQL.

### 3. Create the wan network and the cloud VM (Part 2 only)

```bash
virsh -c qemu:///system net-define infra/wan.xml
virsh -c qemu:///system net-start wan
virsh -c qemu:///system net-autostart wan

# with the edge VM shut off, and the venv deactivated:
virt-clone --connect qemu:///system --original pg-recovery-test --name pg-cloud --auto-clone
sudo virt-sysprep -d pg-cloud --operations machine-id,ssh-hostkeys
```

Attach both VMs to `wan` with the MAC addresses listed in `infra/wan.xml` (so they get
10.10.0.10 and 10.10.0.20), start them, and make sure the host can SSH to both with
keys (`ssh-copy-id meron@192.168.122.92`, `ssh-copy-id meron@10.10.0.20`). On the
cloud VM, the SSH user needs passwordless `sudo` for `iptables`, which `cut.sh` uses.

### 4. Create the tables

```bash
psql "host=192.168.122.92 dbname=failure_lab user=lab" -f infra/schema_edge.sql
psql "host=10.10.0.20     dbname=failure_lab user=lab" -f infra/schema_cloud.sql
```

### 5. Connection settings

```bash
cp infra/env.example.sh infra/env.sh     # then edit the password
source infra/env.sh
```

### 6. Install the sync agent on the edge

The agent runs **on the edge VM**, not on the laptop:

```bash
scp workload/sync_agent.py meron@192.168.122.92:~/sync_agent.py
```

Re-run this every time you change `workload/sync_agent.py`.

### Every new terminal

```bash
cd ~/self-healing-cloud-database && source .venv/bin/activate && source infra/env.sh
```

---

## Reproducing Part 1: crash recovery

The full procedure, including the manual baseline and diagnostics, is in
[`RUNBOOK.md`](RUNBOOK.md). In short, with three terminals:

```bash
# terminal 1: recovery manager
python recovery/manager.py --mode real

# terminal 2: writer (10 writes/s, logs every confirmed write)
python workload/write_client.py sweep-01

# terminal 3: crash the VM, note the stop time
date +%s.%N; virsh -c qemu:///system destroy pg-recovery-test
```

The manager probes with `SELECT 1` every second (`--poll-interval 1`), declares
failure after three consecutive failures (`--fail-threshold 3`), checks that the VM
is actually off, and runs `virsh start`. If the VM is **running** but the database
does not answer, it logs `vm_running_but_database_unreachable` and does **not**
reboot. That case needs a human.

After each trial, verify and plot:

```bash
python workload/verify.py sweep-01           # confirmed writes vs. database
python experiments/plot_results.py           # figures + summary_corrected.csv
```

`recovery/manager.py --mode sim` exercises the manager's state machine with a
scripted fake, without any VM. It logs to `experiments/manager_sim.jsonl`, a separate
file, so simulated events can never mix with real results.

> **Note on `summarize.py`:** its `client_visible_write_gap_s` column (in
> `results.csv`) reports about 0.2 s outages. That number is wrong: a write can be
> confirmed in the instant before `virsh destroy` takes effect and was counted as the
> first write after recovery. `plot_results.py` recomputes the outage as the
> **longest gap between consecutive confirmed writes** and writes the corrected
> values to `summary_corrected.csv`. Use those.

---

## Reproducing Part 2: edge-to-cloud sync

### Fault injection

`infra/cut.sh` breaks and restores the edge↔cloud link and appends exact start/end
times to `experiments/cuts.jsonl`:

| Command | What it does | What the agent sees |
|---|---|---|
| `infra/cut.sh reject` | `iptables ... --dport 5432 -j REJECT --reject-with tcp-reset` on the cloud | immediate error (**loud**) |
| `infra/cut.sh drop` | `iptables ... --dport 5432 -j DROP` on the cloud | no reply at all (**silent**) |
| `infra/cut.sh down` | `virsh domif-setlink pg-cloud <mac> down`, unplugging the cloud VM's virtual cable | no reply at all (**silent**) |
| `infra/cut.sh restore` | undoes all of the above | |

The sync agent is controlled with `infra/agent.sh start [flags] | stop | status`.
Only one agent can run at a time (PostgreSQL advisory lock 262). `stop` matches the
pattern `'^python3 .*sync_agent'` so it never kills its own SSH session.

### Agent settings profiles

`sync_agent.py --profile` adds these libpq parameters to the cloud connection:

| Profile | Extra connection parameters |
|---|---|
| `default` | none (library and kernel defaults) |
| `tuned` | `connect_timeout=2 keepalives=1 keepalives_idle=1 keepalives_interval=1 keepalives_count=3 tcp_user_timeout=3000` |
| `usertimeout` | `tcp_user_timeout=3000` only (used for the ablation) |

### Experiment 1: network failures (≈2.5 h unattended)

```bash
python -u experiments/run_exp1.py --dry-run --tag dry | tee experiments/exp1_dryrun.log   # 3 trials
python -u experiments/run_exp1.py | tee experiments/exp1_run.log                           # 90 trials
```

Each trial: (re)start the agent with a profile → write for 10 s → cut → hold for the
outage length → restore → write 10 more s → wait for the backlog to drain → verify.
Trial order is shuffled with seed 262. Results go to `experiments/exp1_results.csv`
and `experiments/exp1_correctness.csv`.

Useful flags: `--cuts`, `--profiles`, `--outages`, `--reps`, `--batch-size`,
`--results`, `--tag` (run-ID prefix).

### Kernel observation (≈3 min)

Records the kernel's TCP state on the edge once per second during one 60 s silent
outage, with the default profile:

```bash
ssh meron@192.168.122.92 'uname -r; sysctl net.ipv4.tcp_retries2; ip route get 10.10.0.20' \
    | tee experiments/kernel_settings.txt
infra/cut.sh restore
infra/agent.sh start --profile default
ssh meron@192.168.122.92 'for i in $(seq 1 150); do echo "=== $(date +%s.%N)"; ss -tni dst 10.10.0.20:5432; sleep 1; done' > experiments/ss_drop60.txt &
python workload/edge_client.py ss-check2 --duration 140 > experiments/ss_client.out 2>&1 &
sleep 10; infra/cut.sh drop; sleep 60; infra/cut.sh restore; wait
infra/agent.sh stop
python experiments/plot_kernel.py
```

### Ablation: `tcp_user_timeout` alone (≈8 min)

```bash
python -u experiments/run_exp1.py --cuts drop --profiles usertimeout --outages 60 --reps 5 \
    --tag abl --results experiments/ablation_results.csv | tee experiments/ablation_run.log
```

### Experiment 2: forced resend (≈7 min)

Uses the agent's test-only flag `--crash-after-commit 1`, which exits immediately
after the first successful cloud commit and before marking the batch synced:

```bash
python -u experiments/run_exp2.py --dry-run --tag dry      # 1 trial per table
python -u experiments/run_exp2.py --tag full | tee experiments/exp2_run.log   # 20 trials
```

Each trial drains any old backlog, writes about 120 records with no agent running,
runs the crashing agent (expects exit code 3), starts a normal agent to resend and
finish, then verifies. Results go to `experiments/exp2_results.csv`.

---

## Regenerating the figures

All figures are built from the committed data:

| Figure | Command | Output |
|---|---|---|
| Part 1 outage breakdown, probes, example timeline | `python experiments/plot_results.py` | `figures/1_outage_breakdown.png`, `2_detection_probes.png`, `3_example_timeline.png` |
| Experiment 1 stall times | `python experiments/plot_exp1.py` | `figures/exp1_stall.png` (also prints the medians table) |
| Kernel retry timer | `python experiments/plot_kernel.py` | `figures/kernel_rto.png` |

---

## How the sync protocol works

Delivering each record exactly once is hard because of one ambiguous case: the cloud
commits a batch, the connection fails before the confirmation reaches the edge, and
the edge cannot tell whether the batch arrived. The agent handles it with two rules.

**Rule 1: confirm, then mark (at-least-once delivery).** Each loop iteration in
`sync_agent.py`:

1. selects up to 50 rows from `edge_records` where `synced_at IS NULL`;
2. inserts them into the cloud table in one transaction;
3. waits for `COMMIT` to succeed;
4. **only then** sets `synced_at = now()` on the edge.

Any error before step 4 leaves the rows unsynced, so they are sent again later.
Nothing confirmed on the edge can be lost, but a batch may be sent twice.

**Rule 2: idempotent storage.** `cloud_records` has the primary key
`(run_id, seq)`, and the insert uses `ON CONFLICT DO NOTHING`. A record that arrives
a second time is skipped, and the agent logs it as `already_present`. That is how
resends are counted.

Together these give **effectively-once** delivery. Experiment 2 shows that both
rules are needed: with `cloud_records_nouniq` (no unique key), every resend becomes a
duplicate.

The writers (`write_client.py`, `edge_client.py`) apply the same care on their side.
A write is logged as acknowledged **only** after its `COMMIT` is confirmed. If the
connection breaks after `COMMIT` was sent but before the reply arrived, the outcome
is unknown, so that sequence number is abandoned and never logged as acknowledged.
The verifiers only check acknowledged writes, so an unknown outcome can never be
counted as "lost".

---

## Metrics and definitions

| Term | Definition |
|---|---|
| **outage** (Part 1) | longest gap between two consecutive confirmed writes around the crash |
| **detection** (Part 1) | crash → manager's third failed probe |
| **noticed** | start of a network cut → first error the agent logs (blank = never during the outage) |
| **stall** | link restored → first batch the cloud confirms afterwards (headline metric) |
| **catch-up** | link restored → every record written before the restore is synced |
| **lost** | acknowledged on the edge but missing from the cloud after the backlog drained |
| **duplicates** | extra copies of a `(run_id, seq)` in the cloud table |
| **resends** | records the agent sent that the cloud already had (`already_present`) |
| **loud failure** | the application gets an error immediately (`reject`) |
| **silent failure** | packets disappear with no error (`drop`, `down`) |
| **RTO** | TCP retransmission timeout; doubles after each unanswered retransmission |

Full column-by-column descriptions of every data file are in
[`docs/DATA.md`](docs/DATA.md).

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `ssh: connect to host ... No route to host` | The VMs are off. `virsh -c qemu:///system start pg-recovery-test` and `start pg-cloud`, wait ~40 s. |
| `ModuleNotFoundError: No module named 'psycopg'` | Wrong Python. `source .venv/bin/activate`. |
| `No module named 'gi'` from `virt-manager` / `virt-clone` | The venv shadows system Python. Run `deactivate` first. |
| Verifier reports records `already_present` without a crash test | Two agents were running. `infra/agent.sh stop`; the advisory lock now prevents this. Pressing Ctrl+C on an SSH session does **not** necessarily stop the remote agent. |
| `agent failed to start` | Read `~/agent.out` on the edge. Usually the old agent still holds the lock, or `sync_agent.py` was not copied over (`scp` it again). |
| Verifier reports every record lost | The agent was not running, so nothing synced. The verifier waits up to `--wait-drain` seconds and warns when the backlog never drained. |
| Clock offset looks like ~100 ms | It was measured over SSH, which adds its own delay. Compare `clock_timestamp()` from both databases over open connections instead. |
| `ss_drop60.txt` shows no `backoff` | Nothing was in flight during the cut, usually because the client crashed. Never send output to `/dev/null`; check `ss_client.out`. |
| Long runs show impossible outages | The laptop suspended. Disable sleep during runs and check `journalctl` for suspend events. |
| Pasted commands fail with `^[[200~` | Terminal bracketed-paste glitch. Paste again. |

---

## Limitations

- One laptop, one edge, five trials per Experiment 1 condition: enough to separate a
  46 s stall from a 1 s stall, not to give precise numbers for other hardware.
- Network failures are clean on/off switches on a fast virtual network, with no
  added latency, loss, or flapping (`tc netem` would add these).
- `restore_t` is logged when `cut.sh restore` finishes (median ≈0.7 s), so `down`
  stalls may be slightly understated; two `down`/`tuned` trials show small negative
  catch-up times for this reason.
- Experiment 2 simulates the worst moment by stopping the agent, not by cutting the
  network at that exact instant.
- Only `tcp_user_timeout` was tested in isolation; keepalives and `connect_timeout`
  were not.
- The kernel observation is one outage sampled at 1 Hz (about ±1 s).

---

## References

- M. Alfatafta et al. *Toward a Generic Fault Tolerance Technique for Partial Network
  Partitioning.* OSDI 2020.
- M. Hu et al. *Quantifying the Influence of Intermittent Connectivity on Mobile Edge
  Computing.* IEEE Transactions on Cloud Computing, 2022.
- J. N. Matthews et al. *Quantifying the Performance Isolation Properties of
  Virtualization Systems.* ExpCS 2007.
- M. Kleppmann et al. *Local-First Software: You Own Your Data, in Spite of the Cloud.*
  Onward! 2019.
- V. Paxson et al. *Computing TCP's Retransmission Timer.* RFC 6298, 2011.
- Linux `tcp(7)` manual page; PostgreSQL documentation (WAL, libpq connection
  parameters).

The full write-up, with related work and complete citations, is the final paper for
CSC 262.
