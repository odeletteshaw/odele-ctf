"""Digest the memory subsystem, host entry points and offline measurement tools."""
import hashlib
from pathlib import Path

from .repositories.base import encode

ROOT = Path(__file__).resolve().parents[2]


def inventory():
    paths = [p for p in (ROOT/"backend/memory").rglob("*.py") if not p.name.startswith("test_")]
    paths.extend((ROOT/"backend/memory/migrations").glob("*.sql"))
    paths.extend((ROOT/"scripts").glob("*memory*.py"))
    paths.extend(p for p in (ROOT/"backend").glob("*.py") if not p.name.startswith("test_"))
    paths.extend([ROOT/"requirements.txt",ROOT/"scripts/review_population.py"])
    return {str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


def build_id():
    return hashlib.sha256(encode(inventory()).encode()).hexdigest()
