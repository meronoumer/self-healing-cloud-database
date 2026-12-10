"""Experiment #1 runner: how the WAY the link fails affects sync recovery.

Runs ON THE LAPTOP from the repo root, with `source infra/env.sh` done.

Each trial:
  1. (re)start the sync agent on the edge with a chosen profile
  2. start the test client (writes to the edge the whole time)
  3. after --pre seconds, cut the edge<->cloud link (down / reject / drop)
  4. hold the cut for the chosen outage length, then restore
  5. keep writing --post more seconds, then stop the client
  6. run the verifier (correctness) and compute the timing metrics below

Timing metrics, all measured from logs (laptop and edge clocks agree to ~1 ms):
  noticed_s   cut -> first error the agent saw     (blank = never noticed
                                                   during the outage)
  stall_s     link restored -> first batch the cloud confirmed afterwards
              (the headline number: how long sync stays stuck AFTER the
              network is already back)
  catchup_s   link restored -> every record written before the restore is
              synced (the whole backlog drained)

Trial order is shuffled (fixed seed) so slow drift in the laptop's
performance doesn't line up with any one condition.

Usage:
  python experiments/run_exp1.py --dry-run          # 1 trial per cut type, ~4 min
  python experiments/run_exp1.py                    # full grid (90 trials)
"""

import argparse
import csv
import itertools
import json
import os
import random
import shlex
import subprocess
import time
from pathlib import Path

import psycopg

AGENT_CMD = os.environ.get("AGENT_CMD", "infra/agent.sh")
CUT_CMD = os.environ.get("CUT_CMD", "infra/cut.sh")
AGENT_LOG_CMD = os.environ.get(
    "AGENT_LOG_CMD", "ssh -o BatchMode=yes meron@192.168.122.92 'cat ~/sync_events.jsonl'")

FIELDS = ["run_id", "cut", "profile", "outage_s", "rep",
          "cut_t", "restore_t", "outage_actual_s",
          "noticed_s", "first_error", "stall_s", "catchup_s",
          "acknowledged", "lost", "duplicates", "drained"]


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, check=True, text=True, capture_output=True, **kw)


