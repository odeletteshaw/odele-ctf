-- Offline migration journal, independent of the v1 application schema.
CREATE TABLE migration_snapshot (
    source_id TEXT PRIMARY KEY REFERENCES schema_migrations(source_id),
    journal_checksum TEXT NOT NULL, frozen_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('copying','ready','recovery')),
    batches INTEGER NOT NULL DEFAULT 0,
    baseline TEXT, backup_digest TEXT
);
CREATE TABLE migration_manifest (
    source_id TEXT NOT NULL REFERENCES migration_snapshot,
    source_table TEXT NOT NULL CHECK(source_table IN ('memories','lessons')),
    legacy_id INTEGER NOT NULL, row_digest TEXT, batch INTEGER NOT NULL,
    deleted INTEGER NOT NULL CHECK(deleted IN (0,1)),
    PRIMARY KEY(source_id,source_table,legacy_id),
    CHECK(deleted=1 OR row_digest IS NOT NULL)
);
CREATE TRIGGER migration_deleted AFTER UPDATE OF status ON legacy_map
WHEN NEW.status='deleted' BEGIN
    UPDATE migration_manifest SET deleted=1,row_digest=NULL WHERE source_id=NEW.source_id
        AND source_table=NEW.source_table AND legacy_id=NEW.legacy_id;
END;
CREATE TRIGGER migration_no_revive BEFORE UPDATE ON legacy_map
WHEN OLD.status='deleted' BEGIN
    SELECT RAISE(ABORT,'immutable deletion marker');
END;
CREATE TRIGGER migration_no_forget BEFORE DELETE ON legacy_map
WHEN OLD.status='deleted' BEGIN
    SELECT RAISE(ABORT,'immutable deletion marker');
END;

CREATE TRIGGER migration_keep_manifest BEFORE DELETE ON migration_manifest BEGIN
    SELECT RAISE(ABORT,'immutable migration membership');
END;
CREATE TRIGGER migration_keep_identity BEFORE UPDATE ON migration_manifest
WHEN OLD.deleted=1 OR NEW.deleted!=1 OR NEW.row_digest IS NOT NULL OR
    OLD.source_id!=NEW.source_id OR OLD.source_table!=NEW.source_table OR
    OLD.legacy_id!=NEW.legacy_id OR OLD.batch!=NEW.batch BEGIN
    SELECT RAISE(ABORT,'immutable migration identity');
END;
