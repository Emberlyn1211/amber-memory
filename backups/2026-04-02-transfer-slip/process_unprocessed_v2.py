#!/usr/bin/env python3
"""Process existing unprocessed sources into candidate_memories on an explicit DB."""

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import List, Sequence, Tuple

workspace_dir = Path.home() / ".openclaw" / "workspace"
sys.path.insert(0, str(workspace_dir))

from amber_memory.client import AmberMemory

from db_workflow import (
    guard_mutating_db,
    initialize_amber_schema,
    print_db_summary,
    resolve_db_path,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 100

ARK_API_KEY = os.getenv("ARK_API_KEY", "2cad7b32-7bcc-4b36-a545-82bf75eadd8f")
ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
ARK_MODEL = os.getenv("ARK_CHAT_MODEL", "doubao-seed-1-8-251228")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Process unprocessed sources into candidate_memories.")
    parser.add_argument("--db", required=True, help="Target SQLite database path.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--limit", type=int, default=0, help="Process only the first N matching sources.")
    parser.add_argument(
        "--source-id",
        action="append",
        dest="source_ids",
        default=[],
        help="Specific unprocessed source ID to include. Repeat to pass multiple IDs.",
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
        help="Show matching source counts without modifying the DB.",
    )
    return parser.parse_args()


async def call_doubao_llm(prompt: str) -> str:
    import aiohttp

    url = f"{ARK_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {ARK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": ARK_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=payload) as resp:
            if resp.status != 200:
                text = await resp.text()
                raise RuntimeError(f"ARK API error {resp.status}: {text}")
            data = await resp.json()
            return data["choices"][0]["message"]["content"]


def format_source_as_messages(source_type: str, content: str, metadata: str):
    try:
        meta = json.loads(metadata) if metadata else {}
    except json.JSONDecodeError:
        meta = {}

    if source_type == "chat":
        sender = meta.get("sender", "unknown")
        return [{"role": "user", "content": f"[{sender}]: {content}"}]
    return [{"role": "user", "content": content}]


def count_pending_candidates(conn: sqlite3.Connection, source_session: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM candidate_memories WHERE source_session = ? AND status = 'pending'",
        (source_session,),
    ).fetchone()
    return int(row[0]) if row else 0


def build_unprocessed_query(source_ids: Sequence[str], limit: int) -> Tuple[str, List[str]]:
    query = [
        "SELECT id, type, raw_content, metadata, created_at",
        "FROM sources",
        "WHERE processed = 0",
    ]
    params: List[str] = []

    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        query.append(f"AND id IN ({placeholders})")
        params.extend(source_ids)

    query.append("ORDER BY created_at ASC")

    if limit > 0:
        query.append("LIMIT ?")
        params.append(str(limit))

    return " ".join(query), params


async def process_batch(memory: AmberMemory, sources: list) -> Tuple[int, int]:
    processed_count = 0
    staged_count = 0

    for source_id, source_type, content, metadata, _created_at in sources:
        source_session = f"source_{source_id}"

        try:
            messages = format_source_as_messages(source_type, content, metadata)
            before_count = count_pending_candidates(memory.store.conn, source_session)

            await memory.compress_session(
                messages=messages,
                user="frankie",
                session_id=source_session,
                summary="",
            )

            after_count = count_pending_candidates(memory.store.conn, source_session)
            staged_count += max(after_count - before_count, 0)

            memory.store.mark_source_processed(source_id, [])
            processed_count += 1

            if processed_count % 10 == 0:
                logger.info("Processed %s sources, staged %s new candidates", processed_count, staged_count)
        except Exception as exc:
            logger.error("Error processing source %s: %s", source_id, exc)
            memory.store.mark_source_processed(source_id, [])

    return processed_count, staged_count


async def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db)

    if not args.dry_run:
        initialize_amber_schema(db_path)
        guard_mutating_db(
            db_path,
            allow_prod=args.allow_prod_db,
            yes=args.yes,
            action="process_unprocessed_v2.py",
            destructive=False,
        )

    print_db_summary(db_path, "Before process_unprocessed_v2")

    query, params = build_unprocessed_query(args.source_ids, args.limit)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    unprocessed = [dict(row) for row in conn.execute(query, params).fetchall()]
    conn.close()

    logger.info("Found %s matching unprocessed sources", len(unprocessed))

    if args.dry_run or not unprocessed:
        return

    memory = AmberMemory(db_path=str(db_path), llm_fn=call_doubao_llm)

    offset = 0
    total_processed = 0
    total_staged = 0

    while offset < len(unprocessed):
        batch_num = offset // args.batch_size + 1
        batch = unprocessed[offset : offset + args.batch_size]
        if not batch:
            break

        logger.info("=== Processing batch %s (offset %s) ===", batch_num, offset)

        sources = [
            (
                src["id"],
                src["type"],
                src["raw_content"],
                src["metadata"],
                src["created_at"],
            )
            for src in batch
        ]

        processed, staged = await process_batch(memory, sources)
        total_processed += processed
        total_staged += staged
        offset += args.batch_size

        logger.info("Batch complete: %s sources -> %s new candidates", processed, staged)
        logger.info("Progress: %s/%s (%.1f%%)", total_processed, len(unprocessed), 100 * total_processed / len(unprocessed))

    logger.info("=== Processing complete ===")
    logger.info("Total processed: %s sources", total_processed)
    logger.info("Total staged candidates: %s", total_staged)
    print_db_summary(db_path, "After process_unprocessed_v2")


if __name__ == "__main__":
    asyncio.run(main())
