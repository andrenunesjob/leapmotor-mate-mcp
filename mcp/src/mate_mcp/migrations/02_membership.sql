CREATE TABLE vehicle_ids (
    binding TEXT NOT NULL,
    vin TEXT NOT NULL,
    public_id TEXT NOT NULL UNIQUE,
    PRIMARY KEY (binding, vin)
);

CREATE TABLE membership_refresh (
    binding TEXT PRIMARY KEY,
    verified_at TEXT NOT NULL
);

CREATE TABLE vehicle_membership (
    binding TEXT NOT NULL REFERENCES membership_refresh(binding) ON DELETE CASCADE,
    vin TEXT NOT NULL,
    PRIMARY KEY (binding, vin),
    FOREIGN KEY (binding, vin) REFERENCES vehicle_ids(binding, vin)
);

CREATE TABLE rejected_proofs (
    binding TEXT NOT NULL,
    proof_id TEXT NOT NULL,
    PRIMARY KEY (binding, proof_id)
);
