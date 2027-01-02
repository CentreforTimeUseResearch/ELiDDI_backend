import json
import re

from flask import Blueprint, current_app, g, jsonify, request

from . import auth, db
from .patterns import EXPERIMENT_ID

questionnaire = Blueprint('questionnaire', __name__)

# The questionnaire is a separate app (ELiDDI docs/adr/0012). This server only
# keeps what it sends: the state, the section reached and the answers exactly as
# sent. It does not know the questions and checks none of the answers.
#
#   not started   no row yet
#   in progress   a draft is saved
#   ineligible    the questionnaire found the Respondent outside the study
#   submitted     final: no more saves
NOT_STARTED = 'not started'

# A Respondent may have more than one record in a study, told apart by a form
# name (ELiDDI#558). `main` is the questionnaire the diary's gate reads through
# /progress; any other form (`after_day`, say) is kept on its own and never
# blocks the diary. It is the `form` query parameter; absent means `main`.
MAIN_FORM = 'main'
FORM = re.compile(r'[a-z0-9_]{1,32}')
SAVEABLE = ('in progress', 'ineligible')  # what a draft may say about itself


def is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def empty(experiment_id):
    return {'experimentID': experiment_id, 'state': NOT_STARTED, 'section': 0, 'answers': {}}


def read(conn, respondent_id, experiment_id, form=MAIN_FORM):
    return conn.execute(
        'SELECT state, section, answers, submitted_at FROM questionnaires'
        ' WHERE respondent_id = ? AND experiment_id = ? AND form = ?',
        (respondent_id, experiment_id, form),
    ).fetchone()


# The form this request is about: (name, None), or (None, the error response)
def requested_form():
    form = request.args.get('form', MAIN_FORM)
    if not FORM.fullmatch(form):
        return None, (jsonify(error='form must be 1 to 32 lowercase letters, digits or underscores'), 422)
    return form, None


def snapshot(experiment_id, row):
    if row is None:
        return empty(experiment_id)
    return {
        'experimentID': experiment_id,
        'state': row['state'],
        'section': row['section'],
        'answers': json.loads(row['answers']),
    }


# A login token, and a study this Respondent may use. A Respondent registered for
# one study may use only that one; one with none may use any (as for login). Every
# refusal is the same 401 as a missing token, so nothing says which was wrong.
# -> None, or the response to send
def check_access(experiment_id):
    failure = auth.authenticate()
    if failure is not None:
        return failure
    respondent = db.get_db().execute(
        'SELECT experiment_id, revoked_at FROM respondents WHERE id = ?', (g.respondent_id,)
    ).fetchone()
    if (
        respondent is None
        or respondent['revoked_at'] is not None
        or not isinstance(experiment_id, str)
        or not EXPERIMENT_ID.fullmatch(experiment_id)
        or (respondent['experiment_id'] is not None and respondent['experiment_id'] != experiment_id)
    ):
        return auth.unauthorized()
    return None


def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@questionnaire.errorhandler(413)
def too_large(_error):
    return jsonify(error='questionnaire is too large'), 413


# the JSON object sent, or (None, the error response)
def read_body():
    request.max_content_length = current_app.config['QUESTIONNAIRE_MAX_BYTES']
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, (jsonify(error='body must be a JSON object'), 400)
    return body, None


def checked_answers(body):
    answers = body.get('answers')
    if not isinstance(answers, dict):
        return None, (jsonify(error='answers must be a JSON object'), 422)
    return answers, None


@questionnaire.get('/questionnaire/<experiment_id>')
def get_questionnaire(experiment_id):
    failure = check_access(experiment_id)
    if failure is not None:
        return failure
    form, failure = requested_form()
    if failure is not None:
        return failure
    return no_store(jsonify(snapshot(experiment_id, read(db.get_db(), g.respondent_id, experiment_id, form))))


