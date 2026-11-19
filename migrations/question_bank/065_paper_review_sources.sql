-- Paper review reads link scopes and dated training evidence without frozen bodies.
CREATE INDEX idx_grading_link_integer_session ON grading_question_links(
    CAST(grading_session_id AS INTEGER), status
);

ALTER TABLE training_evidence_records ADD COLUMN mastery_volume_id TEXT;
ALTER TABLE training_evidence_records ADD COLUMN mastery_session_ids_json TEXT;
CREATE INDEX idx_training_evidence_mastery_scope ON training_evidence_records(
    COALESCE(julianday(occurred_at), 0)
) WHERE status='active' AND mastery_volume_id IS NULL;

-- The section fallback can use parent relations from prior graph releases.
INSERT INTO data_versions(domain, version) VALUES('paper_review_parents',0);
CREATE TRIGGER paper_review_parent_insert AFTER INSERT ON knowledge_graph_release_relations
WHEN NEW.relation_type='parent' BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='paper_review_parents';
END;
CREATE TRIGGER paper_review_parent_update AFTER UPDATE ON knowledge_graph_release_relations
WHEN (OLD.relation_type='parent' OR NEW.relation_type='parent')
 AND (OLD.release_id IS NOT NEW.release_id OR OLD.relation_type IS NOT NEW.relation_type
      OR OLD.source_key IS NOT NEW.source_key OR OLD.target_key IS NOT NEW.target_key) BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='paper_review_parents';
END;
CREATE TRIGGER paper_review_parent_delete AFTER DELETE ON knowledge_graph_release_relations
WHEN OLD.relation_type='parent' BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='paper_review_parents';
END;

-- A change at t advances every cutoff at or after t. Future markers are
-- superseded by this revision; earlier cutoffs keep their previous revision.
INSERT INTO data_versions(domain, version) VALUES('paper_review_training',0);
CREATE TABLE paper_review_training_revisions (
    scope TEXT NOT NULL,
    occurred_us INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY(scope, occurred_us)
) WITHOUT ROWID;
CREATE TRIGGER paper_review_training_revision_insert BEFORE INSERT ON paper_review_training_revisions BEGIN
    DELETE FROM paper_review_training_revisions WHERE scope=NEW.scope AND occurred_us>=NEW.occurred_us;
END;

CREATE VIEW paper_review_training_change AS
SELECT mastery_volume_id AS volume, mastery_session_ids_json AS sessions, occurred_at
FROM training_evidence_records WHERE 0;

CREATE TRIGGER paper_review_training_change_insert INSTEAD OF INSERT ON paper_review_training_change
WHEN NEW.volume IS NOT NULL BEGIN
    UPDATE data_versions SET version=version+1 WHERE domain='paper_review_training';
    INSERT INTO paper_review_training_revisions(scope,occurred_us,revision)
    SELECT scope,occurred_us,revision FROM (
        WITH
        targets(scope) AS (
            SELECT 'volume:' || NEW.volume WHERE NEW.volume<>''
            UNION
            SELECT 'session:' || value FROM json_each(COALESCE(NEW.sessions,'[]')) WHERE NEW.volume=''
        ),
        timestamp(raw) AS (SELECT trim(NEW.occurred_at)),
        zone(raw, suffix, strip) AS (
            SELECT raw,
                   CASE WHEN substr(raw,-6,1) IN ('+','-') AND substr(raw,-3,1)=':' THEN substr(raw,-6)
                        WHEN substr(raw,-1)='Z' THEN '+00:00' ELSE '+08:00' END,
                   CASE WHEN substr(raw,-6,1) IN ('+','-') AND substr(raw,-3,1)=':' THEN 6
                        WHEN substr(raw,-1)='Z' THEN 1 ELSE 0 END
            FROM timestamp
        ),
        parts(body, suffix) AS (SELECT substr(raw,1,length(raw)-strip), suffix FROM zone),
        epoch(second, fraction) AS (
            SELECT CASE WHEN length(body)=10 THEN unixepoch(body || 'T00:00:00' || suffix)
                        WHEN length(body)=19 OR (substr(body,20,1)='.' AND length(body)>20
                            AND substr(body,21) NOT GLOB '*[^0-9]*')
                        THEN unixepoch(substr(body,1,10) || 'T' || substr(body,12,8) || suffix) END,
                   CAST(substr(substr(body,21) || '000000',1,6) AS INTEGER)
            FROM parts
        )
        SELECT scope,max(0,COALESCE((second+62135596800)*1000000+fraction,0)) AS occurred_us,
               version AS revision
        FROM targets CROSS JOIN epoch CROSS JOIN data_versions
        WHERE domain='paper_review_training'
    );
