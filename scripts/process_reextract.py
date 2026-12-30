#!/usr/bin/env python3
"""Re-extract memories into candidate_memories with explicit DB targeting."""

import argparse
import asyncio
import json
import logging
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
from openclaw_llm import OpenClawConfiguredLLM

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 10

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
    "👶🏻总统府",
    "总统府",
    "废物交流所",
    "深圳AI coffee chat",
    "深圳AI Coffee Chat",
    "深圳 AI coffee chat",
    "深圳 AI Coffee Chat",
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
        "--model-ref",
        help="OpenClaw model ref to use, e.g. yunnet/claude-opus-4-6. Defaults to openclaw.json primary.",
    )
    parser.add_argument(
        "--openclaw-config",
        help="Path to OpenClaw JSON config. Defaults to ~/.openclaw/openclaw.json.",
    )
    parser.add_argument(
        "--llm-timeout",
        type=int,
        default=90,
        help="Per-request LLM timeout in seconds.",
    )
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


def format_source_as_messages(source_type: str, content: str, metadata: str):
    try:
        meta = json.loads(metadata) if metadata else {}
    except json.JSONDecodeError:
        meta = {}

    is_group = meta.get("is_group", False)
    group_name = meta.get("group_name", "")
    group_tier = "direct"

    if is_group and group_name:
        group_tier = classify_group(group_name)
        if group_tier == "tier0":
            return None, None, group_tier, group_name
        if group_tier in {"tier1", "tier2"}:
            is_group = False

    if source_type == "chat":
        sender = meta.get("sender", "unknown")
        return [{"role": "user", "content": f"[{sender}]: {content}"}], is_group, group_tier, group_name

    return [{"role": "user", "content": content}], False, group_tier, group_name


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
            f"UPDATE sources SET processed = 0 WHERE id IN ({placeholders})",
            tuple(source_ids),
        )
    else:
        cur = conn.execute("UPDATE sources SET processed = 0")
    return cur.rowcount


def build_unprocessed_query(source_ids: Sequence[str], limit: int) -> Tuple[str, List[str]]:
    query = [
        "SELECT id, type, raw_content, metadata, process_result, created_at",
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

    for source_id, source_type, content, metadata, prior_process_result, _created_at in sources:
        source_session = f"source_{source_id}"

        try:
            result = format_source_as_messages(source_type, content, metadata)
            if result is None or result[0] is None:
                memory.store.mark_source_processed(source_id, [])
                skipped_count += 1
                continue

            messages, is_group, group_tier, group_name = result
            before_count = count_pending_candidates(memory.store.conn, source_session)

            summary_parts = []
            if group_tier == "tier1" and group_name:
                summary_parts.append(
                    f"⚠️ 这是核心群「{group_name}」的共享上下文模式。"
                    "允许提取所有参与者的重要信息，用于社群脉络和日简报；"
                    "优先保留人物画像、合作/项目线索、稳定偏好、值得跟进的事项；"
                    "但绝不能把他人的经历、偏好或目标写成 Frankie 本人的。"
                )
            elif group_tier == "tier2" and group_name:
                summary_parts.append(
                    f"⚠️ 这是高质量群「{group_name}」的共享上下文模式。"
                    "可以提取其他参与者的重要信息，但只保留对 Frankie 长期有用的内容，"
                    "避免琐碎群聊和无关闲聊。"
                )
            elif is_group:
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

            if staged == 0 and prior_process_result and prior_process_result.strip() not in {
                "[]",
                "[\"skipped:not-tier1-2\"]",
            }:
                logger.warning(
                    "Source %s previously had extracted memories but current run staged 0 candidates; leaving it unprocessed",
                    source_id,
                )
                continue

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
            logger.info("Leaving source %s as unprocessed for retry", source_id)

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

    llm = OpenClawConfiguredLLM(
        config_path=args.openclaw_config,
        model_ref=args.model_ref,
        request_timeout=args.llm_timeout,
    )
    logger.info(
        "Using OpenClaw LLM %s (%s)",
        llm.model_ref,
        llm.provider.get("api", "unknown"),
    )
    memory = AmberMemory(db_path=str(db_path), llm_fn=llm.chat)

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
            (
                src["id"],
                src["type"],
                src["raw_content"],
                src["metadata"],
                src["process_result"],
                src["created_at"],
            )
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
