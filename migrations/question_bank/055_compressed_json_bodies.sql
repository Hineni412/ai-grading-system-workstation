-- migration-policy: rebuild-tables knowledge_graph_releases, training_criterion_versions, question_analysis_items, question_solution_evidence_versions
-- Store the four large JSON bodies as gzip BLOBs. Existing rows are rewritten
-- compressed by qb_gzip_text (registered by the migration runner; deterministic
-- gzip level 6, mtime 0, same bytes as question_bank/stored_json.py). The dual
-- CHECK keeps uncompressed JSON text as compat input. json_extract cannot read
-- BLOBs, so the two SQL-read paths get plain columns backfilled from the text.
-- knowledge_active_relations 视图依赖 knowledge_graph_releases，重建期间跳过
-- RENAME 的依赖对象重写校验（039 同款做法）。
PRAGMA legacy_alter_table = ON;

CREATE TABLE knowledge_graph_releases_compressed (
    release_id TEXT PRIMARY KEY,
    schema_version TEXT NOT NULL
        CHECK (schema_version = 'knowledge-graph-release-v1'),
    taxonomy_revision INTEGER NOT NULL CHECK (taxonomy_revision >= 1),
    content_hash TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL CHECK (
        (typeof(payload_json) = 'blob' AND substr(payload_json, 1, 2) = x'1f8b')
        OR json_valid(payload_json)
    ),
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'active', 'retired', 'failed')),
    predecessor_release_id TEXT,
    source_reference TEXT NOT NULL,
    created_by TEXT NOT NULL,
    activated_by TEXT,
    activation_note TEXT,
    activated_at TEXT,
    retired_at TEXT,
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    CHECK (release_id LIKE 'kgr_%'),
    CHECK (length(content_hash) = 64),
    CHECK (TRIM(source_reference) <> ''),
    CHECK (TRIM(created_by) <> ''),
    CHECK (
        (status = 'active' AND activated_by IS NOT NULL AND activated_at IS NOT NULL)
        OR status <> 'active'
    ),
    FOREIGN KEY(predecessor_release_id)
        REFERENCES knowledge_graph_releases(release_id)
);

INSERT INTO knowledge_graph_releases_compressed
SELECT release_id, schema_version, taxonomy_revision, content_hash,
       qb_gzip_text(payload_json), status, predecessor_release_id,
       source_reference, created_by, activated_by, activation_note,
       activated_at, retired_at, revision, created_at, updated_at
FROM knowledge_graph_releases;

CREATE TABLE "training_criterion_versions_compressed" (
    version_id TEXT PRIMARY KEY,
    question_id INTEGER NOT NULL,
    version_number INTEGER NOT NULL CHECK (version_number >= 1),
    parent_version_id TEXT,
    source_content_hash TEXT NOT NULL,
    schema_version TEXT NOT NULL
        CHECK (
            schema_version IN (
                'training-criteria-draft-v1',
                'judgment-points-v1'
            )
        ),
    status TEXT NOT NULL
        CHECK (
            status IN (
                'proposed', 'approved', 'rejected', 'superseded', 'stale'
            )
        ),
    source_kind TEXT NOT NULL
        CHECK (
            source_kind IN (
                'combined_model',
                'confirmed_rubric_adapter',
                'teacher_manual',
                'backfill'
            )
        ),
    source_reference TEXT NOT NULL,
    criteria_json TEXT NOT NULL,
    criteria_hash TEXT NOT NULL,
    quality_status TEXT NOT NULL
        CHECK (quality_status IN ('passed', 'failed')),
    quality_codes_json TEXT NOT NULL DEFAULT '[]',
    created_by TEXT NOT NULL,
    decision_by TEXT,
    decision_note TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    criteria_evidence_version_id TEXT,
    UNIQUE(question_id, version_number),
    UNIQUE(question_id, source_kind, source_reference),
    CHECK (length(version_id) = 64),
    CHECK (length(source_content_hash) = 64),
    CHECK (length(criteria_hash) = 64),
    CHECK (TRIM(source_reference) <> ''),
    CHECK (
        (typeof(criteria_json) = 'blob' AND substr(criteria_json, 1, 2) = x'1f8b')
        OR json_valid(criteria_json)
    ),
    CHECK (json_valid(quality_codes_json)),
    FOREIGN KEY(question_id) REFERENCES questions(id)
);

