-- Messages between agents of a run. Who may talk to whom comes from the run's snapshot
-- (experiment channels); the gateway enforces it. Append-only, like events.

CREATE TABLE messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- also the read cursor
    run_id     TEXT    NOT NULL,
    sender     TEXT    NOT NULL,
    channel    TEXT,                               -- set for a channel message
    recipient  TEXT,                               -- set for a direct message
    text       TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    CHECK ((channel IS NULL) != (recipient IS NULL))
);

CREATE INDEX messages_run ON messages (run_id, id);

CREATE TRIGGER messages_no_update BEFORE UPDATE ON messages
BEGIN
    SELECT RAISE(ABORT, 'messages are append-only: UPDATE is not allowed');
END;

CREATE TRIGGER messages_no_delete BEFORE DELETE ON messages
BEGIN
    SELECT RAISE(ABORT, 'messages are append-only: DELETE is not allowed');
END;
