-- 跨题词表只收录已审核的条目。答卷、学生归属和具体表现保留在场次。
CREATE TABLE standard_causes (
    cause_id TEXT PRIMARY KEY NOT NULL,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    definition TEXT NOT NULL,
    exclusions TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL CHECK (json_type(aliases_json) = 'array'),
    targets_json TEXT NOT NULL CHECK (json_type(targets_json) = 'array'),
    UNIQUE (category, name)
);

-- 对历史分组的明确裁决。指纹随原分组的证据或名称变化，不能套到重批的答卷。
CREATE TABLE cause_group_reviews (
    session_id INTEGER NOT NULL,
    question_ref TEXT NOT NULL,
    group_digest TEXT NOT NULL,
    cause_id TEXT REFERENCES standard_causes(cause_id),
    decision TEXT NOT NULL CHECK (decision IN ('link', 'reject')),
    CHECK ((decision = 'link') = (cause_id IS NOT NULL)),
    PRIMARY KEY (session_id, question_ref, group_digest)
);

ALTER TABLE semester_assembly_error_records ADD COLUMN standard_cause_id TEXT;

CREATE TRIGGER dv_standard_causes_ins AFTER INSERT ON standard_causes FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER dv_standard_causes_upd AFTER UPDATE ON standard_causes FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER dv_standard_causes_del AFTER DELETE ON standard_causes FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER dv_cause_group_reviews_ins AFTER INSERT ON cause_group_reviews FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER dv_cause_group_reviews_upd AFTER UPDATE ON cause_group_reviews FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER dv_cause_group_reviews_del AFTER DELETE ON cause_group_reviews FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
