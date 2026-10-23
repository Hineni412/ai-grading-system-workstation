-- Imported scores remain in the existing result/teacher-lock tables.
CREATE TABLE import_answer_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES grading_sessions(id) ON DELETE CASCADE,
    upload_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    image_path TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    student_id INTEGER REFERENCES students(id) ON DELETE SET NULL,
    regions_json TEXT NOT NULL DEFAULT '[]',
    revision INTEGER NOT NULL DEFAULT 1,
    UNIQUE(session_id, upload_id, page_number)
);
CREATE INDEX idx_import_pages_student ON import_answer_pages(session_id, student_id, id);
CREATE TABLE import_answer_diagnostics (
    session_id INTEGER NOT NULL REFERENCES grading_sessions(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    question_id TEXT NOT NULL,
    question_type TEXT NOT NULL,
    source_revision TEXT NOT NULL,
    source_json TEXT NOT NULL,
    criteria_json TEXT NOT NULL,
    candidate_json TEXT,
    teacher_json TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    usable INTEGER NOT NULL DEFAULT 0,
    is_wrong INTEGER NOT NULL DEFAULT 0,
    review_reason TEXT NOT NULL DEFAULT '',
    job_id INTEGER,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY(session_id, student_id, question_id)
);
CREATE INDEX idx_import_diagnosis_queue ON import_answer_diagnostics(session_id, state, student_id, question_id);
CREATE INDEX idx_import_diagnosis_evidence ON import_answer_diagnostics(student_id, session_id, usable, is_wrong);
CREATE TABLE import_fill_checks (
    session_id INTEGER NOT NULL REFERENCES grading_sessions(id) ON DELETE CASCADE,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    scope_id TEXT NOT NULL,
    question_ids_json TEXT NOT NULL,
    official_score REAL,
    check_score REAL,
    difference REAL,
    source_revision TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    confirmed_revision INTEGER,
    PRIMARY KEY(session_id, student_id, scope_id)
);
CREATE TRIGGER dv_import_diagnoses_ins AFTER INSERT ON import_answer_diagnostics BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;
CREATE TRIGGER dv_import_diagnoses_upd AFTER UPDATE ON import_answer_diagnostics BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;
CREATE TRIGGER dv_import_diagnoses_del AFTER DELETE ON import_answer_diagnostics BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;
