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
    assert again[0] == {'reference': 'a', 'experimentID': 'mumtime', 'status': 'already registered',
                        'respondentId': first['respondentId']}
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


# ---- reissue, revoke, erase

def call(client, operation, items, key=KEY):
    return client.post(
        f'{URL}/{operation}', json={'respondents': items}, headers={'Authorization': f'Bearer {key}'}
    )


def login(client, code, experiment='mumtime'):
    return client.post('/login', json={'code': code, 'experimentID': experiment})


def seed(client, app, reference='p-1', experiment='mumtime'):
    """A registered Respondent with a saved diary, a login and two submissions."""
    code = register(client, [item(reference, experiment)]).get_json()['results'][0]['code']
    token = login(client, code, experiment).get_json()['token']
    headers = {'Authorization': f'Bearer {token}'}
    assert client.put('/state', json={'baseRevision': 0, 'stateVersion': 1, 'state': {'a': 1}}, headers=headers).status_code in (200, 201)
    for day in ('2026-10-28', '2026-10-29'):
        payload = {'experimentID': experiment, 'date': day, 'status': 100, 'timelines': []}
        assert client.post('/submit', json=payload, headers=headers).status_code == 201
    return code, token


@pytest.mark.parametrize('operation', ['reissue', 'revoke', 'erase'])
def test_each_call_needs_the_key_and_is_not_for_browsers(client, operation):
    assert call(client, operation, [item()], key='wrong').status_code == 401
    assert client.options(f'{URL}/{operation}').status_code == 405


@pytest.mark.parametrize('operation', ['reissue', 'revoke', 'erase'])
def test_each_call_is_404_with_no_key_set(tmp_path, operation):
    app = create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3')
    assert call(app.test_client(), operation, [item()]).status_code == 404


@pytest.mark.parametrize('operation', ['reissue', 'revoke', 'erase'])
def test_each_call_rejects_a_bad_list_whole(client, app, operation):
    seed(client, app)
    assert call(client, operation, [item(), item('x', 'bad id!')]).status_code == 400
    assert call(client, operation, []).status_code == 400
    assert rows(app, 'SELECT revoked_at FROM respondents')[0]['revoked_at'] is None


def test_reissue_replaces_the_code_and_keeps_the_data(client, app):
    old, _ = seed(client, app)
    before = rows(app, 'SELECT * FROM submissions')
    result = call(client, 'reissue', [item()]).get_json()['results'][0]
    assert result['status'] == 'reissued' and result['code'] != old
    assert login(client, old).status_code == 401
    token = login(client, result['code']).get_json()['token']
    state = client.get('/state', headers={'Authorization': f'Bearer {token}'})
    assert state.get_json()['state'] == {'a': 1}
    assert [tuple(r) for r in rows(app, 'SELECT * FROM submissions')] == [tuple(r) for r in before]


def test_a_reissued_code_is_stored_only_as_a_hash(client, app):
    seed(client, app)
    code = call(client, 'reissue', [item()]).get_json()['results'][0]['code']
    assert rows(app, 'SELECT code_hash FROM respondents')[0]['code_hash'] == codes.hash_code(
        code, app.config['CODE_HASH_KEY']
    )


def test_a_revoked_respondent_gets_no_new_code(client, app):
    seed(client, app)
    call(client, 'revoke', [item()])
    assert call(client, 'reissue', [item()]).get_json()['results'][0] == {
        'reference': 'p-1', 'experimentID': 'mumtime', 'status': 'revoked',
        'respondentId': rows(app, 'SELECT id FROM respondents')[0]['id'],
    }


