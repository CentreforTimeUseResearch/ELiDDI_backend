import pytest

from app import create_app, db, respondents


@pytest.fixture
def app(tmp_path):
    app = create_app(data_dir=tmp_path / 'data', database=tmp_path / 'eliddi.sqlite3')
    conn = db.connect(app.config['DATABASE'])
    key = app.config['CODE_HASH_KEY']
    respondents.create_respondent(conn, 'NOSTUDY2', key)
    respondents.create_respondent(conn, 'STUDYAAA', key)
    respondents.create_respondent(conn, 'REVOKED2', key)
    conn.execute("UPDATE respondents SET experiment_id = 'a' WHERE id = ?", (first_id(conn, 'STUDYAAA', key),))
    conn.execute(
        "UPDATE respondents SET experiment_id = 'a', revoked_at = '2026-01-01T00:00:00Z' WHERE id = ?",
        (first_id(conn, 'REVOKED2', key),),
    )
    conn.close()
    return app


def first_id(conn, code, key):
    from app import codes

    return conn.execute('SELECT id FROM respondents WHERE code_hash = ?', (codes.hash_code(code, key),)).fetchone()['id']


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, code, **extra):
    return client.post('/login', json={'code': code, **extra})


def test_a_code_works_for_its_own_study(client):
    assert login(client, 'STUDYAAA', experimentID='a').status_code == 200


def test_a_code_fails_for_another_study_like_a_wrong_code(client):
    wrong_code = login(client, 'ZZZZZZZZ', experimentID='b')
    other_study = login(client, 'STUDYAAA', experimentID='b')
    assert other_study.status_code == wrong_code.status_code == 401
    assert other_study.get_json() == wrong_code.get_json()


def test_a_study_code_fails_when_no_study_is_sent(client):
    assert login(client, 'STUDYAAA').status_code == 401


@pytest.mark.parametrize('extra', [{}, {'experimentID': 'anything'}, {'experimentID': None}])
def test_a_respondent_with_no_study_works_either_way(client, extra):
    assert login(client, 'NOSTUDY2', **extra).status_code == 200


def test_a_revoked_respondent_cannot_log_in_and_is_not_told_why(client):
    revoked = login(client, 'REVOKED2', experimentID='a')
    wrong_code = login(client, 'ZZZZZZZZ', experimentID='a')
    assert revoked.status_code == 401
    assert revoked.get_json() == wrong_code.get_json()


def test_a_refused_study_login_counts_as_a_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_LOGIN_MAX_FAILURES', '2')
    app = create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3')
    conn = db.connect(app.config['DATABASE'])
    respondents.create_respondent(conn, 'STUDYAAA', app.config['CODE_HASH_KEY'])
    conn.execute("UPDATE respondents SET experiment_id = 'a'")
    conn.close()
    client = app.test_client()
    assert login(client, 'STUDYAAA', experimentID='b').status_code == 401
    assert login(client, 'STUDYAAA', experimentID='b').status_code == 401
    assert login(client, 'STUDYAAA', experimentID='a').status_code == 429


@pytest.mark.parametrize('value', ['bad id!', '', 5, ['a'], 'x' * 65])
def test_a_malformed_experiment_id_is_400(client, value):
    assert login(client, 'NOSTUDY2', experimentID=value).status_code == 400
