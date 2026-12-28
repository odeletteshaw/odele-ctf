"""R5 review-loop integration: a candidate produced by the harvest attestation is listed
and reviewable through the console API (the same endpoints the MemoryPage calls)."""

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import SCHEMA
from scripts.migrate_memory import migrate

from .api import memory_router
from .contracts import Proposal
from .longterm import LongTerm
from .solve import write
from .switch import mode
from .transaction import Store


def op(**data):
    return dict(operation_id=uuid4().hex, **data)


class R5ReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "r5.db"
        self.enterContext(patch.dict(os.environ, ODELE_MEMORY_MODE="auto"))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)

    def _client(self):
        app = FastAPI()
        with closing(sqlite3.connect(self.path)) as db:
            manager = SimpleNamespace(path=self.path, memory_project="local",
                                      memory_mode=mode(db))
        app.include_router(memory_router(manager))
        client = TestClient(app, base_url="http://testserver/api/memory/")
        self.addCleanup(client.close)
        return client

    def _attest(self):
        # Host attestation: the harvest's published proposal becomes a pending candidate.
        proposal = Proposal("lesson", "sql-bypass", "Use admin'-- to bypass login", "{}", ())
        return LongTerm(Store(self.path), "local").propose_verified(
            write(), proposal, group="run:test", source="harvest:1")

    def test_candidate_listed_and_reviewable(self):
        cid = self._attest()
        c = self._client()
        # The MemoryPage candidate list sees it.
        candidates = c.get("candidates").json()["candidates"]
        self.assertEqual([x["candidate_id"] for x in candidates], [cid])
        # The user approves it; the decision returns the new item id.
        r = c.post(f"candidates/{cid}/decisions", json=op(decision="approve", expected=0))
        self.assertEqual(r.status_code, 200)
        item = r.json()["result_ref"]
        # The item now carries the claimed body.
        detail = c.get(f"items/{item}").json()
        self.assertEqual(detail["body"], "Use admin'-- to bypass login")


if __name__ == "__main__":
    unittest.main()
