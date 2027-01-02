# ELiDDI_backend

Optional server for [ELiDDI](../ELiDDI). Target environment: Rocky Linux 10, Python 3.12 (Rocky 10's system Python), Flask, SQLite.

**Running it for real?** Follow [docs/production.md](docs/production.md) (install, settings, HTTPS, backups, upgrades, checklist). The Docker set-up below is for development and testing only.

## Run locally

Needs Docker running.

```bash
docker compose up --build
curl http://localhost:5000/
```

Source in `app/` is bind-mounted and Flask runs in debug mode, so edits reload without a rebuild.

## Receiving a Diary

`POST /submit` takes the JSON payload described in ELiDDI's `docs/adr/0006-diary-submission-payload.md`. It has two modes:

- **With a login token** (`Authorization: Bearer <token>`): the Diary is stored in the `submissions` table under that Respondent, exactly as received, and the answer is `201` with `{"id": …}`. `status` must be `0` or `100`. A Diary submitted again adds another row. A token that is sent but missing, unknown or expired gets `401`; it is never treated as "no token".
- **Without a token:** it is saved as `data/<experimentID>/<date>_<UTC timestamp>.json` (`data/` is gitignored) and answers `201` with the saved filename. This is for local testing without accounts, such as MUMTIME.

Set `ELIDDI_REQUIRE_AUTH=1` to refuse requests without a valid token (`401`) and so turn the file mode off. Do this on any server others can reach.

Both modes answer `400` if the body isn't a JSON object or `experimentID` / `date` are missing or unsafe to use in a path. CORS is limited to the origins in `ELIDDI_CORS_ORIGINS` (see [CORS](#cors)).

To use it from ELiDDI **without accounts**, set `general.submit_completed_diary_url` to `http://localhost:5000/submit` in the study config. **With accounts** (`general.server_accounts: true` and `general.backend_url: http://localhost:5000`) ELiDDI sends the Diary to `<backend_url>/submit` with the login token and ignores `submit_completed_diary_url`.

## Exporting Diaries for a researcher

Every Diary sent with a login can be exported as one JSON file, two ways:

- **Command** (on the server, where the database is): `flask --app app export-submissions [--experiment ID] [--output FILE]`. On a production server use `deploy/eliddi-admin export-submissions`.
- **`GET /admin/export[?experimentID=…]`** is a **temporary** route for a researcher who cannot reach the server. It exists only when `ELIDDI_EXPORT_PASSWORD` is set, and then asks for that password with HTTP Basic auth (any username), so a browser shows its own password box and saves `eliddi-export-<date>.json`. A wrong password gets `401` (and counts towards the login rate limit, then `429`); unset, the route answers `404`. It is a stopgap for one researcher in a small test, not an admin system: one shared password, no audit trail, no paging. Serve it over HTTPS only.
- **`POST /registration/respondents`** lets the participant registration system have the backend make login codes (ELiDDI ADR 0011). It exists only when `ELIDDI_REGISTRATION_KEY` is set; see [docs/registration-api.md](docs/registration-api.md).

The file lists every submission with its opaque `respondentId`, `experimentID`, `date`, `status`, `submittedAt` and the `payload` exactly as received, plus `latest` (true on the most recent submission for that Respondent, experiment and date: filter on it for one Diary per day, because a Diary submitted in progress and again as complete has two rows). The file also has a `questionnaires` list, one entry per Respondent and study with `respondentId` (the same id as on their Diary rows and in the registration results), `experimentID`, `state` (`not started` never appears; `in progress` drafts, `submitted` and `ineligible` do), `submittedAt` and `answers` exactly as the questionnaire sent them. It follows the same `experimentID` filter. Submissions saved as files without a login (`data/<experimentID>/…`) are not included. Details: [docs/production.md](docs/production.md#exporting-the-data).

## Testing with the page

ELiDDI has a manual, two-device test script for the whole of login, sync and submission against this backend: [`docs/server-accounts-test.md`](../ELiDDI/docs/server-accounts-test.md) in the ELiDDI repository. The design the backend serves is ELiDDI's [`docs/adr/0007-server-sync-model.md`](../ELiDDI/docs/adr/0007-server-sync-model.md).

## Database

SQLite, through Python's built-in `sqlite3` module (no extra dependency). The file is `data/eliddi.sqlite3` by default (so it is gitignored and, in Docker, kept on the bind-mounted `data/` folder); set `ELIDDI_DATABASE` to put it elsewhere. Foreign keys are switched on for every connection.

Tables (see `app/migrations/0001_initial.sql` for the columns and the reasoning):

| Table               | Holds                                                                                                                                                                                                      |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `respondents`       | a random opaque id and the hash of the Respondent's login code; for a registered Respondent also the study, an opaque reference and when the code was revoked (all empty for ones made by the CLI)         |
| `diary_states`      | a Respondent's in-progress state, with a revision number                                                                                                                                                   |
| `submissions`       | each Diary sent through `POST /submit`, as received                                                                                                                                                        |
| `registration_log`  | one row per registration call: when, which operation, which study, how many (never a code, key or reference)                                                                                               |
| `questionnaires`    | one row per Respondent, study and form for the questionnaire (`main` unless a `form` is named): its state, the section reached and the answers exactly as the questionnaire sent them (the server does not read them); removed with the Respondent |
| `schema_migrations` | which migrations have been applied                                                                                                                                                                         |

### Migrations

Plain SQL files in `app/migrations/`, named `NNNN_description.sql` and applied in numeric order **when the app starts**. Each runs in its own transaction, so a failing one leaves the database as it was, and each is recorded in `schema_migrations` so it only runs once. Start-up refuses to run against a database that is at a newer version than the code.

To change the schema, add the next numbered file. Never edit one that has been released. Back up the SQLite file before upgrading.

Code gets a connection with `app.db.get_db()` (one per request, closed automatically). Connections are in autocommit mode: wrap writes in `with db.transaction(conn):`.

## Login codes (test phase)

A Respondent logs in with a **login code**. Lausanne has not decided how real codes are issued (probably by email), so for now the server makes dummy ones.

- **Format:** 8 characters from `ABCDEFGHJKMNPQRSTUVWXYZ23456789` (no `0/O`, `1/I/L`), drawn with Python's `secrets` module and shown as `ABCD-EFGH`. Entry ignores case, spaces and hyphens. About 8.5 × 10^11 possible codes. Set `ELIDDI_CODE_LENGTH` and `ELIDDI_CODE_ALPHABET` to change them.
- **Stored hashed:** only an HMAC-SHA256 of the code goes in the database, keyed with `ELIDDI_CODE_HASH_KEY` (or, if that is not set, a random key created in `code_hash_key` next to the database). Keep the key: without it every stored code stops working.
- **Dummy Respondents:** with `ELIDDI_DUMMY_RESPONDENTS=6` (set in `compose.yaml`) the server makes that many Respondents at start-up and logs their codes, standing in for the email the full system will send. It is off by default and **must stay off in production**.

```bash
docker compose logs backend      # find the "TEST PHASE login codes" block
```

The codes are kept in `dummy_codes.json` next to the database, so a restart logs the same codes and makes no new Respondents. Asking for more adds only the missing ones. To start over, delete the database and `dummy_codes.json`. That file holds the codes in plain text, which is why it is for development only.

## Login

`POST /login` with `{"code": "ABCD-EFGH"}` returns

```json
{ "token": "…", "respondentId": "c844a447-…", "expiresAt": "2026-11-04T02:46:38Z" }
```

Send the token on later requests as `Authorization: Bearer <token>`. The `respondentId` is a random, non-secret id the page uses to key its local copy of the diary; it is not a credential.

| Status | When                                                                                          |
| ------ | --------------------------------------------------------------------------------------------- |
| 200    | the code is known                                                                             |
| 400    | the body is not a JSON object with a string `code`                                            |
| 401    | the code is not known. Every kind of wrong code (bad length, unknown, empty) answers the same |
| 429    | too many failed attempts from this address. `Retry-After` says how many seconds to wait       |

`POST /logout` (needs the token) ends that one login; the Respondent's other devices stay logged in. A missing, unknown or expired token gets `401` with `WWW-Authenticate: Bearer`.

Protect a route with `@require_auth` from `app/auth.py`; the view can then read `g.respondent_id`.

**Tokens** are random (`secrets.token_urlsafe`) and only their SHA-256 is stored, so a copy of the database can't be used to act as a Respondent. They expire after `ELIDDI_TOKEN_LIFETIME` seconds (default 12 hours; households share devices, so keep it short).

**Rate limiting.** After `ELIDDI_LOGIN_MAX_FAILURES` failed attempts (default 10) within `ELIDDI_LOGIN_WINDOW` seconds (default 900), that client address gets `429`, even with a correct code, until old failures age out. Failures are kept in the database, so the limit holds across several workers. It is per address: there is deliberately no overall lockout, because anyone could trigger one to stop every Respondent logging in.

**Behind a reverse proxy**, every request comes from the proxy's address, which would put all Respondents in one bucket. Set `ELIDDI_PROXY_HOPS` to the number of proxies in front of the app so the client address is read from `X-Forwarded-For`. Leave it at 0 otherwise: the header is just whatever the client sends.

See [CORS](#cors) for which pages may call the backend.

## CORS

The page that calls the backend is served from a different origin, so the browser only lets it through if the backend says so. Set `ELIDDI_CORS_ORIGINS` to a comma-separated list of origins (scheme and host, no path), for example `https://stratus.github.io,https://survey.unil.ch`. A request from a listed origin is answered with that origin in `Access-Control-Allow-Origin` (and `Vary: Origin`); any other origin gets no CORS headers and the browser refuses it. The `Authorization` header is allowed and `Retry-After` is exposed to the page. `*` allows every origin: `compose.yaml` sets it for local testing, and the start-up log warns if it is used elsewhere. **Unset means no page may call the backend** (the right choice only when the page and the backend share an origin).

## Issuing login codes

```bash
flask --app app create-respondents 50 > codes.txt     # in Docker: docker compose run --rm backend flask --app app create-respondents 50
```

Makes that many Respondents and prints their codes once, one per line. Only a hash is stored, so a lost list cannot be recovered. This is the stopgap until it is decided how codes reach Respondents (probably email). On a production server use `deploy/eliddi-admin` instead (see [docs/production.md](docs/production.md)).

## The no-JS diary: fetching a study's config

Work in progress ([ELiDDI ADR 0010](../ELiDDI/docs/adr/0010-backend-serves-the-no-js-diary.md)): this backend will serve the no-JS version of a study's diary, rendered from the study's own config. A study publishes `config.json` and `messages.json` beside its pages, and `app/study.py` fetches them (`fetch_study(site)`), cached for a few minutes. `GET /diary?site=<study address>` (chunk 1) and `GET /diary/<n>?site=...` (n from 1 to 8, three hours each) serve the diary as a plain HTML form with no script. Posting it is not handled yet, so a POST answers `405`.

The address to fetch comes from a link a Respondent clicks, so it is untrusted: it must be an origin listed in `ELIDDI_CORS_ORIGINS` (the study's site, **origin only**, as for login), and this is the one place `*` is **not** accepted, because with `*` any address would be fetched for anyone. Only `https` is used (`http` for `localhost` in debug mode); a query string, a fragment or a login in the address, a redirect to another origin, a file over 1 MB, or anything that is not a JSON object is refused. Set `ELIDDI_STUDY_TIMEOUT` (seconds, default `5`) and `ELIDDI_STUDY_CACHE_SECONDS` (default `300`; `0` turns the cache off) to change the limits.

### Rendering a card

`app/nojs/cards.py` renders one 10-minute card of the diary as HTML, a port of `createCardHTML` in ELiDDI's `scripts/lib/generateNoJs.js`. It is pure (no routes, no state): `prepare_dimensions(config['timeline'])` flattens each Dimension's options, `card_html(dimensions, time_slot, card_num, chunk, messages)` returns the `<li>`, and `data_lists(dimensions)` the `<datalist>`s (free-text Dimensions only). Field names follow [ELiDDI ADR 0004](../ELiDDI/docs/adr/0004-no-js-form-submission-format.md) (`{chunk}_{cardNum}-{dimension}`), so the same Diary can be read whichever layer wrote it. Everything from the config and the messages is HTML-escaped, and a message's `{placeholders}` are filled by a plain substitution (never `str.format`).

`tests/fixtures/config.json` is a copy of ELiDDI's `config/config.json`, used to check the field names against what the JavaScript generator writes. Refresh it when the ADR 0004 contract changes.

### Opening the no-JS diary locally

Serve a study's `config.json` and `messages.json` from any static server, list that origin, and open the page:

```bash
# in a folder holding config.json and messages.json
python -m http.server 8765
# in this repo (http is accepted for localhost in debug mode only)
ELIDDI_CORS_ORIGINS=http://localhost:8765 FLASK_DEBUG=1 flask --app app run -p 5055
```

then open `http://localhost:5055/diary?site=http%3A%2F%2Flocalhost%3A8765`. `messages.json` is the message catalogue (ELiDDI `src/i18n`, ADR 0008) with at least the `noJs.*` keys; until ELiDDI#333 publishes the two files with a study, write them by hand.

## Respondent state

`GET /state` and `PUT /state` (both need the login token) keep a Respondent's in-progress state, so they can carry on from another device. The rules are ELiDDI's `docs/adr/0007-server-sync-model.md`. The server stores the state as one JSON snapshot per Respondent and does not read what is in it. The Respondent always comes from the token, so nobody can reach another Respondent's state.

```
GET /state   -> 200 { revision, stateVersion, state }      404 if nothing has been saved yet
PUT /state   <- { baseRevision, stateVersion, state }
             -> 200 { revision }                           accepted; the revision went up by one
             -> 409 { revision, stateVersion, state }      baseRevision was not the current revision
```

`baseRevision` is the revision the browser last saw (0 if it has seen none). A write built on anything else is refused with `409` and the current snapshot, so the browser can reconcile and try again; this is how two devices avoid overwriting each other. If nothing is stored yet, the `409` is just `{ "revision": 0 }`.

| Status | When                                                                                                      |
| ------ | --------------------------------------------------------------------------------------------------------- |
| 400    | the body is not a JSON object                                                                             |
| 401    | missing, unknown or expired token                                                                         |
| 413    | the body is over `ELIDDI_STATE_MAX_BYTES` (default 1,000,000)                                             |
| 422    | `baseRevision` is not a whole number ≥ 0, `stateVersion` not a whole number ≥ 1, or `state` not an object |

`stateVersion` is stored with the snapshot and handed back unchanged; the browser uses it to tell whether it understands what it was given.

## The questionnaire

The mumtime questionnaire is a separate app (ELiDDI `docs/adr/0012`). It saves its answers here, and the diary reads whether a Respondent has finished. All calls need the login token and act on the Respondent's own record. A Respondent registered for a study may use only that study (otherwise `401`, the same as a missing token); one with none may use any.

```
GET  /questionnaire/<experimentID>
     -> 200 { experimentID, state, section, answers }     state "not started", section 0 if nothing saved
PUT  /questionnaire/<experimentID>   <- { section, answers, state? }
     -> 200 { state }                                      a draft; replaces what was saved. state is
                                                           "in progress" (default) or "ineligible"
POST /questionnaire/<experimentID>/submit   <- { answers? }
     -> 200 { state: "submitted" }                         repeating it changes nothing
GET  /progress?experimentID=<id>
     -> 200 { questionnaire: "not started" | "in progress" | "submitted" | "ineligible" }
```

**Forms.** The three questionnaire calls take an optional `?form=<name>` (1 to 32 lowercase letters, digits or underscores; anything else is `422`). A Respondent has one record per study and form; leaving it out, or saying `main`, is the questionnaire the diary's gate waits for. Another form, such as `after_day` (a questionnaire shown after a submitted diary day, ELiDDI ADR 0013), is kept on its own: saving or submitting it never changes the main record. `GET /progress` and the registration `questionnaire` status read only the `main` form, so a form that is still in progress never locks a Respondent out of the diary. Erasing a Respondent removes every form.

`answers` is any JSON object and is stored exactly as sent; the server does not know the questions and checks none of them. `submit` may carry the final `answers`, so the last section is never lost between a save and the submit. After `submitted`, a save is `409`; an `ineligible` Respondent cannot submit (`409`) but may save again. Other errors: `400` body is not a JSON object, `422` bad `section`, `answers` or `state`, `413` over `ELIDDI_QUESTIONNAIRE_MAX_BYTES` (default 200,000). The questionnaire's origin goes in `ELIDDI_CORS_ORIGINS`.

## Tests

```bash
docker compose run --rm backend pytest
```

## Check the environment

```bash
docker compose exec backend cat /etc/os-release
docker compose exec backend python --version
```
