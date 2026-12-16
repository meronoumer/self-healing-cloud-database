"""Experiment 2: the worst moment. Runs ON THE LAPTOP.

Each trial forces the one case Experiment 1 never hit: the cloud COMMITS a
batch, but the edge never learns it, so the batch is sent again.

  1. drain any old backlog on the edge (so the batch we break is ours)
  2. write --records records on the edge with NO agent running
  3. run the agent with --crash-after-commit 1: it sends the first batch,
     the cloud commits it, and the agent exits BEFORE marking it synced
  4. start a normal agent: it resends that batch, then syncs the rest
  5. verify: lost / duplicates / resends

Done on two cloud tables, in shuffled order:
  cloud_records         PRIMARY KEY + ON CONFLICT DO NOTHING  -> expect 0 duplicates
  cloud_records_nouniq  no unique rule                        -> expect duplicates

Usage:
  source infra/env.sh
  python experiments/run_exp2.py --dry-run        # 1 trial per table
  python experiments/run_exp2.py                  # 10 trials per table
"""

import argparse
import csv
import json
import os
import random
import shlex
import subprocess
import time
from pathlib import Path

import psycopg

EDGE = "meron@192.168.122.92"
SSH = ["ssh", "-o", "BatchMode=yes", EDGE]
TABLES = ["cloud_records", "cloud_records_nouniq"]
FIELDS = ["run_id", "table", "rep", "crash_logged", "crash_batch_n",
          "acknowledged", "lost", "duplicates", "resends", "drained"]


def sh(cmd):
    return subprocess.run(cmd, shell=True, check=True, text=True, capture_output=True)


def unsynced(edge, run_id=None):
    if run_id is None:
        q, a = "SELECT count(*) FROM edge_records WHERE synced_at IS NULL", ()
    else:
        q, a = ("SELECT count(*) FROM edge_records WHERE synced_at IS NULL AND run_id = %s",
                (run_id,))
    return edge.execute(q, a).fetchone()[0]


def wait_drained(edge, run_id, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if unsynced(edge, run_id) == 0:
            return True
        time.sleep(0.5)
    return False


def drain_all(edge, timeout):
    """Sync any leftover records from earlier runs so they can't be in 'our' batch."""
    if unsynced(edge) == 0:
        return
    print(f"  draining {unsynced(edge)} old unsynced records first...")
    sh("infra/agent.sh start --table cloud_records")
    ok = wait_drained(edge, None, timeout)
    sh("infra/agent.sh stop")
    if not ok:
        raise RuntimeError("old backlog did not drain")


def run_trial(run_id, table, rep, args, edge):
    sh("infra/cut.sh restore")
    sh("infra/agent.sh stop")
    drain_all(edge, args.max_wait)

    # 2. Write records with no agent running: they all wait on the edge.
    sh(f"python workload/edge_client.py {shlex.quote(run_id)} "
       f"--duration {args.records / 10:.1f}")
    if unsynced(edge, run_id) == 0:
        raise RuntimeError("client wrote nothing")

    # 3. Crash-after-commit agent, in the foreground; it exits on its own.
    t_crash_start = time.time()
    r = subprocess.run(SSH + [f"python3 ~/sync_agent.py --table {table} "
                              f"--batch-size {args.batch_size} --crash-after-commit 1 "
                              ">> ~/agent.out 2>&1"],
                       text=True, capture_output=True, timeout=120)
    if r.returncode != 3:
        raise RuntimeError(f"crash agent exited with {r.returncode}, expected 3")

    # 4. Normal agent resends the batch and syncs the rest.
    sh(f"infra/agent.sh start --table {table} --batch-size {args.batch_size}")
    drained = wait_drained(edge, run_id, args.max_wait)
    sh("infra/agent.sh stop")

    # 5. Verify, using a snapshot of the agent log.
    events = [json.loads(line) for line in
              subprocess.run(SSH + ["cat ~/sync_events.jsonl"], text=True,
                             capture_output=True, check=True).stdout.splitlines() if line.strip()]
    snap = Path("experiments/agent_log_snapshot.jsonl")
    snap.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    crash = [e for e in events if e["event"] == "injected_crash_after_commit"
             and e["t"] >= t_crash_start]

    v = sh(f"python workload/verify_sync.py {shlex.quote(run_id)} --table {table} "
           f"--agent-log {snap} --wait-drain {args.max_wait} "
           f"--results experiments/exp2_correctness.csv")
    vals = dict(line.split(None, 1) for line in v.stdout.splitlines()
                if line and not line.startswith(("LOST", "WARNING")))
    return {
        "run_id": run_id, "table": table, "rep": rep,
        "crash_logged": bool(crash), "crash_batch_n": crash[0]["n"] if crash else None,
        "acknowledged": vals.get("acknowledged"), "lost": vals.get("lost"),
        "duplicates": vals.get("duplicates"), "resends": vals.get("resends"),
        "drained": drained,
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--reps", type=int, default=10)
    p.add_argument("--records", type=int, default=120, help="records written per trial (10/s)")
    p.add_argument("--batch-size", type=int, default=50)
    p.add_argument("--max-wait", type=float, default=120)
    p.add_argument("--seed", type=int, default=262)
    p.add_argument("--tag", default=time.strftime("%m%d%H%M"))
    p.add_argument("--results", default="experiments/exp2_results.csv")
    p.add_argument("--dry-run", action="store_true", help="1 trial per table")
    args = p.parse_args()
    if args.dry_run:
        args.reps = 1
    if "EDGE_URL" not in os.environ:
        raise SystemExit("EDGE_URL not set: run `source infra/env.sh` first")

    grid = [(t, r) for t in TABLES for r in range(1, args.reps + 1)]
    random.Random(args.seed).shuffle(grid)
    path = Path(args.results)
    is_new = not path.exists()
    print(f"{len(grid)} trials; results -> {path}")

    with psycopg.connect(os.environ["EDGE_URL"], autocommit=True) as edge:
        for i, (table, rep) in enumerate(grid, 1):
            run_id = f"e2-{args.tag}-{i:03d}-{table}-r{rep}"
            t0 = time.time()
            try:
                row = run_trial(run_id, table, rep, args, edge)
            except Exception as exc:
                print(f"[{i}/{len(grid)}] {run_id} FAILED: {exc}")
                subprocess.run("infra/agent.sh stop", shell=True, capture_output=True)
                continue
            with path.open("a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=FIELDS)
                if is_new:
                    w.writeheader()
                    is_new = False
                w.writerow(row)
            print(f"[{i}/{len(grid)}] {table:21} crash={row['crash_logged']} "
                  f"batch={row['crash_batch_n']} | lost {row['lost']} dup {row['duplicates']} "
                  f"resends {row['resends']} | {time.time() - t0:.0f}s")
    print("done")


if __name__ == "__main__":
    main()