INSERT INTO "training_criterion_versions_compressed"
SELECT version_id, question_id, version_number, parent_version_id,
       source_content_hash, schema_version, status, source_kind,
       source_reference, qb_gzip_text(criteria_json), criteria_hash,
       quality_status, quality_codes_json, created_by, decision_by,
       decision_note, decided_at, created_at, updated_at,
       json_extract(criteria_json, '$.solution_evidence.version_id')
FROM "training_criterion_versions";

CREATE TABLE question_analysis_items_compressed (
    operation_id TEXT NOT NULL,
    question_id INTEGER NOT NULL,
    source_content_hash TEXT NOT NULL,
    tag_status TEXT NOT NULL
        CHECK (
            tag_status IN (
                'pending', 'succeeded', 'failed', 'cancelled', 'not_requested'
            )
        ),
    criteria_status TEXT NOT NULL
        CHECK (
            criteria_status IN (
                'pending', 'succeeded', 'failed', 'cancelled', 'not_requested'
            )
        ),
    tag_payload_hash TEXT,
    criteria_payload_json TEXT,
    tag_error_category TEXT NOT NULL DEFAULT '',
    criteria_error_category TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY(operation_id, question_id),
    CHECK (length(source_content_hash) = 64),
    CHECK (
        tag_payload_hash IS NULL OR length(tag_payload_hash) = 64
    ),
    CHECK (
        criteria_payload_json IS NULL
        OR (typeof(criteria_payload_json) = 'blob' AND substr(criteria_payload_json, 1, 2) = x'1f8b')
        OR json_valid(criteria_payload_json)
    ),
    FOREIGN KEY(operation_id)
        REFERENCES question_analysis_operations(operation_id)
        ON DELETE CASCADE,
    FOREIGN KEY(question_id)
        REFERENCES questions(id)
);

INSERT INTO question_analysis_items_compressed
SELECT operation_id, question_id, source_content_hash, tag_status,
       criteria_status, tag_payload_hash, qb_gzip_text(criteria_payload_json),
       tag_error_category, criteria_error_category, revision, created_at, updated_at
FROM question_analysis_items;

CREATE TABLE "question_solution_evidence_versions_compressed" (
    evidence_version_id TEXT PRIMARY KEY,
    question_id INTEGER NOT NULL,
    source_content_hash TEXT NOT NULL,
    schema_version TEXT NOT NULL
        CHECK (
            schema_version IN (
                'question-solution-evidence-v1',
                'question-solution-evidence-v2'
            )
        ),
    content_hash TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'approved', 'rejected', 'superseded', 'stale')),
    source_kind TEXT NOT NULL
        CHECK (source_kind IN ('combined_model', 'teacher_manual', 'import', 'backfill')),
    source_reference TEXT NOT NULL,
    created_by TEXT NOT NULL,
    decision_by TEXT,
    decision_note TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    graph_release_id TEXT REFERENCES knowledge_graph_releases(release_id),
    evidence_semantic_version_id TEXT,
    CHECK (length(evidence_version_id) = 64),
    CHECK (length(source_content_hash) = 64),
    CHECK (length(content_hash) = 64),
    CHECK (
        (typeof(evidence_json) = 'blob' AND substr(evidence_json, 1, 2) = x'1f8b')
        OR json_valid(evidence_json)
    ),
    CHECK (TRIM(source_reference) <> ''),
    CHECK (TRIM(created_by) <> ''),
    UNIQUE(question_id, source_kind, source_reference),
    FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE RESTRICT
);

