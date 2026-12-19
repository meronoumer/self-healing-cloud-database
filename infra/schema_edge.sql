-- Tables on the EDGE database (VM pg-recovery-test, database failure_lab).
--
-- RECONSTRUCTED from the code, not dumped from the original VM (the laptop
-- used for the experiments was returned before a pg_dump was taken). Column
-- names, types and keys match what the scripts read and write:
--   writes        workload/write_client.py, workload/verify.py   (Part 1)
--   edge_records  workload/edge_client.py, workload/sync_agent.py,
--                 workload/verify_sync.py                        (Part 2)
--
-- Load with:  psql "$EDGE_URL" -f infra/schema_edge.sql

-- Part 1: one row per confirmed write. The definition is exactly the one in RUNBOOK.md, step 0.4.
CREATE TABLE IF NOT EXISTS writes (
    run_id  text   NOT NULL,
    seq     bigint NOT NULL,
    PRIMARY KEY (run_id, seq)
);

-- Part 2: records written locally on the edge, waiting to be synced.
--   created_at  sync order (sync_agent.py: ORDER BY created_at, seq)
--   synced_at   NULL until the cloud has confirmed the record's batch
CREATE TABLE IF NOT EXISTS edge_records (
    run_id      text        NOT NULL,
    seq         bigint      NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    synced_at   timestamptz,
    PRIMARY KEY (run_id, seq)
);
