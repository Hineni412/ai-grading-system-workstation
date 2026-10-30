-- Consumer-owned projections; exam evidence and fitted values remain unchanged.
ALTER TABLE semester_mastery_publications ADD COLUMN value_contexts_blob BLOB;
ALTER TABLE semester_mastery_publications ADD COLUMN assembly_ready INTEGER NOT NULL DEFAULT 0;

CREATE TABLE semester_assembly_cause_questions (
    volume_id TEXT NOT NULL,
    session_id INTEGER NOT NULL,
    question_id TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (volume_id, session_id, question_id),
    FOREIGN KEY (volume_id) REFERENCES semester_mastery_publications(volume_id) ON DELETE CASCADE
);

CREATE TABLE semester_assembly_cause_students (
    volume_id TEXT NOT NULL,
    session_id INTEGER NOT NULL,
    question_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (volume_id, session_id, student_id, question_id),
    FOREIGN KEY (volume_id, session_id, question_id)
        REFERENCES semester_assembly_cause_questions(volume_id, session_id, question_id) ON DELETE CASCADE
);

CREATE TABLE semester_assembly_error_records (
    volume_id TEXT NOT NULL,
    session_id INTEGER NOT NULL,
    student_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    record_order INTEGER NOT NULL,
    kind TEXT,
    category TEXT,
    pattern TEXT,
    pattern_status TEXT,
    step_id TEXT,
    step_ids_json TEXT NOT NULL,
    PRIMARY KEY (volume_id, session_id, student_id, question_id, record_order),
    FOREIGN KEY (volume_id) REFERENCES semester_mastery_publications(volume_id) ON DELETE CASCADE
);
