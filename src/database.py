from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Iterable

from supabase import Client, create_client

from rolimons_client import ItemDetail, SaleActivity

logger = logging.getLogger(__name__)

BATCH_SIZE = 1000


class Database:
    def __init__(self, url: str, key: str):
        self.client: Client = create_client(url, key)

    # ------------------------------------------------------------------
    # items (current state)
    # ------------------------------------------------------------------
    def get_current_state(self, item_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
        """Fetch current state for a set of item_ids.

        Used so we can compute deltas before writing price_events.
        Returns dict: item_id -> {field: value}. Missing items are simply absent.
        """
        ids = list(item_ids)
        if not ids:
            return {}

        state: dict[int, dict[str, Any]] = {}
        # Supabase IN filter handles a few thousand at a time; batch to be safe.
        for i in range(0, len(ids), BATCH_SIZE):
            chunk = ids[i : i + BATCH_SIZE]
            resp = (
                self.client.table("items")
                .select("item_id, rap, rolimons_value, default_value, demand, trend, projected, hyped, rare")
                .in_("item_id", chunk)
                .execute()
            )
            for row in resp.data or []:
                state[int(row["item_id"])] = row
        return state

    def upsert_items(self, items: list[ItemDetail], now: datetime) -> int:
        """Upsert items table. Returns number of rows written."""
        if not items:
            return 0

        now_iso = now.isoformat()
        rows = [
            {
                "item_id": it.item_id,
                "name": it.name,
                "acronym": it.acronym,
                "rap": it.rap,
                "rolimons_value": it.value,
                "default_value": it.default_value,
                "demand": it.demand,
                "trend": it.trend,
                "projected": it.projected,
                "hyped": it.hyped,
                "rare": it.rare,
                "last_seen_at": now_iso,
                "last_updated_at": now_iso,
            }
            for it in items
        ]

        total = 0
        for i in range(0, len(rows), BATCH_SIZE):
            chunk = rows[i : i + BATCH_SIZE]
            self.client.table("items").upsert(chunk, on_conflict="item_id").execute()
            total += len(chunk)
        logger.info("Upserted %d items", total)
        return total

    # ------------------------------------------------------------------
    # item_snapshots (append-only)
    # ------------------------------------------------------------------
    def insert_snapshots(self, items: list[ItemDetail], polled_at: datetime) -> int:
        if not items:
            return 0

        polled_iso = polled_at.isoformat()
        rows = [
            {
                "item_id": it.item_id,
                "polled_at": polled_iso,
                "rap": it.rap,
                "rolimons_value": it.value,
                "default_value": it.default_value,
                "demand": it.demand,
                "trend": it.trend,
                "projected": it.projected,
                "hyped": it.hyped,
                "rare": it.rare,
            }
            for it in items
        ]
        total = 0
        for i in range(0, len(rows), BATCH_SIZE):
            chunk = rows[i : i + BATCH_SIZE]
            self.client.table("item_snapshots").insert(chunk).execute()
            total += len(chunk)
        logger.info("Inserted %d snapshots", total)
        return total

    # ------------------------------------------------------------------
    # price_events (append-only, only for CHANGED fields)
    # ------------------------------------------------------------------
    def insert_price_events(
        self,
        items: list[ItemDetail],
        previous_state: dict[int, dict[str, Any]],
        recorded_at: datetime,
    ) -> int:
        """Compare new items against previous state; write one row per changed field.

        Tracks: rap, rolimons_value, default_value, demand, trend.
        (projected/hyped/rare changes could be added but are less interesting.)
        """
        if not items:
            return 0

        recorded_iso = recorded_at.isoformat()
        events: list[dict[str, Any]] = []

        tracked_fields: list[tuple[str, str]] = [
            # (column_on_ItemDetail, field_name_for_event)
            ("rap", "rap"),
            ("value", "rolimons_value"),
            ("default_value", "default_value"),
            ("demand", "demand"),
            ("trend", "trend"),
        ]

        for it in items:
            prev = previous_state.get(it.item_id)
            if prev is None:
                # No previous row → not a "change", skip (the first snapshot captures state)
                continue

            for attr, field_name in tracked_fields:
                new_val = getattr(it, attr)
                old_val = prev.get(field_name)

                if new_val == old_val:
                    continue
                if new_val is None and old_val is None:
                    continue

                delta_pct: float | None = None
                if old_val not in (None, 0) and new_val is not None:
                    try:
                        delta_pct = round(
                            (float(new_val) - float(old_val)) / float(old_val) * 100, 4
                        )
                    except (TypeError, ValueError, ZeroDivisionError):
                        delta_pct = None

                events.append(
                    {
                        "item_id": it.item_id,
                        "recorded_at": recorded_iso,
                        "field_name": field_name,
                        "old_value": old_val,
                        "new_value": new_val,
                        "delta_pct": delta_pct,
                        "data_source": "rolimons_itemdetails",
                    }
                )

        total = 0
        for i in range(0, len(events), BATCH_SIZE):
            chunk = events[i : i + BATCH_SIZE]
            self.client.table("price_events").insert(chunk).execute()
            total += len(chunk)
        logger.info("Inserted %d price events", total)
        return total

    # ------------------------------------------------------------------
    # sales (append-only, dedup on natural key)
    # ------------------------------------------------------------------
    def insert_sales(self, sales: list[SaleActivity]) -> int:
        if not sales:
            return 0

        rows = [
            {
                "item_id": s.item_id,
                "sold_at": s.sold_at.isoformat(),
                "old_rap": s.old_rap,
                "new_rap": s.new_rap,
                "raw_payload": s.raw,
            }
            for s in sales
        ]
        total = 0
        for i in range(0, len(rows), BATCH_SIZE):
            chunk = rows[i : i + BATCH_SIZE]
            # Upsert with on_conflict to silently skip duplicates.
            self.client.table("sales").upsert(
                chunk, on_conflict="item_id,sold_at,old_rap,new_rap"
            ).execute()
            total += len(chunk)
        logger.info("Upserted %d sales (duplicates silently skipped)", total)
        return total

    # ------------------------------------------------------------------
    # scrape_runs (observability)
    # ------------------------------------------------------------------
    def start_run(self, run_type: str) -> int:
        resp = (
            self.client.table("scrape_runs")
            .insert({"run_type": run_type, "started_at": datetime.now(timezone.utc).isoformat()})
            .execute()
        )
        return int(resp.data[0]["id"])

    def finish_run(
        self,
        run_id: int,
        success: bool,
        items_seen: int = 0,
        items_upserted: int = 0,
        events_recorded: int = 0,
        sales_recorded: int = 0,
        error_message: str | None = None,
    ) -> None:
        self.client.table("scrape_runs").update(
            {
                "finished_at": datetime.now(timezone.utc).isoformat(),
                "items_seen": items_seen,
                "items_upserted": items_upserted,
                "events_recorded": events_recorded,
                "sales_recorded": sales_recorded,
                "success": success,
                "error_message": error_message,
            }
        ).eq("id", run_id).execute()
