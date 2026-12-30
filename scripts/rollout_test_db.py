#!/usr/bin/env python3
"""Roll a tested Amber SQLite DB onto production with an automatic backup."""

import argparse
import json
from typing import Dict, List, Tuple

from db_workflow import (
    DEFAULT_PROD_DB,
    build_rollout_backup_path,
    clone_sqlite_database,
    collect_db_stats,
    guard_mutating_db,
    initialize_amber_schema,
    print_db_summary,
    resolve_db_path,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Back up production DB and replace it with a tested DB snapshot.")
    parser.add_argument("--test-db", required=True, help="Validated test DB to roll out.")
    parser.add_argument(
        "--prod-db",
        default=str(DEFAULT_PROD_DB),
        help="Production DB to overwrite. Defaults to ~/.amber/memory.db.",
    )
    parser.add_argument(
        "--backup-path",
        help="Optional explicit backup path. Defaults to ~/.amber/rollout_backups/<name>.backup-before-rollout-<timestamp>.",
    )
    parser.add_argument(
        "--allow-prod-db",
        action="store_true",
        help="Allow overwriting the production DB.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompts.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow rollout even if the test DB looks incomplete.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show rollout checks without modifying any DB files.",
    )
    return parser.parse_args()


def build_checks(test_stats: Dict[str, object], prod_stats: Dict[str, object]) -> Tuple[List[str], List[str]]:
    warnings: List[str] = []
    blockers: List[str] = []

    if test_stats["sources_total"] is not None and prod_stats["sources_total"] is not None:
        if test_stats["sources_total"] < prod_stats["sources_total"]:
            blockers.append(
                f"test DB has fewer sources ({test_stats['sources_total']}) than production ({prod_stats['sources_total']})"
            )

    if prod_stats["contexts_total"] and not test_stats["contexts_total"]:
        blockers.append("test DB has zero canonical contexts while production is non-empty")

    if (test_stats.get("candidate_pending") or 0) > 0:
        blockers.append(f"test DB still has {test_stats['candidate_pending']} pending candidates")

    if (
        test_stats["contexts_total"] is not None
        and prod_stats["contexts_total"] is not None
        and test_stats["contexts_total"] < prod_stats["contexts_total"]
    ):
        warnings.append(
            f"canonical contexts drop from {prod_stats['contexts_total']} to {test_stats['contexts_total']}"
        )

    return warnings, blockers


def main() -> None:
    args = parse_args()
    test_db = resolve_db_path(args.test_db)
    prod_db = resolve_db_path(args.prod_db)
    if test_db == prod_db:
        raise SystemExit("--test-db must not be the same file as --prod-db.")

    test_stats = collect_db_stats(test_db)
    prod_stats = collect_db_stats(prod_db)
    warnings, blockers = build_checks(test_stats, prod_stats)

    print_db_summary(prod_db, "Current production DB")
    print_db_summary(test_db, "Candidate rollout DB")
    print(
        json.dumps(
            {
                "warnings": warnings,
                "blockers": blockers,
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if blockers and not args.force:
        raise SystemExit("Rollout blocked. Re-run with --force only if you have manually reviewed the DB.")

    if args.dry_run:
        return

    guard_mutating_db(
        prod_db,
        allow_prod=args.allow_prod_db,
        yes=args.yes,
        action="rollout_test_db.py",
        destructive=True,
    )

    backup_path = resolve_db_path(args.backup_path) if args.backup_path else build_rollout_backup_path(prod_db)
    clone_sqlite_database(prod_db, backup_path, overwrite=False)
    clone_sqlite_database(test_db, prod_db, overwrite=True)
    initialize_amber_schema(prod_db)

    print(
        json.dumps(
            {
                "backup_path": str(backup_path),
                "rolled_out_from": str(test_db),
                "rolled_out_to": str(prod_db),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    print_db_summary(prod_db, "Production DB after rollout")


if __name__ == "__main__":
    main()
