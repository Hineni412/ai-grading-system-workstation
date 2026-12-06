-- migration-policy: rebuild-tables evidence_point_knowledge_links
-- Keep the original link order and every row attribute while interning its owning scope.
CREATE TABLE evidence_link_groups (
    group_id INTEGER PRIMARY KEY,
    evidence_version_id TEXT NOT NULL REFERENCES question_solution_evidence_versions(evidence_version_id),
    graph_release_id TEXT NOT NULL REFERENCES knowledge_graph_releases(release_id),
    UNIQUE (evidence_version_id, graph_release_id)
);

CREATE TABLE evidence_point_link_rebuild (
    link_order INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES evidence_link_groups(group_id),
    question_id INTEGER NOT NULL REFERENCES questions(id),
    part_id TEXT NOT NULL,
    evidence_point_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('direct', 'supporting_prerequisite')),
    term_id TEXT NOT NULL,
    stable_key TEXT,
    resolution_status TEXT NOT NULL CHECK (resolution_status IN ('resolved', 'unresolved')),
    weight REAL NOT NULL DEFAULT 1.0,
    source_kind TEXT NOT NULL CHECK (source_kind IN ('link_job', 'migrated_from_embedded', 'teacher')),
    source_reference TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (group_id, evidence_point_id, role, term_id)
);

INSERT INTO evidence_link_groups(evidence_version_id, graph_release_id)
SELECT DISTINCT evidence_version_id, graph_release_id FROM evidence_point_knowledge_links;

INSERT INTO evidence_point_link_rebuild
SELECT l.rowid, g.group_id, l.question_id, l.part_id, l.evidence_point_id, l.role,
       l.term_id, l.stable_key, l.resolution_status, l.weight, l.source_kind, l.source_reference, l.created_at
FROM evidence_point_knowledge_links l
JOIN evidence_link_groups g USING (evidence_version_id, graph_release_id)
ORDER BY l.rowid;

CREATE TEMP TABLE evidence_link_copy_check (matched INTEGER NOT NULL CHECK (matched = 1));
INSERT INTO evidence_link_copy_check
SELECT (SELECT COUNT(*) FROM evidence_point_knowledge_links) = (SELECT COUNT(*) FROM evidence_point_link_rebuild)
   AND NOT EXISTS (
    SELECT 1 FROM evidence_point_knowledge_links l
    WHERE NOT EXISTS (
        SELECT 1 FROM evidence_point_link_rebuild n JOIN evidence_link_groups g USING (group_id)
        WHERE n.link_order = l.rowid AND g.evidence_version_id = l.evidence_version_id
          AND g.graph_release_id = l.graph_release_id AND n.question_id = l.question_id
          AND n.part_id = l.part_id AND n.evidence_point_id = l.evidence_point_id
          AND n.role = l.role AND n.term_id = l.term_id AND n.stable_key IS l.stable_key
          AND n.resolution_status = l.resolution_status AND n.weight = l.weight
          AND n.source_kind = l.source_kind AND n.source_reference = l.source_reference AND n.created_at = l.created_at
    )
);

DROP VIEW effective_evidence_point_knowledge_links;
DROP TABLE evidence_point_knowledge_links;
ALTER TABLE evidence_point_link_rebuild RENAME TO evidence_point_knowledge_links;

CREATE INDEX idx_epkl_question ON evidence_point_knowledge_links(question_id, group_id);
CREATE INDEX idx_epkl_stable_key ON evidence_point_knowledge_links(stable_key, group_id);

CREATE VIEW own_evidence_point_knowledge_links AS
SELECT l.link_order, g.evidence_version_id, l.question_id, l.part_id, l.evidence_point_id,
       g.graph_release_id, l.role, l.term_id, l.stable_key, l.resolution_status, l.weight,
       l.source_kind, l.source_reference, l.created_at
FROM evidence_link_groups g JOIN evidence_point_knowledge_links l USING (group_id);

CREATE VIEW effective_evidence_point_knowledge_links AS
SELECT * FROM own_evidence_point_knowledge_links
UNION ALL
SELECT l.link_order, s.evidence_version_id, l.question_id, l.part_id, l.evidence_point_id,
       s.graph_release_id, l.role, l.term_id, l.stable_key, l.resolution_status, l.weight,
       l.source_kind, COALESCE(s.source_reference, l.source_reference), s.created_at
FROM evidence_link_release_sources s
JOIN evidence_link_groups g ON g.evidence_version_id = s.evidence_version_id
                           AND g.graph_release_id = s.source_release_id
JOIN evidence_point_knowledge_links l ON l.group_id = g.group_id
WHERE NOT EXISTS (
    SELECT 1 FROM evidence_link_groups own JOIN evidence_point_knowledge_links member USING (group_id)
    WHERE own.evidence_version_id = s.evidence_version_id AND own.graph_release_id = s.graph_release_id
)
AND (s.allowed_keys_json IS NULL OR l.stable_key IN (SELECT value FROM json_each(s.allowed_keys_json)))
AND (s.effective_only = 0 OR l.source_kind = 'link_job' OR NOT EXISTS (
    SELECT 1 FROM evidence_point_knowledge_links preferred
    WHERE preferred.group_id = l.group_id AND preferred.evidence_point_id = l.evidence_point_id
      AND preferred.source_kind = 'link_job'
));

CREATE TRIGGER evidence_link_groups_identity BEFORE UPDATE ON evidence_link_groups BEGIN
    SELECT RAISE(ABORT, 'evidence link group is immutable');
END;

CREATE TRIGGER evidence_link_groups_prune AFTER DELETE ON evidence_point_knowledge_links
WHEN NOT EXISTS (SELECT 1 FROM evidence_point_knowledge_links WHERE group_id = OLD.group_id) BEGIN
    DELETE FROM evidence_link_groups WHERE group_id = OLD.group_id;
END;

CREATE TRIGGER dv_evidence_point_knowledge_links_ins AFTER INSERT ON evidence_point_knowledge_links BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_evidence_point_knowledge_links_upd AFTER UPDATE ON evidence_point_knowledge_links BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;
CREATE TRIGGER dv_evidence_point_knowledge_links_del AFTER DELETE ON evidence_point_knowledge_links BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'materials';
END;

CREATE TRIGGER qv_evidence_point_knowledge_links_ins AFTER INSERT ON evidence_point_knowledge_links BEGIN
    INSERT INTO question_versions(question_id, version) VALUES (NEW.question_id, 1)
    ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_evidence_point_knowledge_links_upd AFTER UPDATE ON evidence_point_knowledge_links BEGIN
    INSERT INTO question_versions(question_id, version) VALUES (OLD.question_id, 1)
    ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
    INSERT INTO question_versions(question_id, version) VALUES (NEW.question_id, 1)
    ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
CREATE TRIGGER qv_evidence_point_knowledge_links_del AFTER DELETE ON evidence_point_knowledge_links BEGIN
    INSERT INTO question_versions(question_id, version) VALUES (OLD.question_id, 1)
    ON CONFLICT(question_id) DO UPDATE SET version = version + 1;
END;
