-- Metadata for incrementally publishing derived student views and page responses.
ALTER TABLE semester_mastery_publications ADD COLUMN student_source TEXT;
ALTER TABLE semester_mastery_publications ADD COLUMN scope_revision TEXT;
