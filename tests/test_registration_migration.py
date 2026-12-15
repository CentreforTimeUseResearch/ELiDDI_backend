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


def add_respondent(conn, id, experiment_id=None, reference=None):
    conn.execute(
        'INSERT INTO respondents (id, code_hash, experiment_id, reference) VALUES (?, ?, ?, ?)',
        (id, f'hash-{id}', experiment_id, reference),
    )


def test_a_database_with_data_keeps_all_of_it(conn, tmp_path):
    db.migrate(conn, migrations_up_to(tmp_path, 3))
    conn.execute("INSERT INTO respondents (id, code_hash) VALUES ('r1', 'h1')")
    conn.execute("INSERT INTO tokens (token_hash, respondent_id, expires_at) VALUES ('t1', 'r1', '2099-01-01T00:00:00Z')")
    conn.execute("INSERT INTO diary_states (respondent_id, revision, state) VALUES ('r1', 1, '{}')")
    conn.execute(
        "INSERT INTO submissions (respondent_id, experiment_id, date, status, payload) VALUES ('r1', 'e', '2026-01-01', 100, '{}')"
    )

    assert db.migrate(conn)[0] == 4  # applied first; later migrations follow

    assert conn.execute('SELECT COUNT(*) FROM respondents').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM tokens').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM diary_states').fetchone()[0] == 1
    assert conn.execute('SELECT COUNT(*) FROM submissions').fetchone()[0] == 1


def test_existing_respondents_have_no_study_no_reference_and_are_not_revoked(conn, tmp_path):
    db.migrate(conn, migrations_up_to(tmp_path, 3))
    conn.execute("INSERT INTO respondents (id, code_hash) VALUES ('r1', 'h1')")
    db.migrate(conn)

    row = conn.execute("SELECT experiment_id, reference, revoked_at FROM respondents WHERE id = 'r1'").fetchone()
    assert tuple(row) == (None, None, None)


def test_a_reference_is_unique_within_a_study(conn):
    db.migrate(conn)
    add_respondent(conn, 'a', 'study-1', 'ref-1')

    with pytest.raises(sqlite3.IntegrityError):
        add_respondent(conn, 'b', 'study-1', 'ref-1')


def test_the_same_reference_in_another_study_is_fine(conn):
    db.migrate(conn)
    add_respondent(conn, 'a', 'study-1', 'ref-1')
    add_respondent(conn, 'b', 'study-2', 'ref-1')

    assert conn.execute('SELECT COUNT(*) FROM respondents').fetchone()[0] == 2


def test_a_reference_with_no_study_is_still_unique(conn):
    db.migrate(conn)
    add_respondent(conn, 'a', None, 'ref-1')

    with pytest.raises(sqlite3.IntegrityError):
        add_respondent(conn, 'b', None, 'ref-1')


def test_any_number_of_respondents_may_have_no_reference(conn):
    db.migrate(conn)
    for n in range(3):
        add_respondent(conn, f'r{n}', 'study-1', None)
        add_respondent(conn, f'x{n}', None, None)

    assert conn.execute('SELECT COUNT(*) FROM respondents').fetchone()[0] == 6


def test_the_registration_log_has_no_column_for_a_code_a_key_or_a_reference(conn):
    db.migrate(conn)

    columns = [row['name'] for row in conn.execute('PRAGMA table_info(registration_log)')]
    assert columns == ['id', 'logged_at', 'operation', 'experiment_id', 'count']
