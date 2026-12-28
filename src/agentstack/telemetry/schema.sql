-- agentstack telemetry schema (§5.13). CHANGES NEED INTEGRATOR APPROVAL (see contracts.py).
-- Idempotent: safe to execute on every open. The opener sets PRAGMA journal_mode=WAL and
-- PRAGMA foreign_keys=ON. Bump user_version together with contracts.TELEMETRY_SCHEMA_VERSION.
-- Task text is never stored here unless telemetry.store_text is true (only text_hash is).

PRAGMA user_version = 4;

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
    duration_s      REAL,
    max_usd         REAL CHECK (max_usd >= 0),
    cost_unknown    INTEGER NOT NULL DEFAULT 0 CHECK (cost_unknown IN (0, 1)),
    task_text       TEXT,                         -- NULL unless store_text is explicitly enabled
    evaluation_run_id TEXT REFERENCES evaluation_runs(run_id)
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
    role           TEXT NOT NULL DEFAULT 'worker' CHECK (role IN ('worker', 'review', 'tier0')),
    worker_status  TEXT CHECK (worker_status IN ('done', 'partial', 'failed')),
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

CREATE TABLE IF NOT EXISTS budget_reservations (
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

CREATE INDEX IF NOT EXISTS idx_reservations_window ON budget_reservations(day, hour, agent, status);

-- M4 metadata-only context observations. Distinct duplicate samples remain visible.
CREATE TABLE IF NOT EXISTS context_measurements (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    experiment_id TEXT NOT NULL,
    sample_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('baseline', 'brief')),
    evidence TEXT NOT NULL CHECK (evidence IN ('fake', 'live', 'unverified')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS context_measurements_pair ON context_measurements
    (experiment_id, evidence, sample_id, mode);
CREATE INDEX IF NOT EXISTS context_measurements_time ON context_measurements (created_at);

-- M6 provenance-aware learning, initial-route observations and golden receipts.
CREATE TABLE IF NOT EXISTS adaptive_outcomes (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    created_at TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK (evidence IN ('fake', 'live', 'unverified')),
    task_type TEXT NOT NULL,
    complexity INTEGER NOT NULL CHECK (complexity BETWEEN 1 AND 5),
    agent TEXT NOT NULL CHECK (agent IN ('local', 'codex', 'google', 'claude')),
    success INTEGER CHECK (success IN (0, 1)),
    cost_usd REAL CHECK (cost_usd >= 0),
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adaptive_outcomes_cell ON adaptive_outcomes
    (evidence, task_type, complexity, agent);

CREATE TABLE IF NOT EXISTS adaptive_decisions (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    created_at TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK (evidence IN ('fake', 'live', 'unverified')),
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adaptive_decisions_time ON adaptive_decisions(created_at);

CREATE TABLE IF NOT EXISTS evaluation_runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK (evidence IN ('fake', 'live', 'unverified')),
    manifest_digest TEXT NOT NULL,
    repo_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running','completed','cancelled','failed','refused')),
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_evaluation_runs_time ON evaluation_runs(created_at);

CREATE TABLE IF NOT EXISTS evaluation_cases (
    run_id TEXT NOT NULL REFERENCES evaluation_runs(run_id),
    case_id TEXT NOT NULL,
    task_id TEXT REFERENCES tasks(id),
    payload_json TEXT NOT NULL,
    PRIMARY KEY (run_id, case_id)
);
PRAGMA user_version = 4;
