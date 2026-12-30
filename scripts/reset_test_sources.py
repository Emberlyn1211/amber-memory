#!/usr/bin/env python3
"""Reset selected sources to unprocessed on an explicit DB."""

import argparse
import json
import sqlite3

from db_workflow import guard_mutating_db, initialize_amber_schema, print_db_summary, resolve_db_path

DEFAULT_TEST_SOURCES = [
    "src_wx_044f1ed3e51c1514",
    "src_wx_fe2611cc58fc13f6",
    "src_wx_2e4514ec6e159b0d",
    "src_wx_9d59859716ee30d9",
    "src_wx_c1986f4e1eed4b5e",
    "src_wx_cc5e5013e4d4436f",
    "src_wx_ff5c175a8720011f",
    "src_wx_8a280ac2e9bc31de",
    "src_wx_c39efba1d5560096",
    "src_wx_24e96ae2ead6c305",
    "src_wx_e403324ebeb1f774",
    "src_wx_613b1442ca8aa689",
    "src_wx_e432f6dcf449007d",
    "src_wx_f8d8f2efe5e6dbce",
    "src_wx_e9e68d70681d74d1",
    "src_wx_e54b5f9a8ab28954",
    "src_wx_56c156567c320714",
    "src_wx_262099fc04091380",
    "src_wx_faf368d0b3e9014c",
    "src_wx_13936be6f136d30f",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reset selected sources to unprocessed for test reruns.")
    parser.add_argument("--db", required=True, help="Target SQLite database path.")
    parser.add_argument(
        "--source-id",
        action="append",
        dest="source_ids",
        default=[],
        help="Specific source ID to reset. Repeat to pass multiple IDs.",
    )
    parser.add_argument(
        "--use-default-list",
        action="store_true",
        help="Reset the built-in 20-source sample list.",
    )
    parser.add_argument(
        "--allow-prod-db",
        action="store_true",
        help="Allow writes to ~/.amber/memory.db.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompts.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which IDs would be reset without modifying the DB.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source_ids = list(dict.fromkeys((DEFAULT_TEST_SOURCES if args.use_default_list else []) + args.source_ids))
    if not source_ids:
        raise SystemExit("No sources selected. Pass --source-id or --use-default-list.")

    db_path = resolve_db_path(args.db)
    print_db_summary(db_path, "Before reset_test_sources")

    if args.dry_run:
        print(
            json.dumps(
                {
                    "db": str(db_path),
                    "selected_source_count": len(source_ids),
                    "sample_source_ids": source_ids[:20],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    guard_mutating_db(
        db_path,
        allow_prod=args.allow_prod_db,
        yes=args.yes,
        action="reset_test_sources.py",
        destructive=True,
    )
    initialize_amber_schema(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        placeholders = ",".join("?" for _ in source_ids)
        cur = conn.execute(
            f"UPDATE sources SET processed = 0, process_result = '[]' WHERE id IN ({placeholders})",
            tuple(source_ids),
        )
        conn.commit()
        print(
            json.dumps(
                {
                    "db": str(db_path),
                    "selected_source_count": len(source_ids),
                    "reset_rowcount": cur.rowcount,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        conn.close()

    print_db_summary(db_path, "After reset_test_sources")


if __name__ == "__main__":
    main()