def cut(action):
    """Run the cut script; return its (t_start, t_end) from the last log line it wrote."""
    sh(f"{CUT_CMD} {action}")
    last = Path("experiments/cuts.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1]
    e = json.loads(last)
    assert e["action"] == action, f"cut log out of sync: expected {action}, got {e}"
    return e["t_start"], e["t_end"]


def agent_events():
    out = sh(AGENT_LOG_CMD).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def timing(events, cut_end, restore_end, drain_t):
    errors = [e for e in events if e["event"] in ("batch_failed", "connect_failed")
              and e["t"] >= cut_end]
    first_err = min(errors, key=lambda e: e["t"]) if errors else None
    noticed = first_err["t"] - cut_end if first_err and first_err["t"] < restore_end else None
    oks = [e["t"] for e in events if e["event"] == "batch_confirmed" and e["t"] >= restore_end]
    stall = min(oks) - restore_end if oks else None
    catchup = drain_t - restore_end if drain_t is not None else None
    return {
        "noticed_s": noticed,
        "first_error": (first_err["error"].splitlines()[0][:120] if first_err else ""),
        "stall_s": stall,
        "catchup_s": catchup,
    }


def drain_time(run_id, restore_end, wait):
    """Wait until every record created before the restore is synced; return when that happened."""
    with psycopg.connect(os.environ["EDGE_URL"], autocommit=True) as edge:
        deadline = time.time() + wait
        while time.time() < deadline:
            pending = edge.execute(
                "SELECT count(*) FROM edge_records WHERE run_id = %s AND synced_at IS NULL "
                "AND created_at < to_timestamp(%s)", (run_id, restore_end)).fetchone()[0]
            if pending == 0:
                t = edge.execute(
                    "SELECT extract(epoch FROM max(synced_at)) FROM edge_records "
                    "WHERE run_id = %s AND created_at < to_timestamp(%s)",
                    (run_id, restore_end)).fetchone()[0]
                return float(t) if t is not None else None
            time.sleep(0.5)
    return None


def run_trial(run_id, cut_type, profile, outage, rep, args):
    sh(f"{CUT_CMD} restore")  # start from a known-good link
    sh(f"{AGENT_CMD} start --profile {profile} --batch-size {args.batch_size}")
    time.sleep(2)

    client = subprocess.Popen(
        ["python", "workload/edge_client.py", run_id,
         "--duration", str(args.pre + outage + args.post)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    time.sleep(args.pre)
    _, cut_end = cut(cut_type)
    time.sleep(outage)
    restore_start, restore_end = cut("restore")
    client.wait()

    drain_t = drain_time(run_id, restore_end, args.max_wait)
    log_copy = Path("experiments/agent_log_snapshot.jsonl")
    events = agent_events()
    log_copy.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    v = sh("python workload/verify_sync.py " + shlex.quote(run_id) +
           f" --agent-log {log_copy} --wait-drain {args.max_wait}"
           " --results experiments/exp1_correctness.csv")
    vals = dict(line.split(None, 1) for line in v.stdout.splitlines()
                if line and not line.startswith(("LOST", "WARNING")))

    return {
        "run_id": run_id, "cut": cut_type, "profile": profile, "outage_s": outage, "rep": rep,
        "cut_t": cut_end, "restore_t": restore_end,
        "outage_actual_s": restore_start - cut_end,
        **timing(events, cut_end, restore_end, drain_t),
        "acknowledged": vals.get("acknowledged"), "lost": vals.get("lost"),
        "duplicates": vals.get("duplicates"), "drained": vals.get("drained"),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cuts", nargs="+", default=["down", "reject", "drop"])
    p.add_argument("--profiles", nargs="+", default=["default", "tuned"])
    p.add_argument("--outages", nargs="+", type=float, default=[5, 20, 60])
    p.add_argument("--reps", type=int, default=5)
    p.add_argument("--pre", type=float, default=10, help="seconds of normal writing before the cut")
    p.add_argument("--post", type=float, default=10, help="seconds of writing after the restore")
    p.add_argument("--batch-size", type=int, default=50)
    p.add_argument("--max-wait", type=float, default=600, help="max seconds to wait for the backlog to drain")
    p.add_argument("--settle", type=float, default=5, help="pause between trials")
    p.add_argument("--seed", type=int, default=262)
    p.add_argument("--tag", default=time.strftime("%m%d%H%M"), help="prefix for run IDs")
    p.add_argument("--results", default="experiments/exp1_results.csv")
    p.add_argument("--dry-run", action="store_true",
                   help="one trial per cut type: default profile, 5 s outage")
    args = p.parse_args()

    if args.dry_run:
        args.profiles, args.outages, args.reps = ["default"], [5.0], 1
    for var in ("EDGE_URL", "CLOUD_URL"):
        if var not in os.environ:
            raise SystemExit(f"{var} not set: run `source infra/env.sh` first")

    grid = [(c, pr, o, r) for c, pr, o in itertools.product(args.cuts, args.profiles, args.outages)
            for r in range(1, args.reps + 1)]
    random.Random(args.seed).shuffle(grid)

    path = Path(args.results)
    is_new = not path.exists()
    print(f"{len(grid)} trials; results -> {path}")
    for i, (c, pr, o, r) in enumerate(grid, 1):
        run_id = f"e1-{args.tag}-{i:03d}-{c}-{pr}-{int(o)}s-r{r}"
        t0 = time.time()
        try:
            row = run_trial(run_id, c, pr, o, r, args)
        except Exception as exc:  # keep going; record the failure
            sh(f"{CUT_CMD} restore")
            print(f"[{i}/{len(grid)}] {run_id} FAILED: {exc}")
            continue
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            if is_new:
                w.writeheader()
                is_new = False
            w.writerow(row)
        fmt = lambda x: "-" if x is None else f"{x:.1f}s"
        print(f"[{i}/{len(grid)}] {c:6} {pr:7} outage {int(o):3}s | noticed {fmt(row['noticed_s']):>6} "
              f"stall {fmt(row['stall_s']):>7} catch-up {fmt(row['catchup_s']):>7} | "
              f"lost {row['lost']} dup {row['duplicates']} | {time.time() - t0:.0f}s")
        time.sleep(args.settle)

    sh(f"{AGENT_CMD} stop")
    print("done")


if __name__ == "__main__":
    main()
