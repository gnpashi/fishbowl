-- Budgets, agent credentials and the budget ledger.
-- Money is stored as integer nano-dollars (1e-9 USD): exact, and fine-grained enough
-- for per-token prices such as $0.0028 per million tokens.

-- Total budget of a run, shared by all its agents.
CREATE TABLE run_budgets (
    run_id        TEXT    PRIMARY KEY,
    experiment_id TEXT    NOT NULL,
    budget_nusd   INTEGER NOT NULL CHECK (budget_nusd >= 0),
    created_at    TEXT    NOT NULL
);

-- What an agent may do at the gateway. The token itself is never stored, only its hash.
CREATE TABLE agent_credentials (
    token_sha256      TEXT    PRIMARY KEY,
    experiment_id     TEXT    NOT NULL,
    run_id            TEXT    NOT NULL REFERENCES run_budgets (run_id),
    agent_id          TEXT    NOT NULL,
    budget_nusd       INTEGER NOT NULL CHECK (budget_nusd >= 0),
    allowed_models    TEXT    NOT NULL CHECK (json_valid(allowed_models)),
    max_output_tokens INTEGER NOT NULL CHECK (max_output_tokens > 0),
    rate_per_min      INTEGER NOT NULL CHECK (rate_per_min > 0),
    created_at        TEXT    NOT NULL,
    revoked_at        TEXT,
    UNIQUE (run_id, agent_id)
);

-- Reserve before every model call, settle after it. A reservation without a
-- settlement counts as fully spent (e.g. the gateway crashed mid-call).
CREATE TABLE budget_ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ms  INTEGER NOT NULL,                  -- unix epoch milliseconds
    run_id      TEXT    NOT NULL,
    agent_id    TEXT    NOT NULL,
    request_id  TEXT    NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('reserve', 'settle')),
    amount_nusd INTEGER NOT NULL CHECK (amount_nusd >= 0),
    settles     INTEGER REFERENCES budget_ledger (id),
    CHECK ((kind = 'reserve' AND settles IS NULL) OR (kind = 'settle' AND settles IS NOT NULL)),
    UNIQUE (settles)                               -- a reservation is settled at most once
);

CREATE INDEX budget_ledger_agent ON budget_ledger (run_id, agent_id, kind, created_ms);

CREATE TRIGGER budget_ledger_no_update BEFORE UPDATE ON budget_ledger
BEGIN
    SELECT RAISE(ABORT, 'budget_ledger is append-only: UPDATE is not allowed');
END;

CREATE TRIGGER budget_ledger_no_delete BEFORE DELETE ON budget_ledger
BEGIN
    SELECT RAISE(ABORT, 'budget_ledger is append-only: DELETE is not allowed');
END;
