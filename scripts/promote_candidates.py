#!/usr/bin/env python3
"""Promote pending candidate memories into canonical contexts on an explicit DB."""

import argparse
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import List

workspace = Path.home() / ".openclaw" / "workspace"
sys.path.insert(0, str(workspace))

from amber_memory.storage.candidate_store import CandidateStore
from amber_memory.storage.sqlite_store import SQLiteStore
from amber_memory.session.compressor import ExtractionStats, SessionCompressor
from amber_memory.session.memory_extractor import CandidateMemory

from db_workflow import (
    guard_mutating_db,
    initialize_amber_schema,
    print_db_summary,
    resolve_db_path,
    table_exists,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Promote pending candidate memories to canonical contexts.")
    parser.add_argument("--db", required=True, help="Target SQLite database path.")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--min-confidence", type=float, default=0.0)
    parser.add_argument(
        "--source-session",
        action="append",
        dest="source_sessions",
        default=[],
        help="Only promote candidates from the given source_session. Repeat to pass multiple values.",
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
        help="Show how many candidates match the promotion filter without modifying the DB.",
    )
    return parser.parse_args()


def row_to_candidate(row: dict) -> CandidateMemory:
    return CandidateMemory(
        category=row.get("memory_type", "thought"),
        abstract=row.get("abstract", ""),
        overview=row.get("overview", ""),
        content=row.get("content", ""),
        source_session=row.get("source_session", ""),
        language=row.get("language", "zh-CN"),
        source_id=row.get("source_id", ""),
        source_type=row.get("source_type", ""),
        source_span=row.get("source_span", ""),
        speaker_id=row.get("speaker_id", ""),
        speaker_name=row.get("speaker_name", ""),
        subject_guess=row.get("subject_guess", ""),
        evidence_quote=row.get("evidence_quote", ""),
        confidence=float(row.get("confidence", 0.5) or 0.5),
        extraction_reason=row.get("extraction_reason", ""),
        conflicts_with=json.loads(row.get("conflicts_with", "[]") or "[]"),
        meta=json.loads(row.get("meta", "{}") or "{}"),
    )


def load_pending_rows(conn: sqlite3.Connection, limit: int, min_confidence: float, source_sessions: List[str]) -> List[dict]:
    if not table_exists(conn, "candidate_memories"):
        return []

    query = [
        "SELECT *",
        "FROM candidate_memories",
        "WHERE status = 'pending'",
        "AND confidence >= ?",
    ]
    params: List[object] = [min_confidence]

    if source_sessions:
        placeholders = ",".join("?" for _ in source_sessions)
        query.append(f"AND source_session IN ({placeholders})")
        params.extend(source_sessions)

    query.append("ORDER BY created_at LIMIT ?")
    params.append(limit)

    rows = conn.execute(" ".join(query), tuple(params)).fetchall()
    return [dict(row) for row in rows]


def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db)

    print_db_summary(db_path, "Before promote_candidates")

    if args.dry_run:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            rows = load_pending_rows(conn, args.limit, args.min_confidence, args.source_sessions)
            print(
                json.dumps(
                    {
                        "db": str(db_path),
                        "matching_pending": len(rows),
                        "min_confidence": args.min_confidence,
                        "source_sessions": args.source_sessions,
                        "sample_candidate_ids": [row["id"] for row in rows[:10]],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            conn.close()
        return

    initialize_amber_schema(db_path)
    store = SQLiteStore(str(db_path))
    try:
        rows = load_pending_rows(store.conn, args.limit, args.min_confidence, args.source_sessions)

        guard_mutating_db(
            db_path,
            allow_prod=args.allow_prod_db,
            yes=args.yes,
            action="promote_candidates.py",
            destructive=False,
        )

        candidate_store = CandidateStore(store.conn)
        compressor = SessionCompressor(store=store, llm_fn=None, embedder=None, write_to_candidates=False)
        stats = ExtractionStats()
        promoted = 0

        async def run() -> None:
            nonlocal promoted
            for row in rows:
                candidate = row_to_candidate(row)
                ctx = await compressor._process_candidate(candidate, candidate.source_session, stats)
                if ctx:
                    candidate_store.update_status(row["id"], "accepted", accepted_context_id=ctx.id)
                    promoted += 1
                else:
                    candidate_store.update_status(row["id"], "merged")

        asyncio.run(run())

        print(
            json.dumps(
                {
                    "pending_selected": len(rows),
                    "promoted": promoted,
                    "stats": {
                        "created": stats.created,
                        "merged": stats.merged,
                        "deleted": stats.deleted,
                        "skipped": stats.skipped,
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        print_db_summary(db_path, "After promote_candidates")
    finally:
        store.conn.close()


if __name__ == "__main__":
    main()
