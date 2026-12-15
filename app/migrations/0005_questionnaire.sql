-- The questionnaire (ELiDDI docs/adr/0012): a separate app saves a Respondent's
-- answers here. One row per Respondent and study. The server does not interpret
-- the answers: `answers` is the JSON the questionnaire sent, kept as received.
-- No row means "not started". `state` is what the diary's gate reads.
CREATE TABLE questionnaires (
    respondent_id TEXT NOT NULL REFERENCES respondents (id) ON DELETE CASCADE,
    experiment_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('not started', 'in progress', 'submitted', 'ineligible')),
    section INTEGER NOT NULL DEFAULT 0,
    answers TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    submitted_at TEXT,
    PRIMARY KEY (respondent_id, experiment_id)
);
