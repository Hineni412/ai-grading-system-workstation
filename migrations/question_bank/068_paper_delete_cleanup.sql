CREATE TABLE paper_delete_cleanup (
    request_token TEXT PRIMARY KEY,
    asset_paths_json TEXT CHECK (asset_paths_json IS NULL OR json_type(asset_paths_json) = 'array'),
    question_ids_json TEXT CHECK (question_ids_json IS NULL OR json_type(question_ids_json) = 'array')
);

CREATE INDEX idx_document_publications_paper ON question_document_publications(paper_id);
CREATE INDEX idx_authoring_works_source_question ON authoring_works(source_question_id);
CREATE INDEX idx_question_analysis_items_question ON question_analysis_items(question_id);
CREATE INDEX idx_taxonomy_review_applications_question ON taxonomy_review_applications(question_id);
CREATE INDEX idx_taxonomy_review_applications_tag ON taxonomy_review_applications(question_tag_id);
CREATE INDEX idx_criterion_backfill_items_question ON training_criterion_backfill_items(question_id);
CREATE INDEX idx_criterion_backfill_items_version ON training_criterion_backfill_items(version_id);
CREATE INDEX idx_criterion_events_question ON training_criterion_events(question_id);
CREATE INDEX idx_criterion_events_version ON training_criterion_events(version_id);
CREATE INDEX idx_criterion_heads_approved_version ON training_criterion_heads(approved_version_id);
CREATE INDEX idx_criterion_heads_current_version ON training_criterion_heads(current_version_id);
