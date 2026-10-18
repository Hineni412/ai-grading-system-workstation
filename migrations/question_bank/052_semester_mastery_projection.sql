-- Derived current-semester mastery. Business evidence and frozen papers stay intact.
CREATE TABLE semester_mastery_publications (
    volume_id TEXT PRIMARY KEY,
    source_revision TEXT NOT NULL,
    natural_week INTEGER NOT NULL,
    parameter_version TEXT NOT NULL,
    profile_blob BLOB NOT NULL,
    overview_blob BLOB NOT NULL,
    published_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE semester_mastery_students (
    volume_id TEXT NOT NULL,
    view_kind TEXT NOT NULL CHECK (view_kind IN ('diagnosis', 'overview')),
    student_id TEXT NOT NULL,
    result_blob BLOB NOT NULL,
    PRIMARY KEY (volume_id, view_kind, student_id),
    FOREIGN KEY (volume_id) REFERENCES semester_mastery_publications(volume_id)
        ON DELETE CASCADE
);

CREATE TABLE semester_mastery_values (
    volume_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    stable_key TEXT NOT NULL,
    observation_count INTEGER NOT NULL,
    result_blob BLOB NOT NULL,
    PRIMARY KEY (volume_id, student_id, stable_key),
    FOREIGN KEY (volume_id) REFERENCES semester_mastery_publications(volume_id)
        ON DELETE CASCADE
);

CREATE TABLE semester_mastery_updates (
    volume_id TEXT PRIMARY KEY,
    source_revision TEXT NOT NULL,
    natural_week INTEGER NOT NULL,
    parameter_version TEXT NOT NULL,
    requested_at TEXT NOT NULL DEFAULT (datetime('now'))
);
