"""Plot the kernel's TCP retry timer during one silent (drop) outage.

Reads experiments/ss_drop60.txt (ss -tni sampled once per second on the edge)
and the matching drop/restore times from experiments/cuts.jsonl.
Run from the repo root:  python experiments/plot_kernel.py
Writes experiments/figures/kernel_rto.png
"""

import json
import re
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

# 1. One (time, rto_ms, backoff) sample per ss snapshot.
samples, t = [], None
for line in Path("experiments/ss_drop60.txt").read_text().splitlines():
    if line.startswith("==="):
        t = float(line.split()[1])
    elif "rto:" in line and t is not None:
        rto = float(re.search(r"rto:([\d.]+)", line).group(1))
        m = re.search(r"backoff:(\d+)", line)
        samples.append((t, rto, int(m.group(1)) if m else 0))
assert samples, "no rto samples found in ss_drop60.txt"

# 2. The drop/restore pair that happened during this trace.
cuts = [json.loads(l) for l in Path("experiments/cuts.jsonl").read_text().splitlines() if l.strip()]
t0, t1 = samples[0][0], samples[-1][0]
drop = [c for c in cuts if c["action"] == "drop" and t0 <= c["t_end"] <= t1][-1]
restore = next(c for c in cuts if c["action"] == "restore" and c["t_end"] > drop["t_end"])
cut_t, restore_t = drop["t_end"], restore["t_end"]
recovered_t = next(s[0] for s in samples if s[0] > restore_t and s[2] == 0)

# 3. Keep the samples where the timer really changed (>10%), as seconds since the cut.
pts, last = [], None
for s_t, rto, b in samples:
    if s_t < cut_t - 1:
        continue
    if last is None or abs(rto - last) / last > 0.10:
        pts.append((s_t - cut_t, rto / 1000))
        last = rto
pts.append((samples[-1][0] - cut_t, samples[-1][1] / 1000))  # extend the line to the end
x, y = zip(*pts)
r, rec = restore_t - cut_t, recovered_t - cut_t
peak = max(range(len(y)), key=lambda i: y[i])

fig, ax = plt.subplots(figsize=(8, 3.6), dpi=200)
ax.axvspan(0, r, color="#e8e8e8", lw=0)
ax.axvspan(r, rec, color="#fde3cf", lw=0)
ax.step(x, y, where="post", color="#2a78d6", lw=2)
ax.plot(x, y, "o", color="#2a78d6", ms=5, mec="white", mew=1.5)
ax.text(r / 2, y[peak] * 1.1, f"network cut ({r:.0f} s)", ha="center", color="#444", fontsize=9)
ax.text((r + rec) / 2, y[peak] * 0.73, f"network fixed,\nsync still stuck\n(~{rec - r:.1f} s)",
        ha="center", va="top", color="#8a3c00", fontsize=9)
ax.annotate(f"{y[peak]:.0f} s wait set here", (x[peak], y[peak]),
            xytext=(x[peak] - 30, y[peak] * 0.85), fontsize=9, color="#444",
            arrowprops=dict(arrowstyle="-", color="#888"))
ax.set_xlabel("Seconds since the silent cut (drop) began", color="#444")
ax.set_ylabel("Kernel retry timer (s)", color="#444")
ax.set_ylim(0, y[peak] * 1.2)
ax.set_xlim(-3, rec + 6)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
ax.grid(axis="y", color="#eee")
ax.tick_params(colors="#555")
fig.tight_layout()
Path("experiments/figures").mkdir(parents=True, exist_ok=True)
fig.savefig("experiments/figures/kernel_rto.png")
print(f"restore at +{r:.1f} s, connection healthy at +{rec:.1f} s -> stall ~{rec - r:.1f} s")
print("timer values (s):", ", ".join(f"{v:g}" for v in y))
print("saved experiments/figures/kernel_rto.png")
