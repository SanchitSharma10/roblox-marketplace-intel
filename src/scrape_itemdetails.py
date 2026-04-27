from __future__ import annotations

import logging
from datetime import datetime, timezone

from config import Config
from database import Database
from rolimons_client import RolimonsClient

logger = logging.getLogger(__name__)


def run_once(config: Config) -> dict:
    """Run one full itemdetails cycle. Returns a summary dict."""
    db = Database(config.supabase_url, config.supabase_key)
    client = RolimonsClient(user_agent=config.rolimons_user_agent)

    run_id = db.start_run("itemdetails")
    now = datetime.now(timezone.utc)

    try:
        # 1. Fetch current state from the Rolimons API.
        items = client.fetch_item_details()
        if not items:
            raise RuntimeError("No items returned from Rolimons")

        # 2. Get previous state for ALL items we just fetched, so we can detect changes.
        previous_state = db.get_current_state([it.item_id for it in items])
        logger.info("Fetched previous state for %d items", len(previous_state))

        # 3. Append to item_snapshots BEFORE upserting items, so we always have
        # a "before" and "after" if state is changing during this cycle.
        # (Order matters less than consistency, but snapshot-first is safer.)
        n_snapshots = db.insert_snapshots(items, polled_at=now)

        # 4. Write price events based on deltas.
        n_events = db.insert_price_events(items, previous_state, recorded_at=now)

        # 5. Upsert current state.
        n_upserted = db.upsert_items(items, now=now)

        db.finish_run(
            run_id=run_id,
            success=True,
            items_seen=len(items),
            items_upserted=n_upserted,
            events_recorded=n_events,
        )

        return {
            "success": True,
            "items_seen": len(items),
            "snapshots_inserted": n_snapshots,
            "price_events": n_events,
            "items_upserted": n_upserted,
        }

    except Exception as e:
        logger.exception("itemdetails run failed")
        db.finish_run(run_id=run_id, success=False, error_message=str(e))
        raise
