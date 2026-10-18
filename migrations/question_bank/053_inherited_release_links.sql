-- New publications share immutable older link groups. Existing rows stay intact.
CREATE TABLE evidence_link_release_sources (
    evidence_version_id TEXT NOT NULL REFERENCES question_solution_evidence_versions(evidence_version_id),
    question_id INTEGER NOT NULL REFERENCES questions(id),
    graph_release_id TEXT NOT NULL REFERENCES knowledge_graph_releases(release_id),
    source_release_id TEXT NOT NULL REFERENCES knowledge_graph_releases(release_id),
    allowed_keys_json TEXT CHECK (allowed_keys_json IS NULL OR json_valid(allowed_keys_json)),
    effective_only INTEGER NOT NULL CHECK (effective_only IN (0, 1)),
    source_reference TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (evidence_version_id, graph_release_id),
    CHECK (graph_release_id <> source_release_id)
);
CREATE INDEX idx_release_link_sources_question ON evidence_link_release_sources(question_id);

CREATE VIEW effective_evidence_point_knowledge_links AS
SELECT rowid AS link_order, evidence_version_id, question_id, part_id, evidence_point_id,
       graph_release_id, role, term_id, stable_key, resolution_status, weight,
       source_kind, source_reference, created_at
FROM evidence_point_knowledge_links
UNION ALL
SELECT l.rowid, l.evidence_version_id, l.question_id, l.part_id, l.evidence_point_id,
       s.graph_release_id, l.role, l.term_id, l.stable_key, l.resolution_status, l.weight,
       l.source_kind, COALESCE(s.source_reference, l.source_reference), s.created_at
FROM evidence_link_release_sources s
JOIN evidence_point_knowledge_links l
  ON l.evidence_version_id=s.evidence_version_id AND l.graph_release_id=s.source_release_id
WHERE NOT EXISTS (
    SELECT 1 FROM evidence_point_knowledge_links own
    WHERE own.evidence_version_id=s.evidence_version_id AND own.graph_release_id=s.graph_release_id
)
AND (s.allowed_keys_json IS NULL OR l.stable_key IN (SELECT value FROM json_each(s.allowed_keys_json)))
AND (s.effective_only=0 OR l.source_kind='link_job' OR NOT EXISTS (
    SELECT 1 FROM evidence_point_knowledge_links preferred
    WHERE preferred.evidence_version_id=l.evidence_version_id AND preferred.graph_release_id=l.graph_release_id
      AND preferred.evidence_point_id=l.evidence_point_id AND preferred.source_kind='link_job'
));

CREATE TRIGGER dv_evidence_link_release_sources_ins AFTER INSERT ON evidence_link_release_sources BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='materials';
END;
CREATE TRIGGER dv_evidence_link_release_sources_upd AFTER UPDATE ON evidence_link_release_sources BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='materials';
END;
CREATE TRIGGER dv_evidence_link_release_sources_del AFTER DELETE ON evidence_link_release_sources BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='materials';
END;
CREATE TRIGGER qv_evidence_link_release_sources_ins AFTER INSERT ON evidence_link_release_sources BEGIN
    INSERT INTO question_versions(question_id,version) VALUES(NEW.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER qv_evidence_link_release_sources_upd AFTER UPDATE ON evidence_link_release_sources BEGIN
    INSERT INTO question_versions(question_id,version) VALUES(OLD.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
    INSERT INTO question_versions(question_id,version) VALUES(NEW.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
END;
CREATE TRIGGER qv_evidence_link_release_sources_del AFTER DELETE ON evidence_link_release_sources BEGIN
    INSERT INTO question_versions(question_id,version) VALUES(OLD.question_id,1)
    ON CONFLICT(question_id) DO UPDATE SET version=version+1;
END;
