-- The events table: the append-only record of everything that happens in the lab.
-- Live logs, costs, timelines, comparisons and replays are all derived from it.

CREATE TABLE events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- global order; also the read cursor
    ts            TEXT    NOT NULL,                    -- ISO 8601 UTC with milliseconds
    experiment_id TEXT    NOT NULL,
    run_id        TEXT    NOT NULL,
    agent_id      TEXT,                                -- NULL for run-level / system events
    source        TEXT    NOT NULL
        CHECK (source IN ('system', 'gateway', 'runner', 'agent')),
    type          TEXT    NOT NULL CHECK (length(type) > 0),
    payload       TEXT    NOT NULL CHECK (json_valid(payload) AND json_type(payload) = 'object')
);

CREATE INDEX events_run ON events (run_id, id);
CREATE INDEX events_experiment ON events (experiment_id, id);
CREATE INDEX events_run_agent ON events (run_id, agent_id, id);

-- Append-only, enforced by the database, not only by the code that writes to it.
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only: UPDATE is not allowed');
END;

CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only: DELETE is not allowed');
END;
