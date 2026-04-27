from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load .env from project root (two levels up from src/)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _require(key: str) -> str:
    value = os.getenv(key)
    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {key}. "
            f"Copy .env.example to .env and fill in the values."
        )
    return value


def _int(key: str, default: int) -> int:
    value = os.getenv(key)
    return int(value) if value else default


@dataclass(frozen=True)
class Config:
    supabase_url: str
    supabase_key: str
    rolimons_user_agent: str
    itemdetails_interval: int
    saleactivity_interval: int
    log_level: str
    log_file: str
    project_root: Path


def load_config() -> Config:
    return Config(
        supabase_url=_require("SUPABASE_URL"),
        supabase_key=_require("SUPABASE_KEY"),
        rolimons_user_agent=os.getenv(
            "ROLIMONS_USER_AGENT",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        ),
        itemdetails_interval=_int("ITEMDETAILS_INTERVAL_SECONDS", 3600),
        saleactivity_interval=_int("SALEACTIVITY_INTERVAL_SECONDS", 60),
        log_level=os.getenv("LOG_LEVEL", "INFO"),
        log_file=os.getenv("LOG_FILE", "logs/scraper.log"),
        project_root=PROJECT_ROOT,
    )
