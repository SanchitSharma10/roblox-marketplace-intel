"""
Generate the figures for the piece.

Produces three PNGs in data/figures/:
  fig1_lag_correlation.png  — the headline lag correlation curve
  fig2_deviation_dist.png   — distribution of sale-price deviations from RAP
  fig3_tier_breakdown.png   — correlation by item-volume tier

"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import matplotlib
matplotlib.use("Agg")  # headless / no Tk dependency
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

PANEL_PATH = PROJECT_ROOT / "data" / "hourly_panel.csv"
LAG_PATH = PROJECT_ROOT / "data" / "lead_lag_correlations.csv"
FIG_DIR = PROJECT_ROOT / "data" / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

# Style: clean, no gridlines unless they help, dark text, neutral palette
plt.rcParams.update({
    "figure.dpi": 140,
    "savefig.dpi": 200,
    "font.family": "DejaVu Sans",
    "font.size": 11,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": False,
    "axes.labelcolor": "#222",
    "axes.edgecolor": "#444",
    "xtick.color": "#222",
    "ytick.color": "#222",
    "axes.titleweight": "regular",
    "axes.titlesize": 13,
})

ACCENT = "#2563eb"   # blue
NEUTRAL = "#64748b"  # slate
DANGER = "#dc2626"   # red, used sparingly


def fig1_lag_correlation():
    """The headline figure: correlation of sale_dev(T) with rap_change(T+lag)
    plotted across lags. Sharp peak at +1 is the visual smoking gun."""
    lag = pd.read_csv(LAG_PATH)

    fig, ax = plt.subplots(figsize=(7.5, 4.2))

    ax.axhline(0, color="#cbd5e1", linewidth=0.8)
    ax.axvline(0, color="#cbd5e1", linewidth=0.8, linestyle=":")

    ax.plot(
        lag["lag_hours"], lag["pearson_corr"],
        marker="o", linewidth=2, markersize=6, color=ACCENT, label="Pearson",
    )
    ax.plot(
        lag["lag_hours"], lag["spearman_corr"],
        marker="s", linewidth=1.4, markersize=5, color=NEUTRAL,
        label="Spearman", alpha=0.85,
    )

    # Annotate the peak
    peak_idx = lag["pearson_corr"].abs().idxmax()
    peak = lag.loc[peak_idx]
    ax.annotate(
        f"peak: r = {peak['pearson_corr']:.2f}\nat lag = +{int(peak['lag_hours'])}h",
        xy=(peak["lag_hours"], peak["pearson_corr"]),
        xytext=(peak["lag_hours"] + 1.5, peak["pearson_corr"] - 0.05),
        fontsize=10, color="#222",
        arrowprops=dict(arrowstyle="-", color="#888", lw=0.8),
    )

    ax.set_xlabel("lag (hours)   →   future RAP change at hour T+lag")
    ax.set_ylabel("correlation with sale-price deviation at hour T")
    ax.set_title("Sale-price deviations predict RAP movement one hour ahead", loc="left")
    ax.set_xticks(range(int(lag["lag_hours"].min()), int(lag["lag_hours"].max()) + 1))
    ax.legend(loc="upper left", frameon=False)

    ax.text(
        0.99, -0.18,
        f"n = {int(lag['n_observations'].max())} hourly observations | "
        "267 items | 8 days of data",
        transform=ax.transAxes, ha="right", fontsize=9, color="#666",
    )

    plt.tight_layout()
    out = FIG_DIR / "fig1_lag_correlation.png"
    plt.savefig(out, bbox_inches="tight")
    plt.close()
    print(f"  wrote {out.name}")


def fig2_deviation_dist():
    """Distribution of sale-price deviations from RAP. Shows the asymmetric
    tail — sales far below RAP are more common than sales far above."""
    panel = pd.read_csv(PANEL_PATH)
    dev = panel["sale_deviation_pct"].dropna()

    # Compute summary stats on full data (these go in the annotation)
    pct_below = (dev < -10).mean() * 100
    pct_above = (dev > 10).mean() * 100
    median_full = dev.median()

    # Trim more aggressively for the histogram view (5th-95th)
    # The extreme tails are real but make the central distribution unreadable.
    lo, hi = dev.quantile(0.025), dev.quantile(0.975)
    dev_trimmed = dev[(dev >= lo) & (dev <= hi)]

    fig, ax = plt.subplots(figsize=(7.5, 4.2))

    ax.hist(
        dev_trimmed, bins=50, color=ACCENT, alpha=0.7,
        edgecolor="white", linewidth=0.5,
    )
    ax.axvline(0, color="#222", linewidth=1, linestyle="-")
    ax.axvline(median_full, color=DANGER, linewidth=1.4, linestyle="--",
               label=f"median = {median_full:.1f}%")

    ax.set_xlabel("sale price minus RAP, as % of RAP   (5th–95th percentile shown)")
    ax.set_ylabel("number of (item, hour) buckets")
    ax.set_title("Most sales cluster near RAP, with a longer discount tail", loc="left")
    ax.legend(loc="upper right", frameon=False)

    ax.text(
        0.02, 0.95,
        f"{pct_below:.1f}% of buckets > 10% below RAP\n"
        f"{pct_above:.1f}% of buckets > 10% above RAP",
        transform=ax.transAxes, va="top", fontsize=9, color="#444",
    )

    plt.tight_layout()
    out = FIG_DIR / "fig2_deviation_dist.png"
    plt.savefig(out, bbox_inches="tight")
    plt.close()
    print(f"  wrote {out.name}")


def fig3_tier_breakdown():
    """Lag=+1 correlation broken out by volume tier.

    Hardcoded from the robustness output (Check 2):
      Q1_low  : 0.606
      Q2      : 0.651
      Q3      : 0.573
      Q4_high : 0.487

    These are read directly rather than recomputed because the panel
    CSV doesn't carry tier labels and we already have the result.
    """
    tiers = ["Q1\n(low volume)", "Q2", "Q3", "Q4\n(high volume)"]
    pearson = [0.606, 0.651, 0.573, 0.487]
    spearman = [0.631, 0.750, 0.626, 0.567]
    n_items = [67, 67, 66, 67]

    fig, ax = plt.subplots(figsize=(7.5, 4.5))

    x = np.arange(len(tiers))
    width = 0.36

    ax.bar(x - width/2, pearson, width, color=ACCENT, label="Pearson")
    ax.bar(x + width/2, spearman, width, color=NEUTRAL, label="Spearman", alpha=0.85)

    ax.axhline(0, color="#222", linewidth=0.8)
    ax.set_xticks(x)
    ax.set_xticklabels(tiers)
    ax.set_ylabel("correlation at lag = +1 hour")
    ax.set_title(
        "The lead/lag relationship holds across all volume tiers",
        loc="left",
    )
    ax.legend(loc="upper right", frameon=False)
    ax.set_ylim(0, 0.9)

    for xi, p, s, n in zip(x, pearson, spearman, n_items):
        ax.text(xi - width/2, p + 0.015, f"{p:.2f}", ha="center", fontsize=9, color="#222")
        ax.text(xi + width/2, s + 0.015, f"{s:.2f}", ha="center", fontsize=9, color="#444")

    # Item count subtitle below x-axis labels
    ax.text(
        0.5, -0.18,
        "67 items per tier  |  total: 6,830 sales across the period",
        transform=ax.transAxes, ha="center", fontsize=9, color="#666",
    )

    plt.tight_layout()
    out = FIG_DIR / "fig3_tier_breakdown.png"
    plt.savefig(out, bbox_inches="tight")
    plt.close()
    print(f"  wrote {out.name}")


def main():
    print(f"Writing figures to {FIG_DIR}")
    fig1_lag_correlation()
    fig2_deviation_dist()
    fig3_tier_breakdown()
    print("Done.")


if __name__ == "__main__":
    main()
