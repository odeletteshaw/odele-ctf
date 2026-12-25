-- Retain accounting facts only. No session/run FK, plaintext, model output or memory IDs.
CREATE TABLE memory_billing (
    charge_id TEXT PRIMARY KEY NOT NULL,
    project_id TEXT NOT NULL,
    started_ms INTEGER NOT NULL,
    erased_ms INTEGER,
    prompt_tokens INTEGER NOT NULL,
    added_tokens INTEGER NOT NULL,
    empty_context INTEGER NOT NULL CHECK(empty_context IN (0,1)),
    outcome TEXT NOT NULL CHECK(outcome IN ('pending','returned','failed','discarded')),
    reconciliation TEXT NOT NULL CHECK(reconciliation IN ('unknown','matched','missing','duplicate','mismatch')),
    receipt TEXT UNIQUE,
    input_tokens INTEGER,
    output_tokens INTEGER,
    counted_output INTEGER,
    statement_digest TEXT,
    settled_ms INTEGER,
    nano_usd INTEGER CHECK(nano_usd>=0),
    CHECK(statement_digest IS NULL OR (receipt IS NOT NULL AND input_tokens IS NOT NULL
        AND output_tokens IS NOT NULL AND settled_ms IS NOT NULL)),
    CHECK(nano_usd IS NULL OR statement_digest IS NOT NULL)
)
