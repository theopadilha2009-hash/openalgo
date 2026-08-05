#!/usr/bin/env python3
"""Create or verify the isolated paper copy-trading schema."""

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from sqlalchemy import inspect

from database.copy_trading_db import Base, engine, init_db


def migrate() -> None:
    """Run the additive, idempotent schema initialization."""
    init_db()
    expected = set(Base.metadata.tables)
    actual = set(inspect(engine).get_table_names())
    missing = expected - actual
    if missing:
        raise RuntimeError(f"copy-trading migration did not create: {', '.join(sorted(missing))}")
    print(f"[OK] Copy-trading schema ready ({len(expected)} tables)")


if __name__ == "__main__":
    migrate()
