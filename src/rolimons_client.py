from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

ITEMDETAILS_URL = "https://www.rolimons.com/itemapi/itemdetails"
SALEACTIVITY_URL = "https://api.rolimons.com/market/v1/saleactivity"


class RolimonsError(Exception):
    """Raised when Rolimons returns an unexpected response."""


class RolimonsRateLimited(Exception):
    """Raised on HTTP 429."""


@dataclass(frozen=True)
class ItemDetail:
    item_id: int
    name: str
    acronym: str
    rap: int | None
    value: int | None
    default_value: int | None
    demand: int | None
    trend: int | None
    projected: bool | None
    hyped: bool | None
    rare: bool | None

    @classmethod
    def from_raw(cls, item_id_str: str, fields: list[Any]) -> "ItemDetail | None":
        """Parse one row from the itemdetails response.

        Rolimons uses -1 as 'no data' for numeric fields. We convert to None.
        The -1/1 booleans (projected/hyped/rare) become False/True/None.
        """
        try:
            item_id = int(item_id_str)
        except (TypeError, ValueError):
            return None

        def _int_or_none(v: Any) -> int | None:
            if v is None or v == -1:
                return None
            try:
                return int(v)
            except (TypeError, ValueError):
                return None

        def _bool_from_flag(v: Any) -> bool | None:
            # Rolimons uses -1 for "not set", 1 for true. Treat anything else as None.
            if v == 1:
                return True
            if v == -1:
                return False
            return None

        # Defensive: response must have at least name; trailing fields may be absent.
        if not fields or not isinstance(fields, list):
            return None

        # Pad fields to length 10 with None to avoid IndexError.
        padded = list(fields) + [None] * (10 - len(fields))

        return cls(
            item_id=item_id,
            name=padded[0] or "",
            acronym=padded[1] or "",
            rap=_int_or_none(padded[2]),
            value=_int_or_none(padded[3]),
            default_value=_int_or_none(padded[4]),
            demand=_int_or_none(padded[5]) if padded[5] != -1 else None,
            trend=_int_or_none(padded[6]) if padded[6] != -1 else None,
            projected=_bool_from_flag(padded[7]),
            hyped=_bool_from_flag(padded[8]),
            rare=_bool_from_flag(padded[9]),
        )


@dataclass(frozen=True)
class SaleActivity:
    sold_at: datetime
    item_id: int
    old_rap: int
    new_rap: int
    raw: list[Any]

    @property
    def rap_change(self) -> int:
        return self.new_rap - self.old_rap

    @property
    def est_sale_price(self) -> float:
        return 10.0 * (self.new_rap - self.old_rap) + self.old_rap

    @classmethod
    def from_raw(cls, entry: list[Any]) -> "SaleActivity | None":
        """Parse one sale entry. Expected shape: [timestamp, item_id, old_rap, new_rap].

        Timestamp is a Unix epoch (seconds).
        """
        if not isinstance(entry, list) or len(entry) < 4:
            return None
        try:
            ts = datetime.fromtimestamp(int(entry[0]), tz=timezone.utc)
            item_id = int(entry[1])
            old_rap = int(entry[2])
            new_rap = int(entry[3])
        except (TypeError, ValueError, OSError):
            return None

        return cls(
            sold_at=ts,
            item_id=item_id,
            old_rap=old_rap,
            new_rap=new_rap,
            raw=list(entry),
        )


class RolimonsClient:
    def __init__(self, user_agent: str, timeout: int = 30):
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent,
                "Referer": "https://www.rolimons.com/",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        self.timeout = timeout

    @retry(
        retry=retry_if_exception_type((requests.RequestException, RolimonsRateLimited)),
        wait=wait_exponential(multiplier=2, min=5, max=120),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _get(self, url: str) -> dict[str, Any]:
        logger.debug("GET %s", url)
        resp = self.session.get(url, timeout=self.timeout)
        if resp.status_code == 429:
            logger.warning("Rate limited by Rolimons (429). Backing off.")
            raise RolimonsRateLimited(f"429 on {url}")
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError as e:
            raise RolimonsError(f"Non-JSON response from {url}: {e}") from e

    def fetch_item_details(self) -> list[ItemDetail]:
        """Fetch the full item table. Returns one ItemDetail per item."""
        data = self._get(ITEMDETAILS_URL)
        if not data.get("success"):
            raise RolimonsError(f"itemdetails returned success=false: {data}")

        items_raw = data.get("items")
        if not isinstance(items_raw, dict):
            raise RolimonsError(f"itemdetails missing 'items' dict: {data.keys()}")

        results: list[ItemDetail] = []
        for item_id_str, fields in items_raw.items():
            parsed = ItemDetail.from_raw(item_id_str, fields)
            if parsed is not None:
                results.append(parsed)

        logger.info(
            "itemdetails: parsed %d items (reported %s)",
            len(results),
            data.get("item_count"),
        )
        return results

    def fetch_sale_activity(self) -> list[SaleActivity]:
        """Fetch recent sales."""
        data = self._get(SALEACTIVITY_URL)
        # The saleactivity response shape is less documented; look for a list under
        # common keys.
        activities_raw = (
            data.get("activities")
            or data.get("sales")
            or data.get("activity")
            or (data if isinstance(data, list) else None)
        )
        if not isinstance(activities_raw, list):
            logger.warning(
                "saleactivity response had unexpected shape. Keys: %s",
                list(data.keys()) if isinstance(data, dict) else type(data),
            )
            return []

        results: list[SaleActivity] = []
        for entry in activities_raw:
            parsed = SaleActivity.from_raw(entry)
            if parsed is not None:
                results.append(parsed)

        logger.info("saleactivity: parsed %d sales", len(results))
        return results
