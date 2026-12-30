"""Memory Extractor for Amber Memory.

Extracts candidate memories from conversation using LLM + prompt templates.
Stage 1 writes candidate memories first; canonical contexts come later.
"""

import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from ..core.context import Context, ContextType
from ..prompts import render_prompt

logger = logging.getLogger(__name__)


DIMENSION_TO_TYPE = {
    "person": ContextType.PERSON,
    "activity": ContextType.ACTIVITY,
    "object": ContextType.OBJECT,
    "place": ContextType.MEMORY,
    "preference": ContextType.PREFERENCE,
    "taboo": ContextType.TABOO,
    "goal": ContextType.GOAL,
    "pattern": ContextType.PATTERN,
    "thought": ContextType.THOUGHT,
}

ALWAYS_MERGE_CATEGORIES = {"person", "preference"}
MERGE_SUPPORTED_CATEGORIES = {"person", "object", "preference", "pattern", "goal"}
EXTRACTION_DEBUG_LOG = Path(__file__).resolve().parents[1] / "logs" / "memory_extraction_debug.jsonl"
MAX_DEBUG_TEXT = 12000


class ExtractionResponseError(RuntimeError):
    """Raised when an LLM extraction response cannot be trusted."""


@dataclass
class CandidateMemory:
    category: str
    abstract: str
    overview: str
    content: str
    source_session: str = ""
    user: str = ""
    language: str = "zh-CN"
    source_id: str = ""
    source_type: str = "chat"
    source_span: str = ""
    speaker_id: str = ""
    speaker_name: str = ""
    subject_guess: str = ""
    evidence_quote: str = ""
    confidence: float = 0.5
    extraction_reason: str = ""
    conflicts_with: Optional[List[str]] = None
    meta: Optional[Dict[str, Any]] = None

    def to_record(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "source_session": self.source_session,
            "source_span": self.source_span,
            "speaker_id": self.speaker_id,
            "speaker_name": self.speaker_name,
            "subject_guess": self.subject_guess,
            "memory_type": self.category,
            "abstract": self.abstract,
            "overview": self.overview,
            "content": self.content,
            "evidence_quote": self.evidence_quote,
            "confidence": self.confidence,
            "extraction_reason": self.extraction_reason,
            "language": self.language,
            "conflicts_with": self.conflicts_with or [],
            "meta": self.meta or {},
        }


@dataclass
class MergedMemoryPayload:
    abstract: str
    overview: str
    content: str
    reason: str = ""


def parse_json_from_response(text: str) -> Optional[dict]:
    if not text:
        return None
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    patterns = [
        r'```json\s*\n?(.*?)\n?\s*```',
        r'```\s*\n?(.*?)\n?\s*```',
        r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}',
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1) if '```' in pattern else match.group(0))
            except (json.JSONDecodeError, IndexError):
                continue
    return None


def detect_language(messages: List[Dict[str, str]], fallback: str = "zh-CN") -> str:
    user_text = " ".join(
        m.get("content", "") for m in messages
        if m.get("role") == "user" and m.get("content")
    )
    if not user_text:
        return fallback
    han_count = len(re.findall(r'[\u4e00-\u9fff]', user_text))
    kana_count = len(re.findall(r'[\u3040-\u30ff]', user_text))
    if kana_count > 0:
        return "ja"
    if han_count > 5:
        return "zh-CN"
    return "en"


