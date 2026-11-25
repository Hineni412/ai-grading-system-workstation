CREATE TABLE essay_task_records (
    id INTEGER PRIMARY KEY,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    source_hash TEXT NOT NULL,
    layout TEXT NOT NULL,
    parts TEXT NOT NULL,
    summary TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(question_id, source_hash, layout)
);
CREATE UNIQUE INDEX idx_essay_task_current ON essay_task_records(question_id) WHERE active=1;
CREATE TABLE essay_task_hits (
    record_id INTEGER NOT NULL REFERENCES essay_task_records(id) ON DELETE CASCADE,
    term TEXT NOT NULL,
    whole INTEGER NOT NULL,
    labels TEXT NOT NULL,
    PRIMARY KEY(record_id,term)
);
CREATE INDEX idx_essay_task_lookup ON essay_task_hits(term,whole,record_id);
INSERT OR IGNORE INTO data_versions(domain,version) VALUES ('essay_tasks',0);
CREATE TRIGGER essay_task_insert AFTER INSERT ON essay_task_records BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='essay_tasks';
    INSERT INTO question_versions(question_id,version) VALUES(NEW.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER essay_task_content_revision_insert AFTER INSERT ON question_content_revisions BEGIN
    UPDATE essay_task_records SET active=0 WHERE question_id=NEW.question_id AND active=1;
END;
CREATE TRIGGER essay_task_content_revision_update AFTER UPDATE OF content_revision,state ON question_content_revisions
WHEN OLD.content_revision IS NOT NEW.content_revision OR OLD.state IS NOT NEW.state BEGIN
    UPDATE essay_task_records SET active=0 WHERE question_id=NEW.question_id AND active=1;
END;
CREATE TRIGGER essay_task_content_revision_delete AFTER DELETE ON question_content_revisions BEGIN
    UPDATE essay_task_records SET active=0 WHERE question_id=OLD.question_id AND active=1;
END;
CREATE TRIGGER essay_task_update AFTER UPDATE ON essay_task_records BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='essay_tasks';
    INSERT INTO question_versions(question_id,version) VALUES(NEW.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER essay_task_content_changed AFTER UPDATE OF question_text,answer_text,question_type,image_paths ON questions
WHEN OLD.question_text IS NOT NEW.question_text OR OLD.answer_text IS NOT NEW.answer_text
  OR OLD.question_type IS NOT NEW.question_type OR OLD.image_paths IS NOT NEW.image_paths BEGIN
    UPDATE essay_task_records SET active=0 WHERE question_id=NEW.id AND active=1;
END;
