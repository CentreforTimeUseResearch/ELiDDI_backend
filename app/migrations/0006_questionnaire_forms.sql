-- Questionnaire forms (ELiDDI#558, ADR 0013's open dependency): a Respondent
-- may have more than one questionnaire record in a study, told apart by a
-- `form` name. `main` is the questionnaire the diary's gate reads (/progress);
-- any other form, such as `after_day`, is kept separately and never blocks the
-- diary. Existing rows become `main`. SQLite cannot change a primary key in
-- place, so the table is rebuilt.
CREATE TABLE questionnaires_new (
    respondent_id TEXT NOT NULL REFERENCES respondents (id) ON DELETE CASCADE,
    experiment_id TEXT NOT NULL,
    form TEXT NOT NULL DEFAULT 'main',
    state TEXT NOT NULL CHECK (state IN ('not started', 'in progress', 'submitted', 'ineligible')),
    section INTEGER NOT NULL DEFAULT 0,
    answers TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    submitted_at TEXT,
    PRIMARY KEY (respondent_id, experiment_id, form)
);
INSERT INTO questionnaires_new (respondent_id, experiment_id, form, state, section, answers, updated_at, submitted_at)
    SELECT respondent_id, experiment_id, 'main', state, section, answers, updated_at, submitted_at FROM questionnaires;
DROP TABLE questionnaires;
ALTER TABLE questionnaires_new RENAME TO questionnaires;
