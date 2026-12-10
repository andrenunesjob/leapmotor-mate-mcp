CREATE TABLE tokens (
    id TEXT PRIMARY KEY,
    digest BLOB NOT NULL UNIQUE,
    agent TEXT NOT NULL,
    scopes TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    elicitation_only INTEGER NOT NULL CHECK (elicitation_only IN (0, 1)),
    revoked_at INTEGER
);

CREATE TABLE audit (
    id INTEGER PRIMARY KEY,
    at INTEGER NOT NULL,
    agent TEXT,
    source_ip TEXT,
    target TEXT,
    operation TEXT,
    summary TEXT NOT NULL,
    outcome TEXT NOT NULL,
    mate_log_id INTEGER
);
