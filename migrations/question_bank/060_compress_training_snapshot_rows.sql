-- migration-policy: rebuild-tables personalized_recommendation_revisions
-- Compress training snapshot rows written before 051 as plain JSON text.
-- New writes already store gzip BLOBs (051 dual CHECK accepts gzip blob or
-- JSON text as compat input). qb_gzip_text is registered by the migration
-- runner (deterministic gzip level 6, mtime 0, same bytes as
-- question_bank/stored_json.py). Only TEXT rows are converted; rows already
-- stored as gzip BLOBs stay untouched.
-- personalized_recommendation_revisions is rebuilt because its
-- recommendation_revision_immutable trigger blocks UPDATE; the identical
-- schema and all four triggers are recreated. The other tables update in
-- place; their dv_*_upd triggers bump data_versions 'training_ops' once per
-- updated row — the same bump any training write produces.
PRAGMA legacy_alter_table = ON;

UPDATE personalized_recommendation_drafts
SET request_json = qb_gzip_text(request_json)
WHERE request_json IS NOT NULL AND typeof(request_json) = 'text';

UPDATE personalized_paper_instances
SET snapshot_json = qb_gzip_text(snapshot_json)
WHERE snapshot_json IS NOT NULL AND typeof(snapshot_json) = 'text';

UPDATE personalized_paper_items
SET question_snapshot_json = qb_gzip_text(question_snapshot_json)
WHERE question_snapshot_json IS NOT NULL AND typeof(question_snapshot_json) = 'text';

UPDATE personalized_paper_items
SET recommendation_snapshot_json = qb_gzip_text(recommendation_snapshot_json)
WHERE recommendation_snapshot_json IS NOT NULL AND typeof(recommendation_snapshot_json) = 'text';

UPDATE personalized_paper_items
SET criterion_snapshot_json = qb_gzip_text(criterion_snapshot_json)
WHERE criterion_snapshot_json IS NOT NULL AND typeof(criterion_snapshot_json) = 'text';

CREATE TABLE personalized_recommendation_revisions_compressed (
    draft_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    draft_json TEXT NOT NULL CHECK (
        (typeof(draft_json) = 'blob' AND substr(draft_json, 1, 2) = x'1f8b')
        OR json_valid(draft_json)
    ),
    PRIMARY KEY (draft_id, revision),
    FOREIGN KEY (draft_id) REFERENCES personalized_recommendation_drafts(draft_id)
        ON DELETE CASCADE
);

INSERT INTO personalized_recommendation_revisions_compressed
SELECT draft_id, revision,
       CASE WHEN typeof(draft_json) = 'text' THEN qb_gzip_text(draft_json)
            ELSE draft_json END
FROM personalized_recommendation_revisions;

DROP TABLE personalized_recommendation_revisions;
ALTER TABLE personalized_recommendation_revisions_compressed
    RENAME TO personalized_recommendation_revisions;

CREATE TRIGGER recommendation_revision_immutable
BEFORE UPDATE ON personalized_recommendation_revisions
BEGIN
    SELECT RAISE(ABORT, 'recommendation revisions are immutable');
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_ins AFTER INSERT ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_upd AFTER UPDATE ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;
CREATE TRIGGER dv_personalized_recommendation_revisions_del AFTER DELETE ON personalized_recommendation_revisions FOR EACH ROW BEGIN
    UPDATE data_versions SET version = version + 1 WHERE domain = 'training_ops';
END;

PRAGMA legacy_alter_table = OFF;
