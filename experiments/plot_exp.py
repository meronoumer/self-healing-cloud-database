
"""Plot experiment #1: how long sync stays stuck after the link comes back.

Run from the repo root:  python experiments/plot_exp1.py
Writes experiments/figures/exp1_stall.png and prints the summary table.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

BLUE, ORANGE = "#257de0", "#f47230"          # default, tuned (fixed order)
INK, INK_2, GRID = "#191919", "#666666", "#e6e6e6"
CUTS = [("down", "down: virtual cable unplugged"),
        ("drop", "drop: packets silently dropped"),
        ("reject", "reject: connection actively refused")]
OUTAGES = [5, 20, 60]

d = pd.read_csv("experiments/exp1_results.csv")
assert d["lost"].sum() == 0 and d["duplicates"].sum() == 0

fig, axes = plt.subplots(1, 3, figsize=(12, 4.6), sharey=True)
for ax, (cut, title) in zip(axes, CUTS):
    for k, (profile, color, dx) in enumerate([("default", BLUE, -0.12), ("tuned", ORANGE, 0.12)]):
        sub = d[(d["cut"] == cut) & (d["profile"] == profile)]
        meds = []
        for i, o in enumerate(OUTAGES):
            vals = sub[sub["outage_s"] == o]["stall_s"]
            ax.scatter([i + dx] * len(vals), vals, s=34, color=color, edgecolor="white",
                       linewidth=1, zorder=3, label=f"{profile} timeouts" if i == 0 else None)
            meds.append(vals.median())
        ax.plot([i + dx for i in range(3)], meds, color=color, linewidth=2, zorder=2)
    ax.set_title(title, loc="left", fontsize=10.5, color=INK)
    ax.set_xticks(range(3), [f"{o} s" for o in OUTAGES])
    ax.set_xlabel("Outage length", fontsize=9, color=INK_2)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(INK_2)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)

axes[0].set_ylabel("Seconds sync stays stuck\nafter the link is restored", fontsize=9, color=INK_2)
med60 = d[(d["cut"] == "drop") & (d["profile"] == "default") & (d["outage_s"] == 60)]["stall_s"].median()
fig.suptitle(f"After a silent 60 s outage, sync stayed stuck ~{med60:.0f} s more with default timeouts; "
             "tuned timeouts recover in under 2 s", x=0.01, ha="left", fontsize=12.5, color=INK)
axes[0].legend(loc="upper left", frameon=False, fontsize=9, labelcolor=INK_2)
fig.text(0.01, 0.01, "Each dot is one trial (5 per condition, 90 total). Lines join medians. "
         "All 90 trials: 0 records lost, 0 duplicates.", fontsize=8.5, color=INK_2)
fig.tight_layout(rect=(0, 0.04, 1, 0.94))
Path("experiments/figures").mkdir(parents=True, exist_ok=True)
fig.savefig("experiments/figures/exp1_stall.png", dpi=200)

table = (d.groupby(["cut", "profile", "outage_s"])
          .agg(stall_median=("stall_s", "median"), stall_min=("stall_s", "min"),
               stall_max=("stall_s", "max"), noticed_median=("noticed_s", "median"))
          .round(1))
print(table.to_string())
print("\nsaved experiments/figures/exp1_stall.png")

