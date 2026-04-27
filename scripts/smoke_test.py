"""Smoke test: verify API + Supabase connection work, without polluting data.

Run this after setting up .env and running 001_schema.sql:

    python scripts/smoke_test.py

It will:
  1. Fetch itemdetails from Rolimons (read-only).
  2. Fetch saleactivity from Rolimons (read-only).
  3. Connect to Supabase and read schema info (read-only).
  4. Print a summary. Nothing is written to the database.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Allow running from project root: `python scripts/smoke_test.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from config import load_config  # noqa: E402
from logging_setup import setup_logging  # noqa: E402
from rolimons_client import RolimonsClient  # noqa: E402
from supabase import create_client  # noqa: E402


def main() -> int:
    config = load_config()
    setup_logging(level=config.log_level, project_root=config.project_root)

    print("=" * 70)
    print("ROLIMONS MARKETPLACE INTEL — SMOKE TEST")
    print("=" * 70)

    # 1. Rolimons itemdetails
    print("\n[1/3] Testing Rolimons /itemdetails...")
    client = RolimonsClient(user_agent=config.rolimons_user_agent)
    try:
        items = client.fetch_item_details()
        print(f"  OK: parsed {len(items)} items")
        if items:
            sample = items[0]
            print(f"  Sample: item_id={sample.item_id} name={sample.name!r} "
                  f"rap={sample.rap} value={sample.value} demand={sample.demand}")
    except Exception as e:
        print(f"  FAIL: {e}")
        return 1

    # 2. Rolimons saleactivity
    print("\n[2/3] Testing Rolimons /saleactivity...")
    try:
        sales = client.fetch_sale_activity()
        print(f"  OK: parsed {len(sales)} sales")
        if sales:
            s = sales[0]
            print(f"  Sample: item_id={s.item_id} sold_at={s.sold_at} "
                  f"old_rap={s.old_rap} new_rap={s.new_rap} "
                  f"est_price={s.est_sale_price:.0f}")
    except Exception as e:
        print(f"  WARN: {e}")
        print("  (saleactivity may require auth or the endpoint shape may have changed;")
        print("   itemdetails is the primary source and working is what matters.)")

    # 3. Supabase
    print("\n[3/3] Testing Supabase connection...")
    try:
        supabase = create_client(config.supabase_url, config.supabase_key)
        # Verify the schema exists by querying a table we expect.
        resp = supabase.table("items").select("item_id").limit(1).execute()
        print(f"  OK: connected. items table reachable (rows seen: {len(resp.data)})")

        # Also check all expected tables exist.
        expected_tables = ["items", "item_snapshots", "price_events", "sales", "scrape_runs"]
        for tbl in expected_tables:
            try:
                supabase.table(tbl).select("*", count="exact").limit(0).execute()
                print(f"    - {tbl}: OK")
            except Exception as e:
                print(f"    - {tbl}: MISSING ({e})")
                return 1
    except Exception as e:
        print(f"  FAIL: {e}")
        return 1

    print("\n" + "=" * 70)
    print("SMOKE TEST PASSED — safe to run scrapers")
    print("=" * 70)
    print("\nNext: python -m src.main itemdetails")
    return 0


if __name__ == "__main__":
    sys.exit(main())
