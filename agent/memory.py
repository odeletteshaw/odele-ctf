"""Dedicated memory system for accumulated solve experience (the "实战累积" layer).

Two tiers:
- episodic: raw solve writeups live in the `memories` SQLite table (unchanged, in backend).
- semantic: distilled, compact "lessons" live in the `lessons` table. A lesson is a short
  record {category, signal, action, pitfall, success, count, last_seen} plus a normalized
  embedding — NOT a verbose markdown card.

Retrieval is vector-based (sentence-transformers embedding + cosine similarity); writes are
consolidated (a near-duplicate lesson bumps `count` instead of inserting a new row). This is
what used to be written into `skill_library/harvested/` as long, specific markdown cards.
"""

import sqlite3
import time
from pathlib import Path
from typing import Any

import numpy as np

from agent.loop import Tool
from agent.tools.knowledge import redact_flags

DB_PATH = Path.home() / ".odele-ctf" / "sessions.db"
EMBED_MODEL = "BAAI/bge-small-zh-v1.5"
MERGE_THRESHOLD = 0.85  # cosine ≥ this → same lesson, bump count instead of inserting

_model = None
_dim = 0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY,
    category TEXT,
    signal TEXT,
    action TEXT,
    pitfall TEXT,
    success INTEGER DEFAULT 0,
    count INTEGER DEFAULT 1,
    last_seen REAL,
    created_at REAL,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_lessons_category ON lessons(category);
