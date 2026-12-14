CREATE TABLE commands (
    command_id TEXT PRIMARY KEY NOT NULL,
    at TEXT NOT NULL,
    agent TEXT,
    vehicle_id TEXT NOT NULL REFERENCES vehicle_ids(public_id),
    local_id INTEGER NOT NULL,
    operation TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK(outcome IN ('confirmed','accepted_unconfirmed','refused','not_sent','unknown')),
    reason TEXT CHECK(reason IN ('driving','cooldown','no_pin','contract')),
    retry_in INTEGER,
    refusal_code INTEGER,
    mate_log_id INTEGER,
    mate_timestamp TEXT,
    mate_action TEXT
) STRICT;
CREATE INDEX command_history ON commands(vehicle_id, local_id, at DESC, command_id DESC);