INSERT INTO "question_solution_evidence_versions_compressed"
SELECT evidence_version_id, question_id, source_content_hash, schema_version,
       content_hash, qb_gzip_text(evidence_json), status, source_kind,
       source_reference, created_by, decision_by, decision_note, decided_at,
       created_at, updated_at, graph_release_id,
       json_extract(evidence_json, '$.version_id')
FROM "question_solution_evidence_versions";

DROP TABLE question_analysis_items;
DROP TABLE question_solution_evidence_versions;
DROP TABLE training_criterion_versions;
DROP TABLE knowledge_graph_releases;
ALTER TABLE knowledge_graph_releases_compressed RENAME TO knowledge_graph_releases;
ALTER TABLE training_criterion_versions_compressed RENAME TO training_criterion_versions;
ALTER TABLE question_analysis_items_compressed RENAME TO question_analysis_items;
ALTER TABLE question_solution_evidence_versions_compressed RENAME TO question_solution_evidence_versions;

CREATE INDEX idx_knowledge_graph_release_status
ON knowledge_graph_releases(status, created_at, release_id);
CREATE UNIQUE INDEX uq_knowledge_graph_active_release
ON knowledge_graph_releases((1)) WHERE status = 'active';
CREATE INDEX idx_question_analysis_items_status
ON question_analysis_items(tag_status, criteria_status);
CREATE INDEX idx_solution_evidence_question
ON question_solution_evidence_versions(
    question_id, status, source_content_hash, created_at
);
CREATE INDEX idx_training_criterion_versions_question
ON training_criterion_versions(question_id, version_number DESC);
CREATE INDEX idx_training_criterion_versions_status
ON training_criterion_versions(status, question_id);
CREATE INDEX idx_training_criterion_versions_evidence
ON training_criterion_versions(criteria_evidence_version_id);

CREATE TRIGGER dv_knowledge_graph_releases_ins AFTER INSERT ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_knowledge_graph_releases_upd AFTER UPDATE ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_knowledge_graph_releases_del AFTER DELETE ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dvg_knowledge_graph_releases_ins AFTER INSERT ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials_global';
END;
CREATE TRIGGER dvg_knowledge_graph_releases_upd AFTER UPDATE ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials_global';
END;
CREATE TRIGGER dvg_knowledge_graph_releases_del AFTER DELETE ON knowledge_graph_releases FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials_global';
END;
CREATE TRIGGER dv_training_criterion_versions_ins AFTER INSERT ON training_criterion_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_training_criterion_versions_upd AFTER UPDATE ON training_criterion_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_training_criterion_versions_del AFTER DELETE ON training_criterion_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER qv_training_criterion_versions_ins AFTER INSERT ON training_criterion_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_training_criterion_versions_upd AFTER UPDATE ON training_criterion_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_training_criterion_versions_del AFTER DELETE ON training_criterion_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER dv_question_analysis_items_ins AFTER INSERT ON question_analysis_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_question_analysis_items_upd AFTER UPDATE ON question_analysis_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_question_analysis_items_del AFTER DELETE ON question_analysis_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER qv_question_analysis_items_ins AFTER INSERT ON question_analysis_items FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_question_analysis_items_upd AFTER UPDATE ON question_analysis_items FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_question_analysis_items_del AFTER DELETE ON question_analysis_items FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER dv_question_solution_evidence_versions_ins AFTER INSERT ON question_solution_evidence_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_question_solution_evidence_versions_upd AFTER UPDATE ON question_solution_evidence_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_question_solution_evidence_versions_del AFTER DELETE ON question_solution_evidence_versions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER qv_question_solution_evidence_versions_ins AFTER INSERT ON question_solution_evidence_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_question_solution_evidence_versions_upd AFTER UPDATE ON question_solution_evidence_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.question_id, 1 WHERE NEW.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_question_solution_evidence_versions_del AFTER DELETE ON question_solution_evidence_versions FOR EACH ROW BEGIN
    INSERT INTO question_versions (question_id, version)
        SELECT OLD.question_id, 1 WHERE OLD.question_id IS NOT NULL AND true
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;

PRAGMA legacy_alter_table = OFF;
