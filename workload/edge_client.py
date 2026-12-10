"""Test client for the edge-sync experiments. Runs ON THE LAPTOP.

Writes one numbered record per transaction to the EDGE database (the
laptop -> edge path is never cut) and logs every write the edge confirmed.
That ack log is the ground truth the verifier checks the cloud against.

Outcomes per write (same rules as workload/write_client.py):
  connect_failed  no connection at all; nothing sent. Retry the SAME seq.
  insert_failed   INSERT raised before COMMIT was sent. Retry the SAME seq.
  uncertain       COMMIT sent, reply lost. Outcome unknown, so this seq is
                  abandoned (never retried) and NOT logged as acknowledged.
  acknowledged    COMMIT confirmed. Appended (and fsynced) to the ack log.

Usage:
  python workload/edge_client.py RUN_ID --duration 30
"""

import argparse
import json
import os
import time
from pathlib import Path

import psycopg


def main():
    p = argparse.ArgumentParser()
    p.add_argument("run_id")
    p.add_argument("--duration", type=float, default=0, help="seconds to run; 0 = until Ctrl+C")
    p.add_argument("--rate", type=float, default=10, help="target writes per second")
    p.add_argument("--dsn", default=os.environ.get("EDGE_URL"))
    p.add_argument("--ack-log", default="experiments/edge_acks.jsonl")
    p.add_argument("--events-log", default="experiments/edge_client_events.jsonl")
    args = p.parse_args()
    if not args.dsn:
        raise SystemExit("EDGE_URL is not set: run `source infra/env.sh` first")

    Path(args.ack_log).parent.mkdir(parents=True, exist_ok=True)
    ack_f = open(args.ack_log, "a", encoding="utf-8")
    ev_f = open(args.events_log, "a", buffering=1, encoding="utf-8")

    def event(seq, outcome, **extra):
        ev_f.write(json.dumps({"run_id": args.run_id, "t": time.time(),
                               "seq": seq, "outcome": outcome, **extra}) + "\n")

    counts = {"acknowledged": 0, "uncertain": 0, "connect_failed": 0, "insert_failed": 0}
    interval = 1.0 / args.rate
    start = time.time()
    next_t = start
    seq = 1
    conn = None

    try:
        while not args.duration or time.time() - start < args.duration:
            if conn is None:
                try:
                    conn = psycopg.connect(args.dsn, connect_timeout=2)
                except psycopg.Error as exc:
                    counts["connect_failed"] += 1
                    event(seq, "connect_failed", error=str(exc).strip())
                    time.sleep(0.5)
                    continue

            try:
                conn.execute("INSERT INTO edge_records (run_id, seq) VALUES (%s, %s)",
                             (args.run_id, seq))
            except psycopg.Error as exc:
                counts["insert_failed"] += 1
                event(seq, "insert_failed", error=str(exc).strip())
                conn.close()
                conn = None
                time.sleep(0.5)
                continue

            try:
                conn.commit()
            except psycopg.Error as exc:
                counts["uncertain"] += 1
                event(seq, "uncertain", error=str(exc).strip())
                conn.close()
                conn = None
                seq += 1  # abandon this ID; never retry an ID whose fate is unknown
                continue

            ack_t = time.time()
            ack_f.write(json.dumps({"run_id": args.run_id, "seq": seq, "ack_time": ack_t}) + "\n")
            ack_f.flush()
            os.fsync(ack_f.fileno())
            counts["acknowledged"] += 1
            seq += 1

            next_t += interval
            time.sleep(max(0.0, next_t - time.time()))
    except KeyboardInterrupt:
        pass
    finally:
        if conn is not None:
            conn.close()

    print(f"{args.run_id}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))


if __name__ == "__main__":
    main()
