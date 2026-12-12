-- Metadata only: no task, brief, prompt, transcript, path or session text.
CREATE TABLE context_measurements (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    experiment_id TEXT NOT NULL,
    sample_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('baseline', 'brief')),
    evidence TEXT NOT NULL CHECK (evidence IN ('fake', 'live', 'unverified')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX context_measurements_pair ON context_measurements
    (experiment_id, evidence, sample_id, mode);
CREATE INDEX context_measurements_time ON context_measurements (created_at);
PRAGMA user_version = 3;
