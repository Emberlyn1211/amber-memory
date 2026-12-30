#!/usr/bin/env python3
"""Re-extract memories into candidate_memories with explicit DB targeting."""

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
    collect_db_stats,
    guard_mutating_db,
    initialize_amber_schema,
    print_db_summary,
    resolve_db_path,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 10

ARK_API_KEY = os.getenv("ARK_API_KEY", "2cad7b32-7bcc-4b36-a545-82bf75eadd8f")
ARK_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
ARK_MODEL = os.getenv("ARK_CHAT_MODEL", "doubao-seed-1-8-251228")

VIP_LIST = """
- 木马：Frankie 最重要的人，所有相关记忆都要提取（只是不主动提及）
- 张丙萱（父亲，微信名颍川散人/风轻扬）
- 母亲
- 外婆
- 发小们（十一去哪群成员）
"""

TIER0_JUNK_GROUPS = [
    "乐高",
    "游戏",
    "广告",
    "羊毛",
    "拼单",
    "团购",
]

TIER1_CORE_GROUPS = [
    "十一去哪",
    "十一去哪儿",
    "司令部",
    "总统府",
]

TIER2_QUALITY_GROUPS = [
    "OpenClaw",
    "缘社",
    "生财有术",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Re-extract sources into candidate_memories on an explicit SQLite DB."
    )
    parser.add_argument("--db", required=True, help="Target SQLite database path.")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--limit", type=int, default=0, help="Process only the first N matching sources.")
    parser.add_argument(
        "--source-id",
        action="append",
        dest="source_ids",
        default=[],
        help="Specific source ID to include. Repeat to pass multiple IDs.",
    )
    parser.add_argument(
        "--clear-contexts",
        action="store_true",
        help="Delete canonical contexts, links, and embeddings before processing.",
    )
    parser.add_argument(
        "--clear-candidates",
        action="store_true",
        help="Delete all candidate_memories before processing.",
    )
    parser.add_argument(
        "--reset-sources",
        action="store_true",
        help="Reset matching sources to unprocessed before processing.",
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
        help="Show planned actions and matching source counts without modifying the DB.",
    )
    return parser.parse_args()


def classify_group(group_name: str) -> str:
    if not group_name:
        return "unknown"

    group_lower = group_name.lower()

    for keyword in TIER0_JUNK_GROUPS:
        if keyword.lower() in group_lower:
            return "tier0"

    for name in TIER1_CORE_GROUPS:
        if name in group_name:
            return "tier1"

    for name in TIER2_QUALITY_GROUPS:
        if name in group_name:
            return "tier2"

    return "tier2"


async def call_doubao_llm(prompt: str) -> str:
    import aiohttp
    import ssl

    ssl_context = ssl.create_default_context()
    ssl_context.check_hostname = False
    ssl_context.verify_mode = ssl.CERT_NONE

    url = f"{ARK_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {ARK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": ARK_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
    }

    connector = aiohttp.TCPConnector(ssl=ssl_context)
    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.post(url, headers=headers, json=payload, timeout=60) as resp:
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

    is_group = meta.get("is_group", False)
    group_name = meta.get("group_name", "")

    if is_group and group_name:
        tier = classify_group(group_name)
        if tier == "tier0":
            return None, None
        if tier == "tier1":
            is_group = False

    if source_type == "chat":
        sender = meta.get("sender", "unknown")
        return [{"role": "user", "content": f"[{sender}]: {content}"}], is_group

    return [{"role": "user", "content": content}], False


def count_pending_candidates(conn: sqlite3.Connection, source_session: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM candidate_memories WHERE source_session = ? AND status = 'pending'",
        (source_session,),
    ).fetchone()
    return int(row[0]) if row else 0


def reset_sources(conn: sqlite3.Connection, source_ids: Sequence[str]) -> int:
    if source_ids:
        placeholders = ",".join("?" for _ in source_ids)
        cur = conn.execute(
            f"UPDATE sources SET processed = 0, process_result = '[]' WHERE id IN ({placeholders})",
            tuple(source_ids),
        )
    else:
        cur = conn.execute("UPDATE sources SET processed = 0, process_result = '[]'")
    return cur.rowcount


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


def planned_actions(args: argparse.Namespace) -> List[str]:
    actions: List[str] = []
    if args.clear_contexts:
        actions.append("clear contexts, links, and embeddings")
    if args.clear_candidates:
        actions.append("clear candidate_memories")
    if args.reset_sources:
        actions.append(
            "reset specific sources to unprocessed"
            if args.source_ids
            else "reset all sources to unprocessed"
        )
    actions.append("extract matching unprocessed sources into candidate_memories")
    return actions


