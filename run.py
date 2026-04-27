"""Top-level entrypoint.

Usage:
    python run.py itemdetails
    python run.py saleactivity
    python run.py loop

This script adds src/ to sys.path so the flat imports inside src/ work
regardless of where the script is invoked from.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Put src/ on the path so `from config import ...` etc. work.
SRC_DIR = Path(__file__).resolve().parent / "src"
sys.path.insert(0, str(SRC_DIR))

from main import main  # noqa: E402

if __name__ == "__main__":
    main()
