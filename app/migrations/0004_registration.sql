-- Registration (ELiDDI docs/adr/0011): a separate registration system hands login
-- codes to this server. A code belongs to a study (experiment_id), is matched to
-- the registration system's records by an opaque reference, and can be revoked.
-- All three are NULL for a Respondent made before this (the CLI, the dummy
-- respondents), who keeps working as before.
ALTER TABLE respondents ADD COLUMN experiment_id TEXT;
ALTER TABLE respondents ADD COLUMN reference TEXT;
ALTER TABLE respondents ADD COLUMN revoked_at TEXT;

-- a reference is unique within a study; Respondents with no reference are not
-- constrained (any number may have none)
CREATE UNIQUE INDEX respondents_by_reference ON respondents (COALESCE(experiment_id, ''), reference) WHERE reference IS NOT NULL;

-- one row per registration call: when, what, for which study, how many.
-- Deliberately no column that could hold a code, a key or a reference.
CREATE TABLE registration_log (
    id INTEGER PRIMARY KEY,
    logged_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    operation TEXT NOT NULL,
    experiment_id TEXT NOT NULL,
    count INTEGER NOT NULL
);
