"""Correctness check for one edge-sync run. Runs ON THE LAPTOP, after the run.

Compares the client's ack log (every write the EDGE confirmed) against the
edge and cloud databases, and reads the sync agent's log for resend counts.

  lost          acknowledged, but not in the cloud after the backlog drained
  duplicates    extra copies of an ID in the cloud table
  resends       records the agent sent that the cloud already had
                (only visible with cloud_records, whose ON CONFLICT skips them)
  unsynced      still waiting on the edge (should be 0 once drained)

It first WAITS until the edge has no unsynced records for this run (up to
--wait-drain seconds), so "not synced yet" is never miscounted as "lost".

Usage:
  python workload/verify_sync.py RUN_ID [--table cloud_records_nouniq]
"""

import argparse
import csv
import json
import os
import subprocess
import time
from pathlib import Path

import psycopg

FIELDS = ["run_id", "table", "acknowledged", "missing_on_edge", "unsynced_on_edge",
          "cloud_rows", "cloud_distinct", "lost", "duplicates", "resends",
          "batches_confirmed", "batches_failed", "connects_failed", "drained", "verified_at"]


def load_agent_log(path):
    if path:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    else:
        out = subprocess.run(["ssh", "-o", "BatchMode=yes", "meron@192.168.122.92",
                              "cat ~/sync_events.jsonl"],
                             capture_output=True, text=True, check=True)
        lines = out.stdout.splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("run_id")
    p.add_argument("--table", choices=["cloud_records", "cloud_records_nouniq"], default="cloud_records")
    p.add_argument("--edge-dsn", default=os.environ.get("EDGE_URL"))
    p.add_argument("--cloud-dsn", default=os.environ.get("CLOUD_URL"))
    p.add_argument("--ack-log", default="experiments/edge_acks.jsonl")
    p.add_argument("--agent-log", default=None, help="local copy; default reads it from the edge over ssh")
    p.add_argument("--wait-drain", type=float, default=60)
    p.add_argument("--results", default="experiments/sync_results.csv")
    args = p.parse_args()
    if not args.edge_dsn or not args.cloud_dsn:
        raise SystemExit("EDGE_URL / CLOUD_URL not set: run `source infra/env.sh` first")

    acks = [json.loads(line) for line in open(args.ack_log, encoding="utf-8") if line.strip()]
    acks = [a for a in acks if a["run_id"] == args.run_id]
    if not acks:
        raise SystemExit(f"no acknowledged writes for {args.run_id} in {args.ack_log}")
    acked = {a["seq"] for a in acks}
    run_start = min(a["ack_time"] for a in acks)

    with psycopg.connect(args.edge_dsn, autocommit=True) as edge:
        deadline = time.time() + args.wait_drain
        while True:
            unsynced = edge.execute(
                "SELECT count(*) FROM edge_records WHERE run_id = %s AND synced_at IS NULL",
                (args.run_id,)).fetchone()[0]
            if unsynced == 0 or time.time() > deadline:
                break
            time.sleep(1)
        on_edge = {r[0] for r in edge.execute(
            "SELECT seq FROM edge_records WHERE run_id = %s", (args.run_id,))}

    with psycopg.connect(args.cloud_dsn, autocommit=True) as cloud:
        cloud_seqs = [r[0] for r in cloud.execute(
            f"SELECT seq FROM {args.table} WHERE run_id = %s", (args.run_id,))]

    cloud_set = set(cloud_seqs)
    lost = sorted(acked - cloud_set)
    verified_at = time.time()

    agent = [e for e in load_agent_log(args.agent_log) if run_start - 1 <= e["t"] <= verified_at]
    confirmed = [e for e in agent if e["event"] == "batch_confirmed"]

    row = {
        "run_id": args.run_id,
        "table": args.table,
        "acknowledged": len(acked),
        "missing_on_edge": len(acked - on_edge),
        "unsynced_on_edge": unsynced,
        "cloud_rows": len(cloud_seqs),
        "cloud_distinct": len(cloud_set),
        "lost": len(lost),
        "duplicates": len(cloud_seqs) - len(cloud_set),
        "resends": sum(e["already_present"] for e in confirmed),
        "batches_confirmed": len(confirmed),
        "batches_failed": sum(e["event"] == "batch_failed" for e in agent),
        "connects_failed": sum(e["event"] == "connect_failed" for e in agent),
        "drained": unsynced == 0,
        "verified_at": verified_at,
    }

    path = Path(args.results)
    is_new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if is_new:
            w.writeheader()
        w.writerow(row)

    for k in FIELDS[:-1]:
        print(f"{k:18} {row[k]}")
    if lost:
        print(f"LOST IDs (first 20): {lost[:20]}")
    if not row["drained"]:
        print("WARNING: edge backlog did not drain; 'lost' may include records still waiting")


if __name__ == "__main__":
    main()
