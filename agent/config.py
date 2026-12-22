"""Shared model/provider configuration for every challenge category.

DeepSeek is the default because its credits are cheap for debugging. Any
OpenAI-compatible provider works by setting CTF_API_BASE / CTF_MODEL / CTF_API_KEY.
Real environment variables win over .env, so a one-off `CTF_MODEL=... python ...`
overrides the file without editing it.
"""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    try:
        text = path.read_text()
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        # setdefault: a real environment variable takes precedence over .env.
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")

API_BASE = os.environ.get("CTF_API_BASE", "https://api.deepseek.com")
API_KEY = os.environ.get("CTF_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
DEFAULT_MODEL = os.environ.get("CTF_MODEL", "deepseek-chat")
# Per-request timeout (seconds) so a hung API call errors out instead of freezing a session.
# The client also retries a timed-out request; timeout × (retries + 1) bounds one bad turn
# (120s × 2 ≈ 4 min, vs the ~20 min a 300s × 3 attempt default could stall a benchmark).
API_TIMEOUT = float(os.environ.get("CTF_API_TIMEOUT", "120"))
API_RETRIES = int(os.environ.get("CTF_API_RETRIES", "1"))


@dataclass(frozen=True)
class Provider:
    base: str
    api_key: str | None = field(repr=False)
    model: str
    timeout: float
    retries: int


_provider = ContextVar[Provider | None]("provider", default=None)


def current_provider() -> Provider:
    return _provider.get() or Provider(API_BASE, API_KEY, DEFAULT_MODEL, API_TIMEOUT, API_RETRIES)


@contextmanager
def provider_scope(api_key: str | None = None):
    """Freeze the defaults for one session, including any inherited override."""
    provider = current_provider()
    token = _provider.set(replace(provider, api_key=api_key) if api_key else provider)
    try:
        yield current_provider()
    finally:
        _provider.reset(token)


def bind_provider(fn):
    """Thread pools do not reliably inherit the submitting session's context."""
    provider = current_provider()

    def bound(*args, **kwargs):
        token = _provider.set(provider)
        try:
            return fn(*args, **kwargs)
        finally:
            _provider.reset(token)

    return bound
