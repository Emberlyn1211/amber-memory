"""Candidate memory storage operations."""
import json
import time
from typing import Dict, List, Optional


class CandidateStore:
    """Operations for candidate_memories table."""

    def __init__(self, conn):
        self.conn = conn

    @staticmethod
    def _text(value, default: str = "") -> str:
        if value is None:
            return default
        if isinstance(value, str):
            return value
        if isinstance(value, (dict, list, tuple, set)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    @staticmethod
    def _json_text(value, default):
        if value is None or value == "":
            value = default
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _float(value, default: float = 0.5) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def insert(self, candidate: dict) -> str:
        """Insert a new candidate memory."""
        import uuid
        candidate_id = str(uuid.uuid4())
        now = time.time()

        self.conn.execute("""
            INSERT INTO candidate_memories 
            (id, source_id, source_type, source_session, source_span, speaker_id, speaker_name,
             subject_guess, memory_type, abstract, overview, content, evidence_quote,
             confidence, extraction_reason, language, conflicts_with, status, created_at, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            candidate_id,
            self._text(candidate.get("source_id", "")),
            self._text(candidate.get("source_type", "")),
            self._text(candidate.get("source_session", "")),
            self._text(candidate.get("source_span", "")),
            self._text(candidate.get("speaker_id", "")),
            self._text(candidate.get("speaker_name", "")),
            self._text(candidate.get("subject_guess", "")),
            self._text(candidate.get("memory_type", "thought"), "thought"),
            self._text(candidate.get("abstract", "")),
            self._text(candidate.get("overview", "")),
            self._text(candidate.get("content", "")),
            self._text(candidate.get("evidence_quote", "")),
            self._float(candidate.get("confidence", 0.5), 0.5),
            self._text(candidate.get("extraction_reason", "")),
            self._text(candidate.get("language", "zh-CN"), "zh-CN"),
            self._json_text(candidate.get("conflicts_with", []), []),
            self._text(candidate.get("status", "pending"), "pending"),
            now,
            self._json_text(candidate.get("meta", {}), {})
        ))
        self.conn.commit()
        return candidate_id

    def get_pending(self, limit: int = 100) -> List[dict]:
        """Get pending candidates for review."""
        rows = self.conn.execute(
            "SELECT * FROM candidate_memories WHERE status = 'pending' ORDER BY created_at LIMIT ?",
            (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def update_status(self, candidate_id: str, status: str, accepted_context_id: str = "", meta: Optional[dict] = None):
        """Update candidate status (pending/accepted/rejected/merged)."""
        now = time.time()
        self.conn.execute("""
            UPDATE candidate_memories 
            SET status = ?, reviewed_at = ?, accepted_context_id = ?,
                meta = COALESCE(meta, '{}') || ?
            WHERE id = ?
        """, (status, now, accepted_context_id, json.dumps(meta or {}), candidate_id))
        self.conn.commit()

    def find_conflicts(self, candidate: dict) -> List[dict]:
        """Find potentially conflicting existing candidates."""
        mem_type = candidate.get("memory_type", "")
        subject = candidate.get("subject_guess", "")

        rows = self.conn.execute("""
            SELECT * FROM candidate_memories 
            WHERE memory_type = ? AND subject_guess = ? AND status != 'rejected'
        """, (mem_type, subject)).fetchall()

        return [dict(r) for r in rows]
