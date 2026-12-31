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
ALTER TABLE tasks ADD COLUMN evaluation_run_id TEXT REFERENCES evaluation_runs(run_id);
PRAGMA user_version = 4;
