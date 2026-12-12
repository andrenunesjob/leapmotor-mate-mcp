ALTER TABLE audit ADD COLUMN event TEXT NOT NULL DEFAULT 'operation'
    CHECK (event IN ('operation', 'request', 'accept', 'decline', 'cancel', 'token_use', 'no_start'));
CREATE INDEX audit_time_id ON audit (at DESC, id DESC);

CREATE TABLE pending_confirmations (
    token BLOB PRIMARY KEY NOT NULL CHECK (length(token) = 32),
    generation BLOB NOT NULL CHECK (length(generation) = 16),
    issuer BLOB NOT NULL CHECK (length(issuer) = 32),
    destination BLOB NOT NULL CHECK (length(destination) = 32),
    inputs BLOB NOT NULL CHECK (length(inputs) = 32),
    effect BLOB NOT NULL CHECK (length(effect) = 32),
    rule INTEGER NOT NULL CHECK (rule >= 0),
    deadline REAL NOT NULL CHECK (deadline > 0),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'spent'))
) STRICT;
CREATE INDEX confirmation_expiry ON pending_confirmations (deadline);
CREATE INDEX confirmation_issuer ON pending_confirmations (issuer, state);