"""


def _get_model():
    global _model, _dim
    if _model is None:
        from sentence_transformers import SentenceTransformer
        _model = SentenceTransformer(EMBED_MODEL)
        _dim = int(_model.get_embedding_dimension())
    return _model


def embed(texts: str | list[str]) -> np.ndarray:
    """Normalized embedding(s). Returns shape (n, dim); (0, dim) for empty input."""
    if isinstance(texts, str):
        texts = [texts]
    texts = [t for t in texts if t and t.strip()]
    if not texts:
        _get_model()
        return np.zeros((0, _dim), dtype=np.float32)
    vecs = _get_model().encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vecs, dtype=np.float32)


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(_SCHEMA)
    return conn


def _decode(raw: bytes) -> np.ndarray:
    return np.frombuffer(raw, dtype=np.float32)


def _rows(category: str | None = None) -> list[tuple]:
    conn = _conn()
    try:
        if category:
            rows = conn.execute(
                "SELECT id, category, signal, action, pitfall, success, count, last_seen, "
                "embedding FROM lessons WHERE category = ?", (category,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, category, signal, action, pitfall, success, count, last_seen, "
                "embedding FROM lessons").fetchall()
    finally:
        conn.close()
    return rows


def add_lesson(category: str, signal: str, action: str, pitfall: str = "",
               success: bool = True, merge_threshold: float = MERGE_THRESHOLD) -> dict[str, Any]:
    """Add a distilled lesson, or merge into an existing near-duplicate (bump count)."""
    category = (category or "").strip()
    signal = (signal or "").strip()
    action = (action or "").strip()
    pitfall = (pitfall or "").strip()
    if not category or not signal or not action:
        return {"status": "rejected", "reason": "category/signal/action are required"}
    vec = embed(f"{signal}\n{action}\n{pitfall}")[0]
    now = time.time()
    for row in _rows(category):
        sim = float(_decode(row[8]) @ vec)
        if sim >= merge_threshold:
            conn = _conn()
            try:
                conn.execute(
                    "UPDATE lessons SET count = count + 1, last_seen = ?, "
                    "success = max(success, ?) WHERE id = ?",
                    (now, int(success), row[0]))
                conn.commit()
            finally:
                conn.close()
            return {"status": "merged", "id": row[0], "score": sim}
    conn = _conn()
    try:
        cur = conn.execute(
            "INSERT INTO lessons (category, signal, action, pitfall, success, count, "
            "last_seen, created_at, embedding) VALUES (?,?,?,?,?,1,?,?,?)",
            (category, signal, action, pitfall, int(success), now, now, vec.tobytes()))
        conn.commit()
        new_id = cur.lastrowid
    finally:
        conn.close()
    return {"status": "added", "id": new_id}


def search_lessons(query: str, category: str | None = None, limit: int = 3,
                   min_score: float | None = None) -> list[dict[str, Any]]:
    """Cosine-similarity recall of the most relevant lessons."""
    q = (query or "").strip()
    if not q:
        return []
    vec = embed(q)[0]
    rows = _rows(category)
    if not rows:
        return []
    mat = np.stack([_decode(r[8]) for r in rows])
    sims = mat @ vec  # cosine (vectors are normalized)
    out: list[dict[str, Any]] = []
    for idx in np.argsort(-sims):
        if len(out) >= limit:
            break
        score = float(sims[idx])
        if min_score is not None and score < min_score:
            break
        r = rows[idx]
        out.append({
            "category": r[1], "signal": r[2], "action": r[3], "pitfall": r[4],
            "success": bool(r[5]), "count": r[6], "score": score,
        })
    return out


def list_lessons(category: str | None = None) -> list[dict[str, Any]]:
    """All lessons (compact fields), most recently seen first — for the UI."""
    conn = _conn()
    try:
        if category:
            rows = conn.execute(
                "SELECT id, category, signal, action, pitfall, success, count, last_seen, "
                "created_at FROM lessons WHERE category = ? ORDER BY last_seen DESC",
                (category,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, category, signal, action, pitfall, success, count, last_seen, "
                "created_at FROM lessons ORDER BY last_seen DESC").fetchall()
    finally:
        conn.close()
    return [{"id": r[0], "category": r[1], "signal": r[2], "action": r[3], "pitfall": r[4],
             "success": bool(r[5]), "count": r[6], "last_seen": r[7], "created_at": r[8]}
            for r in rows]


def delete_lesson(lesson_id: int) -> bool:
    conn = _conn()
    try:
        cur = conn.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def recall_tool() -> Tool:
    """recall_lesson: pull up distilled past lessons during a solve."""
    def handler(args: dict[str, Any]) -> str:
        query = str(args.get("query", "")).strip()
        category = args.get("category")
        if not query:
            return "Error: 'query' is required"
        hits = search_lessons(query, category=category, limit=3)
        if not hits:
            return f"No lesson matches {query!r}. Try broader keywords."
        parts: list[str] = []
        for h in hits:
            parts.append(
                f"[{h['category']}] 信号：{h['signal']}\n做法：{h['action']}"
                + (f"\n坑：{h['pitfall']}" if h["pitfall"] else "")
                + f"\n（复现 {h['count']} 次 · {'有效' if h['success'] else '存疑'} · 相似度 {h['score']:.2f}）")
        return redact_flags("\n" + "\n\n---\n\n".join(parts) + "\n")

    return Tool(
        name="recall_lesson",
        description=(
            "Recall distilled lessons from past solves (the accumulated memory). Each lesson "
            "is a compact 'signal → action → pitfall' tuple. Use it when you hit a familiar "
            "situation — e.g. a filter you've seen before, a payload that fails in a known "
            "way, or a triage signal — to pull up what worked (or failed) before."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string",
                          "description": "Keywords describing the situation, e.g. 'SQL 注入过滤绕过', 'ret2win 对齐', '占位响应 200'"},
                "category": {"type": "string",
                             "description": "Optional direction (web/crypto/pwn/...) to scope the recall."},
            },
            "required": ["query"],
        },
        handler=handler,
        flag_source=False,
    )


def harvest_lesson_tool(max_lessons: int = 2) -> Tool:
    """harvest_lesson: write ONE compact, reusable lesson (dedup + consolidate enforced)."""
    written = 0

    def handler(args: dict[str, Any]) -> str:
        nonlocal written
        category = str(args.get("category", "")).strip()
        signal = str(args.get("signal", "")).strip()
        action = str(args.get("action", "")).strip()
        pitfall = str(args.get("pitfall", "")).strip()
        success = bool(args.get("success", True))
        if not category or not signal or not action:
            return "Error: category, signal and action are required."
        if len(signal) > 200 or len(action) > 400 or len(pitfall) > 400:
            return ("Rejected: keep it distilled — signal<=200, action<=400, pitfall<=400 "
                    "chars. 只留可复用的要点，不要写步骤清单或证据。")
        if written >= max_lessons:
            return f"Rejected: per-solve limit reached ({max_lessons} new lessons)."
        result = add_lesson(category, signal, action, pitfall, success)
        if result["status"] == "merged":
            return (f"已并入现有教训（相似度 {result['score']:.2f}），计数 +1，不新增。"
                    "除非是真正不同的技术，否则不要再写。")
        if result["status"] == "rejected":
            return f"Rejected: {result['reason']}"
        written += 1
        return f"已写入新教训（{written}/{max_lessons} this solve）。"

    return Tool(
        name="harvest_lesson",
        description=(
            "Write ONE compact, reusable lesson from this solve into the accumulated memory. "
            "Rules: max 2 new lessons per solve; signal<=200 / action<=400 / pitfall<=400 "
            "chars (distilled, not a writeup); a near-duplicate lesson is merged (count+1) "
            "instead of duplicated; no flags / target hosts. First recall_lesson to confirm "
            "it isn't already covered."
        ),
        parameters={
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "Direction: web/crypto/pwn/misc/forensics/reverse/ai/cloud/blockchain/ics/iot/ir/pentest"},
                "signal": {"type": "string", "description": "触发信号/指纹，一句话（<=200 字）"},
                "action": {"type": "string", "description": "可复用的做法/方法，几句话（<=400 字）"},
                "pitfall": {"type": "string", "description": "坑/反例/易错点（<=400 字，可空）"},
                "success": {"type": "boolean", "description": "是否有效/成功（默认 true）"},
            },
            "required": ["category", "signal", "action"],
        },
        handler=handler,
    )