class MemoryExtractor:
    def __init__(self, llm_fn=None):
        self.llm_fn = llm_fn

    def _append_debug_log(
        self,
        *,
        reason: str,
        prompt: str,
        response: str,
        session_id: str,
        source_id: str,
        user: str,
        repaired_response: str = "",
    ) -> None:
        EXTRACTION_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "ts": time.time(),
            "reason": reason,
            "session_id": session_id,
            "source_id": source_id,
            "user": user,
            "prompt_preview": prompt[:MAX_DEBUG_TEXT],
            "response_preview": response[:MAX_DEBUG_TEXT],
            "repaired_response_preview": repaired_response[:MAX_DEBUG_TEXT] if repaired_response else "",
        }
        with EXTRACTION_DEBUG_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _normalize_extraction_payload(self, data: Any) -> Optional[Dict[str, Any]]:
        if isinstance(data, list):
            return {"memories": data}
        if not isinstance(data, dict):
            return None
        if isinstance(data.get("memories"), list):
            return {"memories": data["memories"]}
        for key in ("candidate_memories", "candidates", "items"):
            if isinstance(data.get(key), list):
                return {"memories": data[key]}
        return None

    def _build_repair_prompt(self, response: str) -> str:
        return (
            "请把下面这段模型输出，整理成严格 JSON。\n"
            "只输出 JSON，不要解释，不要 markdown。\n"
            "格式必须是：\n"
            "{\n"
            '  "memories": [\n'
            "    {\n"
            '      "category": "person|activity|object|place|preference|taboo|goal|pattern|thought",\n'
            '      "abstract": "...",\n'
            '      "overview": "...",\n'
            '      "content": "...",\n'
            '      "source_span": "",\n'
            '      "speaker_id": "",\n'
            '      "speaker_name": "",\n'
            '      "subject_guess": "",\n'
            '      "evidence_quote": "",\n'
            '      "confidence": 0.0,\n'
            '      "reason": "",\n'
            '      "conflicts_with": [],\n'
            '      "meta": {}\n'
            "    }\n"
            "  ]\n"
            "}\n"
            "如果没有任何可提取记忆，返回 {\"memories\": []}\n\n"
            "待整理文本：\n"
            f"{response[:MAX_DEBUG_TEXT]}"
        )

    async def _repair_extraction_response(self, response: str) -> str:
        if not self.llm_fn or not response.strip():
            return ""
        try:
            return await self.llm_fn(self._build_repair_prompt(response))
        except Exception as exc:
            logger.warning("Repair extraction response failed: %s", exc)
            return ""

    async def _parse_or_repair_payload(
        self,
        *,
        prompt: str,
        response: str,
        session_id: str,
        source_id: str,
        user: str,
    ) -> Dict[str, Any]:
        parsed = self._normalize_extraction_payload(parse_json_from_response(response))
        if parsed is not None:
            return parsed

        repaired_response = await self._repair_extraction_response(response)
        if repaired_response:
            repaired = self._normalize_extraction_payload(parse_json_from_response(repaired_response))
            if repaired is not None:
                logger.warning("Recovered malformed extraction response for source %s via repair pass", source_id or session_id)
                self._append_debug_log(
                    reason="repaired_extraction_response",
                    prompt=prompt,
                    response=response,
                    repaired_response=repaired_response,
                    session_id=session_id,
                    source_id=source_id,
                    user=user,
                )
                return repaired

        self._append_debug_log(
            reason="invalid_extraction_response",
            prompt=prompt,
            response=response,
            repaired_response=repaired_response,
            session_id=session_id,
            source_id=source_id,
            user=user,
        )
        raise ExtractionResponseError(
            f"Extractor response was not valid JSON with a memories array for source {source_id or session_id}"
        )

    async def extract(
        self,
        messages: List[Dict[str, str]],
        user: str = "",
        session_id: str = "",
        summary: str = "",
        source_id: str = "",
        source_type: str = "chat",
    ) -> List[CandidateMemory]:
        if not self.llm_fn:
            logger.warning("No LLM function provided, skipping extraction")
            return []
        if not messages:
            return []

        formatted = "\n".join(
            f"[{m.get('role', 'user')}]: {m.get('content', '')}"
            for m in messages if m.get("content")
        )
        if not formatted:
            return []

        output_language = detect_language(messages)
        prompt = render_prompt(
            "compression.memory_extraction",
            {
                "summary": summary,
                "recent_messages": formatted,
                "user": user or "unknown",
                "output_language": output_language,
            },
        )

        try:
            response = await self.llm_fn(prompt)
            if response is None:
                response = ""
            if not isinstance(response, str):
                response = str(response)
            if not response.strip():
                self._append_debug_log(
                    reason="empty_extraction_response",
                    prompt=prompt,
                    response=response,
                    session_id=session_id,
                    source_id=source_id,
                    user=user,
                )
                raise ExtractionResponseError(
                    f"Extractor returned an empty response for source {source_id or session_id}"
                )

            data = await self._parse_or_repair_payload(
                prompt=prompt,
                response=response,
                session_id=session_id,
                source_id=source_id,
                user=user,
            )

            memories = data.get("memories", [])
            if not isinstance(memories, list):
                raise ExtractionResponseError(
                    f"Extractor response contained a non-list memories field for source {source_id or session_id}"
                )

            candidates = []
            for mem in memories:
                if not isinstance(mem, dict):
                    logger.warning("Skipping non-dict memory payload: %r", mem)
                    continue
                category = mem.get("category", "thought")
                if category not in DIMENSION_TO_TYPE:
                    category = "thought"

                candidates.append(CandidateMemory(
                    category=category,
                    abstract=mem.get("abstract", ""),
                    overview=mem.get("overview", ""),
                    content=mem.get("content", ""),
                    source_session=session_id,
                    user=user,
                    language=output_language,
                    source_id=source_id,
                    source_type=source_type,
                    source_span=mem.get("source_span", ""),
                    speaker_id=mem.get("speaker_id", ""),
                    speaker_name=mem.get("speaker_name", ""),
                    subject_guess=mem.get("subject_guess", user),
                    evidence_quote=mem.get("evidence_quote", ""),
                    confidence=float(mem.get("confidence", 0.5)),
                    extraction_reason=mem.get("reason", ""),
                    conflicts_with=mem.get("conflicts_with", []),
                    meta=mem.get("meta", {}),
                ))

            if not candidates:
                logger.info("LLM returned explicit empty memories array for source %s", source_id or session_id)
            else:
                logger.info("Extracted %s candidate memories", len(candidates))
            return candidates
        except Exception as e:
            logger.error("Memory extraction failed: %s", e)
            raise

    async def merge_memory_bundle(
        self,
        existing_abstract: str,
        existing_overview: str,
        existing_content: str,
        new_abstract: str,
        new_overview: str,
        new_content: str,
        category: str,
        output_language: str = "zh-CN",
    ) -> Optional[MergedMemoryPayload]:
        if not self.llm_fn:
            return None
        prompt = render_prompt(
            "compression.memory_merge_bundle",
            {
                "existing_abstract": existing_abstract,
                "existing_overview": existing_overview,
                "existing_content": existing_content,
                "new_abstract": new_abstract,
                "new_overview": new_overview,
                "new_content": new_content,
                "category": category,
                "output_language": output_language,
            },
        )
        try:
            response = await self.llm_fn(prompt)
            data = parse_json_from_response(response) or {}
            abstract = str(data.get("abstract", "")).strip()
            content = str(data.get("content", "")).strip()
            if not abstract or not content:
                logger.error("Merge bundle missing abstract/content")
                return None
            return MergedMemoryPayload(
                abstract=abstract,
                overview=str(data.get("overview", "")).strip(),
                content=content,
                reason=str(data.get("reason", "")).strip(),
            )
        except Exception as e:
            logger.error("Memory merge bundle failed: %s", e)
            return None

    def candidate_to_context(self, candidate: CandidateMemory, session_id: str = "") -> Context:
        context_type = DIMENSION_TO_TYPE.get(candidate.category, ContextType.MEMORY)
        uri = f"amber://memories/{candidate.category}/{uuid4().hex[:12]}"
        return Context(
            uri=uri,
            parent_uri=f"amber://memories/{candidate.category}",
            abstract=candidate.abstract,
            overview=candidate.overview,
            content=candidate.content,
            context_type=context_type.value,
            category=candidate.category,
            confidence=candidate.confidence,
            source_count=1,
            last_verified_at=time.time(),
            stability="conflicting" if candidate.conflicts_with else ("stable" if candidate.confidence >= 0.75 else "drifting"),
            person_id=(candidate.meta or {}).get("person_id", ""),
            place_id=(candidate.meta or {}).get("place_id", ""),
            conflict_group_id=(candidate.meta or {}).get("conflict_group_id", ""),
            source_session=session_id or candidate.source_session,
            meta={
                "confidence": candidate.confidence,
                "evidence_quote": candidate.evidence_quote,
                "speaker_id": candidate.speaker_id,
                "speaker_name": candidate.speaker_name,
                "subject_guess": candidate.subject_guess,
                "source_id": candidate.source_id,
                "source_span": candidate.source_span,
                **(candidate.meta or {}),
            },
        )
