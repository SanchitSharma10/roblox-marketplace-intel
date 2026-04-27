"""
Exploratory analysis: Does RAP lead or lag observed sale prices
in the Roblox limited-item market?

This is the first-pass script. Run it against your current Supabase
data to validate whether the lead/lag question is answerable at this
data volume. Output is diagnostic, not publication-ready.

What it does:
  1. Loads all sales and all itemdetails snapshots from Supabase
  2. For each item with enough activity, computes:
       - RAP time series (from snapshots)
       - Sale-price time series (est_sale_price from sales)
       - Per-sale deviation from most-recent-RAP
  3. Tests the core hypothesis:
       - If sale prices deviate from RAP, does RAP subsequently move
         in the direction of the deviation?
       - Measured at multiple time lags (1h, 2h, 4h, 8h)
  4. Prints a correlation table and saves a CSV for further plotting

Usage:
    cd roblox-marketplace-intel
    .venv\\Scripts\\activate
    python analysis/01_lead_lag.py
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Put src/ on path so we can reuse the scraper's config/db loaders
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import pandas as pd
import numpy as np
from config import load_config
from supabase import create_client


# --------------------------------------------------------------------------
# 1. Load data
# --------------------------------------------------------------------------

def load_data(min_sales_per_item: int = 5) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load sales and item_snapshots from Supabase into pandas.

    Filters to items with at least `min_sales_per_item` observed sales
    so we have enough activity per item to say anything meaningful.
    """
    config = load_config()
    client = create_client(config.supabase_url, config.supabase_key)

    # Pull all sales. This will be small for now (<10K rows).
    # Supabase paginates at 1000 rows by default; set range explicitly.
    print("Loading sales...", end=" ", flush=True)
    sales_rows = []
    page = 0
    page_size = 1000
    while True:
        resp = (
            client.table("sales")
            .select("item_id, sold_at, old_rap, new_rap, est_sale_price")
            .order("sold_at", desc=False)
            .range(page * page_size, (page + 1) * page_size - 1)
            .execute()
        )
        if not resp.data:
            break
        sales_rows.extend(resp.data)
        if len(resp.data) < page_size:
            break
        page += 1
    sales = pd.DataFrame(sales_rows)
    print(f"{len(sales)} rows")

    if sales.empty:
        raise RuntimeError("No sales data. Scraper may not be running.")

    sales["sold_at"] = pd.to_datetime(sales["sold_at"], utc=True)
    sales["est_sale_price"] = sales["est_sale_price"].astype(float)

    # Filter to items with enough activity
    item_counts = sales.groupby("item_id").size()
    active_items = item_counts[item_counts >= min_sales_per_item].index
    sales = sales[sales["item_id"].isin(active_items)].copy()
    print(f"  {len(active_items)} items with >= {min_sales_per_item} sales")

    # Pull snapshots only for those items (big space win)
    print("Loading snapshots...", end=" ", flush=True)
    snap_rows = []
    # Supabase .in_() has a limit around a few hundred items per call.
    # Batch to be safe.
    active_items_list = list(active_items)
    for i in range(0, len(active_items_list), 200):
        chunk = active_items_list[i : i + 200]
        page = 0
        while True:
            resp = (
                client.table("item_snapshots")
                .select("item_id, polled_at, rap, rolimons_value")
                .in_("item_id", chunk)
                .order("polled_at", desc=False)
                .range(page * page_size, (page + 1) * page_size - 1)
                .execute()
            )
            if not resp.data:
                break
            snap_rows.extend(resp.data)
            if len(resp.data) < page_size:
                break
            page += 1
    snapshots = pd.DataFrame(snap_rows)
    print(f"{len(snapshots)} rows")

    snapshots["polled_at"] = pd.to_datetime(snapshots["polled_at"], utc=True)

    return sales, snapshots


# --------------------------------------------------------------------------
# 2. Build per-item time series
# --------------------------------------------------------------------------

def build_hourly_panel(
    sales: pd.DataFrame, snapshots: pd.DataFrame
) -> pd.DataFrame:
    """Build an hourly panel: one row per (item_id, hour) with aggregated
    sale stats and the RAP observed at that hour's end.

    Columns:
        item_id, hour, n_sales, median_sale_price, mean_sale_price,
        rap_at_hour, rap_prev_hour, rap_change, sale_deviation_from_rap
    """
    # Bucket sales by hour
    sales = sales.copy()
    sales["hour"] = sales["sold_at"].dt.floor("h")
    hourly_sales = (
        sales.groupby(["item_id", "hour"])
        .agg(
            n_sales=("est_sale_price", "count"),
            median_sale_price=("est_sale_price", "median"),
            mean_sale_price=("est_sale_price", "mean"),
        )
        .reset_index()
    )

    # For each (item, hour), find the RAP from the snapshot closest to
    # the end of that hour but not after. Snapshots are hourly so we can
    # just round down.
    snapshots = snapshots.copy()
    snapshots["hour"] = snapshots["polled_at"].dt.floor("h")
    # If multiple snapshots in same hour (shouldn't happen at hourly cadence
    # but defensive), take last.
    snapshots_h = snapshots.sort_values("polled_at").groupby(
        ["item_id", "hour"]
    ).last().reset_index()[["item_id", "hour", "rap"]]
    snapshots_h = snapshots_h.rename(columns={"rap": "rap_at_hour"})

    # Outer join so we see hours with sales but no snapshot (bad) and
    # hours with snapshots but no sales (expected and fine).
    panel = hourly_sales.merge(
        snapshots_h, on=["item_id", "hour"], how="left"
    )

    # Sort by item, hour for the lead/lag computations
    panel = panel.sort_values(["item_id", "hour"]).reset_index(drop=True)

    # RAP from previous hour (per item)
    panel["rap_prev_hour"] = panel.groupby("item_id")["rap_at_hour"].shift(1)
    panel["rap_change"] = panel["rap_at_hour"] - panel["rap_prev_hour"]
    panel["rap_pct_change"] = (
        panel["rap_change"] / panel["rap_prev_hour"] * 100
    )

    # Sale deviation from RAP *at the same hour*:
    # positive = people paid more than the appraised value
    # negative = people paid less
    panel["sale_deviation"] = (
        panel["median_sale_price"] - panel["rap_at_hour"]
    )
    panel["sale_deviation_pct"] = (
        panel["sale_deviation"] / panel["rap_at_hour"] * 100
    )

    return panel


