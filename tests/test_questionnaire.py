import json

import pytest

from app import create_app, db, respondents

CODE = 'ABCDEFGH'
OTHER = 'ZZZZZZZZ'
STUDY_CODE = 'STUDYAAA'
ANSWERS = {'nationality': 'Cyprus', 'age': 34, 'household': ['Partner', 'Children'], 'children_ages_years[]': ['3', '7']}


@pytest.fixture
def app(tmp_path):
    app = create_app(data_dir=tmp_path / 'data', database=tmp_path / 'eliddi.sqlite3')
    conn = db.connect(app.config['DATABASE'])
    key = app.config['CODE_HASH_KEY']
    app.rid = respondents.create_respondent(conn, CODE, key)  # no study
    app.other = respondents.create_respondent(conn, OTHER, key)
    app.study_rid = respondents.create_respondent(conn, STUDY_CODE, key)
    conn.execute("UPDATE respondents SET experiment_id = 'mumtime' WHERE id = ?", (app.study_rid,))
    conn.close()
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def headers_for(client, code, experiment=None):
    body = {'code': code} if experiment is None else {'code': code, 'experimentID': experiment}
    token = client.post('/login', json=body).get_json()['token']
    return {'Authorization': f'Bearer {token}'}


@pytest.fixture
def h(client):
    return headers_for(client, CODE)


def put(client, h, experiment='mumtime', **body):
    body.setdefault('section', 1)
    body.setdefault('answers', ANSWERS)
    return client.put(f'/questionnaire/{experiment}', json=body, headers=h)


def rows(app, sql, args=()):
    conn = db.connect(app.config['DATABASE'])
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


# ---- access

@pytest.mark.parametrize('method,path', [
    ('get', '/questionnaire/mumtime'), ('put', '/questionnaire/mumtime'),
    ('post', '/questionnaire/mumtime/submit'), ('get', '/progress?experimentID=mumtime'),
])
def test_every_call_needs_a_login(client, method, path):
    assert getattr(client, method)(path).status_code == 401
    assert getattr(client, method)(path, headers={'Authorization': 'Bearer nope'}).status_code == 401


def test_a_study_respondent_may_use_only_their_own_study_and_is_not_told_why(client, app):
    h = headers_for(client, STUDY_CODE, 'mumtime')
    assert put(client, h, 'mumtime').status_code == 200
    for response in (
        put(client, h, 'another'),
        client.get('/questionnaire/another', headers=h),
        client.post('/questionnaire/another/submit', json={'answers': {}}, headers=h),
        client.get('/progress?experimentID=another', headers=h),
    ):
        assert response.status_code == 401
        assert response.get_json() == {'error': 'login required'}
    assert [r['experiment_id'] for r in rows(app, 'SELECT experiment_id FROM questionnaires')] == ['mumtime']


def test_a_respondent_with_no_study_may_use_any(client, h):
    assert put(client, h, 'mumtime').status_code == 200
    assert put(client, h, 'another').status_code == 200


@pytest.mark.parametrize('experiment', ['bad id!', 'x' * 65])
def test_a_malformed_experiment_id_is_refused(client, h, experiment):
    assert client.get(f'/questionnaire/{experiment}', headers=h).status_code == 401
    assert client.get('/progress', query_string={'experimentID': experiment}, headers=h).status_code == 401
    assert client.get('/progress', headers=h).status_code == 401


def test_a_revoked_respondent_is_refused_even_with_a_token(client, app, h):
    conn = db.connect(app.config['DATABASE'])
    conn.execute("UPDATE respondents SET revoked_at = '2026-01-01T00:00:00Z' WHERE id = ?", (app.rid,))
    conn.close()
    assert client.get('/questionnaire/mumtime', headers=h).status_code == 401


def test_respondents_cannot_see_each_others_questionnaire(client, h):
    put(client, h)
    other = headers_for(client, OTHER)
    assert client.get('/questionnaire/mumtime', headers=other).get_json()['state'] == 'not started'


# ---- reading and saving

def test_nothing_saved_is_not_started(client, h):
    assert client.get('/questionnaire/mumtime', headers=h).get_json() == {
        'experimentID': 'mumtime', 'state': 'not started', 'section': 0, 'answers': {}}
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'not started'}


def test_a_draft_is_saved_and_read_back_exactly(client, h):
    response = put(client, h, section=2)
    assert response.get_json() == {'state': 'in progress'}
    assert response.headers['Cache-Control'] == 'no-store'
    got = client.get('/questionnaire/mumtime', headers=h)
    assert got.get_json() == {'experimentID': 'mumtime', 'state': 'in progress', 'section': 2, 'answers': ANSWERS}
    assert got.headers['Cache-Control'] == 'no-store'
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'in progress'}


