import pytest

from app import codes, create_app, db

KEY = 'a-long-registration-test-key'
URL = '/registration/respondents'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_REGISTRATION_KEY', KEY)
    return create_app(data_dir=tmp_path / 'data', database=tmp_path / 'eliddi.sqlite3')


@pytest.fixture
def client(app):
    return app.test_client()


def item(reference='p-1', experiment='mumtime'):
    return {'reference': reference, 'experimentID': experiment}


def register(client, items, key=KEY, headers=None):
    headers = dict(headers or {})
    if key is not None:
        headers['Authorization'] = f'Bearer {key}'
    return client.post(URL, json={'respondents': items}, headers=headers)


def rows(app, sql, args=()):
    conn = db.connect(app.config['DATABASE'])
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def test_unset_key_means_no_such_route(tmp_path):
    app = create_app(data_dir=tmp_path / 'data', database=tmp_path / 'e.sqlite3')
    assert register(app.test_client(), [item()]).status_code == 404
    assert register(app.test_client(), [item()], key='anything').status_code == 404


@pytest.mark.parametrize('key', [None, 'wrong', ''])
def test_missing_or_wrong_key_is_401(client, key):
    response = register(client, [item()], key=key)
    assert response.status_code == 401
    assert response.headers['WWW-Authenticate'] == 'Bearer'


def test_nothing_is_stored_without_the_key(client, app):
    register(client, [item()], key='wrong')
    assert rows(app, 'SELECT * FROM respondents') == []


def test_wrong_keys_are_rate_limited_like_logins(tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_LOGIN_MAX_FAILURES', '3')
    monkeypatch.setenv('ELIDDI_REGISTRATION_KEY', KEY)
    client = create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3').test_client()
    for _ in range(3):
        assert register(client, [item()], key='wrong').status_code == 401
    blocked = register(client, [item()], key=KEY)
    assert blocked.status_code == 429
    assert int(blocked.headers['Retry-After']) > 0


def test_no_cors_headers_even_when_every_origin_is_allowed(client):
    response = register(client, [item()], headers={'Origin': 'https://evil.example'})
    assert response.status_code == 200
    assert 'Access-Control-Allow-Origin' not in response.headers


def test_preflight_is_refused(client):
    response = client.options(
        URL, headers={'Origin': 'https://evil.example', 'Access-Control-Request-Method': 'POST'}
    )
    assert response.status_code == 405
    assert 'Access-Control-Allow-Origin' not in response.headers


def test_registers_in_order_and_returns_each_code_once(client, app):
    response = register(client, [item('a'), item('b'), item('c', 'other')])
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    results = response.get_json()['results']
    assert [r['reference'] for r in results] == ['a', 'b', 'c']
    assert [r['experimentID'] for r in results] == ['mumtime', 'mumtime', 'other']
    assert all(r['status'] == 'registered' for r in results)
    assert len({r['code'] for r in results}) == 3
    assert rows(app, 'SELECT COUNT(*) AS n FROM respondents')[0]['n'] == 3


def test_a_code_works_at_login_and_is_stored_only_as_a_hash(client, app):
    code = register(client, [item()]).get_json()['results'][0]['code']
    assert len(codes.normalize_code(code)) == app.config['CODE_LENGTH']
    row = rows(app, 'SELECT * FROM respondents')[0]
    assert row['code_hash'] == codes.hash_code(code, app.config['CODE_HASH_KEY'])
    assert row['experiment_id'] == 'mumtime' and row['reference'] == 'p-1'
    assert code not in str(tuple(row)) and codes.normalize_code(code) not in str(tuple(row))
    assert client.post('/login', json={'code': code, 'experimentID': 'mumtime'}).status_code == 200


def test_a_known_reference_is_reported_with_no_code_and_keeps_its_own_code(client, app):
    first = register(client, [item('a')]).get_json()['results'][0]
    again = register(client, [item('a'), item('b')]).get_json()['results']
    assert again[0] == {'reference': 'a', 'experimentID': 'mumtime', 'status': 'already registered'}
    assert again[1]['status'] == 'registered'
    assert client.post('/login', json={'code': first['code'], 'experimentID': 'mumtime'}).status_code == 200
    assert rows(app, 'SELECT COUNT(*) AS n FROM respondents')[0]['n'] == 2


def test_same_reference_in_another_study_is_a_different_respondent(client):
    results = register(client, [item('a', 'one'), item('a', 'two')]).get_json()['results']
    assert [r['status'] for r in results] == ['registered', 'registered']


@pytest.mark.parametrize(
    'items',
    [
        [],
        [item()] * 2,
        [item(), {'reference': 'x'}],
        [item(), {'experimentID': 'mumtime'}],
        [item(), item('y', 'bad id!')],
        [item(), item('y', '')],
        [item(), item('', 'mumtime')],
        [item(), item(5)],
        [item(), 'text'],
        [item('z' * 201)],
    ],
)
def test_a_bad_call_is_400_and_stores_nothing(client, app, items):
    assert register(client, items).status_code == 400
    assert rows(app, 'SELECT * FROM respondents') == []
    assert rows(app, 'SELECT * FROM registration_log') == []


def test_a_bad_item_after_a_new_one_stores_nothing(client, app):
    assert register(client, [item('ok'), item('bad', 'no no')]).status_code == 400
    assert rows(app, 'SELECT * FROM respondents') == []


@pytest.mark.parametrize('body', [None, 'text', [], {}, {'respondents': 'x'}])
def test_malformed_body_is_400(client, body):
    response = client.post(URL, json=body, headers={'Authorization': f'Bearer {KEY}'})
    assert response.status_code == 400


def test_non_json_body_is_400(client):
    response = client.post(URL, data='nope', headers={'Authorization': f'Bearer {KEY}'})
    assert response.status_code == 400


def test_five_hundred_is_allowed_and_five_hundred_and_one_is_not(client):
    assert register(client, [item(f'r{i}') for i in range(500)]).status_code == 200
    assert register(client, [item(f'q{i}') for i in range(501)]).status_code == 400


def test_each_call_is_logged_per_study_without_secrets(client, app):
    result = register(client, [item('a'), item('b'), item('c', 'other')]).get_json()['results']
    register(client, [item('a')])  # nothing new: nothing logged
    log = rows(app, 'SELECT operation, experiment_id, count FROM registration_log ORDER BY id')
    assert [tuple(r) for r in log] == [('register', 'mumtime', 2), ('register', 'other', 1)]
    text = str([tuple(r) for r in rows(app, 'SELECT * FROM registration_log')])
    assert KEY not in text and result[0]['code'] not in text
    assert "'a'" not in text and "'b'" not in text  # no reference


def test_a_short_key_is_warned_about(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv('ELIDDI_REGISTRATION_KEY', 'short')
    create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3')
    assert 'ELIDDI_REGISTRATION_KEY is shorter than 16' in caplog.text
