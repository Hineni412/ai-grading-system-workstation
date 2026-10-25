-- Track which source snapshot was classified; keep each semester's own dependency revision.
ALTER TABLE semester_mastery_updates ADD COLUMN observed_revision TEXT NOT NULL DEFAULT '';

-- Calculation inputs are loaded only by the background updater, never by page reads.
ALTER TABLE semester_mastery_publications ADD COLUMN fit_inputs_blob BLOB;
