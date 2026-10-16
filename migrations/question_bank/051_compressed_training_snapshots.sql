-- migration-policy: rebuild-tables personalized_recommendation_drafts, personalized_recommendation_revisions, personalized_paper_instances, personalized_paper_items
-- Store new training snapshot bodies as gzip BLOBs. Existing rows are copied
-- unchanged and keep their TEXT JSON bodies as compat input. The two assembly
-- lookup values move into plain columns because json_extract cannot read BLOBs.
CREATE TABLE personalized_recommendation_revisions_compressed (
    draft_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    draft_json TEXT NOT NULL CHECK (
        (typeof(draft_json) = 'blob' AND substr(draft_json, 1, 2) = x'1f8b')
        OR json_valid(draft_json)
    ),
    PRIMARY KEY (draft_id, revision),
    FOREIGN KEY (draft_id) REFERENCES personalized_recommendation_drafts(draft_id)
        ON DELETE CASCADE
);

INSERT INTO personalized_recommendation_revisions_compressed (draft_id, revision, draft_json)
SELECT draft_id, revision, draft_json FROM personalized_recommendation_revisions;

CREATE TABLE personalized_recommendation_drafts_compressed (
    draft_id TEXT PRIMARY KEY,
    request_token TEXT NOT NULL UNIQUE,
    input_fingerprint TEXT NOT NULL,
    result_version TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    source_version TEXT NOT NULL,
    request_json TEXT NOT NULL,
    assembly_revision TEXT,
    assembly_class_ids TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'reviewed')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    CHECK (length(draft_id) = 64),
    CHECK (length(request_token) = 32),
    CHECK (length(input_fingerprint) = 64),
    CHECK (length(result_version) = 64),
    CHECK (length(source_version) = 64),
    CHECK (
        (typeof(request_json) = 'blob' AND substr(request_json, 1, 2) = x'1f8b')
        OR json_valid(request_json)
    ),
    FOREIGN KEY (draft_id, revision)
        REFERENCES personalized_recommendation_revisions(draft_id, revision)
        DEFERRABLE INITIALLY DEFERRED
);

INSERT INTO personalized_recommendation_drafts_compressed
SELECT draft_id, request_token, input_fingerprint, result_version, engine_version,
       source_version, request_json,
       json_extract(request_json, '$.assembly_snapshot.revision'),
       json_extract(request_json, '$.assembly_snapshot.class_ids'),
       status, revision, created_by, created_at, updated_at
FROM personalized_recommendation_drafts;

