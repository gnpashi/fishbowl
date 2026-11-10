-- Runs and experiments deleted from the UI. Nothing is erased (events are append-only and
-- experiments are immutable): a deleted run or experiment is only hidden from lists, its
-- API and Compare. One row per id; rows are never updated or removed.

CREATE TABLE deletions (
    id         TEXT PRIMARY KEY,                   -- a run id or an experiment id
    kind       TEXT NOT NULL CHECK (kind IN ('run', 'experiment')),
    deleted_at TEXT NOT NULL
);

CREATE TRIGGER deletions_no_update BEFORE UPDATE ON deletions
BEGIN
    SELECT RAISE(ABORT, 'deletions are append-only: UPDATE is not allowed');
END;

CREATE TRIGGER deletions_no_delete BEFORE DELETE ON deletions
BEGIN
    SELECT RAISE(ABORT, 'deletions are append-only: DELETE is not allowed');
END;
