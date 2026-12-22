-- Managed by scripts/migrate_memory.py. IDs are opaque text, times UTC Unix ms.
CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY, checksum TEXT NOT NULL, applied_ms INTEGER NOT NULL,
    source_id TEXT NOT NULL UNIQUE
);
CREATE TABLE memory_scopes (
    scope_id TEXT NOT NULL PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('global','project','run')),
    context_epoch INTEGER NOT NULL DEFAULT 0 CHECK(context_epoch>=0)
);
CREATE TABLE runs (
    run_id TEXT NOT NULL PRIMARY KEY REFERENCES memory_scopes,
    project_id TEXT NOT NULL REFERENCES memory_scopes,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    mode TEXT NOT NULL CHECK(mode IN ('new','resume','retry')),
    parent_run_id TEXT, parent_version INTEGER,
    status TEXT NOT NULL CHECK(status IN ('running','completed','failed','cancelled','interrupted')),
    input_revision TEXT NOT NULL, started_ms INTEGER NOT NULL, ended_ms INTEGER,
    UNIQUE(run_id,project_id,session_id),
    FOREIGN KEY(parent_run_id,project_id,session_id) REFERENCES runs(run_id,project_id,session_id),
    FOREIGN KEY(parent_run_id,parent_version) REFERENCES checkpoints(run_id,version),
    CHECK((mode='new')=(parent_run_id IS NULL)),
    CHECK((mode='resume')=(parent_version IS NOT NULL)),
    CHECK(parent_run_id IS NULL OR parent_run_id<>run_id)
);
CREATE INDEX runs_session ON runs(session_id,started_ms);
CREATE TABLE run_transcripts (
    run_id TEXT NOT NULL PRIMARY KEY REFERENCES runs, transcript_json TEXT NOT NULL,
    archived_ms INTEGER NOT NULL
);
CREATE TABLE node_attempts (
    attempt_id TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs,
    wave_id TEXT NOT NULL, node_id TEXT NOT NULL, role TEXT NOT NULL,
    dependencies_json TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('running','completed','failed','cancelled')),
    UNIQUE(run_id,attempt_id)
);
CREATE TABLE memory_objects (
    object_id TEXT NOT NULL PRIMARY KEY, scope_id TEXT NOT NULL REFERENCES memory_scopes,
    object_kind TEXT NOT NULL CHECK(object_kind IN ('revision','observation','declaration','artifact','summary')),
    state TEXT NOT NULL CHECK(state IN ('active','suspended','superseded','retired','revoked','deleting','deleted')),
    created_ms INTEGER NOT NULL, source_ref TEXT, UNIQUE(object_id,scope_id)
);
CREATE TABLE memory_events (
    run_id TEXT NOT NULL REFERENCES runs, event_id TEXT NOT NULL, attempt_id TEXT,
    wave_id TEXT, kind TEXT NOT NULL, actor TEXT NOT NULL, sanitized_json TEXT NOT NULL,
    created_ms INTEGER NOT NULL, publish_seq INTEGER CHECK(publish_seq>0),
    object_id TEXT UNIQUE, PRIMARY KEY(run_id,event_id), UNIQUE(run_id,publish_seq),
    FOREIGN KEY(run_id,attempt_id) REFERENCES node_attempts(run_id,attempt_id),
    FOREIGN KEY(object_id,run_id) REFERENCES memory_objects(object_id,scope_id),
    CHECK((publish_seq IS NULL)=(object_id IS NULL))
);
CREATE TABLE checkpoints (
    run_id TEXT NOT NULL REFERENCES runs, version INTEGER NOT NULL CHECK(version>0),
    through_seq INTEGER NOT NULL, state_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
    created_ms INTEGER NOT NULL, PRIMARY KEY(run_id,version),
    FOREIGN KEY(run_id,through_seq) REFERENCES memory_events(run_id,publish_seq)
);
CREATE TABLE memory_items (
    item_id TEXT NOT NULL PRIMARY KEY, scope_id TEXT NOT NULL REFERENCES memory_scopes,
    kind TEXT NOT NULL CHECK(kind IN ('preference','fact','lesson','episode')),
    logical_key TEXT NOT NULL, variant_key TEXT NOT NULL, head_revision_id TEXT,
    lock_version INTEGER NOT NULL DEFAULT 0 CHECK(lock_version>=0),
    UNIQUE(scope_id,kind,logical_key,variant_key), UNIQUE(item_id,scope_id),
    FOREIGN KEY(item_id,head_revision_id) REFERENCES memory_revisions(item_id,revision_id)
);
CREATE TABLE memory_revisions (
    revision_id TEXT NOT NULL PRIMARY KEY, item_id TEXT NOT NULL, scope_id TEXT NOT NULL,
    revision_no INTEGER NOT NULL CHECK(revision_no>0), body TEXT NOT NULL,
    conditions_json TEXT NOT NULL, valid_from_ms INTEGER NOT NULL, valid_until_ms INTEGER,
    recorded_ms INTEGER NOT NULL, review_due_ms INTEGER, supersedes_id TEXT,
    UNIQUE(item_id,revision_no), UNIQUE(item_id,revision_id),
    FOREIGN KEY(item_id,scope_id) REFERENCES memory_items(item_id,scope_id),
    FOREIGN KEY(revision_id,scope_id) REFERENCES memory_objects(object_id,scope_id),
    FOREIGN KEY(item_id,supersedes_id) REFERENCES memory_revisions(item_id,revision_id),
    CHECK(supersedes_id<>revision_id), CHECK(valid_until_ms>valid_from_ms)
);
CREATE TABLE memory_sources (
    revision_id TEXT NOT NULL REFERENCES memory_revisions, source_object_id TEXT NOT NULL REFERENCES memory_objects,
    stance TEXT NOT NULL CHECK(stance IN ('support','refute')), input_group_id TEXT,
    verification TEXT NOT NULL CHECK(verification IN ('pending','verified','rejected')),
    verified_ms INTEGER, reviewer TEXT, PRIMARY KEY(revision_id,source_object_id),
    CHECK(revision_id<>source_object_id)
);
CREATE INDEX source_reverse ON memory_sources(source_object_id,revision_id);
CREATE TABLE memory_conflicts (
    left_id TEXT NOT NULL REFERENCES memory_revisions, right_id TEXT NOT NULL REFERENCES memory_revisions,
    overlap_json TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','resolved')),
    resolution_ref TEXT, PRIMARY KEY(left_id,right_id), CHECK(left_id<right_id)
);
CREATE TABLE context_dependencies (
    consumer_id TEXT NOT NULL REFERENCES memory_objects, provider_id TEXT NOT NULL REFERENCES memory_objects,
    kind TEXT NOT NULL CHECK(kind IN ('requires','derived_from')),
    PRIMARY KEY(consumer_id,provider_id,kind), CHECK(consumer_id<>provider_id)
);
CREATE INDEX deps_reverse ON context_dependencies(provider_id,consumer_id);
CREATE TRIGGER deps_acyclic BEFORE INSERT ON context_dependencies BEGIN
    SELECT RAISE(ABORT,'cyclic dependency') WHERE EXISTS (
        WITH RECURSIVE upstream(id) AS (
            SELECT NEW.provider_id UNION
            SELECT provider_id FROM context_dependencies JOIN upstream ON consumer_id=id
        ) SELECT 1 FROM upstream WHERE id=NEW.consumer_id
    );
