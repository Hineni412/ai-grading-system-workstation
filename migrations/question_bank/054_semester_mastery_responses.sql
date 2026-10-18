-- Saved semester page responses; a new publication replaces them.
CREATE TABLE semester_mastery_responses (
    volume_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    validity TEXT NOT NULL,
    content BLOB NOT NULL,
    PRIMARY KEY (volume_id, request_key),
    FOREIGN KEY (volume_id) REFERENCES semester_mastery_publications(volume_id)
        ON DELETE CASCADE
);
