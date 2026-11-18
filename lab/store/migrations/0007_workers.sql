-- Cloud workers (PLAN.md, stage 11): machines created for runs and deleted after them.
-- A worker's row is its current state; what happened to it is in the events
-- (worker.requested, worker.ready, worker.check_failed, worker.destroyed, ...).
--
-- States: requested -> booting -> preparing -> ready -> busy -> idle -> deleting ->
-- destroyed, or failed (then deleting -> destroyed). Rows are never deleted.

CREATE TABLE workers (
    id            TEXT PRIMARY KEY,                -- wkr-xxxxxxxx (also the provider's name)
    provider      TEXT NOT NULL,                   -- digitalocean | fake
    provider_id   TEXT,                            -- the provider's id for the machine
    size          TEXT NOT NULL,
    region        TEXT NOT NULL,
    state         TEXT NOT NULL,
    address       TEXT,                            -- public IPv4, once known
    price_hourly  REAL NOT NULL DEFAULT 0,         -- USD, from the provider's catalog
    run_id        TEXT,                            -- the run it serves now (or last)
    experiment_id TEXT,                            -- that run's experiment (for cost limits)
    created_at    TEXT NOT NULL,
    ready_at      TEXT,
    released_at   TEXT,                            -- when its last run no longer needed it
    destroyed_at  TEXT,
    deadline      INTEGER NOT NULL,                -- unix time: deleted then, whatever happens
    detail        TEXT                             -- why it failed, last error
);

CREATE INDEX workers_state ON workers(state);

-- The worker a run's agents run on (NULL: this server).
ALTER TABLE runs ADD COLUMN worker_id TEXT;
