#!/usr/bin/env python3
"""Create a schema-ready Amber test DB snapshot from another SQLite DB."""

import argparse
import json
from pathlib import Path

from db_workflow import (
    DEFAULT_PROD_DB,
    build_default_test_db_path,
    clone_sqlite_database,
    initialize_amber_schema,
    print_db_summary,
    resolve_db_path,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clone an Amber DB into a test DB and ensure candidate schema exists.")
    parser.add_argument(
        "--source-db",
        default=str(DEFAULT_PROD_DB),
        help="Source SQLite database path. Defaults to ~/.amber/memory.db.",
    )
    parser.add_argument(
        "--output-db",
        help="Destination test DB path. Defaults to ~/.amber/test_dbs/memory.<label>-<timestamp>.db.",
    )
    parser.add_argument("--label", default="candidate", help="Label used when auto-generating the test DB filename.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the destination if it already exists.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source_db = resolve_db_path(args.source_db)
    output_db = resolve_db_path(args.output_db) if args.output_db else build_default_test_db_path(args.label)

    clone_sqlite_database(source_db, output_db, overwrite=args.force)
    initialize_amber_schema(output_db)

    print_db_summary(source_db, "Source DB")
    print_db_summary(output_db, "Created test DB")
    print(
        json.dumps(
            {
                "next_steps": [
                    f"python scripts/process_reextract.py --db {output_db} --source-id <SOURCE_ID> --reset-sources --clear-candidates --yes",
                    f"python scripts/promote_candidates.py --db {output_db} --limit 100 --yes",
                    f"python scripts/rollout_test_db.py --test-db {output_db} --allow-prod-db --yes",
                ]
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
