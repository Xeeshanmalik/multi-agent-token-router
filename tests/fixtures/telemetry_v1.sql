-- agentstack telemetry schema (§5.13). CHANGES NEED INTEGRATOR APPROVAL (see contracts.py).
-- Idempotent: safe to execute on every open. The opener sets PRAGMA journal_mode=WAL and
-- PRAGMA foreign_keys=ON. Bump user_version together with contracts.TELEMETRY_SCHEMA_VERSION.
-- Task text is never stored here unless telemetry.store_text is true (only text_hash is).

PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,
    repo_hash       TEXT NOT NULL,
    parent_id       TEXT REFERENCES tasks(id),
    created_at      TEXT NOT NULL,                  -- ISO-8601 UTC
    text_hash       TEXT NOT NULL,
    task_type       TEXT,
    complexity      INTEGER CHECK (complexity BETWEEN 1 AND 5),
    risk            TEXT CHECK (risk IN ('low', 'medium', 'high')),
    final_agent     TEXT,
    status          TEXT NOT NULL,
    total_cost_usd  REAL NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0,
    escalations     INTEGER NOT NULL DEFAULT 0,
    duration_s      REAL
);

CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_type ON tasks(task_type, complexity);

CREATE TABLE IF NOT EXISTS decisions (
    task_id          TEXT NOT NULL REFERENCES tasks(id),
    layer            TEXT NOT NULL,                 -- contracts.DecisionLayer
    choice           TEXT NOT NULL,                 -- contracts.AgentName
    candidates_json  TEXT NOT NULL,
    reasons_json     TEXT NOT NULL,
    shadow_choice    TEXT
);

CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(task_id);

CREATE TABLE IF NOT EXISTS attempts (
    task_id        TEXT NOT NULL REFERENCES tasks(id),
    n              INTEGER NOT NULL,
    agent          TEXT NOT NULL,
    tier           INTEGER NOT NULL CHECK (tier BETWEEN 0 AND 3),
    readonly       INTEGER NOT NULL CHECK (readonly IN (0, 1)),
    tokens_in      INTEGER,
    tokens_out     INTEGER,
    cost_usd       REAL,
    duration_s     REAL NOT NULL,
    ok             INTEGER NOT NULL CHECK (ok IN (0, 1)),
    verify_passed  INTEGER CHECK (verify_passed IN (0, 1)),
    review_passed  INTEGER CHECK (review_passed IN (0, 1)),
    error_kind     TEXT NOT NULL DEFAULT 'none',    -- contracts.ErrorKind
    PRIMARY KEY (task_id, n)
);

CREATE TABLE IF NOT EXISTS bandit (
    task_type   TEXT NOT NULL,
    complexity  INTEGER NOT NULL,
    agent       TEXT NOT NULL,
    alpha       REAL NOT NULL DEFAULT 1,
    beta        REAL NOT NULL DEFAULT 1,
    mean_cost   REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (task_type, complexity, agent)
);

CREATE TABLE IF NOT EXISTS budget_ledger (
    day       TEXT NOT NULL,                        -- YYYY-MM-DD, local time
    hour      INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
    provider  TEXT NOT NULL,
    usd       REAL NOT NULL DEFAULT 0,
    calls     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, hour, provider)
);
