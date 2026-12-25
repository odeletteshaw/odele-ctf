CREATE TABLE IF NOT EXISTS memory_calls (
    request_id TEXT PRIMARY KEY NOT NULL,
    run_id TEXT NOT NULL, attempt_id TEXT NOT NULL,
    candidates TEXT NOT NULL, selected TEXT NOT NULL,
    block_tokens INTEGER NOT NULL, base_tokens INTEGER NOT NULL, prompt_tokens INTEGER NOT NULL,
    started_ms INTEGER NOT NULL, returned_ms INTEGER, confirmation_id TEXT,
    outcome TEXT NOT NULL DEFAULT 'pending' CHECK(outcome IN ('pending','returned','discarded','failed')),
    reconciliation TEXT NOT NULL DEFAULT 'unknown' CHECK(reconciliation IN ('unknown','missing','matched','mismatch','duplicate')),
    model TEXT, receipt TEXT UNIQUE, input_tokens INTEGER, output_tokens INTEGER,
    total_tokens INTEGER, cached_input INTEGER, counted_output INTEGER,
    FOREIGN KEY(run_id,attempt_id) REFERENCES node_attempts(run_id,attempt_id) ON DELETE CASCADE
)