CREATE TABLE personalized_paper_instances_compressed (
    paper_instance_id TEXT PRIMARY KEY,
    operation_token TEXT NOT NULL UNIQUE,
    operation_fingerprint TEXT NOT NULL,
    draft_id TEXT NOT NULL,
    draft_revision INTEGER NOT NULL CHECK (draft_revision >= 1),
    draft_result_version TEXT NOT NULL,
    paper_batch_id TEXT NOT NULL,
    series_version INTEGER NOT NULL CHECK (series_version >= 1),
    student_id TEXT NOT NULL,
    student_code_snapshot TEXT,
    student_name_snapshot TEXT,
    class_id_snapshot TEXT,
    status TEXT NOT NULL DEFAULT 'creating'
        CHECK (status IN ('creating', 'review_pending', 'failed', 'frozen')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    layout_version TEXT NOT NULL,
    budget_version TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    signing_secret TEXT NOT NULL,
    review_docx_path TEXT,
    review_docx_sha256 TEXT,
    reviewed_docx_path TEXT,
    reviewed_docx_sha256 TEXT,
    frozen_pdf_path TEXT,
    frozen_pdf_sha256 TEXT,
    page_count INTEGER,
    error_code TEXT,
    created_by TEXT NOT NULL,
    frozen_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    frozen_at TEXT,
    CHECK (length(paper_instance_id) = 64),
    CHECK (length(operation_token) = 32),
    CHECK (length(operation_fingerprint) = 64),
    CHECK (length(draft_id) = 64),
    CHECK (length(draft_result_version) = 64),
    CHECK (length(paper_batch_id) = 64),
    CHECK (length(signing_secret) = 64),
    CHECK (json_valid(budget_json)),
    CHECK (
        (typeof(snapshot_json) = 'blob' AND substr(snapshot_json, 1, 2) = x'1f8b')
        OR json_valid(snapshot_json)
    ),
    CHECK (
        (status = 'frozen'
         AND reviewed_docx_path IS NOT NULL
         AND reviewed_docx_sha256 IS NOT NULL
         AND frozen_pdf_path IS NOT NULL
         AND frozen_pdf_sha256 IS NOT NULL
         AND page_count IS NOT NULL
         AND page_count > 0)
        OR status <> 'frozen'
    ),
    UNIQUE(draft_id, student_id, series_version),
    FOREIGN KEY(draft_id)
        REFERENCES personalized_recommendation_drafts(draft_id)
        ON DELETE RESTRICT
);

INSERT INTO personalized_paper_instances_compressed
SELECT paper_instance_id, operation_token, operation_fingerprint, draft_id,
       draft_revision, draft_result_version, paper_batch_id, series_version,
       student_id, student_code_snapshot, student_name_snapshot, class_id_snapshot,
       status, revision, layout_version, budget_version, budget_json, snapshot_json,
       signing_secret, review_docx_path, review_docx_sha256, reviewed_docx_path,
       reviewed_docx_sha256, frozen_pdf_path, frozen_pdf_sha256, page_count,
       error_code, created_by, frozen_by, created_at, updated_at, frozen_at
FROM personalized_paper_instances;

CREATE TABLE personalized_paper_items_compressed (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_instance_id TEXT NOT NULL,
    task_item_code TEXT NOT NULL UNIQUE,
    item_order INTEGER NOT NULL CHECK (item_order >= 1),
    bank_question_id INTEGER,
    question_content_hash TEXT NOT NULL,
    question_snapshot_json TEXT NOT NULL,
    criterion_version_id TEXT NOT NULL,
    criterion_hash TEXT NOT NULL,
    criterion_snapshot_json TEXT NOT NULL,
    recommendation_snapshot_json TEXT NOT NULL,
    CHECK (length(question_content_hash) = 64),
    CHECK (length(criterion_version_id) = 64),
    CHECK (length(criterion_hash) = 64),
    CHECK (
        (typeof(question_snapshot_json) = 'blob' AND substr(question_snapshot_json, 1, 2) = x'1f8b')
        OR json_valid(question_snapshot_json)
    ),
    CHECK (
        (typeof(criterion_snapshot_json) = 'blob' AND substr(criterion_snapshot_json, 1, 2) = x'1f8b')
        OR json_valid(criterion_snapshot_json)
    ),
    CHECK (
        (typeof(recommendation_snapshot_json) = 'blob' AND substr(recommendation_snapshot_json, 1, 2) = x'1f8b')
        OR json_valid(recommendation_snapshot_json)
    ),
    UNIQUE(paper_instance_id, item_order),
    FOREIGN KEY(paper_instance_id)
        REFERENCES personalized_paper_instances(paper_instance_id)
        ON DELETE CASCADE
);

INSERT INTO personalized_paper_items_compressed
SELECT item_id, paper_instance_id, task_item_code, item_order, bank_question_id,
       question_content_hash, question_snapshot_json, criterion_version_id,
       criterion_hash, criterion_snapshot_json, recommendation_snapshot_json
FROM personalized_paper_items;

DROP TABLE personalized_paper_items;
DROP TABLE personalized_paper_instances;
DROP TABLE personalized_recommendation_drafts;
DROP TABLE personalized_recommendation_revisions;
ALTER TABLE personalized_recommendation_revisions_compressed RENAME TO personalized_recommendation_revisions;
ALTER TABLE personalized_recommendation_drafts_compressed RENAME TO personalized_recommendation_drafts;
ALTER TABLE personalized_paper_instances_compressed RENAME TO personalized_paper_instances;
ALTER TABLE personalized_paper_items_compressed RENAME TO personalized_paper_items;

CREATE INDEX idx_personalized_draft_status
ON personalized_recommendation_drafts(status, updated_at, draft_id);
CREATE INDEX idx_personalized_paper_draft_student
ON personalized_paper_instances(draft_id, student_id, series_version);
CREATE INDEX idx_personalized_paper_status
ON personalized_paper_instances(status, updated_at, paper_instance_id);

CREATE TRIGGER recommendation_revision_immutable
BEFORE UPDATE ON personalized_recommendation_revisions
BEGIN
    SELECT RAISE(ABORT, 'recommendation revisions are immutable');
END;

CREATE TRIGGER dv_personalized_recommendation_drafts_ins AFTER INSERT ON personalized_recommendation_drafts FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_drafts_upd AFTER UPDATE ON personalized_recommendation_drafts FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_drafts_del AFTER DELETE ON personalized_recommendation_drafts FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_ins AFTER INSERT ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_upd AFTER UPDATE ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_del AFTER DELETE ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_instances_ins AFTER INSERT ON personalized_paper_instances FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_instances_upd AFTER UPDATE ON personalized_paper_instances FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_instances_del AFTER DELETE ON personalized_paper_instances FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_items_ins AFTER INSERT ON personalized_paper_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_items_upd AFTER UPDATE ON personalized_paper_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_paper_items_del AFTER DELETE ON personalized_paper_items FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
