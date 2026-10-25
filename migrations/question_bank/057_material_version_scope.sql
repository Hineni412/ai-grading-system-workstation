-- Progress envelopes do not change teaching materials. Item outputs remain tracked.
DROP TRIGGER IF EXISTS dv_question_analysis_operations_ins;
DROP TRIGGER IF EXISTS dv_question_analysis_operations_upd;
DROP TRIGGER IF EXISTS dv_question_analysis_operations_del;
DROP TRIGGER IF EXISTS dvg_question_analysis_operations_ins;
DROP TRIGGER IF EXISTS dvg_question_analysis_operations_upd;
DROP TRIGGER IF EXISTS dvg_question_analysis_operations_del;

-- No-op writes keep their versions. A changed question advances once per id.
DROP TRIGGER qv_questions_upd;
CREATE TRIGGER qv_questions_upd AFTER UPDATE ON questions FOR EACH ROW
WHEN OLD."id" IS NOT NEW."id"
    OR OLD."paper_id" IS NOT NEW."paper_id"
    OR OLD."question_number" IS NOT NEW."question_number"
    OR OLD."question_type" IS NOT NEW."question_type"
    OR OLD."question_text" IS NOT NEW."question_text"
    OR OLD."answer_text" IS NOT NEW."answer_text"
    OR OLD."source_file" IS NOT NEW."source_file"
    OR OLD."page_range" IS NOT NEW."page_range"
    OR OLD."image_paths" IS NOT NEW."image_paths"
    OR OLD."difficulty" IS NOT NEW."difficulty"
    OR OLD."typicality" IS NOT NEW."typicality"
    OR OLD."reason" IS NOT NEW."reason"
    OR OLD."needs_review" IS NOT NEW."needs_review"
    OR OLD."has_images" IS NOT NEW."has_images"
    OR OLD."needs_image_review" IS NOT NEW."needs_image_review"
    OR OLD."is_deleted" IS NOT NEW."is_deleted"
    OR OLD."deleted_at" IS NOT NEW."deleted_at"
    OR OLD."created_at" IS NOT NEW."created_at"
    OR OLD."updated_at" IS NOT NEW."updated_at"
    OR OLD."paper_delete_operation_id" IS NOT NEW."paper_delete_operation_id"
BEGIN
    INSERT INTO question_versions (question_id, version) VALUES (OLD.id, 1)
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
    INSERT INTO question_versions (question_id, version)
        SELECT NEW.id, 1 WHERE NEW.id IS NOT OLD.id
        ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;

DROP TRIGGER dv_questions_upd;
CREATE TRIGGER dv_questions_upd AFTER UPDATE ON questions FOR EACH ROW
WHEN OLD."id" IS NOT NEW."id"
    OR OLD."paper_id" IS NOT NEW."paper_id"
    OR OLD."question_number" IS NOT NEW."question_number"
    OR OLD."question_type" IS NOT NEW."question_type"
    OR OLD."question_text" IS NOT NEW."question_text"
    OR OLD."answer_text" IS NOT NEW."answer_text"
    OR OLD."source_file" IS NOT NEW."source_file"
    OR OLD."page_range" IS NOT NEW."page_range"
    OR OLD."image_paths" IS NOT NEW."image_paths"
    OR OLD."difficulty" IS NOT NEW."difficulty"
    OR OLD."typicality" IS NOT NEW."typicality"
    OR OLD."reason" IS NOT NEW."reason"
    OR OLD."needs_review" IS NOT NEW."needs_review"
    OR OLD."has_images" IS NOT NEW."has_images"
    OR OLD."needs_image_review" IS NOT NEW."needs_image_review"
    OR OLD."is_deleted" IS NOT NEW."is_deleted"
    OR OLD."deleted_at" IS NOT NEW."deleted_at"
    OR OLD."created_at" IS NOT NEW."created_at"
    OR OLD."updated_at" IS NOT NEW."updated_at"
    OR OLD."paper_delete_operation_id" IS NOT NEW."paper_delete_operation_id"
BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
