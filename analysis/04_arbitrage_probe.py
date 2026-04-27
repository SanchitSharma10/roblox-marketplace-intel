"""
Arbitrage probe: are there observable patterns where one deviated sale
is followed by same-direction sales before RAP catches up?

The hypothesis: if information leaks via individual sales, sophisticated
traders should observe a deviated sale and stack on, extracting value
before RAP updates.

compare:
  - Frequency of clusters
  - Distribution of cluster sizes
  - RAP movement following clusters vs single deviations

If clusters are common AND followed by larger RAP moves, that's
consistent with arbitrage extraction. If clusters are rare or no
larger RAP move follows, the lag is just a property of RAP definition
and there's no observable trader behavior.
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import pandas as pd
import numpy as np
from datetime import timedelta

from config import load_config
from supabase import create_client


# Configuration
DEVIATION_THRESHOLD_PCT = 5.0   # what counts as a "deviated" trade
CLUSTER_WINDOW_MINUTES = 60     # how long after the seed trade we look
MIN_CLUSTER_FOLLOWERS = 1       # need at least this many follow-ons to count


def load_sales_with_rap() -> pd.DataFrame:
    """Load sales joined with the most-recent-prior RAP from item_snapshots.

    For each sale, compute deviation from RAP-at-time-of-sale. Returns a
    sales DataFrame enriched with rap_at_sale and dev_pct columns.
    """
    config = load_config()
    client = create_client(config.supabase_url, config.supabase_key)

    # Pull all sales
    print("Loading sales...", end=" ", flush=True)
    sales_rows = []
    page = 0
    while True:
        resp = (
            client.table("sales")
            .select("item_id, sold_at, old_rap, new_rap, est_sale_price")
            .order("sold_at")
            .range(page * 1000, (page + 1) * 1000 - 1)
            .execute()
        )
        if not resp.data:
            break
        sales_rows.extend(resp.data)
        if len(resp.data) < 1000:
            break
        page += 1
    sales = pd.DataFrame(sales_rows)
    sales["sold_at"] = pd.to_datetime(sales["sold_at"], utc=True)
    sales["est_sale_price"] = sales["est_sale_price"].astype(float)
    sales["old_rap"] = sales["old_rap"].astype(float)
    print(f"{len(sales)} rows")

    # For each sale, deviation = (sale_price - old_rap) / old_rap * 100
    # old_rap is RAP at time of trade (from the API), so this is exact.
    sales = sales[sales["old_rap"] > 0].copy()
    sales["dev_pct"] = (
        (sales["est_sale_price"] - sales["old_rap"]) / sales["old_rap"] * 100
    )

    return sales.sort_values(["item_id", "sold_at"]).reset_index(drop=True)


def find_clusters(sales: pd.DataFrame) -> pd.DataFrame:
    """For each candidate "seed" sale (|dev_pct| > threshold), look at
    same-direction subsequent sales within CLUSTER_WINDOW.

    Returns one row per detected cluster.
    """
    threshold = DEVIATION_THRESHOLD_PCT
    window = timedelta(minutes=CLUSTER_WINDOW_MINUTES)

    clusters = []

    # Process per-item to avoid cross-item contamination
    for item_id, item_sales in sales.groupby("item_id"):
        item_sales = item_sales.reset_index(drop=True)

        # Iterate through possible seed trades
        for i, seed in item_sales.iterrows():
            if abs(seed["dev_pct"]) < threshold:
                continue

            seed_dir = np.sign(seed["dev_pct"])
            window_end = seed["sold_at"] + window

            # Subsequent sales within window AND same direction
            following = item_sales.iloc[i + 1:]
            in_window = following[following["sold_at"] <= window_end]
            same_dir = in_window[
                (np.sign(in_window["dev_pct"]) == seed_dir)
                & (in_window["dev_pct"].abs() >= threshold * 0.5)
                # At least half the threshold so we count meaningful follow-ons
            ]

            if len(same_dir) < MIN_CLUSTER_FOLLOWERS:
                continue

            cluster_total_dev = (
                seed["dev_pct"] + same_dir["dev_pct"].sum()
            )

            # RAP movement from start to end of cluster:
            # last new_rap in cluster vs old_rap of seed
            last_sale = same_dir.iloc[-1]
            rap_pct_change_during_cluster = (
                (last_sale["new_rap"] - seed["old_rap"])
                / seed["old_rap"] * 100
            )

            clusters.append({
                "item_id": item_id,
                "seed_time": seed["sold_at"],
                "seed_dev_pct": seed["dev_pct"],
                "n_followers": len(same_dir),
                "cluster_duration_min": (
                    last_sale["sold_at"] - seed["sold_at"]
                ).total_seconds() / 60,
                "total_cluster_dev_pct": cluster_total_dev,
                "rap_pct_change_during": rap_pct_change_during_cluster,
                "direction": "up" if seed_dir > 0 else "down",
            })

    return pd.DataFrame(clusters)


def summarize(clusters: pd.DataFrame, n_total_sales: int, n_items: int) -> None:
    print()
    print("=" * 72)
    print("ARBITRAGE CLUSTER SUMMARY")
    print("=" * 72)
    print(f"Threshold: |dev| >= {DEVIATION_THRESHOLD_PCT}% for seed,")
    print(f"           |dev| >= {DEVIATION_THRESHOLD_PCT/2}% for followers,")
    print(f"           within {CLUSTER_WINDOW_MINUTES} min of seed.")
    print()

    if clusters.empty:
        print("No clusters detected. Likely means: deviated sales are not")
        print("typically followed by additional same-direction sales.")
        print("Translation: no observable arbitrage stacking behavior at")
        print("this resolution. The lead/lag is consistent with single")
        print("informed trades + RAP definition lag, not coordinated extraction.")
        return

    n_clusters = len(clusters)
    n_unique_items = clusters["item_id"].nunique()
    print(f"Total clusters: {n_clusters}")
    print(f"Unique items with at least one cluster: {n_unique_items} of {n_items}")
    print(f"  ({n_unique_items / n_items * 100:.1f}% of tracked items)")
    print()

    print("Cluster sizes (number of follower trades):")
    print(clusters["n_followers"].describe(percentiles=[0.5, 0.75, 0.9, 0.99]))
    print()

    print("Cluster duration (minutes from seed to last follower):")
    print(clusters["cluster_duration_min"].describe(percentiles=[0.5, 0.75, 0.9]))
    print()

    print("Direction breakdown:")
    print(clusters["direction"].value_counts())
    print()

    # The interesting comparison: RAP movement during clusters vs
    # the median per-trade dev_pct. If clusters move RAP more than
    # the seed deviation alone, that's evidence of stacking.
    print("RAP pct change during cluster (start of seed -> end of last follower):")
    print(clusters["rap_pct_change_during"].describe(percentiles=[0.5, 0.75, 0.9]))
    print()

    # Top 10 most extreme clusters by absolute RAP movement
    print("TOP 10 most extreme clusters (by absolute RAP movement during):")
    top = clusters.reindex(
        clusters["rap_pct_change_during"].abs().sort_values(ascending=False).index
    ).head(10)
    print(top.to_string(index=False))


def main():
    sales = load_sales_with_rap()
    n_total = len(sales)
    n_items = sales["item_id"].nunique()
    print(f"  {n_items} items, {n_total} sales\n")

    print("Detecting clusters...")
    clusters = find_clusters(sales)

    out_path = PROJECT_ROOT / "data" / "arbitrage_clusters.csv"
    clusters.to_csv(out_path, index=False)
    print(f"Saved {len(clusters)} clusters to {out_path}")

    summarize(clusters, n_total, n_items)


if __name__ == "__main__":
    main()
