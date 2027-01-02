import hmac

from flask import Blueprint, current_app, jsonify, request

from . import auth, codes, db, respondents as respondent_store
from .patterns import EXPERIMENT_ID

registration = Blueprint('registration', __name__, url_prefix='/registration')

# ELiDDI ADR 0011: the registration system asks this backend to make login
# codes, and gets each code back once. Only the keyed hash is stored.
#
# Not for browsers: no CORS headers (cors.py skips this prefix) and a preflight
# is refused (405), so a page can never call it. The key in
# ELIDDI_REGISTRATION_KEY is separate from every other secret.

MAX_ITEMS = 500
MAX_REFERENCE_LENGTH = 200


def error(message, status):
    return jsonify(error=message), status


# None when the request carries the right key, else the response to send.
# Unset key: the route does not exist (404). A wrong key counts towards the
# same per-address limit as wrong login codes.
def check_key():
    expected = current_app.config['REGISTRATION_KEY']
    if not expected:
        return error('not found', 404)

    conn = db.get_db()
    ip = request.remote_addr or 'unknown'
    wait = auth.seconds_until_allowed(conn, ip)
    if wait:
        response, status = error('too many failed attempts, try again later', 429)
        response.headers['Retry-After'] = str(wait)
        return response, status

    scheme, _, given = request.headers.get('Authorization', '').partition(' ')
    if scheme.lower() == 'bearer' and hmac.compare_digest(given.strip().encode(), expected.encode()):
        return None
    if scheme.lower() == 'bearer' and given.strip():
        conn.execute('INSERT INTO login_failures (ip, failed_at) VALUES (?, ?)', (ip, auth.to_text(auth.utcnow())))
    response, status = error('registration key required', 401)
    response.headers['WWW-Authenticate'] = 'Bearer'
    return response, status


# The items of a request body, checked, or (None, message). Everything is
# checked before anything is stored.
def read_items(body):
    items = body.get('respondents') if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        return None, 'body must be a JSON object with a non-empty "respondents" list'
    if len(items) > MAX_ITEMS:
        return None, f'at most {MAX_ITEMS} respondents per call'
    seen = set()
    for position, item in enumerate(items):
        reference = item.get('reference') if isinstance(item, dict) else None
        experiment_id = item.get('experimentID') if isinstance(item, dict) else None
        if not isinstance(reference, str) or not reference.strip() or len(reference) > MAX_REFERENCE_LENGTH:
            return None, f'item {position}: reference is missing or invalid'
        if not isinstance(experiment_id, str) or not EXPERIMENT_ID.fullmatch(experiment_id):
            return None, f'item {position}: experimentID is missing or invalid'
        if (experiment_id, reference) in seen:
            return None, f'item {position}: reference appears twice for this study'
        seen.add((experiment_id, reference))
    return items, None


def new_code(conn):
    key = current_app.config['CODE_HASH_KEY']
    while True:
        code = codes.generate_code(current_app.config['CODE_LENGTH'], current_app.config['CODE_ALPHABET'])
        code_hash = codes.hash_code(code, key)
        if not conn.execute('SELECT 1 FROM respondents WHERE code_hash = ?', (code_hash,)).fetchone():
            return code, code_hash


def find(conn, item):
    return conn.execute(
        'SELECT id, revoked_at FROM respondents WHERE experiment_id = ? AND reference = ?',
        (item['experimentID'], item['reference']),
    ).fetchone()


def log(conn, operation, counts):
    # one row per study in the call: never a code, key or reference
    for experiment_id, count in counts.items():
        if count:
            conn.execute(
                'INSERT INTO registration_log (operation, experiment_id, count) VALUES (?, ?, ?)',
                (operation, experiment_id, count),
            )


# The steps every call shares: the key, the list, one transaction. `apply(conn,
# item)` does one item and returns (result fields, whether it changed anything);
# a reference that is not registered is reported for that item and stops nothing.
def run(operation, apply):
    failure = check_key()
    if failure is not None:
        return failure

    items, problem = read_items(request.get_json(silent=True))
    if problem:
        return error(problem, 400)

    results = []
    counts = {}
    conn = db.get_db()
    with db.transaction(conn):
        for item in items:
            fields, changed = apply(conn, item)
            results.append({'reference': item['reference'], 'experimentID': item['experimentID'], **fields})
            if changed:
                counts[item['experimentID']] = counts.get(item['experimentID'], 0) + 1
        log(conn, operation, counts)

    response = jsonify(results=results)
    response.headers['Cache-Control'] = 'no-store'
    return response


UNKNOWN = {'status': 'unknown reference'}


def route(path):
    return registration.route(path, methods=['POST'], provide_automatic_options=False)


