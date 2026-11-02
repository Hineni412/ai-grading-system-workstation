-- Contextual knowledge-point observations. No readers or automatic activation.
CREATE TABLE knowledge_map_batches (
    batch_id TEXT PRIMARY KEY,
    graph_release_id TEXT NOT NULL REFERENCES knowledge_graph_releases(release_id),
    taxonomy_revision INTEGER NOT NULL CHECK (taxonomy_revision > 0),
    source_audit_at TEXT NOT NULL,
    source_versions_json TEXT NOT NULL CHECK (json_valid(source_versions_json)),
    review_record_json TEXT NOT NULL CHECK (json_valid(review_record_json)),
    summary_json TEXT NOT NULL CHECK (json_valid(summary_json)),
    status TEXT NOT NULL DEFAULT 'inactive'
        CHECK (status IN ('inactive', 'active', 'withdrawn')),
    revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
    imported_by TEXT NOT NULL,
    backup_path TEXT NOT NULL,
    withdrawn_by TEXT,
    withdrawal_note TEXT,
    withdrawn_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    CHECK (TRIM(batch_id) <> ''),
    CHECK (TRIM(imported_by) <> '')
);
CREATE UNIQUE INDEX uq_knowledge_map_active_release
    ON knowledge_map_batches(graph_release_id) WHERE status='active';

CREATE TABLE knowledge_map_links (
    batch_id TEXT NOT NULL REFERENCES knowledge_map_batches(batch_id),
    relation_id TEXT NOT NULL,
    source_key TEXT NOT NULL REFERENCES knowledge_tag_identities(stable_key),
    target_key TEXT NOT NULL REFERENCES knowledge_tag_identities(stable_key),
    relation_kind TEXT NOT NULL CHECK (relation_kind IN ('co', 'step', 'support')),
    scope_note TEXT NOT NULL,
    original_status TEXT NOT NULL CHECK (original_status IN ('adopt', 'review')),
    decision_kind TEXT NOT NULL
        CHECK (decision_kind IN ('rule_recommended', 'teacher_batch_passed')),
    original_note TEXT NOT NULL,
    original_flags_json TEXT NOT NULL CHECK (json_valid(original_flags_json)),
    source_question_count INTEGER NOT NULL CHECK (source_question_count > 0),
    source_record_count INTEGER NOT NULL CHECK (source_record_count > 0),
    pair_key TEXT NOT NULL,
    pair_question_count INTEGER NOT NULL CHECK (pair_question_count > 0),
    PRIMARY KEY (batch_id, relation_id),
    CHECK (source_key <> target_key),
    CHECK (relation_kind <> 'co' OR source_key < target_key)
);
CREATE INDEX idx_knowledge_map_source ON knowledge_map_links(batch_id, source_key);
CREATE INDEX idx_knowledge_map_target ON knowledge_map_links(batch_id, target_key);
CREATE INDEX idx_knowledge_map_pair ON knowledge_map_links(batch_id, pair_key);

-- Historical locators deliberately do not constrain deletion of questions or
-- criterion versions. The original question workflows retain their semantics.
CREATE TABLE knowledge_map_link_sources (
    batch_id TEXT NOT NULL,
    relation_id TEXT NOT NULL,
    question_id INTEGER NOT NULL CHECK (question_id > 0),
    from_point_id TEXT NOT NULL,
    to_point_id TEXT NOT NULL,
    basis TEXT NOT NULL CHECK (basis IN ('co_point', 'co_part', 'step', 'support')),
    from_part_no INTEGER NOT NULL CHECK (from_part_no > 0),
    from_point_no INTEGER NOT NULL CHECK (from_point_no > 0),
    to_part_no INTEGER NOT NULL CHECK (to_part_no > 0),
    to_point_no INTEGER NOT NULL CHECK (to_point_no > 0),
    criterion_version_id TEXT NOT NULL,
    evidence_version_id TEXT NOT NULL,
    criterion_status TEXT NOT NULL,
    origins_json TEXT NOT NULL CHECK (json_valid(origins_json)),
    source_flags_json TEXT NOT NULL CHECK (json_valid(source_flags_json)),
    PRIMARY KEY (batch_id, relation_id, question_id, from_point_id, to_point_id, basis),
    FOREIGN KEY (batch_id, relation_id)
        REFERENCES knowledge_map_links(batch_id, relation_id)
);
CREATE INDEX idx_knowledge_map_question
    ON knowledge_map_link_sources(batch_id, question_id);
