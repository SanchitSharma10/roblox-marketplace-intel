"""
Event-level analysis: deduplicate overlapping cluster detections into
distinct events, then zoom in on the most extreme.

An event is defined as: a contiguous span of trades on a single item
where consecutive trades are <= EVENT_GAP_MINUTES apart and all share
the same direction.

"""
from __future__ import annotations

import sys
from pathlib import Path
from datetime import timedelta

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np
import pandas as pd

from config import load_config
from supabase import create_client


# Two trades within EVENT_GAP_MINUTES, same direction, same item = same event.
EVENT_GAP_MINUTES = 5
DEVIATION_THRESHOLD_PCT = 5.0

FIG_DIR = PROJECT_ROOT / "data" / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

plt.rcParams.update({
    "figure.dpi": 140,
    "savefig.dpi": 200,
    "font.family": "DejaVu Sans",
    "font.size": 11,
    "axes.spines.top": False,
    "axes.spines.right": False,
})

ACCENT = "#2563eb"
NEUTRAL = "#64748b"
DANGER = "#dc2626"


def load_sales() -> pd.DataFrame:
    """Load all sales joined with deviation from old_rap."""
    config = load_config()
    client = create_client(config.supabase_url, config.supabase_key)

    print("Loading sales...", end=" ", flush=True)
    rows = []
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
        rows.extend(resp.data)
        if len(resp.data) < 1000:
            break
        page += 1
    sales = pd.DataFrame(rows)
    sales["sold_at"] = pd.to_datetime(sales["sold_at"], utc=True)
    sales["est_sale_price"] = sales["est_sale_price"].astype(float)
    sales["old_rap"] = sales["old_rap"].astype(float)
    sales["new_rap"] = sales["new_rap"].astype(float)
    sales = sales[sales["old_rap"] > 0].copy()
    sales["dev_pct"] = (
        (sales["est_sale_price"] - sales["old_rap"]) / sales["old_rap"] * 100
    )
    print(f"{len(sales)} rows")
    return sales.sort_values(["item_id", "sold_at"]).reset_index(drop=True)


def find_events(sales: pd.DataFrame) -> pd.DataFrame:
    """Group consecutive same-direction deviated trades on the same item
    into events. Returns one row per event."""
    gap = timedelta(minutes=EVENT_GAP_MINUTES)
    events = []

    for item_id, item_sales in sales.groupby("item_id"):
        item_sales = item_sales.sort_values("sold_at").reset_index(drop=True)
        deviated = item_sales[
            item_sales["dev_pct"].abs() >= DEVIATION_THRESHOLD_PCT
        ].copy()

        if deviated.empty:
            continue

        deviated["direction"] = np.sign(deviated["dev_pct"])
        deviated["time_gap"] = deviated["sold_at"].diff()
        deviated["dir_change"] = deviated["direction"].diff().fillna(0) != 0
        deviated["new_event"] = (
            (deviated["time_gap"] > gap) | deviated["dir_change"]
        )
        deviated["event_id"] = deviated["new_event"].cumsum()

        for eid, group in deviated.groupby("event_id"):
            if len(group) < 2:  # require at least 2 trades to be an "event"
                continue
            first = group.iloc[0]
            last = group.iloc[-1]
            duration_sec = (
                last["sold_at"] - first["sold_at"]
            ).total_seconds()

            events.append({
                "item_id": item_id,
                "start_time": first["sold_at"],
                "end_time": last["sold_at"],
                "duration_sec": duration_sec,
                "n_trades": len(group),
                "direction": "up" if first["direction"] > 0 else "down",
                "first_old_rap": first["old_rap"],
                "last_new_rap": last["new_rap"],
                "rap_pct_change": (
                    (last["new_rap"] - first["old_rap"])
                    / first["old_rap"] * 100
                ),
                "max_abs_dev_pct": group["dev_pct"].abs().max(),
                "median_dev_pct": group["dev_pct"].median(),
                "total_volume_robux": group["est_sale_price"].sum(),
            })

    df = pd.DataFrame(events)
    if df.empty:
        return df

    return df.sort_values(
        "rap_pct_change", key=lambda s: s.abs(), ascending=False
    ).reset_index(drop=True)