# Registers a list of Respondents: either the new code (shown only now) or
# "already registered" for a reference that this study already has. Each known
# Respondent comes back with its respondentId, the opaque id that login returns
# and the export shows, so the registration system can join them to its records.
@route('/respondents')
def register():
    def apply(conn, item):
        found = find(conn, item)
        if found:
            return {'status': 'already registered', 'respondentId': found['id']}, False
        code, code_hash = new_code(conn)
        respondent_id = respondent_store.new_id()
        conn.execute(
            'INSERT INTO respondents (id, code_hash, experiment_id, reference) VALUES (?, ?, ?, ?)',
            (respondent_id, code_hash, item['experimentID'], item['reference']),
        )
        return {'status': 'registered', 'respondentId': respondent_id, 'code': codes.format_code(code)}, True

    return run('register', apply)


# A new code; the old one stops working. The saved diary, submissions and
# logins that are already open stay. A revoked Respondent gets no code: a new
# code would not work either.
@route('/respondents/reissue')
def reissue():
    def apply(conn, item):
        found = find(conn, item)
        if not found:
            return UNKNOWN, False
        if found['revoked_at'] is not None:
            return {'status': 'revoked', 'respondentId': found['id']}, False
        code, code_hash = new_code(conn)
        conn.execute('UPDATE respondents SET code_hash = ? WHERE id = ?', (code_hash, found['id']))
        return {'status': 'reissued', 'respondentId': found['id'], 'code': codes.format_code(code)}, True

    return run('reissue', apply)


# Blocks login and ends every open login; the data stays (and stays in the export)
@route('/respondents/revoke')
def revoke():
    def apply(conn, item):
        found = find(conn, item)
        if not found:
            return UNKNOWN, False
        if found['revoked_at'] is not None:
            return {'status': 'already revoked'}, False
        conn.execute(
            'UPDATE respondents SET revoked_at = ? WHERE id = ?', (auth.to_text(auth.utcnow()), found['id'])
        )
        conn.execute('DELETE FROM tokens WHERE respondent_id = ?', (found['id'],))
        return {'status': 'revoked'}, True

    return run('revoke', apply)


# Removes the Respondent, their saved diary, questionnaire, logins and every
# submission, and says how many of each. Submissions do not cascade from the Respondent, so they
# go first, explicitly.
@route('/respondents/erase')
def erase():
    def apply(conn, item):
        found = find(conn, item)
        if not found:
            return UNKNOWN, False
        rid = found['id']
        deleted = {
            'submissions': conn.execute('DELETE FROM submissions WHERE respondent_id = ?', (rid,)).rowcount,
            'states': conn.execute('SELECT COUNT(*) FROM diary_states WHERE respondent_id = ?', (rid,)).fetchone()[0],
            'tokens': conn.execute('SELECT COUNT(*) FROM tokens WHERE respondent_id = ?', (rid,)).fetchone()[0],
            'questionnaires': conn.execute(
                'SELECT COUNT(*) FROM questionnaires WHERE respondent_id = ?', (rid,)
            ).fetchone()[0],
        }
        # cascades to the state, questionnaire and tokens
        conn.execute('DELETE FROM respondents WHERE id = ?', (rid,))
        return {'status': 'erased', 'deleted': deleted}, True

    return run('erase', apply)


# How far a Respondent has got, and nothing about what they answered:
#   registered  nothing saved yet
#   started     a saved diary exists
#   submitted   at least one complete Diary (status 100) was submitted
# questionnaire is the state of the Respondent's questionnaire for this study
# (not started, in progress, submitted or ineligible), never an answer.
# submittedDays counts the distinct days with a complete Diary. What "done"
# means depends on the study, so the registration system decides that from
# these facts. lastActiveAt is the latest save, submission or login, or null.
@route('/respondents/status')
def status():
    def apply(conn, item):
        found = find(conn, item)
        if not found:
            return UNKNOWN, False
        rid = found['id']
        saved = conn.execute('SELECT updated_at FROM diary_states WHERE respondent_id = ?', (rid,)).fetchone()
        days, last_submission = conn.execute(
            'SELECT COUNT(DISTINCT CASE WHEN status = 100 THEN date END), MAX(submitted_at)'
            ' FROM submissions WHERE respondent_id = ?',
            (rid,),
        ).fetchone()
        record = conn.execute(
            'SELECT state FROM questionnaires WHERE respondent_id = ? AND experiment_id = ? AND form = \'main\'',
            (rid, item['experimentID']),
        ).fetchone()
        last_login = conn.execute('SELECT MAX(created_at) FROM tokens WHERE respondent_id = ?', (rid,)).fetchone()[0]
        moments = [m for m in (saved and saved['updated_at'], last_submission, last_login) if m]
        if days:
            state = 'submitted'
        elif saved or last_submission:
            state = 'started'
        else:
            state = 'registered'
        return {
            'status': state,
            'respondentId': rid,
            'revoked': found['revoked_at'] is not None,
            'lastActiveAt': max(moments) if moments else None,
            'submittedDays': days,
            'questionnaire': record['state'] if record else 'not started',
        }, True

    return run('status', apply)