def test_revoke_blocks_login_and_ends_open_logins_and_keeps_the_data(client, app):
    code, token = seed(client, app)
    assert call(client, 'revoke', [item()]).get_json()['results'][0]['status'] == 'revoked'
    assert login(client, code).status_code == 401
    assert client.get('/state', headers={'Authorization': f'Bearer {token}'}).status_code == 401
    assert rows(app, 'SELECT COUNT(*) AS n FROM submissions')[0]['n'] == 2
    assert rows(app, 'SELECT COUNT(*) AS n FROM diary_states')[0]['n'] == 1
    assert call(client, 'revoke', [item()]).get_json()['results'][0]['status'] == 'already revoked'


def test_revoked_submissions_are_still_exported(client, app):
    from app.export import build_export

    seed(client, app)
    call(client, 'revoke', [item()])
    assert build_export(db.connect(app.config['DATABASE']))['count'] == 2


def test_erase_removes_the_respondent_and_everything_of_theirs_and_nobody_elses(client, app):
    seed(client, app, 'gone')
    seed(client, app, 'stays')
    result = call(client, 'erase', [item('gone')]).get_json()['results'][0]
    assert result == {
        'reference': 'gone', 'experimentID': 'mumtime', 'status': 'erased',
        'deleted': {'submissions': 2, 'states': 1, 'tokens': 1, 'questionnaires': 0},
    }
    assert [r['reference'] for r in rows(app, 'SELECT reference FROM respondents')] == ['stays']
    assert rows(app, 'SELECT COUNT(*) AS n FROM submissions')[0]['n'] == 2
    assert rows(app, 'SELECT COUNT(*) AS n FROM diary_states')[0]['n'] == 1
    assert rows(app, 'SELECT COUNT(*) AS n FROM tokens')[0]['n'] == 1
    assert call(client, 'erase', [item('gone')]).get_json()['results'][0]['status'] == 'unknown reference'
    # the reference can be registered again, as a new Respondent
    assert register(client, [item('gone')]).get_json()['results'][0]['status'] == 'registered'


def test_an_unknown_reference_is_reported_and_the_others_still_happen(client, app):
    seed(client, app, 'a')
    seed(client, app, 'b')
    results = call(client, 'revoke', [item('a'), item('nope'), item('b', 'mumtime')]).get_json()['results']
    assert [r['status'] for r in results] == ['revoked', 'unknown reference', 'revoked']
    # a reference is looked up within its own study
    other = call(client, 'erase', [item('a', 'another-study')]).get_json()['results'][0]
    assert other['status'] == 'unknown reference'


def test_each_operation_is_logged_with_counts_and_no_references(client, app):
    seed(client, app, 'secret-ref')
    seed(client, app, 'other-ref')
    call(client, 'reissue', [item('secret-ref'), item('nope')])
    call(client, 'revoke', [item('secret-ref')])
    call(client, 'erase', [item('other-ref')])
    call(client, 'revoke', [item('nope')])  # nothing changed: nothing logged
    log = rows(app, 'SELECT operation, experiment_id, count FROM registration_log ORDER BY id')
    assert [tuple(r) for r in log] == [
        ('register', 'mumtime', 1), ('register', 'mumtime', 1),
        ('reissue', 'mumtime', 1), ('revoke', 'mumtime', 1), ('erase', 'mumtime', 1),
    ]
    assert 'ref' not in str([tuple(r) for r in rows(app, 'SELECT * FROM registration_log')])


# ---- status

def status(client, items):
    return call(client, 'status', items).get_json()['results']


def test_status_needs_the_key_and_is_not_for_browsers(client):
    assert call(client, 'status', [item()], key='wrong').status_code == 401
    assert client.options(f'{URL}/status').status_code == 405


def test_a_new_respondent_is_registered_with_no_activity(client, app):
    register(client, [item()])
    assert status(client, [item()]) == [
        {'reference': 'p-1', 'experimentID': 'mumtime', 'status': 'registered',
         'respondentId': rows(app, 'SELECT id FROM respondents')[0]['id'],
         'revoked': False, 'lastActiveAt': None, 'submittedDays': 0, 'questionnaire': 'not started'}
    ]