async def process_batch(memory: AmberMemory, sources: list) -> Tuple[int, int, int]:
    processed_count = 0
    candidate_count = 0
    skipped_count = 0

    for source_id, source_type, content, metadata, _created_at in sources:
        source_session = f"source_{source_id}"

        try:
            result = format_source_as_messages(source_type, content, metadata)
            if result is None or result[0] is None:
                memory.store.mark_source_processed(source_id, [])
                skipped_count += 1
                continue

            messages, is_group = result
            before_count = count_pending_candidates(memory.store.conn, source_session)

            summary_parts = []
            if is_group:
                summary_parts.append("⚠️ 这是群聊记录，只提取 Frankie（「我:」）的记忆。")
            summary_parts.append(f"\n🌟 重要人物（VIP）：\n{VIP_LIST}")

            await memory.compress_session(
                messages=messages,
                user="frankie",
                session_id=source_session,
                summary="\n".join(summary_parts),
            )

            after_count = count_pending_candidates(memory.store.conn, source_session)
            staged = max(after_count - before_count, 0)
            candidate_count += staged

            memory.store.mark_source_processed(source_id, [])
            processed_count += 1

            if processed_count % 100 == 0:
                logger.info(
                    "Processed %s sources, staged %s new candidates, skipped %s",
                    processed_count,
                    candidate_count,
                    skipped_count,
                )
        except Exception as exc:
            logger.error("Error processing source %s: %s", source_id, exc)
            memory.store.mark_source_processed(source_id, [])

    return processed_count, candidate_count, skipped_count


async def main() -> None:
    args = parse_args()
    db_path = resolve_db_path(args.db)

    destructive = args.clear_contexts or args.clear_candidates or args.reset_sources
    if not args.dry_run:
        initialize_amber_schema(db_path)
        guard_mutating_db(
            db_path,
            allow_prod=args.allow_prod_db,
            yes=args.yes,
            action="process_reextract.py",
            destructive=destructive,
        )

    print_db_summary(db_path, "Before re-extract")

    query, params = build_unprocessed_query(args.source_ids, args.limit)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    if args.dry_run:
        if args.reset_sources:
            reset_target = len(args.source_ids) if args.source_ids else collect_db_stats(db_path)["sources_total"]
        else:
            reset_target = 0
        cursor = conn.execute(query, params)
        matching = [dict(row) for row in cursor.fetchall()]
        conn.close()
        print(
            json.dumps(
                {
                    "db": str(db_path),
                    "actions": planned_actions(args),
                    "matching_sources": len(matching),
                    "selected_source_ids": args.source_ids[:20],
                    "reset_target_count": reset_target,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    if args.clear_contexts:
        logger.info("Clearing canonical tables on %s", db_path)
        conn.execute("DELETE FROM contexts")
        conn.execute("DELETE FROM links")
        conn.execute("DELETE FROM embeddings")

    if args.clear_candidates:
        logger.info("Clearing candidate_memories on %s", db_path)
        conn.execute("DELETE FROM candidate_memories")

    if args.reset_sources:
        updated = reset_sources(conn, args.source_ids)
        logger.info("Reset %s sources to unprocessed", updated)

    conn.commit()

    cursor = conn.execute(query, params)
    unprocessed = [dict(row) for row in cursor.fetchall()]
    conn.close()

    total_unprocessed = len(unprocessed)
    logger.info("Found %s matching unprocessed sources", total_unprocessed)

    if total_unprocessed == 0:
        logger.info("No matching sources, exiting")
        return

    memory = AmberMemory(db_path=str(db_path), llm_fn=call_doubao_llm)

    offset = 0
    total_processed = 0
    total_candidates = 0
    total_skipped = 0

    while offset < total_unprocessed:
        batch_num = offset // args.batch_size + 1
        batch = unprocessed[offset : offset + args.batch_size]
        if not batch:
            break

        logger.info("=== Batch %s (offset %s) ===", batch_num, offset)
        sources = [
            (src["id"], src["type"], src["raw_content"], src["metadata"], src["created_at"])
            for src in batch
        ]

        processed, staged, skipped = await process_batch(memory, sources)
        total_processed += processed
        total_candidates += staged
        total_skipped += skipped
        offset += args.batch_size

        progress = total_processed + total_skipped
        logger.info(
            "Batch %s complete: %s sources -> %s new candidates (skipped %s)",
            batch_num,
            processed,
            staged,
            skipped,
        )
        logger.info("Progress: %s/%s (%.1f%%)", progress, total_unprocessed, 100 * progress / total_unprocessed)

    logger.info("=== Processing complete ===")
    logger.info("Total processed: %s", total_processed)
    logger.info("Total skipped: %s", total_skipped)
    logger.info("Total staged candidates: %s", total_candidates)
    print_db_summary(db_path, "After re-extract")


if __name__ == "__main__":
    asyncio.run(main())
