"""
Robustness checks for the lead/lag finding from 01_lead_lag.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import numpy as np
import pandas as pd

# Reuse the panel built by 01_lead_lag.py if it exists; otherwise rebuild.
PANEL_PATH = PROJECT_ROOT / "data" / "hourly_panel.csv"
OUTPUT_DIR = PROJECT_ROOT / "data"


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

def trim(s: pd.Series, q: float) -> pd.Series:
    """Trim a series to its central (q, 1-q) percentile range."""
    lo, hi = s.quantile(q), s.quantile(1 - q)
    return s[(s >= lo) & (s <= hi)]


def correlate_at_lag(
    panel: pd.DataFrame, lag: int, trim_q: float = 0.01
) -> dict:
    """Compute Pearson and Spearman of sale_deviation_pct(T) vs
    rap_pct_change(T+lag). Trim to (q, 1-q) per series."""
    panel = panel.sort_values(["item_id", "hour"])
    shifted = panel.groupby("item_id")["rap_pct_change"].shift(-lag)
    df = pd.DataFrame({
        "sale_dev_pct": panel["sale_deviation_pct"].values,
        "future_rap_pct": shifted.values,
    }).dropna()

    if len(df) < 10:
        return {"pearson": np.nan, "spearman": np.nan, "n": len(df)}

    # Symmetric trim: only keep rows where both series are within bounds
    lo_s, hi_s = (
        df["sale_dev_pct"].quantile(trim_q),
        df["sale_dev_pct"].quantile(1 - trim_q),
    )
    lo_r, hi_r = (
        df["future_rap_pct"].quantile(trim_q),
        df["future_rap_pct"].quantile(1 - trim_q),
    )
    df = df[
        (df["sale_dev_pct"].between(lo_s, hi_s))
        & (df["future_rap_pct"].between(lo_r, hi_r))
    ]

    if len(df) < 10:
        return {"pearson": np.nan, "spearman": np.nan, "n": len(df)}

    return {
        "pearson": df["sale_dev_pct"].corr(df["future_rap_pct"]),
        "spearman": df["sale_dev_pct"].corr(
            df["future_rap_pct"], method="spearman"
        ),
        "n": len(df),
    }


# --------------------------------------------------------------------------
# CHECK 1: Mechanical RAP baseline
# --------------------------------------------------------------------------

def check_mechanical_baseline(panel: pd.DataFrame) -> None:
    """Estimate how much of the +1 correlation is mechanical RAP update.

    Roblox computes RAP as the rolling average of the last ~10 sales (the
    exact window is undocumented but widely understood from how
    10*(new-old)+old formula derives sale price). So one sale moves RAP
    by approximately (sale_price - old_rap) / 10.

    If sale_dev_pct = (median_sale - rap) / rap * 100, then the mechanical
    rap_pct_change next hour is approximately:
        (n_sales / 10) * sale_dev_pct
    capped at the case where the window fully refreshes.

    We compute this expected mechanical correlation and compare to observed.
    """
    print("=" * 72)
    print("CHECK 1: MECHANICAL RAP RECOMPUTATION")
    print("=" * 72)
    print()
    print("If RAP is a 10-sale rolling average, a sale at deviation X moves")
    print("RAP by approximately X/10 per sale. We compute observed vs.")
    print("mechanical-only correlation.")
    print()

    panel = panel.sort_values(["item_id", "hour"]).copy()

    # Mechanical predicted RAP change next hour:
    # if n_sales sold this hour at avg deviation D, RAP moves by ~D * n/10
    # capped at full window refresh
    panel["mech_predicted_rap_pct"] = np.minimum(
        panel["sale_deviation_pct"] * panel["n_sales"] / 10,
        panel["sale_deviation_pct"],  # cap: can't exceed the deviation itself
    )

    # Observed sale_dev correlation with rap_change at +1
    observed = correlate_at_lag(panel, lag=1)

    # "Mechanical-only" prediction correlation: how well does our mechanical
    # model alone predict the observed RAP change?
    df = pd.DataFrame({
        "mech": panel["mech_predicted_rap_pct"].values,
        "actual_next": panel.groupby("item_id")["rap_pct_change"]
            .shift(-1).values,
    }).dropna()
    df = df[df["mech"].between(df["mech"].quantile(0.01), df["mech"].quantile(0.99))]
    df = df[df["actual_next"].between(
        df["actual_next"].quantile(0.01), df["actual_next"].quantile(0.99)
    )]
    if len(df) >= 10:
        mech_corr = df["mech"].corr(df["actual_next"])
    else:
        mech_corr = np.nan

    print(f"  Observed sale_dev(T) -> rap_change(T+1) Pearson: {observed['pearson']:.3f}")
    print(f"  Mechanical-prediction          Pearson:           {mech_corr:.3f}")
    print()

    # Residual analysis: regress out the mechanical component, recompute
    # correlation between residual sale_dev and future RAP
    rap_next = panel.groupby("item_id")["rap_pct_change"].shift(-1).values
    sale_dev = panel["sale_deviation_pct"].values
    mech = panel["mech_predicted_rap_pct"].values

    df = pd.DataFrame({
        "rap_next": rap_next, "sale_dev": sale_dev, "mech": mech
    }).dropna()
    if len(df) >= 30:
        # OLS via numpy: rap_next = a + b1*mech + b2*(sale_dev - mech) + e
        # The coefficient on the residualized sale_dev tells us the
        # informational lead beyond mechanical.
        df["sale_dev_resid"] = df["sale_dev"] - df["mech"]
        # Trim
        for col in ["rap_next", "mech", "sale_dev_resid"]:
            df = df[df[col].between(df[col].quantile(0.01), df[col].quantile(0.99))]

        X = np.column_stack([np.ones(len(df)), df["mech"].values, df["sale_dev_resid"].values])
        y = df["rap_next"].values
        try:
            coefs, *_ = np.linalg.lstsq(X, y, rcond=None)
            print(f"  Linear decomposition of rap_change(T+1):")
            print(f"    intercept       = {coefs[0]:.4f}")
            print(f"    coef on mechanical predicted RAP move    = {coefs[1]:.4f}")
            print(f"    coef on residual deviation (informational) = {coefs[2]:.4f}")
            print()
            print(f"  Both coefficients should be > 0 if there is real info.")
            print(f"  If only the mechanical coef is large, finding is mechanical.")
            print(f"  If both are large, the residual coef quantifies the real")
            print(f"  informational lead beyond what RAP definition forces.")
        except np.linalg.LinAlgError:
            print("  Linear decomposition failed (singular matrix).")

    print()


# --------------------------------------------------------------------------
# CHECK 2: Item concentration
# --------------------------------------------------------------------------

def check_item_concentration(panel: pd.DataFrame) -> None:
    print("=" * 72)
    print("CHECK 2: ITEM CONCENTRATION")
    print("=" * 72)
    print()
    print("Is the +1 correlation broad-based or driven by a few hot items?")
    print()

    # Total sales per item, sorted ascending so qcut gives Q1=lowest volume
    item_volume = (
        panel.groupby("item_id")["n_sales"].sum().sort_values(ascending=True)
    )
    n_items = len(item_volume)

    # Quartile splits on rank, attached to item_volume's index
    tiers_by_item = pd.qcut(
        item_volume.rank(method="first"),
        4,
        labels=["Q1_low", "Q2", "Q3", "Q4_high"],
    )  # Series indexed by item_id

    # Tier-level volume summary (clean, no panel cross-indexing)
    print(f"  Total items: {n_items}")
    print(f"  Sales by tier:")
    for tier in ["Q1_low", "Q2", "Q3", "Q4_high"]:
        items_in_tier = tiers_by_item.index[tiers_by_item == tier]
        sales_in_tier = item_volume.loc[items_in_tier].sum()
        print(
            f"    {tier}: {len(items_in_tier)} items, "
            f"{int(sales_in_tier)} total sales"
        )
    print()

    # Attach tier to panel via map (this works — tier_map keyed by item_id)
    tier_map = tiers_by_item.to_dict()
    panel = panel.copy()
    panel["volume_tier"] = panel["item_id"].map(tier_map)

    print(f"  Correlation at lag=+1 by volume tier:")
    print(f"  {'tier':<10} {'pearson':>10} {'spearman':>10} {'n':>8}")
    for tier in ["Q1_low", "Q2", "Q3", "Q4_high"]:
        sub = panel[panel["volume_tier"] == tier].copy()
        result = correlate_at_lag(sub, lag=1)
        print(
            f"  {tier:<10} {result['pearson']:>10.3f} "
            f"{result['spearman']:>10.3f} {result['n']:>8}"
        )

    print()
    print("  Reading: if correlation is similar across all four tiers, the")
    print("  finding is broad-based. If it's only Q4_high, it's a narrow")
    print("  finding about active items only.")
    print()


# --------------------------------------------------------------------------
# CHECK 3: Reverse-direction pseudo-replication (sanity)
# --------------------------------------------------------------------------

def check_24h_shift(panel: pd.DataFrame) -> None:
    print("=" * 72)
    print("CHECK 3: 24-HOUR SHIFTED SANITY CHECK")
    print("=" * 72)
    print()
    print("If we shift sale_deviation_pct by 24 hours within each item")
    print("(same hour-of-day, different day), the +1 correlation should")
    print("collapse to ~zero. If it doesn't, something is structurally")
    print("wrong with the methodology.")
    print()

    panel = panel.sort_values(["item_id", "hour"]).copy()
    panel["sale_dev_24h_shifted"] = panel.groupby("item_id")["sale_deviation_pct"].shift(24)

    rap_next = panel.groupby("item_id")["rap_pct_change"].shift(-1)
    df = pd.DataFrame({
        "shifted_sale_dev": panel["sale_dev_24h_shifted"].values,
        "rap_next": rap_next.values,
    }).dropna()
    df = df[df["shifted_sale_dev"].between(
        df["shifted_sale_dev"].quantile(0.01),
        df["shifted_sale_dev"].quantile(0.99),
    )]
    df = df[df["rap_next"].between(
        df["rap_next"].quantile(0.01), df["rap_next"].quantile(0.99)
    )]

    if len(df) < 10:
        print("  Not enough data after 24h shift; need more days of data.")
        return

    pearson = df["shifted_sale_dev"].corr(df["rap_next"])
    spearman = df["shifted_sale_dev"].corr(df["rap_next"], method="spearman")
    print(f"  Pearson:  {pearson:.3f}")
    print(f"  Spearman: {spearman:.3f}")
    print(f"  n: {len(df)}")
    print()
    print("  Expected: both near zero (|r| < 0.05).")
    print("  If observed > 0.1, methodology has a structural bug.")
    print()


# --------------------------------------------------------------------------
# CHECK 4: Outlier sensitivity
# --------------------------------------------------------------------------

def check_outlier_sensitivity(panel: pd.DataFrame) -> None:
    print("=" * 72)
    print("CHECK 4: OUTLIER SENSITIVITY")
    print("=" * 72)
    print()
    print("Re-run the +1 correlation under progressively tighter trimming.")
    print("If the finding survives 5% trimming on each side, it's robust.")
    print()

    print(f"  {'trim_q':>8} {'pearson':>10} {'spearman':>10} {'n':>8}")
    for q in [0.001, 0.01, 0.025, 0.05, 0.10]:
        result = correlate_at_lag(panel, lag=1, trim_q=q)
        print(f"  {q:>8.3f} {result['pearson']:>10.3f} {result['spearman']:>10.3f} {result['n']:>8}")
    print()
    print("  Reading: correlation should remain materially > 0.3 even at")
    print("  10% trim. If it collapses below 0.2 with mild trimming, the")
    print("  finding is being driven by tail outliers (likely alt-account")
    print("  artifacts).")
    print()


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main() -> None:
    if not PANEL_PATH.exists():
        print(f"Panel CSV not found at {PANEL_PATH}")
        print("Run analysis/01_lead_lag.py first.")
        sys.exit(1)

    panel = pd.read_csv(PANEL_PATH)
    panel["hour"] = pd.to_datetime(panel["hour"], utc=True)
    print(f"Loaded {len(panel)} panel rows across {panel['item_id'].nunique()} items")
    print(f"Period: {panel['hour'].min()} to {panel['hour'].max()}")
    print()

    check_mechanical_baseline(panel)
    check_item_concentration(panel)
    check_24h_shift(panel)
    check_outlier_sensitivity(panel)

    print("=" * 72)
    print("DONE")
    print("=" * 72)
    print()
    print("Decision rules:")
    print("  - If CHECK 1 residual coef on informational deviation is > 0.1,")
    print("    the finding has a real informational component beyond mechanics.")
    print("  - If CHECK 2 shows correlation > 0.3 in at least Q3 and Q4,")
    print("    the finding generalizes beyond just the most active items.")
    print("  - If CHECK 3 returns |r| < 0.1, methodology is sound.")
    print("  - If CHECK 4 holds correlation > 0.3 at 5% trim, robust to outliers.")
    print()
    print("Pass all four -> publish. Fail one -> tighten claim. Fail two -> rethink.")


if __name__ == "__main__":
    main()