def test_a_save_replaces_the_earlier_one(client, h, app):
    put(client, h, section=1, answers={'a': 1, 'b': 2})
    put(client, h, section=3, answers={'a': 5})
    got = client.get('/questionnaire/mumtime', headers=h).get_json()
    assert (got['section'], got['answers']) == (3, {'a': 5})
    assert len(rows(app, 'SELECT * FROM questionnaires')) == 1


def test_the_questionnaire_may_say_the_respondent_is_ineligible_and_then_correct_it(client, h):
    assert put(client, h, state='ineligible').get_json() == {'state': 'ineligible'}
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'ineligible'}
    put(client, h)  # went back and changed the answer
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'in progress'}


@pytest.mark.parametrize('body', [
    {'section': 1}, {'section': 1, 'answers': []}, {'section': 1, 'answers': 'x'},
    {'answers': {}}, {'section': -1, 'answers': {}}, {'section': '1', 'answers': {}}, {'section': True, 'answers': {}},
    {'section': 1, 'answers': {}, 'state': 'submitted'}, {'section': 1, 'answers': {}, 'state': 'done'},
])
def test_a_bad_save_is_422_and_stores_nothing(client, h, app, body):
    assert client.put('/questionnaire/mumtime', json=body, headers=h).status_code == 422
    assert rows(app, 'SELECT * FROM questionnaires') == []


@pytest.mark.parametrize('body', [[], 'text', 5, None])
def test_a_body_that_is_not_an_object_is_400(client, h, body):
    assert client.put('/questionnaire/mumtime', json=body, headers=h).status_code == 400


def test_a_body_that_is_not_json_is_400(client, h):
    assert client.put('/questionnaire/mumtime', data='nope', headers=h).status_code == 400


def test_a_save_over_the_cap_is_413_and_stores_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_QUESTIONNAIRE_MAX_BYTES', '300')
    app = create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3')
    conn = db.connect(app.config['DATABASE'])
    respondents.create_respondent(conn, CODE, app.config['CODE_HASH_KEY'])
    conn.close()
    client = app.test_client()
    h = headers_for(client, CODE)
    assert put(client, h, answers={'a': 'x' * 100}).status_code == 200
    assert put(client, h, answers={'a': 'x' * 1000}).status_code == 413
    assert client.get('/questionnaire/mumtime', headers=h).get_json()['answers'] == {'a': 'x' * 100}
    assert client.post('/questionnaire/mumtime/submit', json={'answers': {'a': 'x' * 1000}}, headers=h).status_code == 413


# ---- submit

def test_submit_finishes_the_saved_draft(client, h):
    put(client, h, section=6)
    response = client.post('/questionnaire/mumtime/submit', headers=h)
    assert response.get_json() == {'state': 'submitted'}
    got = client.get('/questionnaire/mumtime', headers=h).get_json()
    assert (got['state'], got['answers']) == ('submitted', ANSWERS)
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'submitted'}


def test_submit_may_carry_the_final_answers(client, h):
    put(client, h, answers={'a': 1})
    client.post('/questionnaire/mumtime/submit', json={'answers': {'a': 1, 'last': 'yes'}}, headers=h)
    assert client.get('/questionnaire/mumtime', headers=h).get_json()['answers'] == {'a': 1, 'last': 'yes'}


def test_submit_with_answers_and_no_draft_works(client, h):
    assert client.post('/questionnaire/mumtime/submit', json={'answers': {'a': 1}}, headers=h).status_code == 200
    assert client.get('/questionnaire/mumtime', headers=h).get_json()['state'] == 'submitted'


def test_submit_with_nothing_saved_is_409(client, h, app):
    assert client.post('/questionnaire/mumtime/submit', headers=h).status_code == 409
    assert rows(app, 'SELECT * FROM questionnaires') == []


def test_a_bad_submit_body_is_refused(client, h):
    put(client, h)
    assert client.post('/questionnaire/mumtime/submit', json={'answers': 'x'}, headers=h).status_code == 422
    assert client.post('/questionnaire/mumtime/submit', json=[1], headers=h).status_code == 400
    assert client.get('/questionnaire/mumtime', headers=h).get_json()['state'] == 'in progress'


def test_submitting_again_changes_nothing(client, h, app):
    put(client, h)
    client.post('/questionnaire/mumtime/submit', headers=h)
    first = rows(app, 'SELECT * FROM questionnaires')[0]
    again = client.post('/questionnaire/mumtime/submit', json={'answers': {'other': 1}}, headers=h)
    assert again.status_code == 200 and again.get_json() == {'state': 'submitted'}
    assert tuple(rows(app, 'SELECT * FROM questionnaires')[0]) == tuple(first)
    assert json.loads(first['answers']) == ANSWERS and first['submitted_at']


