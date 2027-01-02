# Registration API

For the system that registers participants (ELiDDI
[ADR 0011](https://github.com/CentreforTimeUseResearch/ELiDDI/blob/main/docs/adr/0011-registration-hands-login-codes-to-the-backend.md)).
It asks this backend to make login codes and gets each code back **once**; the
backend keeps only the hash. It is for servers, not browsers: no CORS headers,
and a browser preflight is refused (`405`).

## Turning it on

Set `ELIDDI_REGISTRATION_KEY` (16 or more random characters, for example
`python3 -c "import secrets; print(secrets.token_urlsafe(24))"`). Unset or empty,
every route here answers `404`. The key is separate from the export password and
from Respondent tokens.

Every call sends it as `Authorization: Bearer <key>`:

| Answer | When |
| ------ | ---- |
| `404`  | no key is configured |
| `401`  | the header is missing or the key is wrong (compared in constant time) |
| `429`  | too many wrong keys or logins from this address; wait `Retry-After` seconds |

A wrong key counts towards the same per-address limit as wrong login codes.

## Register Respondents

`POST /registration/respondents`

```json
{
  "respondents": [
    { "reference": "p-0001", "experimentID": "mumtime" },
    { "reference": "p-0002", "experimentID": "mumtime" }
  ]
}
```

- `respondents`: 1 to 500 items, applied as **one transaction**.
- `reference`: your opaque id for the participant (1 to 200 characters, unique
  within a study). Use a pseudonym, never a name or an email address.
- `experimentID`: the study; the same pattern as in a submission
  (`A-Z a-z 0-9 _ -`, 1 to 64 characters). The code only works for this study.

```sh
curl -X POST "$BACKEND/registration/respondents" \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"respondents": [{"reference": "p-0001", "experimentID": "mumtime"}]}'
```

Answer `200`, one result per item, in the order sent:

```json
{
  "results": [
    { "reference": "p-0001", "experimentID": "mumtime", "status": "registered", "respondentId": "3f1c9a52-8d4e-4b7a-9c61-0e2b7d5a1f48", "code": "K7QM-2XPD" },
    { "reference": "p-0002", "experimentID": "mumtime", "status": "already registered", "respondentId": "a7b2e4c0-61d3-4f98-b5e7-2c9d0f3a8e16" }
  ]
}
```

- `registered`: a new Respondent. `code` is shown **only in this answer**. Store
  or send it now; it cannot be read back, only replaced.
- `respondentId` comes with every register, reissue and status result for a known
  reference (revoke and erase do not return it). It is the
  backend's own random, opaque id for the Respondent: the same `respondentId`
  that login returns and that the data export shows, so exported diaries can be
  joined to your records. It holds nothing about the person.
- `already registered`: that study already has this `reference`. No code is
  returned and nothing changes, so a call that failed half way can be repeated
  safely, but a code lost this way can only be replaced by a reissue.

Any problem with any item (a missing or wrong field, a bad `experimentID`, the
same `reference` twice for one study, an empty list, more than 500 items, a body
that is not JSON) answers `400` with `{"error": "..."}` naming the item, and
**nothing is stored**.

The code can be typed with or without the hyphen, in any case.

## Reissue, revoke and erase

Three more calls, each by `reference`. They take the same body as register (1 to
500 items of `{reference, experimentID}`), use the same key, and answer
`{"results": [...]}` in the order sent, with the `reference` and `experimentID`
of each item. A reference that is not registered for that study is reported for
that item (`"status": "unknown reference"`) and the others still go ahead. A
malformed item is a `400` for the whole call, as for register.

### Reissue

`POST /registration/respondents/reissue`: a new code for a lost one.

```sh
curl -X POST "$BACKEND/registration/respondents/reissue"   -H "Authorization: Bearer $KEY"   -H "Content-Type: application/json"   -d '{"respondents": [{"reference": "p-0001", "experimentID": "mumtime"}]}'
```

```json
{ "results": [{ "reference": "p-0001", "experimentID": "mumtime", "status": "reissued", "respondentId": "3f1c9a52-8d4e-4b7a-9c61-0e2b7d5a1f48", "code": "M4RT-9WHB" }] }
```

The old code stops working at once. The saved diary and submissions stay, and a
login that is already open stays open until it ends. A revoked Respondent is
answered `"status": "revoked"` with no code: revoke is for good.

### Revoke

`POST /registration/respondents/revoke`: for a Respondent who leaves but whose
data stays in the research.

```sh
curl -X POST "$BACKEND/registration/respondents/revoke"   -H "Authorization: Bearer $KEY"   -H "Content-Type: application/json"   -d '{"respondents": [{"reference": "p-0001", "experimentID": "mumtime"}]}'
```

`"status": "revoked"` (or `"already revoked"`). Login is refused with the same
`401` as a wrong code and every open login ends. Nothing is deleted: the saved
diary and submissions stay, and the export still includes them.

### Erase

`POST /registration/respondents/erase`: for a withdrawal that must remove the data.

```sh
curl -X POST "$BACKEND/registration/respondents/erase"   -H "Authorization: Bearer $KEY"   -H "Content-Type: application/json"   -d '{"respondents": [{"reference": "p-0001", "experimentID": "mumtime"}]}'
```

```json
{
  "results": [
    {
      "reference": "p-0001",
      "experimentID": "mumtime",
      "status": "erased",
      "deleted": { "submissions": 2, "states": 1, "tokens": 1, "questionnaires": 1 }
    }
  ]
}
```

The Respondent, their saved diary, their questionnaire, their logins and **every
submission of theirs** are removed, and only these counts come back. It cannot be undone. The same
`reference` can be registered again later, as a new Respondent. Diaries saved as
files by `/submit` without a login (`data/<experimentID>/...`) are not linked to
a Respondent and are not touched.

## Status

`POST /registration/respondents/status`: how far each Respondent has got. Same
body, key and per-item rules as the calls above. It changes nothing.

```sh
curl -X POST "$BACKEND/registration/respondents/status" \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"respondents": [{"reference": "p-0001", "experimentID": "mumtime"}]}'
```

```json
{
  "results": [
    {
      "reference": "p-0001",
      "experimentID": "mumtime",
      "status": "submitted",
      "respondentId": "3f1c9a52-8d4e-4b7a-9c61-0e2b7d5a1f48",
      "revoked": false,
      "lastActiveAt": "2026-11-03T18:42:10Z",
      "submittedDays": 2,
      "questionnaire": "submitted"
    }
  ]
}
```

- `status`: `registered` (nothing saved yet), `started` (a saved diary or an
  in-progress submission exists) or `submitted` (at least one complete Diary was
  submitted).
- `submittedDays`: the number of distinct days with a complete Diary.
- `questionnaire`: where the Respondent is with the study's questionnaire: `not started`
  (also when there is no record), `in progress`, `submitted` or `ineligible`. It
  is the state only, never an answer, and only of the `main` form: another form (`after_day`, say) is not counted. Revoking keeps the records; erase removes them.
- `lastActiveAt`: the latest save, submission or login (UTC), or `null`.
- `respondentId`: as for register.
- `revoked`: whether the Respondent has been revoked.

What counts as "finished" depends on the study (how many days, which days), so
the registration system decides it from these facts. `status: submitted` means at
least one complete Diary, not all of them: a study that collects more than one day
sets `general.diary_days` in its `config.json` (the ELiDDI diary, default 2), and the
registration system compares `submittedDays` with that number. This service does not
read the study's config here, because the status call carries only the
`experimentID`, and knows nothing about the number of days. The answer never contains
answers, entry times, diary content, a code or a hash. An unknown reference is
`"status": "unknown reference"`.

## Logging in with the code

`POST /login` takes `{"code": "...", "experimentID": "mumtime"}`. A code registered for a
study works only for that study: for another study, with no `experimentID`, or after
it has been revoked, login answers `401 invalid code`, exactly as for a code that
does not exist, and counts as a failed attempt. A Respondent with no study (made by
the command line) works for any study, with or without `experimentID`. An
`experimentID` that does not match the pattern is a `400`.

## What is logged

One `registration_log` row per study in each call that changed someone: the
time, the operation (`register`, `reissue`, `revoke`, `erase` or `status`), the
`experimentID` and how many. Never a code, a key or a
reference.
