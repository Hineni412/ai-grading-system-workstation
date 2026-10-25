-- Analysis ledgers retain status, recovery and usage records. Only their
-- saved teaching outputs (tags, evidence and criteria) invalidate materials.
DROP TRIGGER IF EXISTS dv_question_analysis_requests_ins;
DROP TRIGGER IF EXISTS dv_question_analysis_requests_upd;
DROP TRIGGER IF EXISTS dv_question_analysis_requests_del;
DROP TRIGGER IF EXISTS qv_question_analysis_requests_ins;
DROP TRIGGER IF EXISTS qv_question_analysis_requests_upd;
DROP TRIGGER IF EXISTS qv_question_analysis_requests_del;
DROP TRIGGER IF EXISTS qvg_question_analysis_requests_ins;
DROP TRIGGER IF EXISTS qvg_question_analysis_requests_upd;
DROP TRIGGER IF EXISTS qvg_question_analysis_requests_del;

DROP TRIGGER IF EXISTS dv_question_analysis_items_ins;
DROP TRIGGER IF EXISTS dv_question_analysis_items_upd;
DROP TRIGGER IF EXISTS dv_question_analysis_items_del;
DROP TRIGGER IF EXISTS qv_question_analysis_items_ins;
DROP TRIGGER IF EXISTS qv_question_analysis_items_upd;
DROP TRIGGER IF EXISTS qv_question_analysis_items_del;
