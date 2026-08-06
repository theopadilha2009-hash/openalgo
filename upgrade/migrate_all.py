#!/usr/bin/env python3
"""
OpenAlgo Master Migration Script

This script runs ALL migrations in the correct order.
Each migration is idempotent - it skips if already applied.

Usage:
    cd upgrade
    uv run migrate_all.py

    # Or from project root:
    uv run upgrade/migrate_all.py

Works for:
- Fresh installations (runs all migrations)
- Existing users on any version (skips already applied migrations)
"""

import os
import subprocess
import sys
import time

# Set UTF-8 encoding for output to handle Unicode characters on Windows
if sys.platform == "win32":
    import io

    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# Get the upgrade directory path
UPGRADE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(UPGRADE_DIR)

# Migration scripts in order of execution
# Each migration is idempotent - safe to run multiple times
#
# DO NOT add destructive migrations here.
# In particular, upgrade/rotate_pepper.py is intentionally absent from this
# list. It rotates API_KEY_PEPPER and re-encrypts every PEPPER-derived
# ciphertext, which invalidates Argon2 password hashes and forces a one-time
# password reset for every user. That is operator-controlled work, not
# something to run unattended on every update. Operators run it explicitly:
#   cd upgrade && uv run rotate_pepper.py
MIGRATIONS = [
    # Legacy migrations (for users upgrading from older versions)
    ("add_feed_token.py", "Feed Token Support"),
    ("add_user_id.py", "User ID Column"),
    # Core feature migrations
    ("migrate_telegram_bot.py", "Telegram Bot Integration"),
    ("migrate_smtp_simple.py", "SMTP Configuration"),
    ("migrate_security_columns.py", "Security Columns"),
    ("migrate_sandbox.py", "Sandbox Mode"),
    ("migrate_order_mode.py", "Order Mode & Action Center"),
    ("migrate_copy_trading.py", "Paper-only Copy Trading"),
    ("migrate_sandbox_pnl.py", "Sandbox Day-wise PnL Tracking"),
    ("migrate_sandbox_trigger_pending.py", "Sandbox Trigger-Pending Order Status"),
    ("migrate_gtt.py", "GTT Order Support"),
    # Performance migrations
    ("migrate_indexes.py", "Database Performance Indexes"),
    # Feature migrations
    ("migrate_historify.py", "Historify DuckDB Setup"),
    ("migrate_historify_scheduler.py", "Historify Scheduler Tables"),
    ("migrate_flow.py", "Flow Workflow Automation"),
    ("migrate_health_process_details.py", "Health Metrics Process Details"),
    ("migrate_master_contract_stats.py", "Master Contract Smart Download"),
    ("migrate_contract_value.py", "Contract Value Column for Crypto"),
    ("migrate_market_holidays.py", "2026 Market Holiday Calendar Update"),
    ("migrate_leverage.py", "Leverage Configuration for Crypto"),
    ("migrate_samco_auth.py", "Samco 2FA Authentication"),
    ("migrate_zerodha_new_exchanges.py", "Zerodha NCO/GLOBAL_INDEX & GIFTNIFTY Cleanup"),
    ("add_totp_purpose_flags.py", "Per-Purpose 2FA Flags (login/MCP/reset)"),
    ("migrate_gtt_sandbox.py", "Sandbox GTT Support & CAS F&O Close (15:40)"),
]


def bootstrap_core_schema():
    """Create current core tables before legacy migrations inspect them.

    Existing installations are unaffected because both initializers use
    ``CREATE TABLE IF NOT EXISTS``.  On a fresh volume this prevents legacy
    column migrations from failing merely because ``auth``, ``api_keys`` or
    the market-calendar tables do not exist yet.
    """
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)

    from database.auth_db import db_session as auth_session
    from database.auth_db import init_db as init_auth_db
    from database.market_calendar_db import db_session as calendar_session
    from database.market_calendar_db import init_db as init_market_calendar_db

    try:
        init_auth_db()
        init_market_calendar_db()
    finally:
        auth_session.remove()
        calendar_session.remove()


def run_migration(script_name, description):
    """Run a single migration script"""
    script_path = os.path.join(UPGRADE_DIR, script_name)

    # Check if script exists
    if not os.path.exists(script_path):
        print(f"  [SKIP] {script_name} - Script not found")
        return True  # Not an error, might be removed in future

    print(f"\n{'=' * 60}")
    print(f"Running: {description}")
    print(f"Script: {script_name}")
    print("=" * 60)

    try:
        # Run the migration script
        result = subprocess.run(
            [sys.executable, script_path], cwd=PROJECT_ROOT, capture_output=False, text=True
        )

        if result.returncode == 0:
            print(f"[OK] {description} - Completed")
            return True
        else:
            print(f"[!] {description} - Completed with warnings")
            return True  # Continue even with warnings

    except Exception as e:
        print(f"[X] {description} - Error: {e}")
        return False


def main():
    """Run all migrations"""
    print()
    print("#" * 60)
    print("#" + " " * 58 + "#")
    print("#" + "       OpenAlgo Master Migration Script".center(58) + "#")
    print("#" + " " * 58 + "#")
    print("#" * 60)
    print()
    print("This script will run all migrations in order.")
    print("Already applied migrations will be automatically skipped.")
    print()

    start_time = time.time()
    success_count = 0
    fail_count = 0

    try:
        bootstrap_core_schema()
        print("[OK] Core schema ready for fresh-install migrations")
    except Exception as exc:
        # Continue so an isolated optional migration cannot prevent recovery
        # of an existing installation, but make the bootstrap failure count.
        print(f"[X] Core schema bootstrap failed: {exc}")
        fail_count += 1

    for script_name, description in MIGRATIONS:
        if run_migration(script_name, description):
            success_count += 1
        else:
            fail_count += 1

    elapsed = time.time() - start_time

    # Summary
    print()
    print("#" * 60)
    print("#" + " " * 58 + "#")
    print("#" + "              Migration Summary".center(58) + "#")
    print("#" + " " * 58 + "#")
    print("#" * 60)
    print()
    print(f"  Total migrations: {len(MIGRATIONS)}")
    print(f"  Successful: {success_count}")
    print(f"  Failed: {fail_count}")
    print(f"  Time elapsed: {elapsed:.1f} seconds")
    print()

    if fail_count == 0:
        print("[OK] All migrations completed successfully!")
        print()
        print("Next steps:")
        print("  cd ..")
        print("  uv run app.py")
        print()
        return 0
    else:
        print("[!] Some migrations had issues. Check the output above.")
        print()
        return 1


if __name__ == "__main__":
    sys.exit(main())
