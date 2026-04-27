from __future__ import annotations

import logging
from datetime import datetime, timezone

from config import Config
from database import Database
from rolimons_client import RolimonsClient

logger = logging.getLogger(__name__)


def run_once(config: Config) -> dict:
    """Run one saleactivity poll. Returns a summary dict."""
    db = Database(config.supabase_url, config.supabase_key)
    client = RolimonsClient(user_agent=config.rolimons_user_agent)

    run_id = db.start_run("saleactivity")

    try:
        sales = client.fetch_sale_activity()
        n_recorded = db.insert_sales(sales)

        db.finish_run(
            run_id=run_id,
            success=True,
            sales_recorded=n_recorded,
            items_seen=len(sales),
        )

        return {
            "success": True,
            "sales_seen": len(sales),
            "sales_recorded": n_recorded,
        }

    except Exception as e:
        logger.exception("saleactivity run failed")
        db.finish_run(run_id=run_id, success=False, error_message=str(e))
        raise