# Saves a draft: the section reached and all the answers so far, replacing what
# was saved (last write wins: a questionnaire is filled in once, in order).
# `state` may be "in progress" (the default) or "ineligible".
@questionnaire.put('/questionnaire/<experiment_id>')
def save_draft(experiment_id):
    failure = check_access(experiment_id)
    if failure is not None:
        return failure
    form, failure = requested_form()
    if failure is not None:
        return failure
    body, failure = read_body()
    if failure is not None:
        return failure
    answers, failure = checked_answers(body)
    if failure is not None:
        return failure
    section = body.get('section')
    if not is_integer(section) or section < 0:
        return jsonify(error='section must be a whole number, 0 or more'), 422
    state = body.get('state', 'in progress')
    if state not in SAVEABLE:
        return jsonify(error='state must be "in progress" or "ineligible"'), 422

    conn = db.get_db()
    with db.transaction(conn):
        row = read(conn, g.respondent_id, experiment_id, form)
        if row is not None and row['state'] == 'submitted':
            return jsonify(error='the questionnaire has been submitted and cannot be changed'), 409
        conn.execute(
            'INSERT INTO questionnaires (respondent_id, experiment_id, form, state, section, answers, updated_at)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?)'
            ' ON CONFLICT (respondent_id, experiment_id, form) DO UPDATE SET state = excluded.state,'
            ' section = excluded.section, answers = excluded.answers, updated_at = excluded.updated_at',
            (g.respondent_id, experiment_id, form, state, section, json.dumps(answers), auth.to_text(auth.utcnow())),
        )
    return no_store(jsonify(state=state))


# Finishes the questionnaire. The body may carry the final answers (so the last
# section is never lost between a save and the submit); without it the saved
# draft is what is submitted. Repeating it changes nothing. An ineligible
# Respondent cannot submit.
@questionnaire.post('/questionnaire/<experiment_id>/submit')
def submit(experiment_id):
    failure = check_access(experiment_id)
    if failure is not None:
        return failure
    form, failure = requested_form()
    if failure is not None:
        return failure
    request.max_content_length = current_app.config['QUESTIONNAIRE_MAX_BYTES']
    body = {}
    if request.get_data():
        body, failure = read_body()
        if failure is not None:
            return failure
    answers = None
    if 'answers' in body:
        answers, failure = checked_answers(body)
        if failure is not None:
            return failure

    conn = db.get_db()
    with db.transaction(conn):
        row = read(conn, g.respondent_id, experiment_id, form)
        if row is not None and row['state'] == 'submitted':
            return no_store(jsonify(state='submitted'))
        if row is not None and row['state'] == 'ineligible':
            return jsonify(error='this Respondent is not eligible to submit'), 409
        if row is None and answers is None:
            return jsonify(error='nothing has been saved to submit'), 409
        now = auth.to_text(auth.utcnow())
        if row is None:
            conn.execute(
                'INSERT INTO questionnaires (respondent_id, experiment_id, form, state, answers, updated_at, submitted_at)'
                " VALUES (?, ?, ?, 'submitted', ?, ?, ?)",
                (g.respondent_id, experiment_id, form, json.dumps(answers), now, now),
            )
        else:
            conn.execute(
                "UPDATE questionnaires SET state = 'submitted', answers = ?, updated_at = ?, submitted_at = ?"
                ' WHERE respondent_id = ? AND experiment_id = ? AND form = ?',
                (json.dumps(answers) if answers is not None else row['answers'], now, now, g.respondent_id, experiment_id, form),
            )
    return no_store(jsonify(state='submitted'))


# What the diary reads to decide whether to let a Respondent in. Only the main
# form counts: a post-day form must never lock a Respondent out of the diary
@questionnaire.get('/progress')
def progress():
    experiment_id = request.args.get('experimentID')
    failure = check_access(experiment_id)
    if failure is not None:
        return failure
    row = read(db.get_db(), g.respondent_id, experiment_id)
    return no_store(jsonify(questionnaire=row['state'] if row else NOT_STARTED))
