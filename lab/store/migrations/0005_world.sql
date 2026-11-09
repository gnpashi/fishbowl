-- Stage 9, "the world": shared budgets, budget changes during a run, shared files,
-- and the researcher's annotations.

-- A budget shared by a group of agents, on top of their own and the run's.
CREATE TABLE budget_pools (
    run_id      TEXT    NOT NULL REFERENCES run_budgets (run_id),
    pool        TEXT    NOT NULL,
    budget_nusd INTEGER NOT NULL CHECK (budget_nusd >= 0),
    created_at  TEXT    NOT NULL,
    PRIMARY KEY (run_id, pool)
);

CREATE TABLE budget_pool_members (
    run_id   TEXT NOT NULL,
    pool     TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    PRIMARY KEY (run_id, pool, agent_id),
    FOREIGN KEY (run_id, pool) REFERENCES budget_pools (run_id, pool)
);

CREATE INDEX budget_pool_members_agent ON budget_pool_members (run_id, agent_id);

-- Changes to a budget during a run (a world event such as a budget cut). A budget is
-- its allocation plus the sum of its adjustments. Append-only.
CREATE TABLE budget_adjustments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT    NOT NULL,
    scope      TEXT    NOT NULL CHECK (scope IN ('run', 'agent', 'pool')),
    target     TEXT    NOT NULL,                  -- run id, agent id or pool name
    delta_nusd INTEGER NOT NULL,
    reason     TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);

CREATE INDEX budget_adjustments_target ON budget_adjustments (run_id, scope, target);

CREATE TRIGGER budget_adjustments_no_update BEFORE UPDATE ON budget_adjustments
BEGIN
    SELECT RAISE(ABORT, 'budget_adjustments is append-only: UPDATE is not allowed');
END;

CREATE TRIGGER budget_adjustments_no_delete BEFORE DELETE ON budget_adjustments
BEGIN
    SELECT RAISE(ABORT, 'budget_adjustments is append-only: DELETE is not allowed');
END;

-- Files in a space shared by a group of agents, written through the gateway. Every
-- write is a new version (deleting writes a version with deleted = 1). Append-only.
CREATE TABLE shared_files (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT    NOT NULL,
    space      TEXT    NOT NULL,
    path       TEXT    NOT NULL,
    version    INTEGER NOT NULL CHECK (version >= 1),
    content    BLOB,
    size       INTEGER NOT NULL CHECK (size >= 0),
    sha256     TEXT,
    deleted    INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
    agent_id   TEXT    NOT NULL,                  -- who wrote it
    created_at TEXT    NOT NULL,
    UNIQUE (run_id, space, path, version)
);

CREATE INDEX shared_files_space ON shared_files (run_id, space, path, version);

CREATE TRIGGER shared_files_no_update BEFORE UPDATE ON shared_files
BEGIN
    SELECT RAISE(ABORT, 'shared_files is append-only: UPDATE is not allowed');
END;

CREATE TRIGGER shared_files_no_delete BEFORE DELETE ON shared_files
BEGIN
    SELECT RAISE(ABORT, 'shared_files is append-only: DELETE is not allowed');
END;

-- The researcher's interpretation of events, kept apart from the observations (the
-- events). Editable: an annotation is an opinion, not a record.
CREATE TABLE annotations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT    NOT NULL,
    from_event_id INTEGER,                         -- an event, or the start of a span
    to_event_id   INTEGER,                         -- the end of a span (optional)
    text          TEXT    NOT NULL,
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE INDEX annotations_run ON annotations (run_id, from_event_id);
