-- Per-session change counters for semester publications; no evidence or scores are rewritten.
INSERT INTO data_versions(domain,version) VALUES('mastery-tracking',1),('mastery-global',0);
CREATE TRIGGER ms_grading_sessions_insert AFTER INSERT ON grading_sessions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.id,1 WHERE NEW.id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_sessions_update AFTER UPDATE ON grading_sessions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.id,1 WHERE OLD.id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.id,1 WHERE NEW.id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_sessions_delete AFTER DELETE ON grading_sessions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.id,1 WHERE OLD.id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_results_insert AFTER INSERT ON session_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_results_update AFTER UPDATE ON session_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_results_delete AFTER DELETE ON session_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_attendance_insert AFTER INSERT ON session_attendance BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_attendance_update AFTER UPDATE ON session_attendance BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_attendance_delete AFTER DELETE ON session_attendance BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_details_insert AFTER INSERT ON session_details BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM session_results WHERE id=NEW.result_id),1 WHERE (SELECT session_id FROM session_results WHERE id=NEW.result_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_details_update AFTER UPDATE ON session_details BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM session_results WHERE id=OLD.result_id),1 WHERE (SELECT session_id FROM session_results WHERE id=OLD.result_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM session_results WHERE id=NEW.result_id),1 WHERE (SELECT session_id FROM session_results WHERE id=NEW.result_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_details_delete AFTER DELETE ON session_details BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM session_results WHERE id=OLD.result_id),1 WHERE (SELECT session_id FROM session_results WHERE id=OLD.result_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_exam_papers_insert AFTER INSERT ON exam_papers BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_exam_papers_update AFTER UPDATE ON exam_papers BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_exam_papers_delete AFTER DELETE ON exam_papers BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_answer_regions_insert AFTER INSERT ON answer_regions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_answer_regions_update AFTER UPDATE ON answer_regions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_answer_regions_delete AFTER DELETE ON answer_regions BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_templates_insert AFTER INSERT ON session_templates BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_templates_update AFTER UPDATE ON session_templates BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_session_templates_delete AFTER DELETE ON session_templates BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_teacher_score_locks_insert AFTER INSERT ON teacher_score_locks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_teacher_score_locks_update AFTER UPDATE ON teacher_score_locks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_teacher_score_locks_delete AFTER DELETE ON teacher_score_locks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_annotated_results_insert AFTER INSERT ON annotated_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_annotated_results_update AFTER UPDATE ON annotated_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_annotated_results_delete AFTER DELETE ON annotated_results BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_runs_insert AFTER INSERT ON grading_runs BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_runs_update AFTER UPDATE ON grading_runs BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_runs_delete AFTER DELETE ON grading_runs BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_run_items_insert AFTER INSERT ON grading_run_items BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM grading_runs WHERE id=NEW.run_id),1 WHERE (SELECT session_id FROM grading_runs WHERE id=NEW.run_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_run_items_update AFTER UPDATE ON grading_run_items BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM grading_runs WHERE id=OLD.run_id),1 WHERE (SELECT session_id FROM grading_runs WHERE id=OLD.run_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM grading_runs WHERE id=NEW.run_id),1 WHERE (SELECT session_id FROM grading_runs WHERE id=NEW.run_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_grading_run_items_delete AFTER DELETE ON grading_run_items BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || (SELECT session_id FROM grading_runs WHERE id=OLD.run_id),1 WHERE (SELECT session_id FROM grading_runs WHERE id=OLD.run_id) IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_pages_insert AFTER INSERT ON import_answer_pages BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_pages_update AFTER UPDATE ON import_answer_pages BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_pages_delete AFTER DELETE ON import_answer_pages BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_diagnostics_insert AFTER INSERT ON import_answer_diagnostics BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_diagnostics_update AFTER UPDATE ON import_answer_diagnostics BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_answer_diagnostics_delete AFTER DELETE ON import_answer_diagnostics BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_fill_checks_insert AFTER INSERT ON import_fill_checks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_fill_checks_update AFTER UPDATE ON import_fill_checks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || NEW.session_id,1 WHERE NEW.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_import_fill_checks_delete AFTER DELETE ON import_fill_checks BEGIN
  INSERT INTO data_versions(domain,version) SELECT 'mastery-session:' || OLD.session_id,1 WHERE OLD.session_id IS NOT NULL
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_students_insert AFTER INSERT ON students BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_students_update AFTER UPDATE ON students BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_students_delete AFTER DELETE ON students BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_app_settings_insert AFTER INSERT ON app_settings BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_app_settings_update AFTER UPDATE ON app_settings BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;

CREATE TRIGGER ms_app_settings_delete AFTER DELETE ON app_settings BEGIN
  INSERT INTO data_versions(domain,version) VALUES('mastery-global',1)
  ON CONFLICT(domain) DO UPDATE SET version=version+1;
END;
