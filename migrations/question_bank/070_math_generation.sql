-- 草稿不占用正式题号，也不制造试卷出现记录。
ALTER TABLE questions ADD COLUMN origin_type TEXT NOT NULL DEFAULT 'legacy'
    CHECK (origin_type IN ('legacy','imported','ai_variant','ai_original','teacher_original','teacher_adapted'));
CREATE INDEX questions_by_origin ON questions(origin_type, id);

CREATE TABLE generation_boards (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 0,
    layout TEXT NOT NULL DEFAULT '{}', updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE lineage_nodes (
    id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES lineage_nodes(id),
    question_id INTEGER UNIQUE REFERENCES questions(id) ON DELETE SET NULL,
    origin_type TEXT NOT NULL, head INTEGER NOT NULL DEFAULT 1,
    published INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX generation_tree ON lineage_nodes(root_id);
CREATE TABLE question_content_versions (
    node_id TEXT NOT NULL REFERENCES lineage_nodes(id), version INTEGER NOT NULL,
    content TEXT NOT NULL, digest TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(node_id, version)
);
CREATE TABLE generation_board_cards (
    id TEXT PRIMARY KEY, board_id TEXT NOT NULL REFERENCES generation_boards(id),
    node_id TEXT NOT NULL, version INTEGER NOT NULL, state TEXT NOT NULL,
    x REAL NOT NULL, y REAL NOT NULL, targets TEXT NOT NULL DEFAULT '[]',
    reviewed INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY(node_id, version) REFERENCES question_content_versions(node_id, version)
);
CREATE UNIQUE INDEX generation_active_card ON generation_board_cards(board_id, node_id, version) WHERE active=1;
CREATE TABLE generation_runs (
    id TEXT PRIMARY KEY, board_id TEXT NOT NULL REFERENCES generation_boards(id),
    card_id TEXT NOT NULL REFERENCES generation_board_cards(id),
    node_id TEXT NOT NULL, version INTEGER NOT NULL, plan TEXT NOT NULL, plan_hash TEXT NOT NULL,
    phase TEXT NOT NULL, status TEXT NOT NULL, confirmation TEXT UNIQUE, submit_token TEXT UNIQUE,
    job_id INTEGER, expires INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(node_id, version) REFERENCES question_content_versions(node_id, version)
);
CREATE INDEX generation_board_runs ON generation_runs(board_id, created_at);
CREATE TABLE generation_items (
    run_id TEXT NOT NULL REFERENCES generation_runs(id), slot INTEGER NOT NULL, kind TEXT NOT NULL,
    status TEXT NOT NULL, card_id TEXT REFERENCES generation_board_cards(id), error TEXT,
    PRIMARY KEY(run_id,slot)
);
CREATE TABLE question_derivations (
    child_id TEXT PRIMARY KEY REFERENCES lineage_nodes(id), parent_id TEXT NOT NULL,
    parent_version INTEGER NOT NULL, run_id TEXT NOT NULL, slot INTEGER NOT NULL,
    FOREIGN KEY(parent_id, parent_version) REFERENCES question_content_versions(node_id,version),
    FOREIGN KEY(run_id,slot) REFERENCES generation_items(run_id,slot), UNIQUE(run_id,slot)
);
CREATE INDEX generation_children ON question_derivations(parent_id,parent_version);
CREATE TABLE generation_attempts (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES generation_runs(id),
    slot INTEGER NOT NULL, phase TEXT NOT NULL, attempt INTEGER NOT NULL, status TEXT NOT NULL,
    message_hash TEXT NOT NULL, messages TEXT NOT NULL, response TEXT, usage TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(run_id,slot,phase,attempt)
);
CREATE TABLE generation_checks (
    node_id TEXT NOT NULL, version INTEGER NOT NULL, run_id TEXT NOT NULL REFERENCES generation_runs(id),
    result TEXT NOT NULL, PRIMARY KEY(node_id,version),
    FOREIGN KEY(node_id,version) REFERENCES question_content_versions(node_id,version)
);
CREATE TABLE generation_reviews (
    id INTEGER PRIMARY KEY, card_id TEXT NOT NULL REFERENCES generation_board_cards(id),
    version INTEGER NOT NULL, action TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE generation_publications (
    node_id TEXT PRIMARY KEY, version INTEGER NOT NULL, question_id INTEGER NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(node_id,version) REFERENCES question_content_versions(node_id,version)
);