def test_after_submit_a_save_is_409_and_changes_nothing(client, h):
    put(client, h)
    client.post('/questionnaire/mumtime/submit', headers=h)
    assert put(client, h, answers={'changed': 1}).status_code == 409
    assert client.get('/questionnaire/mumtime', headers=h).get_json()['answers'] == ANSWERS


def test_an_ineligible_respondent_cannot_submit(client, h):
    put(client, h, state='ineligible')
    assert client.post('/questionnaire/mumtime/submit', headers=h).status_code == 409
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'ineligible'}


# ---- the browser

def test_the_questionnaire_origin_may_call_it_when_listed(tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_CORS_ORIGINS', 'https://q.example.org')
    app = create_app(data_dir=tmp_path / 'd', database=tmp_path / 'e.sqlite3')
    client = app.test_client()
    preflight = client.options('/questionnaire/mumtime', headers={
        'Origin': 'https://q.example.org', 'Access-Control-Request-Method': 'PUT'})
    assert preflight.status_code in (200, 204)
    assert preflight.headers['Access-Control-Allow-Origin'] == 'https://q.example.org'
    assert 'PUT' in preflight.headers['Access-Control-Allow-Methods']
    other = client.options('/questionnaire/mumtime', headers={'Origin': 'https://evil.example'})
    assert 'Access-Control-Allow-Origin' not in other.headers


def test_erasing_a_respondent_removes_the_questionnaire(client, h, app):
    put(client, h)
    conn = db.connect(app.config['DATABASE'])
    conn.execute('DELETE FROM respondents WHERE id = ?', (app.rid,))
    conn.close()
    assert rows(app, 'SELECT * FROM questionnaires') == []


# ---- forms (ELiDDI#558): a post-day form has its own record and never touches /progress

def test_a_form_has_its_own_record_and_the_main_one_is_untouched(client, h, app):
    put(client, h)
    assert client.put('/questionnaire/mumtime?form=after_day', json={'section': 2, 'answers': {'d1': 'x'}}, headers=h).status_code == 200

    main = client.get('/questionnaire/mumtime', headers=h).get_json()
    after = client.get('/questionnaire/mumtime?form=after_day', headers=h).get_json()

    assert (main['section'], main['answers']) == (1, ANSWERS)
    assert (after['state'], after['section'], after['answers']) == ('in progress', 2, {'d1': 'x'})
    assert [r['form'] for r in rows(app, 'SELECT form FROM questionnaires ORDER BY form')] == ['after_day', 'main']


def test_a_form_nobody_has_saved_is_not_started(client, h):
    put(client, h)
    assert client.get('/questionnaire/mumtime?form=after_day', headers=h).get_json()['state'] == 'not started'


def test_progress_reads_only_the_main_form(client, h):
    client.put('/questionnaire/mumtime?form=after_day', json={'section': 0, 'answers': {}}, headers=h)
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'not started'}

    client.post('/questionnaire/mumtime/submit', json={'answers': ANSWERS}, headers=h)
    client.put('/questionnaire/mumtime?form=after_day', json={'section': 1, 'answers': {'d1': 'x'}}, headers=h)
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'submitted'}


def test_submitting_a_form_leaves_the_others_alone(client, h):
    client.put('/questionnaire/mumtime?form=after_day', json={'section': 1, 'answers': {'d1': 'x'}}, headers=h)
    assert client.post('/questionnaire/mumtime/submit?form=after_day', headers=h).get_json() == {'state': 'submitted'}

    assert client.get('/questionnaire/mumtime?form=after_day', headers=h).get_json()['state'] == 'submitted'
    assert client.put('/questionnaire/mumtime?form=after_day', json={'section': 1, 'answers': {}}, headers=h).status_code == 409
    assert client.get('/progress?experimentID=mumtime', headers=h).get_json() == {'questionnaire': 'not started'}
    assert put(client, h).status_code == 200  # the main questionnaire can still be saved


@pytest.mark.parametrize('form', ['', 'After', 'a-b', 'a b', 'x' * 33, 'main%2Fx'])
def test_a_malformed_form_is_422_everywhere_and_stores_nothing(client, h, app, form):
    assert client.get('/questionnaire/mumtime', query_string={'form': form}, headers=h).status_code == 422
    assert client.put('/questionnaire/mumtime', query_string={'form': form}, json={'section': 0, 'answers': {}}, headers=h).status_code == 422
    assert client.post('/questionnaire/mumtime/submit', query_string={'form': form}, json={'answers': {}}, headers=h).status_code == 422
    assert rows(app, 'SELECT * FROM questionnaires') == []


def test_naming_the_main_form_is_the_same_as_leaving_it_out(client, h):
    put(client, h)
    assert client.get('/questionnaire/mumtime?form=main', headers=h).get_json() == client.get('/questionnaire/mumtime', headers=h).get_json()
