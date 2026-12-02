"""Plot the crash-recovery sweep from the raw logs.

Run from the repo root, after a sweep:

    python experiments/plot_results.py

Reads:
  experiments/results.csv          run IDs, stop times, missing-write counts
  experiments/acknowledged.jsonl   every confirmed write (the ground truth)
  experiments/manager.jsonl        manager events (real mode only)

Writes:
  experiments/figures/1_outage_breakdown.png   where the outage time goes, per trial
  experiments/figures/2_detection_probes.png   when each failed probe happened
  experiments/figures/3_example_timeline.png   one trial's writes around the crash
  experiments/summary_corrected.csv            corrected per-trial numbers

Why it recomputes the outage instead of reading client_visible_write_gap_s:
the stop time is recorded just BEFORE `virsh destroy` runs, so a write
can still be confirmed in the instant before the VM actually dies. The
old column treated that write as "first after recovery" and reported a
~0.2 s gap. Here the outage is the LONGEST gap between consecutive
confirmed writes around the stop time, which is robust to that race.
"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

# Reference categorical palette, light mode, fixed order (slots 1-4).
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
INK, INK_2, GRID = "#191919", "#666666", "#e6e6e6"

PHASES = [
    ("detect_s", "Detection (3 failed probes)", BLUE),
    ("request_s", "Manager issues restart", ORANGE),
    ("boot_s", "VM boot + PostgreSQL start", AQUA),
    ("reconnect_s", "Client reconnects", YELLOW),
]


def style_axes(ax):
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(INK_2)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def load_jsonl(path):
    p = Path(path)
    if not p.exists():
        return pd.DataFrame()
    rows = [json.loads(line) for line in p.open(encoding="utf-8") if line.strip()]
    return pd.DataFrame(rows)


def first_event(mgr, name, after):
    hits = mgr[(mgr["event"] == name) & (mgr["t"] >= after)]
    return hits["t"].min() if len(hits) else float("nan")


def analyze(results, acks, mgr, prefix):
    if prefix:
        results = results[results["run_id"].str.startswith(prefix)]
    out = []
    for _, r in results.iterrows():
        run, stop = r["run_id"], float(r["stop_time"])
        t = acks.loc[acks["run_id"] == run, "ack_time"].sort_values().to_numpy()
        # Only gaps whose end is at or after (stop - 1 s): the crash window.
        gaps = [(b - a, a, b) for a, b in zip(t[:-1], t[1:]) if b >= stop - 1]
        if not gaps:
            print(f"skipping {run}: no confirmed writes after the stop")
            continue
        gap, last_ok, first_back = max(gaps)

        declared = first_event(mgr, "failure_declared", stop)
        requested = first_event(mgr, "restart_requested", stop)
        recovered = first_event(mgr, "service_recovered", stop)
        boot_end = min(recovered, first_back)  # client may see the DB before the next probe does

        # Phases measured from the last confirmed write, so they sum to the outage.
        out.append({
            "run_id": run,
            "outage_s": gap,
            "detection_from_stop_s": declared - stop,
            "detect_s": max(0.0, declared - last_ok),
            "request_s": requested - declared,
            "boot_s": boot_end - requested,
            "reconnect_s": max(0.0, first_back - recovered),
            "confirmed_writes": len(t),
            "missing_confirmed_writes": int(r["acknowledged_writes_missing"]),
            "last_write_after_stop_s": last_ok - stop,
            "stop_time": stop,
        })
    return pd.DataFrame(out)


def fig_breakdown(df, path):
    df = df.iloc[::-1]  # first trial at the top
    fig, ax = plt.subplots(figsize=(9, 0.42 * len(df) + 1.9))
    left = pd.Series(0.0, index=df.index)
    for col, label, color in PHASES:
        ax.barh(df["run_id"], df[col], left=left, height=0.62, color=color,
                edgecolor="white", linewidth=2, label=label)
        left += df[col]
    for y, total in zip(df["run_id"], df["outage_s"]):
        ax.text(total + 0.3, y, f"{total:.1f} s", va="center", fontsize=9, color=INK)

    med = df["outage_s"].median()
    share = {label: df[col].sum() / df["outage_s"].sum() for col, label, _ in PHASES}
    biggest = max(share, key=share.get)
    short = {"Detection (3 failed probes)": "detection", "Manager issues restart": "the restart request",
             "VM boot + PostgreSQL start": "VM boot + PostgreSQL start", "Client reconnects": "client reconnect"}
    ax.set_title(f"Client-visible outage: median {med:.1f} s; "
                 f"{short[biggest]} is {share[biggest]:.0%} of it",
                 loc="left", fontsize=12, color=INK, pad=28)
    ax.set_xlabel("Seconds from last confirmed write to first write after recovery",
                  fontsize=9, color=INK_2)
    ax.set_xlim(0, df["outage_s"].max() * 1.12)
    style_axes(ax)
    ax.legend(ncol=4, loc="lower left", bbox_to_anchor=(0, 1.0), frameon=False,
              fontsize=8.5, labelcolor=INK_2, handlelength=1.2)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_probes(df, mgr, path):
    fig, ax = plt.subplots(figsize=(9, 0.42 * len(df) + 1.9))
    rows = df.iloc[::-1].reset_index(drop=True)
    for i, r in rows.iterrows():
        stop, declared = r["stop_time"], r["stop_time"] + r["detection_from_stop_s"]
        probes = mgr[(mgr["event"] == "probe_failed") & (mgr["t"] >= stop - 1)
                     & (mgr["t"] <= declared + 0.01)]["t"] - stop
        ax.plot([0, r["detection_from_stop_s"]], [i, i], color=GRID, linewidth=2, zorder=1)
        ax.scatter(probes, [i] * len(probes), s=55, color=BLUE, edgecolor="white",
                   linewidth=1.5, zorder=3, label="Failed probe" if i == 0 else None)
        ax.scatter([r["detection_from_stop_s"]], [i], s=70, marker="D", color=ORANGE,
                   edgecolor="white", linewidth=1.5, zorder=3,
                   label="Failure declared (logged right after the last failed probe)" if i == 0 else None)
        ax.text(r["detection_from_stop_s"] + 0.25, i, f"{r['detection_from_stop_s']:.1f} s",
                va="center", fontsize=9, color=INK)
    ax.set_yticks(range(len(rows)), rows["run_id"])
    ax.axvline(0, color=INK_2, linewidth=1, linestyle="--")
    ax.set_title("When each health check failed, measured from the stop command",
                 loc="left", fontsize=12, color=INK, pad=28)
    ax.set_xlabel("Seconds after the stop time", fontsize=9, color=INK_2)
    ax.set_xlim(-1, df["detection_from_stop_s"].max() + 1.8)
    style_axes(ax)
    ax.legend(ncol=2, loc="lower left", bbox_to_anchor=(0, 1.0), frameon=False,
              fontsize=8.5, labelcolor=INK_2)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def fig_timeline(df, acks, mgr, path):
    # The trial whose outage is closest to the median is the honest example.
    r = df.iloc[(df["outage_s"] - df["outage_s"].median()).abs().argmin()]
    stop = r["stop_time"]
    a = acks[acks["run_id"] == r["run_id"]].copy()
    a["x"] = a["ack_time"] - stop
    a = a[(a["x"] > -8) & (a["x"] < r["outage_s"] + 8)]

    fig, ax = plt.subplots(figsize=(9, 4.2))
    ax.scatter(a["x"], a["seq"], s=10, color=BLUE, linewidth=0, label="Confirmed write")
    events = [
        (0, "stop"),
        (first_event(mgr, "failure_declared", stop) - stop, "failure declared"),
        (first_event(mgr, "restart_requested", stop) - stop, "restart requested"),
        (first_event(mgr, "service_recovered", stop) - stop, "service recovered"),
    ]
    ymin, span = a["seq"].min(), a["seq"].max() - a["seq"].min()
    for k, (x, label) in enumerate(events):
        ax.axvline(x, color=INK_2, linewidth=1, linestyle="--")
        ax.text(x + 0.2, ymin + span * 0.07 * k, label, fontsize=8.5, color=INK_2, va="bottom")
    missing = int(r["missing_confirmed_writes"])
    verdict = "none lost" if missing == 0 else f"{missing} confirmed writes lost"
    ax.set_title(f"{r['run_id']}: no writes confirmed for {r['outage_s']:.1f} s, {verdict}",
                 loc="left", fontsize=12, color=INK)
    ax.set_xlabel("Seconds after the stop time", fontsize=9, color=INK_2)
    ax.set_ylabel("Write sequence number", fontsize=9, color=INK_2)
    style_axes(ax)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--prefix", default="sweep-", help="only plot run IDs starting with this")
    p.add_argument("--dir", default="experiments")
    args = p.parse_args()
    d = Path(args.dir)

    results = pd.read_csv(d / "results.csv")
    results = results[results["kind"] == "automated"]
    acks = load_jsonl(d / "acknowledged.jsonl")
    mgr = load_jsonl(d / "manager.jsonl")
    mgr = mgr[mgr["mode"] == "real"]

    df = analyze(results, acks, mgr, args.prefix)
    if df.empty:
        raise SystemExit("No trials found. Check --prefix and that the sweep wrote results.csv.")

    figs = d / "figures"
    figs.mkdir(exist_ok=True)
    fig_breakdown(df, figs / "1_outage_breakdown.png")
    fig_probes(df, mgr, figs / "2_detection_probes.png")
    fig_timeline(df, acks, mgr, figs / "3_example_timeline.png")

    cols = ["run_id", "outage_s", "detection_from_stop_s", "boot_s",
            "confirmed_writes", "missing_confirmed_writes", "last_write_after_stop_s"]
    df[cols].round(2).to_csv(d / "summary_corrected.csv", index=False)

    print(df[cols].round(2).to_string(index=False))
    print()
    for col, name in [("outage_s", "Client-visible outage"),
                      ("detection_from_stop_s", "Detection time"),
                      ("boot_s", "VM boot + PostgreSQL start")]:
        print(f"{name:28} median {df[col].median():5.1f} s   "
              f"range {df[col].min():.1f}-{df[col].max():.1f} s")
    print(f"{'Missing confirmed writes':28} {df['missing_confirmed_writes'].sum()} "
          f"of {df['confirmed_writes'].sum()} across {len(df)} trials")
    print(f"\nFigures written to {figs}/")


if __name__ == "__main__":
    main()
