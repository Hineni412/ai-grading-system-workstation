-- Fine revisions accompany the original mastery counters. Session 0 is the roster.
-- An increase in the coarse counter without a matching fine change requires a full publish.
CREATE TABLE semester_student_revisions (
    session_id INTEGER NOT NULL,
    student_id INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (session_id, student_id)
) WITHOUT ROWID;

CREATE INDEX idx_semester_student_revision
ON semester_student_revisions(session_id, revision);

CREATE VIEW semester_student_change AS
SELECT session_id, student_id FROM semester_student_revisions WHERE 0;

CREATE TRIGGER semester_student_change_insert INSTEAD OF INSERT ON semester_student_change
WHEN NEW.session_id IS NOT NULL AND NEW.student_id IS NOT NULL BEGIN
    INSERT INTO data_versions(domain, version) VALUES('mastery-students:' || NEW.session_id, 1)
    ON CONFLICT(domain) DO UPDATE SET version=version+1;
    INSERT INTO semester_student_revisions(session_id,student_id,revision)
    SELECT NEW.session_id,NEW.student_id,version FROM data_versions
    WHERE domain='mastery-students:' || NEW.session_id
    ON CONFLICT(session_id,student_id) DO UPDATE SET revision=excluded.revision;
END;

CREATE TRIGGER semester_students_insert AFTER INSERT ON students BEGIN
    INSERT INTO semester_student_change SELECT 0,NEW.id;
END;

CREATE TRIGGER semester_students_update AFTER UPDATE ON students BEGIN
    INSERT INTO semester_student_change SELECT 0,NEW.id;
END;

CREATE TRIGGER semester_students_delete AFTER DELETE ON students BEGIN
    INSERT INTO semester_student_change SELECT 0,OLD.id;
END;

CREATE TRIGGER semester_session_results_insert AFTER INSERT ON session_results BEGIN
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_session_results_update AFTER UPDATE ON session_results BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_session_results_delete AFTER DELETE ON session_results BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
END;

CREATE TRIGGER semester_session_details_insert AFTER INSERT ON session_details BEGIN
    INSERT INTO semester_student_change SELECT session_id,student_id FROM session_results WHERE id=NEW.result_id;
END;

CREATE TRIGGER semester_session_details_update AFTER UPDATE ON session_details BEGIN
    INSERT INTO semester_student_change SELECT session_id,student_id FROM session_results WHERE id=OLD.result_id;
    INSERT INTO semester_student_change SELECT session_id,student_id FROM session_results WHERE id=NEW.result_id;
END;

CREATE TRIGGER semester_session_details_delete AFTER DELETE ON session_details BEGIN
    INSERT INTO semester_student_change SELECT session_id,student_id FROM session_results WHERE id=OLD.result_id;
END;

CREATE TRIGGER semester_teacher_score_locks_insert AFTER INSERT ON teacher_score_locks BEGIN
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_teacher_score_locks_update AFTER UPDATE ON teacher_score_locks BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_teacher_score_locks_delete AFTER DELETE ON teacher_score_locks BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
END;

CREATE TRIGGER semester_session_attendance_insert AFTER INSERT ON session_attendance BEGIN
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_session_attendance_update AFTER UPDATE ON session_attendance BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_session_attendance_delete AFTER DELETE ON session_attendance BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
END;

CREATE TRIGGER semester_import_answer_diagnostics_insert AFTER INSERT ON import_answer_diagnostics BEGIN
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_import_answer_diagnostics_update AFTER UPDATE ON import_answer_diagnostics BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_import_answer_diagnostics_delete AFTER DELETE ON import_answer_diagnostics BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
END;

CREATE TRIGGER semester_import_fill_checks_insert AFTER INSERT ON import_fill_checks BEGIN
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_import_fill_checks_update AFTER UPDATE ON import_fill_checks BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
    INSERT INTO semester_student_change SELECT NEW.session_id,NEW.student_id;
END;

CREATE TRIGGER semester_import_fill_checks_delete AFTER DELETE ON import_fill_checks BEGIN
    INSERT INTO semester_student_change SELECT OLD.session_id,OLD.student_id;
END;
