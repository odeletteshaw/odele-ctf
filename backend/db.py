"""SQLite store shared by the console: sessions, transcripts, memories, the failed
blacklist, and local settings (tokens / team / model config).

One file at ~/.odele-ctf/sessions.db holds everything, created with mode 0600 because
settings may contain API keys and platform tokens. Both the session manager and the
settings store open their own connection to it; SQLite serializes the short writes.
"""

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from backend.session_tokens import replace_tokens

DEFAULT_PATH = Path(
    os.environ.get("ODELE_DB") or (Path.home() / ".odele-ctf" / "sessions.db")
).expanduser()

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    name TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    category TEXT,
    title TEXT,
    folder TEXT,
    status TEXT,
    flag TEXT,
    spec TEXT,
    state TEXT,
    transcript TEXT,
    created_at REAL,
    updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sessions_folder ON sessions(folder);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);
CREATE TABLE IF NOT EXISTS failed_challenges (
    challenge_id TEXT PRIMARY KEY,
    direction TEXT,
    ts REAL
);
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    category TEXT,
    title TEXT,
    content TEXT,
    source TEXT,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_memories_category ON memories(category);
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
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def session_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Retain credential references without persisting the resolved secrets."""
    clean = dict(spec)
    replace_tokens(clean)
    if "llm_api_key" in clean:
        del clean["llm_api_key"]
        clean["use_direction_key"] = True
    return clean


def _migrate_session_keys(conn: sqlite3.Connection) -> None:
    # Also inspect escaped JSON field names. Leave unrelated and malformed rows intact.
    rows = conn.execute(
        r"""SELECT id, spec FROM sessions WHERE instr(spec, 'llm_api_key')
            OR instr(spec, '"ctf2_token"') OR instr(spec, '"tokens"')
            OR instr(spec, '\u')"""
    )
    changes = []
    for session_id, raw in rows:
        try:
            spec = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(spec, dict) and spec.keys() & {"llm_api_key", "ctf2_token", "tokens"}:
            changes.append((json.dumps(session_spec(spec), ensure_ascii=False), session_id, raw))
    if changes:
        # Avoid overwriting a newer save from another connection during startup.
        with conn:
            conn.executemany("UPDATE sessions SET spec=? WHERE id=? AND spec=?", changes)


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the console database with the full schema applied."""
    path = Path(path) if path else DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        conn.executescript(SCHEMA)
        # migrate older DBs that predate the created_at column
        cols = [r[1] for r in conn.execute("PRAGMA table_info(sessions)")]
        if "created_at" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN created_at REAL")
            conn.commit()
            cols.append("created_at")
        if "updated_at" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN updated_at REAL")
            # backfill: existing rows were never "updated", so seed from created_at
            conn.execute("UPDATE sessions SET updated_at = created_at WHERE updated_at IS NULL")
            conn.commit()
        _migrate_session_keys(conn)
        try:
            os.chmod(path, 0o600)  # settings can hold secrets
        except OSError:
            pass
    except BaseException:
        conn.close()
        raise
    return conn


def get_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (key, json.dumps(value, ensure_ascii=False)),
    )
    conn.commit()