def plot_event_zoom(sales: pd.DataFrame, event: pd.Series) -> Path:
    """Plot the trade-by-trade detail of a single event."""
    item_id = event["item_id"]
    pad = timedelta(minutes=2)

    window_start = event["start_time"] - pad
    window_end = event["end_time"] + pad

    s = sales[
        (sales["item_id"] == item_id)
        & (sales["sold_at"] >= window_start)
        & (sales["sold_at"] <= window_end)
    ].copy().sort_values("sold_at")

    if s.empty:
        print(f"No sales found for event on item {item_id}")
        return None

    fig, ax = plt.subplots(figsize=(8.5, 4.5))

    # Sale prices as scatter
    ax.scatter(
        s["sold_at"], s["est_sale_price"],
        s=70, color=ACCENT, alpha=0.9, edgecolor="white", linewidth=1.2,
        zorder=3, label="sale price",
    )

    # RAP as a step line (each sale's old_rap shows the RAP-as-known
    # at the moment of trade)
    rap_x = list(s["sold_at"]) + [s["sold_at"].iloc[-1]]
    rap_y = list(s["old_rap"]) + [s["new_rap"].iloc[-1]]
    ax.step(
        rap_x, rap_y, where="post",
        color=NEUTRAL, linewidth=2, alpha=0.85, zorder=2,
        label="RAP (running)",
    )

    # Highlight the event window
    ax.axvspan(
        event["start_time"], event["end_time"],
        color=DANGER if event["direction"] == "down" else "#16a34a",
        alpha=0.08, zorder=1,
    )

    ax.set_ylabel("Robux")
    ax.set_title(
        f"Item {item_id}: {event['n_trades']} trades in "
        f"{event['duration_sec']:.0f}s, RAP moved {event['rap_pct_change']:+.1f}%",
        loc="left",
    )
    ax.legend(loc="best", frameon=False)

    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S", tz=None))
    fig.autofmt_xdate(rotation=0, ha="center")

    ax.text(
        0.99, -0.18,
        f"{event['start_time'].strftime('%Y-%m-%d %H:%M:%S')} UTC",
        transform=ax.transAxes, ha="right", fontsize=9, color="#666",
    )

    plt.tight_layout()
    out = FIG_DIR / "fig4_event_zoom.png"
    plt.savefig(out, bbox_inches="tight")
    plt.close()
    return out


def main():
    sales = load_sales()
    print(f"  {sales['item_id'].nunique()} items\n")

    print("Detecting events (deduplicating overlapping clusters)...")
    events = find_events(sales)
    n_events = len(events)
    n_items = events["item_id"].nunique() if not events.empty else 0
    print(f"  {n_events} distinct events across {n_items} items")

    out_path = PROJECT_ROOT / "data" / "events.csv"
    events.to_csv(out_path, index=False)
    print(f"  saved to {out_path}")

    print("\nTOP 15 EVENTS by absolute RAP change:")
    cols = ["item_id", "start_time", "duration_sec", "n_trades",
            "direction", "rap_pct_change", "max_abs_dev_pct"]
    print(events[cols].head(15).to_string(index=False))
    print()

    print("Direction breakdown across all events:")
    print(events["direction"].value_counts())
    print()

    print("Duration distribution (seconds):")
    print(events["duration_sec"].describe(percentiles=[0.5, 0.9, 0.99]))
    print()

    # Zoom on the single most extreme
    if not events.empty:
        top = events.iloc[0]
        print(f"Zooming on most extreme event: item {top['item_id']} "
              f"at {top['start_time']} ({top['rap_pct_change']:+.1f}% RAP move)")
        plot_event_zoom(sales, top)
        print(f"  wrote {FIG_DIR / 'fig4_event_zoom.png'}")


if __name__ == "__main__":
    main()