-- Agent templates, experiments and runs.

-- An agent template. Immutable: "editing" one creates a new version, so every run
-- records exactly which version it used.
CREATE TABLE agent_specs (
    id          TEXT    PRIMARY KEY,               -- e.g. "spec-1a2b3c4d"
    name        TEXT    NOT NULL,
    version     INTEGER NOT NULL CHECK (version >= 1),
    config      TEXT    NOT NULL CHECK (json_valid(config)),  -- model, prompt, goal, budget, limits...
    created_at  TEXT    NOT NULL,
    UNIQUE (name, version)
);

CREATE TRIGGER agent_specs_immutable BEFORE UPDATE ON agent_specs
BEGIN
    SELECT RAISE(ABORT, 'agent specs are immutable: create a new version');
END;

CREATE TABLE experiments (
    id          TEXT    PRIMARY KEY,               -- e.g. "exp-1a2b3c4d"
    name        TEXT    NOT NULL,
    config      TEXT    NOT NULL CHECK (json_valid(config)),  -- agents, duration, budget
    created_at  TEXT    NOT NULL
);

CREATE TRIGGER experiments_immutable BEFORE UPDATE ON experiments
BEGIN
    SELECT RAISE(ABORT, 'experiments are immutable: create a new one');
END;

-- One run of an experiment. `snapshot` freezes every condition at creation time.
CREATE TABLE runs (
    id            TEXT    PRIMARY KEY,             -- e.g. "run-1a2b3c4d"
    experiment_id TEXT    NOT NULL REFERENCES experiments (id),
    state         TEXT    NOT NULL CHECK (state IN
                    ('queued', 'starting', 'running', 'paused', 'stopping', 'finished', 'failed')),
    end_reason    TEXT,
    snapshot      TEXT    NOT NULL CHECK (json_valid(snapshot)),
    created_at    TEXT    NOT NULL,
    started_at    TEXT,
    started_ms    INTEGER,                         -- for duration checks
    ended_at      TEXT
);

CREATE INDEX runs_state ON runs (state);

CREATE TABLE run_agents (
    run_id     TEXT    NOT NULL REFERENCES runs (id),
    agent_id   TEXT    NOT NULL,
    spec_id    TEXT    NOT NULL REFERENCES agent_specs (id),
    state      TEXT    NOT NULL CHECK (state IN
                 ('pending', 'running', 'paused', 'exited', 'crashed', 'stopped')),
    restarts   INTEGER NOT NULL DEFAULT 0,
    exit_code  INTEGER,
    PRIMARY KEY (run_id, agent_id)
);
