import hmac

from flask import Blueprint, current_app, jsonify, request

from . import auth, codes, db, respondents as respondent_store
from .submissions import EXPERIMENT_ID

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


# Registers a list of Respondents in one transaction. Answers, in order, either
# the new code (shown only now) or "already registered" for a reference that
# this study already has.
@registration.route('/respondents', methods=['POST'], provide_automatic_options=False)
def register():
    failure = check_key()
    if failure is not None:
        return failure

    items, problem = read_items(request.get_json(silent=True))
    if problem:
        return error(problem, 400)

    results = []
    created = {}
    conn = db.get_db()
    with db.transaction(conn):
        for item in items:
            reference, experiment_id = item['reference'], item['experimentID']
            known = conn.execute(
                'SELECT 1 FROM respondents WHERE experiment_id = ? AND reference = ?',
                (experiment_id, reference),
            ).fetchone()
            result = {'reference': reference, 'experimentID': experiment_id}
            if known:
                result['status'] = 'already registered'
            else:
                code, code_hash = new_code(conn)
                conn.execute(
                    'INSERT INTO respondents (id, code_hash, experiment_id, reference) VALUES (?, ?, ?, ?)',
                    (respondent_store.new_id(), code_hash, experiment_id, reference),
                )
                result['status'] = 'registered'
                result['code'] = codes.format_code(code)
                created[experiment_id] = created.get(experiment_id, 0) + 1
            results.append(result)
        # one row per study in the call: never a code, key or reference
        for experiment_id, count in created.items():
            conn.execute(
                'INSERT INTO registration_log (operation, experiment_id, count) VALUES (?, ?, ?)',
                ('register', experiment_id, count),
            )

    response = jsonify(results=results)
    response.headers['Cache-Control'] = 'no-store'
    return response