END;
CREATE TRIGGER deps_no_update BEFORE UPDATE ON context_dependencies BEGIN
    SELECT RAISE(ABORT,'replace dependency via delete and insert');
END;
CREATE TABLE operation_receipts (
    operation_id TEXT NOT NULL PRIMARY KEY, scope_id TEXT NOT NULL REFERENCES memory_scopes,
    request_digest TEXT NOT NULL, result_ref TEXT, status TEXT NOT NULL, created_ms INTEGER NOT NULL
);
CREATE TABLE memory_candidates (
    candidate_id TEXT NOT NULL PRIMARY KEY, scope_id TEXT NOT NULL REFERENCES memory_scopes,
    run_id TEXT REFERENCES runs, archive_revision TEXT, rule_version TEXT NOT NULL,
    draft_json TEXT NOT NULL, source_refs_json TEXT NOT NULL, fingerprint TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
    lock_version INTEGER NOT NULL DEFAULT 0, UNIQUE(scope_id,fingerprint)
);
CREATE TABLE consolidation_decisions (
    decision_id TEXT NOT NULL PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES memory_candidates,
    operation_id TEXT NOT NULL REFERENCES operation_receipts, target_id TEXT REFERENCES memory_revisions,
    expected_version INTEGER, action TEXT NOT NULL, reason TEXT NOT NULL,
    reviewer TEXT NOT NULL, created_ms INTEGER NOT NULL
);
CREATE TABLE memory_transitions (
    transition_id TEXT NOT NULL PRIMARY KEY, object_id TEXT NOT NULL REFERENCES memory_objects,
    from_state TEXT, to_state TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
    operation_id TEXT NOT NULL REFERENCES operation_receipts, created_ms INTEGER NOT NULL
);
CREATE TABLE memory_reads (
    read_id TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs,
    attempt_id TEXT NOT NULL, request_id TEXT NOT NULL, revision_id TEXT NOT NULL REFERENCES memory_revisions,
    stage TEXT NOT NULL, reason TEXT NOT NULL, token_cost INTEGER NOT NULL CHECK(token_cost>=0),
    FOREIGN KEY(run_id,attempt_id) REFERENCES node_attempts(run_id,attempt_id),
    UNIQUE(request_id,revision_id,stage)
);
CREATE TABLE memory_feedback (
    feedback_id TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs,
    target_kind TEXT NOT NULL CHECK(target_kind IN ('run','request','read')),
    target_id TEXT NOT NULL, kind TEXT NOT NULL, actor TEXT NOT NULL,
    evidence_ref TEXT, operation_id TEXT NOT NULL UNIQUE REFERENCES operation_receipts,
    created_ms INTEGER NOT NULL
);
CREATE TABLE memory_jobs (
    job_key TEXT NOT NULL PRIMARY KEY, kind TEXT NOT NULL, source_ref TEXT NOT NULL,
    source_revision TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','running','done','failed','cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0, next_retry_ms INTEGER
);
CREATE TABLE legacy_map (
    source_id TEXT NOT NULL, source_table TEXT NOT NULL CHECK(source_table IN ('memories','lessons')),
    legacy_id INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('quarantined','mapped','rejected','deleted')),
    target_ref TEXT, PRIMARY KEY(source_id,source_table,legacy_id)
);
