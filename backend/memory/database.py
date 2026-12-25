"""Short-lived, thread-local-by-construction connections to an existing P1 database."""
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .switch import journal_state


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def remaining(deadline_ms: int) -> int:
    ms = deadline_ms - now_ms()
    if ms <= 0:
        raise TimeoutError("memory operation deadline expired")
    return min(ms, 2_147_483_647)


@contextmanager
def transaction(path: Path, deadline_ms: int, *, write: bool):
    mode = "rw" if write else "ro"
    uri = path.resolve(strict=True).as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None,
                                 timeout=remaining(deadline_ms) / 1000)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            remaining(deadline_ms)
            if [r[0] for r in db.execute("SELECT version FROM schema_migrations")] != [1]:
                raise RuntimeError("expected P1 schema v1")
            if journal_state(db) not in ("v1", "ready", "recovery"):
                raise RuntimeError("offline migration not ready")
            yield db
            db.execute(f"PRAGMA busy_timeout={remaining(deadline_ms)}")
            db.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise TimeoutError("memory database locked") from exc
            raise
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")
