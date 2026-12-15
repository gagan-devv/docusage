#!/usr/bin/env python3
"""CLI script to migrate locally stored fallback contracts (data/contracts/) to Cloudflare R2."""

import argparse
import json
import logging
import os
import sys

sys.path.append(os.path.abspath("backend"))

from src.backend.app.services.storage import migrate_local_contracts_to_r2  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("docusage.migrate_r2")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate locally stored contract files (data/contracts/) to Cloudflare R2."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List eligible local contracts without uploading to R2 or modifying the database.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum number of contracts to process in this run (default: 100).",
    )
    args = parser.parse_args()

    summary = migrate_local_contracts_to_r2(dry_run=args.dry_run, limit=args.limit)
    output = {
        "r2_healthy": summary.r2_healthy,
        "dry_run": args.dry_run,
        "scanned": summary.scanned,
        "migrated": summary.migrated,
        "skipped": summary.skipped,
        "failed": summary.failed,
        "details": summary.details,
    }
    print(json.dumps(output, indent=2))

    if not summary.r2_healthy:
        logger.error("Cloudflare R2 is not configured or unreachable; migration aborted.")
        return 1
    if summary.failed > 0:
        logger.warning("Migration completed with %d failure(s).", summary.failed)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