END;

CREATE TRIGGER paper_review_training_insert AFTER INSERT ON training_evidence_records
WHEN NEW.status='active' BEGIN
    INSERT INTO paper_review_training_change VALUES(NEW.mastery_volume_id,NEW.mastery_session_ids_json,NEW.occurred_at);
END;

CREATE TRIGGER paper_review_training_update AFTER UPDATE ON training_evidence_records
WHEN (OLD.status='active' OR NEW.status='active')
 AND (OLD.status IS NOT NEW.status OR OLD.student_id IS NOT NEW.student_id
      OR OLD.stable_key IS NOT NEW.stable_key OR OLD.occurred_at IS NOT NEW.occurred_at
      OR OLD.source_review_revision IS NOT NEW.source_review_revision OR OLD.payload_hash IS NOT NEW.payload_hash
      OR OLD.criterion_version_id IS NOT NEW.criterion_version_id OR OLD.final_points_json IS NOT NEW.final_points_json
      OR OLD.source_json IS NOT NEW.source_json OR OLD.mastery_volume_id IS NOT NEW.mastery_volume_id
      OR OLD.mastery_session_ids_json IS NOT NEW.mastery_session_ids_json) BEGIN
    INSERT INTO paper_review_training_change
    SELECT OLD.mastery_volume_id,OLD.mastery_session_ids_json,OLD.occurred_at
    WHERE OLD.status='active' AND (NEW.status<>'active' OR OLD.occurred_at IS NOT NEW.occurred_at
        OR OLD.mastery_volume_id IS NOT NEW.mastery_volume_id
        OR OLD.mastery_session_ids_json IS NOT NEW.mastery_session_ids_json);
    INSERT INTO paper_review_training_change
    SELECT NEW.mastery_volume_id,NEW.mastery_session_ids_json,NEW.occurred_at WHERE NEW.status='active';
END;

CREATE TRIGGER paper_review_training_delete AFTER DELETE ON training_evidence_records
WHEN OLD.status='active' BEGIN
    INSERT INTO paper_review_training_change VALUES(OLD.mastery_volume_id,OLD.mastery_session_ids_json,OLD.occurred_at);
END;

-- Older writers or a restored draft may change a frozen scope without supplying its index fields.
CREATE INDEX idx_training_evidence_active_draft ON training_evidence_records(
    json_extract(source_json,'$.draft_id')
) WHERE status='active';
CREATE TRIGGER paper_review_training_draft_changed AFTER UPDATE OF request_json ON personalized_recommendation_drafts
WHEN OLD.request_json IS NOT NEW.request_json BEGIN
    UPDATE training_evidence_records SET mastery_volume_id=NULL,mastery_session_ids_json=NULL
    WHERE status='active' AND json_extract(source_json,'$.draft_id')=OLD.draft_id;
END;
CREATE TRIGGER paper_review_training_draft_deleted AFTER DELETE ON personalized_recommendation_drafts BEGIN
    UPDATE training_evidence_records SET mastery_volume_id=NULL,mastery_session_ids_json=NULL
    WHERE status='active' AND json_extract(source_json,'$.draft_id')=OLD.draft_id;
END;
CREATE TRIGGER paper_review_training_source_changed AFTER UPDATE OF source_json ON training_evidence_records
WHEN json_extract(OLD.source_json,'$.draft_id') IS NOT json_extract(NEW.source_json,'$.draft_id')
 AND OLD.mastery_volume_id IS NEW.mastery_volume_id
 AND OLD.mastery_session_ids_json IS NEW.mastery_session_ids_json BEGIN
    UPDATE training_evidence_records SET mastery_volume_id=NULL,mastery_session_ids_json=NULL
    WHERE evidence_id=NEW.evidence_id;
END;
