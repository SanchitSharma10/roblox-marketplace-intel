from __future__ import annotations

import argparse
import logging
import sys
import time

from config import load_config
from logging_setup import setup_logging
import scrape_itemdetails
import scrape_saleactivity

logger = logging.getLogger(__name__)


def run_itemdetails() -> None:
    config = load_config()
    result = scrape_itemdetails.run_once(config)
    logger.info("itemdetails result: %s", result)


def run_saleactivity() -> None:
    config = load_config()
    result = scrape_saleactivity.run_once(config)
    logger.info("saleactivity result: %s", result)


def run_loop() -> None:
    """Run both scrapers in a loop. Itemdetails on a slower schedule.

    For production, prefer scheduled execution (cron / Task Scheduler) over this
    loop — it's easier to monitor and recover from failures.
    """
    config = load_config()
    last_itemdetails_at = 0.0

    while True:
        now = time.monotonic()

        # Itemdetails runs on its own slow cadence.
        if now - last_itemdetails_at >= config.itemdetails_interval:
            try:
                result = scrape_itemdetails.run_once(config)
                logger.info("itemdetails result: %s", result)
            except Exception:
                logger.exception("itemdetails cycle failed; continuing loop")
            last_itemdetails_at = time.monotonic()

        # Saleactivity runs on every tick.
        try:
            result = scrape_saleactivity.run_once(config)
            logger.info("saleactivity result: %s", result)
        except Exception:
            logger.exception("saleactivity cycle failed; continuing loop")

        time.sleep(config.saleactivity_interval)


def main() -> None:
    config = load_config()
    setup_logging(level=config.log_level, log_file=config.log_file, project_root=config.project_root)

    parser = argparse.ArgumentParser(description="Roblox marketplace intel scraper")
    parser.add_argument(
        "command",
        choices=["itemdetails", "saleactivity", "loop"],
        help="Which scraper to run (or 'loop' for both in a continuous loop)",
    )
    args = parser.parse_args()

    if args.command == "itemdetails":
        run_itemdetails()
    elif args.command == "saleactivity":
        run_saleactivity()
    elif args.command == "loop":
        try:
            run_loop()
        except KeyboardInterrupt:
            logger.info("Loop stopped by user (KeyboardInterrupt)")
            sys.exit(0)


if __name__ == "__main__":
    main()
