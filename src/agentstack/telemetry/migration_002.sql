-- Coordinator-owned additive migration from Phase B schema v1 to the M3 seed v2.
ALTER TABLE tasks ADD COLUMN max_usd REAL CHECK (max_usd >= 0);
ALTER TABLE tasks ADD COLUMN cost_unknown INTEGER NOT NULL DEFAULT 0
    CHECK (cost_unknown IN (0, 1));
ALTER TABLE tasks ADD COLUMN task_text TEXT;
UPDATE tasks SET cost_unknown = 1 WHERE EXISTS (
    SELECT 1 FROM attempts WHERE attempts.task_id = tasks.id
    AND attempts.agent != 'local' AND attempts.cost_usd IS NULL
);
ALTER TABLE attempts ADD COLUMN role TEXT NOT NULL DEFAULT 'worker'
    CHECK (role IN ('worker', 'review', 'tier0'));
ALTER TABLE attempts ADD COLUMN worker_status TEXT CHECK (worker_status IN ('done', 'partial', 'failed'));

CREATE TABLE budget_reservations (
    id             TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES tasks(id),
    n              INTEGER NOT NULL CHECK (n >= 1),
    agent          TEXT NOT NULL CHECK (agent IN ('local', 'codex', 'google', 'claude')),
    role           TEXT NOT NULL CHECK (role IN ('worker', 'review', 'tier0')),
    day            TEXT NOT NULL,
    hour           INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
    reserved_usd   REAL NOT NULL CHECK (reserved_usd >= 0),
    actual_usd     REAL CHECK (actual_usd >= 0),
    started        INTEGER NOT NULL DEFAULT 0 CHECK (started IN (0, 1)),
    status         TEXT NOT NULL DEFAULT 'reserved'
                   CHECK (status IN ('reserved', 'settled', 'unknown', 'cancelled')),
    created_at     TEXT NOT NULL,
    settled_at     TEXT,
    UNIQUE (task_id, n)
);
CREATE INDEX idx_reservations_window ON budget_reservations(day, hour, agent, status);
PRAGMA user_version = 2;