def test_a_saved_diary_means_started(client, app):
    code = register(client, [item()]).get_json()['results'][0]['code']
    token = login(client, code).get_json()['token']
    client.put('/state', json={'baseRevision': 0, 'stateVersion': 1, 'state': {'a': 1}},
               headers={'Authorization': f'Bearer {token}'})
    result = status(client, [item()])[0]
    assert result['status'] == 'started' and result['submittedDays'] == 0
    assert result['lastActiveAt'] is not None


def test_a_login_alone_is_activity_but_not_started(client):
    code = register(client, [item()]).get_json()['results'][0]['code']
    login(client, code)
    result = status(client, [item()])[0]
    assert result['status'] == 'registered' and result['lastActiveAt'] is not None


def test_submitted_counts_distinct_days_with_a_complete_diary(client, app):
    _, token = seed(client, app)  # two days, both complete
    headers = {'Authorization': f'Bearer {token}'}
    again = {'experimentID': 'mumtime', 'date': '2026-10-28', 'status': 100, 'timelines': []}
    client.post('/submit', json=again, headers=headers)  # the same day twice
    third = {'experimentID': 'mumtime', 'date': '2026-10-30', 'status': 0, 'timelines': []}
    client.post('/submit', json=third, headers=headers)  # in progress only
    result = status(client, [item()])[0]
    assert result['status'] == 'submitted' and result['submittedDays'] == 2


def test_an_in_progress_submission_alone_is_started(client, app):
    code = register(client, [item()]).get_json()['results'][0]['code']
    token = login(client, code).get_json()['token']
    payload = {'experimentID': 'mumtime', 'date': '2026-10-28', 'status': 0, 'timelines': []}
    client.post('/submit', json=payload, headers={'Authorization': f'Bearer {token}'})
    assert status(client, [item()])[0]['status'] == 'started'


