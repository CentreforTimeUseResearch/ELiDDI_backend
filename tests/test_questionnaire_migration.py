import shutil
import sqlite3

import pytest

from app import db


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / 'test.sqlite3')
    yield connection
    connection.close()


def migrations_up_to(tmp_path, version):
    directory = tmp_path / f'migrations_to_{version}'
    directory.mkdir()
    for number, path in db.migration_files(db.MIGRATIONS_DIR).items():
        if number <= version:
            shutil.copy(path, directory / path.name)
    return directory


def add_respondent(conn, id):
    conn.execute('INSERT INTO respondents (id, code_hash) VALUES (?, ?)', (id, f'hash-{id}'))


def add_questionnaire(conn, respondent_id, experiment_id='mumtime', state='in progress'):
    conn.execute(
        'INSERT INTO questionnaires (respondent_id, experiment_id, state) VALUES (?, ?, ?)',
        (respondent_id, experiment_id, state),
    )


def test_a_database_with_data_keeps_all_of_it(conn, tmp_path):
    db.migrate(conn, migrations_up_to(tmp_path, 4))
    add_respondent(conn, 'r1')
    conn.execute("INSERT INTO tokens (token_hash, respondent_id, expires_at) VALUES ('t1', 'r1', '2099-01-01T00:00:00Z')")
    conn.execute("INSERT INTO diary_states (respondent_id, revision, state) VALUES ('r1', 1, '{}')")
    conn.execute(
        "INSERT INTO submissions (respondent_id, experiment_id, date, status, payload) VALUES ('r1', 'e', '2026-01-01', 100, '{}')"
    )
    conn.execute(
        "INSERT INTO registration_log (operation, experiment_id, count) VALUES ('register', 'e', 1)"
    )

    assert db.migrate(conn, db.MIGRATIONS_DIR) == [5, 6]

    for table, expected in [
        ('respondents', 1), ('tokens', 1), ('diary_states', 1), ('submissions', 1), ('registration_log', 1),
    ]:
        assert conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == expected, table
    assert conn.execute('SELECT COUNT(*) FROM questionnaires').fetchone()[0] == 0


def test_one_row_per_respondent_and_study(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    add_respondent(conn, 'r1')
    add_questionnaire(conn, 'r1', 'mumtime')
    add_questionnaire(conn, 'r1', 'another-study')  # a different study is a different row
    with pytest.raises(sqlite3.IntegrityError):
        add_questionnaire(conn, 'r1', 'mumtime')


def test_every_respondent_may_have_one(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    for id in ('r1', 'r2'):
        add_respondent(conn, id)
        add_questionnaire(conn, id)
    assert conn.execute('SELECT COUNT(*) FROM questionnaires').fetchone()[0] == 2


@pytest.mark.parametrize('state', ['not started', 'in progress', 'submitted', 'ineligible'])
def test_the_four_states_are_allowed(conn, state):
    db.migrate(conn, db.MIGRATIONS_DIR)
    add_respondent(conn, 'r1')
    add_questionnaire(conn, 'r1', state=state)


@pytest.mark.parametrize('state', ['', 'done', 'SUBMITTED', None])
def test_any_other_state_is_refused(conn, state):
    db.migrate(conn, db.MIGRATIONS_DIR)
    add_respondent(conn, 'r1')
    with pytest.raises(sqlite3.IntegrityError):
        add_questionnaire(conn, 'r1', state=state)


def test_it_must_belong_to_a_respondent(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    with pytest.raises(sqlite3.IntegrityError):
        add_questionnaire(conn, 'nobody')


def test_deleting_a_respondent_deletes_their_questionnaire_and_nobody_elses(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    for id in ('r1', 'r2'):
        add_respondent(conn, id)
        add_questionnaire(conn, id)
    conn.execute("DELETE FROM respondents WHERE id = 'r1'")
    assert [r['respondent_id'] for r in conn.execute('SELECT respondent_id FROM questionnaires')] == ['r2']


def test_a_new_row_starts_empty_with_a_time(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    add_respondent(conn, 'r1')
    add_questionnaire(conn, 'r1')
    row = conn.execute('SELECT * FROM questionnaires').fetchone()
    assert (row['section'], row['answers'], row['submitted_at']) == (0, '{}', None)
    assert row['updated_at'].endswith('Z')


def test_the_table_has_no_column_that_could_hold_a_code_or_a_key(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    columns = [row['name'] for row in conn.execute('PRAGMA table_info(questionnaires)')]
    assert columns == [
        'respondent_id', 'experiment_id', 'form', 'state', 'section', 'answers', 'updated_at', 'submitted_at',
    ]


# ---- forms (ELiDDI#558)

def test_existing_rows_become_the_main_form_with_everything_else_kept(conn, tmp_path):
    db.migrate(conn, migrations_up_to(tmp_path, 5))
    add_respondent(conn, 'r1')
    conn.execute(
        "INSERT INTO questionnaires (respondent_id, experiment_id, state, section, answers, submitted_at)"
        " VALUES ('r1', 'mumtime', 'submitted', 3, '{\"a\": 1}', '2026-10-27T09:00:00Z')"
    )

    db.migrate(conn, db.MIGRATIONS_DIR)

    row = conn.execute('SELECT * FROM questionnaires').fetchone()
    assert (row['form'], row['state'], row['section'], row['answers'], row['submitted_at']) == (
        'main', 'submitted', 3, '{"a": 1}', '2026-10-27T09:00:00Z')


def test_one_row_per_respondent_study_and_form(conn):
    db.migrate(conn, db.MIGRATIONS_DIR)
    add_respondent(conn, 'r1')
    add_questionnaire(conn, 'r1')
    conn.execute(
        "INSERT INTO questionnaires (respondent_id, experiment_id, form, state) VALUES ('r1', 'mumtime', 'after_day', 'in progress')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO questionnaires (respondent_id, experiment_id, form, state) VALUES ('r1', 'mumtime', 'after_day', 'in progress')"
        )
