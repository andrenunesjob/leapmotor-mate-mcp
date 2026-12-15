CREATE TABLE boots (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    demo INTEGER NOT NULL
) STRICT;

CREATE TABLE operations (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    boot INTEGER NOT NULL,
    requested_at TEXT NOT NULL,
    requested_demo INTEGER,
    status TEXT NOT NULL CHECK(status IN ('pending','complete','failed'))
) STRICT;

-- Mate's original logbook has no vehicle column. Keep only the binding here.
CREATE TABLE research_notes (
    row_id INTEGER PRIMARY KEY,
    vehicle_id TEXT NOT NULL,
    stamp INTEGER NOT NULL,
    digest TEXT NOT NULL
) STRICT;
