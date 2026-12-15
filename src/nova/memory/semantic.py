"""Hybrid Episodic & Semantic Memory Engine (SQLite FTS5 BM25 + Vector Cosine RRF)."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any

import numpy as np

from nova.memory.db import NovaDatabase

_LOCAL_EMBED_DIM = 256
_STOPWORDS = {
    "a", "an", "the", "and", "or", "to", "of", "in", "on", "for", "with", "is", "are",
    "was", "were", "be", "my", "me", "i", "you", "it", "this", "that", "what", "where",
    "can", "please", "nova", "do", "did", "about",
}


def _tokenize_for_search(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", text.lower())
    return [w for w in words if len(w) >= 2 and w not in _STOPWORDS]


def _build_fts_query(query: str) -> str:
    tokens = _tokenize_for_search(query)
    if not tokens:
        return ""
    # OR-join prefix terms so partial words and multi-word queries recall cleanly
    return " OR ".join(f'"{t}"*' for t in tokens[:10])


def compute_local_embedding(text: str, dim: int = _LOCAL_EMBED_DIM) -> list[float]:
    """Deterministic, zero-RAM offline word + char-trigram hashed embedding vector."""
    vec = np.zeros(dim, dtype=np.float32)
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    tokens = _tokenize_for_search(cleaned)

    features: list[tuple[str, float]] = [(f"w:{t}", 1.5) for t in tokens]
    for t in tokens:
        if len(t) >= 3:
            for i in range(len(t) - 2):
                features.append((f"g:{t[i : i + 3]}", 0.5))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dim
        sign = 1.0 if ((val >> 8) & 1) else -1.0
        vec[idx] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return [round(float(x), 5) for x in vec]


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom <= 1e-9:
        return 0.0
    return float(np.dot(va, vb) / denom)


class HybridMemoryEngine:
    """Manages Episodic task history and Semantic facts with hybrid FTS5 + vector search."""

    def __init__(
        self,
        db: NovaDatabase,
        *,
        gemini_api_key: str | None = None,
        use_cloud_embeddings: bool = False,
    ) -> None:
        self.db = db
        self._gemini_api_key = gemini_api_key
        self._use_cloud_embeddings = bool(use_cloud_embeddings and gemini_api_key)
        self._cloud_disabled = False

    def _embed(self, text: str) -> list[float]:
        if self._use_cloud_embeddings and not self._cloud_disabled and self._gemini_api_key:
            try:
                from google import genai

                client = genai.Client(
                    api_key=self._gemini_api_key,
                    http_options={
                        "timeout": 4000,
                        "retry_options": {"attempts": 1},
                    },
                )
                resp = client.models.embed_content(
                    model="gemini-embedding-001",
                    contents=text[:2000],
                )
                values = resp.embeddings[0].values if resp.embeddings else None
                if values:
                    return [float(x) for x in values]
            except Exception:  # noqa: BLE001
                self._cloud_disabled = True
        return compute_local_embedding(text)

    def record_episode(
        self,
        *,
        session_id: str,
        user_objective: str,
        tools_used: list[str],
        outcome_summary: str,
    ) -> int:
        """Persist a completed task episode with FTS5 indexing and embedding vector."""
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        clean_obj = user_objective.strip()[:500]
        clean_out = outcome_summary.strip()[:800]
        tools_json = json.dumps(tools_used, ensure_ascii=False)
        embed_text = f"{clean_obj}\nTools: {' '.join(tools_used)}\nOutcome: {clean_out}"
        emb_json = json.dumps(self._embed(embed_text))

        with self.db.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO episodes (
                    timestamp, session_id, user_objective, tools_used_json,
                    outcome_summary, embedding_json
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (ts, session_id, clean_obj, tools_json, clean_out, emb_json),
            )
            return int(cur.lastrowid or 0)

    def save_fact(
        self,
        *,
        topic: str,
        fact: str,
        category: str = "general",
    ) -> dict[str, Any]:
        """Store a durable semantic fact/knowledge note indexed for hybrid recall."""
        ts = datetime.now(UTC).isoformat(timespec="seconds")
        clean_topic = topic.strip()[:120]
        clean_fact = fact.strip()[:1000]
        clean_cat = category.strip().lower()[:40] or "general"
        emb_json = json.dumps(self._embed(f"{clean_cat} {clean_topic}: {clean_fact}"))

        with self.db.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO semantic_facts (timestamp, category, topic, fact, embedding_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ts, clean_cat, clean_topic, clean_fact, emb_json),
            )
            fact_id = int(cur.lastrowid or 0)

        return {
            "id": fact_id,
            "timestamp": ts,
            "category": clean_cat,
            "topic": clean_topic,
            "fact": clean_fact,
        }

    def delete_fact(self, fact_id: int) -> bool:
        with self.db.connection() as conn:
            cur = conn.execute("DELETE FROM semantic_facts WHERE id = ?", (fact_id,))
            return cur.rowcount > 0

    def list_facts(self, limit: int = 25) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, category, topic, fact
                FROM semantic_facts
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_recent_episodes(self, limit: int = 12) -> list[dict[str, Any]]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT id, timestamp, session_id, user_objective, tools_used_json, outcome_summary
                FROM episodes
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["tools_used"] = json.loads(item.pop("tools_used_json", "[]"))
            results.append(item)
        return results

    def _hybrid_rank(
        self,
        *,
        table: str,
        fts_table: str,
        columns: str,
        query: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        fts_q = _build_fts_query(query)
        q_vec = self._embed(query)
        scores: dict[int, float] = {}
        rows_by_id: dict[int, dict[str, Any]] = {}

        prefixed_cols = ", ".join(f"t.{c.strip()}" for c in columns.split(","))

        with self.db.connection() as conn:
            # 1. Exact/Prefix BM25 lexical rank via SQLite FTS5
            if fts_q:
                fts_rows = conn.execute(
                    f"""
                    SELECT {prefixed_cols}, t.embedding_json
                    FROM {fts_table} f
                    JOIN {table} t ON t.id = f.rowid
                    WHERE {fts_table} MATCH ?
                    ORDER BY bm25({fts_table})
                    LIMIT ?
                    """,
                    (fts_q, max(limit * 3, 15)),
                ).fetchall()
                for rank_idx, row in enumerate(fts_rows):
                    d = dict(row)
                    rid = int(d["id"])
                    rows_by_id[rid] = d
                    # Reciprocal Rank Fusion (RRF) contribution from FTS5 BM25
                    scores[rid] = scores.get(rid, 0.0) + (1.0 / (20.0 + rank_idx + 1))

            # 2. Vector cosine similarity over recent 250 entries (fast <2ms NumPy scan)
            vec_rows = conn.execute(
                f"SELECT {columns}, embedding_json FROM {table} ORDER BY id DESC LIMIT 250"
            ).fetchall()

        vec_scored: list[tuple[float, int, dict[str, Any]]] = []
        for row in vec_rows:
            d = dict(row)
            rid = int(d["id"])
            raw_emb = d.get("embedding_json")
            if not raw_emb:
                continue
            try:
                emb = json.loads(raw_emb)
            except (TypeError, ValueError):
                continue
            sim = _cosine_similarity(q_vec, emb)
            if sim >= 0.16:
                vec_scored.append((sim, rid, d))

        vec_scored.sort(key=lambda item: item[0], reverse=True)
        for rank_idx, (sim, rid, d) in enumerate(vec_scored[: max(limit * 3, 15)]):
            rows_by_id[rid] = d
            scores[rid] = scores.get(rid, 0.0) + (sim * 0.08) + (1.0 / (25.0 + rank_idx + 1))

        # Apply candidate-normalized recency boost so newer/updated facts outrank superseded older ones
        if len(scores) > 1:
            min_rid = min(scores)
            max_rid = max(scores)
            span = max(1, max_rid - min_rid)
            for rid in list(scores):
                scores[rid] += 0.025 * ((rid - min_rid) / span)

        ranked_ids = sorted(scores, key=lambda rid: scores[rid], reverse=True)[:limit]
        output: list[dict[str, Any]] = []
        for rid in ranked_ids:
            entry = dict(rows_by_id[rid])
            entry.pop("embedding_json", None)
            entry["relevance_score"] = round(scores[rid], 4)
            output.append(entry)
        return output

    def search(self, query: str, limit: int = 5) -> dict[str, Any]:
        """Run hybrid FTS5 + vector search across both semantic facts and episodic history."""
        cap = max(1, min(limit, 20))
        facts = self._hybrid_rank(
            table="semantic_facts",
            fts_table="semantic_facts_fts",
            columns="id, timestamp, category, topic, fact",
            query=query,
            limit=cap,
        )
        raw_episodes = self._hybrid_rank(
            table="episodes",
            fts_table="episodes_fts",
            columns="id, timestamp, session_id, user_objective, tools_used_json, outcome_summary",
            query=query,
            limit=cap,
        )
        episodes: list[dict[str, Any]] = []
        for ep in raw_episodes:
            ep_copy = dict(ep)
            ep_copy["tools_used"] = json.loads(ep_copy.pop("tools_used_json", "[]"))
            episodes.append(ep_copy)

        return {
            "query": query,
            "facts": facts,
            "episodes": episodes,
        }

    def build_recall_context(self, query: str, *, max_facts: int = 3, max_episodes: int = 2) -> str:
        """Build a concise recalled-memory snippet to inject into NOVA's system prompt."""
        if not query or len(query.strip()) < 4:
            return ""
        hits = self.search(query, limit=max(max_facts, max_episodes))
        lines: list[str] = []

        for f in hits["facts"][:max_facts]:
            lines.append(f"  - [Fact #{f['id']} | {f['topic']}]: {f['fact']}")
        for ep in hits["episodes"][:max_episodes]:
            tools_str = ", ".join(ep["tools_used"][:4]) if ep["tools_used"] else "chat"
            lines.append(
                f"  - [Past Task {ep['timestamp'][:10]} | tools={tools_str}]: "
                f"'{ep['user_objective'][:90]}' -> {ep['outcome_summary'][:140]}"
            )
        return "\n".join(lines)
