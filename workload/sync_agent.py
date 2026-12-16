"""Edge -> cloud sync agent. Runs ON THE EDGE VM.

The rule it implements:
  A record counts as synced only after the cloud has committed it AND the
  edge has received that confirmation. Only then is synced_at set. If no
  confirmation arrives -- for any reason, including the link breaking after
  the cloud already committed -- the record stays unsynced and is sent
  again later. The cloud keeps one copy per (run_id, seq) because
  cloud_records has a PRIMARY KEY and the insert uses ON CONFLICT DO NOTHING;
  a resend of a stored record is a no-op that still commits successfully.

Experiment settings (command-line flags):
  --batch-size   how many records per cloud transaction        (experiment #2)
  --table        cloud_records (one copy per ID) or
                 cloud_records_nouniq (no rule: duplicates possible)
  --profile      default     = library/OS default timeouts   (experiment #1)
                 tuned       = TCP keepalives + user timeout + connect timeout
                 usertimeout = ONLY tcp_user_timeout=3000          (ablation)
  --crash-after-commit N
                 test switch for experiment #2: exit right after the Nth
                 cloud COMMIT succeeds, BEFORE marking the batch synced on
                 the edge. From the edge's point of view this is the same as
                 losing the link at the worst possible moment.

Every event is appended to a JSON-lines log with a wall-clock timestamp `t`
(time.time(), same clock as the laptop-side logs -- check guest/host skew).
"""

import argparse
import json
import os
import time

import psycopg

PROFILES = {
    "default": "",
    "tuned": ("connect_timeout=2 keepalives=1 keepalives_idle=1 "
              "keepalives_interval=1 keepalives_count=3 tcp_user_timeout=3000"),
    "usertimeout": "tcp_user_timeout=3000",
}

SELECT_BATCH = """
    SELECT run_id, seq FROM edge_records
    WHERE synced_at IS NULL
    ORDER BY created_at, seq
    LIMIT %s
"""
INSERT_BATCH = """
    INSERT INTO {table} (run_id, seq)
    SELECT * FROM unnest(%s::text[], %s::bigint[])
    ON CONFLICT DO NOTHING
"""
MARK_SYNCED = """
    UPDATE edge_records SET synced_at = now()
    WHERE (run_id, seq) IN (SELECT * FROM unnest(%s::text[], %s::bigint[]))
"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--edge-dsn", default="host=127.0.0.1 dbname=failure_lab user=lab password=labtest")
    p.add_argument("--cloud-dsn", default="host=10.10.0.20 dbname=failure_lab user=lab password=labtest")
    p.add_argument("--table", choices=["cloud_records", "cloud_records_nouniq"], default="cloud_records")
    p.add_argument("--batch-size", type=int, default=50)
    p.add_argument("--profile", choices=list(PROFILES), default="default")
    p.add_argument("--idle-sleep", type=float, default=0.2, help="seconds to wait when nothing is unsynced")
    p.add_argument("--retry-sleep", type=float, default=1.0, help="seconds to wait after a failure")
    p.add_argument("--crash-after-commit", type=int, default=0,
                   help="TEST ONLY: exit after the Nth successful cloud commit, before marking")
    p.add_argument("--log", default=os.path.expanduser("~/sync_events.jsonl"))
    args = p.parse_args()

    cloud_dsn = (args.cloud_dsn + " " + PROFILES[args.profile]).strip()
    insert_sql = INSERT_BATCH.format(table=args.table)
    log_file = open(args.log, "a", buffering=1, encoding="utf-8")

    def log(event, **fields):
        log_file.write(json.dumps({"t": time.time(), "event": event, **fields}) + "\n")

    log("agent_start", table=args.table, batch_size=args.batch_size, profile=args.profile,
        crash_after_commit=args.crash_after_commit)
    edge = psycopg.connect(args.edge_dsn, autocommit=True)  # local, never cut
    # Only one agent may run: a second copy would resend the same records
    # and inflate the resend counts the experiments measure.
    if not edge.execute("SELECT pg_try_advisory_lock(262)").fetchone()[0]:
        log("agent_refused_second_copy")
        raise SystemExit("another sync agent is already running on this edge")
    cloud = None  # one long-lived connection, reused across batches
    commits = 0

    while True:
        # 1. Pick up to N unsynced records.
        rows = edge.execute(SELECT_BATCH, (args.batch_size,)).fetchall()
        if not rows:
            time.sleep(args.idle_sleep)
            continue
        run_ids = [r[0] for r in rows]
        seqs = [r[1] for r in rows]

        # (Re)connect to the cloud if we have no live connection.
        if cloud is None:
            t0 = time.time()
            try:
                cloud = psycopg.connect(cloud_dsn)
                log("connect_ok", took_s=time.time() - t0)
            except psycopg.Error as exc:
                log("connect_failed", took_s=time.time() - t0, error=str(exc).strip())
                time.sleep(args.retry_sleep)
                continue

        # 2-3. Send the batch in one transaction and wait for COMMIT to be confirmed.
        t0 = time.time()
        stage = "insert"
        try:
            inserted = cloud.execute(insert_sql, (run_ids, seqs)).rowcount
            stage = "commit"
            cloud.commit()
        except psycopg.Error as exc:
            # Unknown or failed: do NOT mark anything. These records stay
            # unsynced and will be picked up again on a later pass.
            log("batch_failed", stage=stage, n=len(rows), took_s=time.time() - t0,
                error=str(exc).strip())
            try:
                cloud.close()
            except psycopg.Error:
                pass
            cloud = None
            time.sleep(args.retry_sleep)
            continue

        commits += 1
        if args.crash_after_commit and commits == args.crash_after_commit:
            # Cloud HAS these records, but the edge never marks them synced.
            log("injected_crash_after_commit", n=len(rows), inserted=inserted)
            os._exit(3)

        # 4. Only now, after the cloud confirmed, mark them synced on the edge.
        edge.execute(MARK_SYNCED, (run_ids, seqs))
        log("batch_confirmed", n=len(rows), inserted=inserted,
            already_present=len(rows) - inserted, sent_t=t0, took_s=time.time() - t0)


if __name__ == "__main__":
    main()
