-- 导入表纳入 results 数据版本：覆盖检查要求每张表都有 dv_<表>_<ins|upd|del>，
-- 缺一个就整库回退提交编号，任务进度写入也会被当成数据变化。

DROP TRIGGER IF EXISTS dv_import_diagnoses_ins;
DROP TRIGGER IF EXISTS dv_import_diagnoses_upd;
DROP TRIGGER IF EXISTS dv_import_diagnoses_del;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_diagnostics_ins AFTER INSERT ON import_answer_diagnostics FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_diagnostics_upd AFTER UPDATE ON import_answer_diagnostics FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_diagnostics_del AFTER DELETE ON import_answer_diagnostics FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_pages_ins AFTER INSERT ON import_answer_pages FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_pages_upd AFTER UPDATE ON import_answer_pages FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_answer_pages_del AFTER DELETE ON import_answer_pages FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_fill_checks_ins AFTER INSERT ON import_fill_checks FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_fill_checks_upd AFTER UPDATE ON import_fill_checks FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;

CREATE TRIGGER IF NOT EXISTS dv_import_fill_checks_del AFTER DELETE ON import_fill_checks FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'results';
END;
