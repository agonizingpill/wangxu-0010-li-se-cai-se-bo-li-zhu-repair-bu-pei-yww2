CREATE TABLE lock_pairs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    idempotency_key text NOT NULL UNIQUE,
    medium text NOT NULL CHECK (medium IN ('clear-film','neutral-bed')),
    pair_delta_e double precision NOT NULL CHECK (pair_delta_e >= 0),
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE bead_locks ADD COLUMN pair_id bigint REFERENCES lock_pairs(id);
COMMENT ON COLUMN bead_locks.pair_id IS 'Pair reservation this lock belongs to; NULL means a single-hole reservation';