def put_questionnaire(app, rid, experiment, state, answers='{"secret": "answer"}'):
    conn = db.connect(app.config['DATABASE'])
    conn.execute(
        'INSERT INTO questionnaires (respondent_id, experiment_id, state, answers) VALUES (?, ?, ?, ?)',
        (rid, experiment, state, answers),
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize('state', ['in progress', 'submitted', 'ineligible'])
def test_status_reports_the_questionnaire_state_and_never_an_answer(client, app, state):
    register(client, [item()])
    put_questionnaire(app, rows(app, 'SELECT id FROM respondents')[0]['id'], 'mumtime', state)
    text = call(client, 'status', [item()]).get_data(as_text=True)
    assert status(client, [item()])[0]['questionnaire'] == state
    assert 'secret' not in text and 'answer' not in text


def test_status_questionnaire_is_for_this_study_only(client, app):
    register(client, [item()])
    put_questionnaire(app, rows(app, 'SELECT id FROM respondents')[0]['id'], 'other', 'submitted')
    assert status(client, [item()])[0]['questionnaire'] == 'not started'


def test_revoke_keeps_the_questionnaire_record(client, app):
    register(client, [item()])
    put_questionnaire(app, rows(app, 'SELECT id FROM respondents')[0]['id'], 'mumtime', 'in progress')
    call(client, 'revoke', [item()])
    assert rows(app, 'SELECT COUNT(*) AS n FROM questionnaires')[0]['n'] == 1
    assert status(client, [item()])[0]['questionnaire'] == 'in progress'


def test_erase_removes_and_counts_the_questionnaire_and_nobody_elses(client, app):
    seed(client, app, 'gone')
    seed(client, app, 'stays')
    ids = {r['reference']: r['id'] for r in rows(app, 'SELECT reference, id FROM respondents')}
    put_questionnaire(app, ids['gone'], 'mumtime', 'submitted')
    put_questionnaire(app, ids['stays'], 'mumtime', 'in progress')
    result = call(client, 'erase', [item('gone')]).get_json()['results'][0]
    assert result['deleted']['questionnaires'] == 1
    left = rows(app, 'SELECT respondent_id, state FROM questionnaires')
    assert [(r['respondent_id'], r['state']) for r in left] == [(ids['stays'], 'in progress')]


def test_status_says_when_revoked_and_reports_unknown_references(client, app):
    seed(client, app)
    call(client, 'revoke', [item()])
    results = status(client, [item(), item('nope')])
    assert results[0]['revoked'] is True and results[0]['status'] == 'submitted'
    assert results[1] == {'reference': 'nope', 'experimentID': 'mumtime', 'status': 'unknown reference'}


def test_status_never_returns_answers_codes_or_hashes(client, app):
    code, _ = seed(client, app)
    text = call(client, 'status', [item()]).get_data(as_text=True)
    stored = rows(app, 'SELECT code_hash FROM respondents')[0]['code_hash']
    assert codes.normalize_code(code) not in text and stored not in text
    assert set(status(client, [item()])[0]) == {
        'reference', 'experimentID', 'status', 'respondentId', 'revoked', 'lastActiveAt', 'submittedDays',
        'questionnaire',
    }


def test_status_changes_nothing_and_is_logged_without_references(client, app):
    seed(client, app)
    before = rows(app, 'SELECT * FROM respondents')
    status(client, [item(), item('nope')])
    assert [tuple(r) for r in rows(app, 'SELECT * FROM respondents')] == [tuple(r) for r in before]
    last = rows(app, 'SELECT operation, experiment_id, count FROM registration_log ORDER BY id DESC')[0]
    assert tuple(last) == ('status', 'mumtime', 1)


# ---- respondentId in the results

def test_register_returns_the_id_that_login_and_the_export_use(client, app):
    from app.export import build_export

    result = register(client, [item()]).get_json()['results'][0]
    assert result['respondentId'] == rows(app, 'SELECT id FROM respondents')[0]['id']
    token = login(client, result['code']).get_json()
    assert token['respondentId'] == result['respondentId']
    payload = {'experimentID': 'mumtime', 'date': '2026-10-28', 'status': 100, 'timelines': []}
    client.post('/submit', json=payload, headers={'Authorization': f"Bearer {token['token']}"})
    exported = build_export(db.connect(app.config['DATABASE']))['submissions']
    assert [s['respondentId'] for s in exported] == [result['respondentId']]


def test_a_repeated_call_recovers_the_id_without_a_code(client):
    first = register(client, [item()]).get_json()['results'][0]
    again = register(client, [item()]).get_json()['results'][0]
    assert again == {'reference': 'p-1', 'experimentID': 'mumtime', 'status': 'already registered',
                     'respondentId': first['respondentId']}


def test_reissue_and_status_return_the_same_id(client):
    first = register(client, [item()]).get_json()['results'][0]
    assert call(client, 'reissue', [item()]).get_json()['results'][0]['respondentId'] == first['respondentId']
    assert status(client, [item()])[0]['respondentId'] == first['respondentId']


def test_unknown_revoke_and_erase_results_carry_no_id(client, app):
    seed(client, app, 'a')
    assert 'respondentId' not in call(client, 'revoke', [item('nope')]).get_json()['results'][0]
    assert 'respondentId' not in status(client, [item('nope')])[0]
    assert 'respondentId' not in call(client, 'revoke', [item('a')]).get_json()['results'][0]
    assert 'respondentId' not in call(client, 'erase', [item('a')]).get_json()['results'][0]


def test_status_questionnaire_is_the_main_form_only(client, app):
    register(client, [item()])
    rid = rows(app, 'SELECT id FROM respondents')[0]['id']
    conn = db.connect(app.config['DATABASE'])
    conn.execute(
        "INSERT INTO questionnaires (respondent_id, experiment_id, form, state) VALUES (?, 'mumtime', 'after_day', 'submitted')",
        (rid,),
    )
    conn.close()
    assert status(client, [item()])[0]['questionnaire'] == 'not started'
