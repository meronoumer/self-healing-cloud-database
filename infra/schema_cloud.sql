-- Tables on the CLOUD database (VM pg-cloud, database failure_lab).
--
-- RECONSTRUCTED from the code, not dumped from the original VM (the laptop
-- used for the experiments was returned before a pg_dump was taken). Column
-- names, types and keys match what workload/sync_agent.py inserts and
-- workload/verify_sync.py reads.
--
-- Load with:  psql "$CLOUD_URL" -f infra/schema_cloud.sql

-- One copy per (run_id, seq): the PRIMARY KEY plus the agent's
-- INSERT ... ON CONFLICT DO NOTHING makes a resent record a no-op.
CREATE TABLE IF NOT EXISTS cloud_records (
    run_id  text   NOT NULL,
    seq     bigint NOT NULL,
    PRIMARY KEY (run_id, seq)
);

-- Same columns, deliberately NO unique constraint: used by Experiment 2 to
-- show that every resend becomes a duplicate without the key.
CREATE TABLE IF NOT EXISTS cloud_records_nouniq (
    run_id  text   NOT NULL,
    seq     bigint NOT NULL
);
