-- migration-policy: rebuild-tables training_assessment_events
-- Training-paper list summary columns on drafts + manual_start assessment event.
-- Old drafts keep NULL purpose/students_json and stay out of the list.

ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN purpose TEXT
    CHECK (purpose IS NULL OR purpose IN ('training', 'handout'));
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN paper_mode TEXT;
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN question_count INTEGER;
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN students_json TEXT
    CHECK (students_json IS NULL OR json_valid(students_json));
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN dismissed_at TEXT;
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN handout_exported_at TEXT;
ALTER TABLE personalized_recommendation_drafts
    ADD COLUMN handout_export_format TEXT
    CHECK (handout_export_format IS NULL OR handout_export_format IN ('pdf', 'docx'));

CREATE TABLE training_assessment_events_rebuilt (
    event_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    operation_token TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    event_type TEXT NOT NULL
        CHECK (event_type IN ('review_point', 'retry', 'pause', 'resume',
                              'cancel', 'recover', 'manual_start')),
    actor_ref TEXT NOT NULL CHECK (TRIM(actor_ref) <> ''),
    from_review_revision INTEGER NOT NULL
        CHECK (from_review_revision >= 1),
    to_review_revision INTEGER NOT NULL
        CHECK (to_review_revision >= from_review_revision),
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    CHECK (length(event_id) = 64),
    CHECK (length(operation_token) = 32),
    CHECK (length(request_fingerprint) = 64),
    CHECK (json_valid(detail_json)),
    UNIQUE(operation_token),
    FOREIGN KEY(run_id) REFERENCES training_assessment_runs(run_id)
        ON DELETE CASCADE
);

INSERT INTO training_assessment_events_rebuilt
SELECT * FROM training_assessment_events;

DROP TABLE training_assessment_events;
ALTER TABLE training_assessment_events_rebuilt RENAME TO training_assessment_events;

CREATE INDEX idx_training_assessment_event_run
ON training_assessment_events(run_id, created_at);

CREATE TRIGGER dv_training_assessment_events_ins AFTER INSERT ON training_assessment_events FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_training_assessment_events_upd AFTER UPDATE ON training_assessment_events FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_training_assessment_events_del AFTER DELETE ON training_assessment_events FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