# --------------------------------------------------------------------------
# 3. Core lead/lag test
# --------------------------------------------------------------------------

def test_lead_lag(panel: pd.DataFrame, max_lag_hours: int = 8) -> pd.DataFrame:
    """For each lag k in [-max, +max], compute the correlation between
    sale_deviation_pct at hour T and rap_pct_change at hour T+k.

    Positive lag k = does sale-deviation PREDICT future RAP change?
    Negative lag k = is sale-deviation REACTING to prior RAP change?

    Strong correlation at positive k -> deviations lead RAP (traders informed)
    Strong correlation at negative k -> deviations lag RAP (market catches up)
    Strong correlation only at k=0 -> contemporaneous, can't distinguish.
    """
    # Need panel sorted per-item
    panel = panel.sort_values(["item_id", "hour"]).copy()

    results = []
    for lag in range(-max_lag_hours, max_lag_hours + 1):
        # Per-item lag: shift rap_pct_change by -lag within each item
        # (so row T now has rap_pct_change from hour T+lag)
        shifted = panel.groupby("item_id")["rap_pct_change"].shift(-lag)
        merged = pd.DataFrame({
            "sale_dev_pct": panel["sale_deviation_pct"],
            "future_rap_pct": shifted,
        }).dropna()

        # Filter out extreme outliers (likely data artifacts: alt-account
        # trades, giveaways, etc.). Cap at 99th percentile abs.
        if len(merged) > 10:
            cap = merged.abs().quantile(0.99)
            merged = merged[
                (merged["sale_dev_pct"].abs() <= cap["sale_dev_pct"])
                & (merged["future_rap_pct"].abs() <= cap["future_rap_pct"])
            ]

        if len(merged) < 10:
            corr = np.nan
            spearman = np.nan
        else:
            corr = merged["sale_dev_pct"].corr(merged["future_rap_pct"])
            spearman = merged["sale_dev_pct"].corr(
                merged["future_rap_pct"], method="spearman"
            )

        results.append({
            "lag_hours": lag,
            "n_observations": len(merged),
            "pearson_corr": corr,
            "spearman_corr": spearman,
        })

    return pd.DataFrame(results)


# --------------------------------------------------------------------------
# 4. Entry point
# --------------------------------------------------------------------------

def main() -> None:
    print("=" * 72)
    print("EXPLORATORY LEAD/LAG ANALYSIS")
    print("=" * 72)

    sales, snapshots = load_data(min_sales_per_item=5)

    panel = build_hourly_panel(sales, snapshots)
    print(f"\nPanel size: {len(panel)} rows across {panel['item_id'].nunique()} items")
    print(f"Hours covered: {panel['hour'].min()} to {panel['hour'].max()}")

    # Save panel for interactive exploration later
    out_dir = PROJECT_ROOT / "data"
    out_dir.mkdir(exist_ok=True)
    panel_path = out_dir / "hourly_panel.csv"
    panel.to_csv(panel_path, index=False)
    print(f"Saved panel to {panel_path}")

    # Descriptive: what does sale_deviation_pct look like?
    print("\nSale deviation from RAP (%):")
    print(panel["sale_deviation_pct"].describe(percentiles=[0.05, 0.25, 0.5, 0.75, 0.95]))

    print("\nHourly RAP change (%):")
    print(panel["rap_pct_change"].describe(percentiles=[0.05, 0.25, 0.5, 0.75, 0.95]))

    # Core test
    lag_table = test_lead_lag(panel)
    print("\nLEAD/LAG CORRELATION TABLE")
    print("  lag < 0: sale_deviation reacting to past RAP change")
    print("  lag > 0: sale_deviation predicting future RAP change")
    print()
    print(lag_table.to_string(index=False))

    # Interpret the strongest
    valid = lag_table.dropna(subset=["pearson_corr"])
    if not valid.empty:
        peak = valid.loc[valid["pearson_corr"].abs().idxmax()]
        print(f"\nPeak |correlation| at lag = {int(peak['lag_hours'])}h")
        print(f"  Pearson = {peak['pearson_corr']:.3f}")
        print(f"  Spearman = {peak['spearman_corr']:.3f}")
        print(f"  n = {int(peak['n_observations'])}")

        if peak["lag_hours"] > 0:
            print("\n  --> Sale prices LEAD RAP. Informed traders move first.")
        elif peak["lag_hours"] < 0:
            print("\n  --> Sale prices LAG RAP. Market catches up to the appraisal.")
        else:
            print("\n  --> Contemporaneous. Need longer time series to distinguish.")

    lag_path = out_dir / "lead_lag_correlations.csv"
    lag_table.to_csv(lag_path, index=False)
    print(f"\nSaved correlations to {lag_path}")


if __name__ == "__main__":
    main()