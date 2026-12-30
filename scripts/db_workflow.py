#!/usr/bin/env python3
"""Shared helpers for explicit Amber DB workflows."""

import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Union

WORKSPACE_ROOT = Path.home() / ".openclaw" / "workspace"
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

DEFAULT_PROD_DB = Path.home() / ".amber" / "memory.db"
DEFAULT_TEST_DB_DIR = Path.home() / ".amber" / "test_dbs"
DEFAULT_ROLLOUT_BACKUP_DIR = Path.home() / ".amber" / "rollout_backups"


def timestamp_slug() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def slugify_label(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in value.strip().lower())
    cleaned = cleaned.strip("-")
    return cleaned or "test"


def resolve_db_path(raw_path: Union[os.PathLike, str]) -> Path:
    return Path(raw_path).expanduser().resolve()


def is_prod_db(db_path: Path, prod_db: Optional[Path] = None) -> bool:
    return resolve_db_path(db_path) == resolve_db_path(prod_db or DEFAULT_PROD_DB)


def ensure_db_exists(db_path: Path) -> None:
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")


def confirm_or_exit(prompt: str, yes: bool) -> None:
    if yes:
        return
    if not sys.stdin.isatty():
        raise SystemExit(f"{prompt} Pass --yes to continue in non-interactive mode.")
    answer = input(f"{prompt} Type 'yes' to continue: ").strip().lower()
    if answer != "yes":
        raise SystemExit("Aborted.")


def guard_mutating_db(db_path: Path, *, allow_prod: bool, yes: bool, action: str, destructive: bool) -> None:
    db_path = resolve_db_path(db_path)
    if is_prod_db(db_path):
        if not allow_prod:
            raise SystemExit(
                f"{action} refuses to touch production DB {db_path}. Re-run with --allow-prod-db."
            )
        confirm_or_exit(
            f"{action} will write to PRODUCTION DB {db_path}.",
            yes=yes,
        )
    elif destructive:
        confirm_or_exit(f"{action} will modify {db_path}.", yes=yes)


def cleanup_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def clone_sqlite_database(source_db: Path, destination_db: Path, *, overwrite: bool = False) -> None:
    source_db = resolve_db_path(source_db)
    destination_db = resolve_db_path(destination_db)
    ensure_db_exists(source_db)

    destination_db.parent.mkdir(parents=True, exist_ok=True)
    if destination_db.exists():
        if not overwrite:
            raise SystemExit(f"Destination already exists: {destination_db}")
        destination_db.unlink()
    cleanup_sidecars(destination_db)

    src_conn = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True)
    dest_conn = sqlite3.connect(str(destination_db))
    try:
        src_conn.backup(dest_conn)
        dest_conn.commit()
    finally:
        dest_conn.close()
        src_conn.close()


def initialize_amber_schema(db_path: Path) -> None:
    from amber_memory.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(str(resolve_db_path(db_path)))
    store.conn.close()


def table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def count_rows(conn: sqlite3.Connection, table_name: str, where: str = "") -> Optional[int]:
    if not table_exists(conn, table_name):
        return None
    query = f"SELECT COUNT(*) FROM {table_name}"
    if where:
        query += f" WHERE {where}"
    row = conn.execute(query).fetchone()
    return int(row[0]) if row else 0


def collect_db_stats(db_path: Path) -> Dict[str, object]:
    db_path = resolve_db_path(db_path)
    ensure_db_exists(db_path)

    conn = sqlite3.connect(str(db_path))
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        stats: Dict[str, object] = {
            "db": str(db_path),
            "size_bytes": db_path.stat().st_size,
            "tables": tables,
            "contexts_total": count_rows(conn, "contexts"),
            "candidate_total": count_rows(conn, "candidate_memories"),
            "candidate_pending": count_rows(conn, "candidate_memories", "status = 'pending'"),
            "candidate_accepted": count_rows(conn, "candidate_memories", "status = 'accepted'"),
            "candidate_merged": count_rows(conn, "candidate_memories", "status = 'merged'"),
            "people_total": count_rows(conn, "people"),
            "sources_total": count_rows(conn, "sources"),
            "sources_processed": count_rows(conn, "sources", "processed = 1"),
            "sources_unprocessed": count_rows(conn, "sources", "processed = 0"),
        }
        return stats
    finally:
        conn.close()


def print_db_summary(db_path: Path, label: str) -> None:
    print(json.dumps({"label": label, "stats": collect_db_stats(db_path)}, ensure_ascii=False, indent=2))


def build_default_test_db_path(label: str) -> Path:
    return DEFAULT_TEST_DB_DIR / f"memory.{slugify_label(label)}-{timestamp_slug()}.db"


def build_rollout_backup_path(prod_db: Path) -> Path:
    prod_db = resolve_db_path(prod_db)
    return DEFAULT_ROLLOUT_BACKUP_DIR / f"{prod_db.name}.backup-before-rollout-{timestamp_slug()}"
