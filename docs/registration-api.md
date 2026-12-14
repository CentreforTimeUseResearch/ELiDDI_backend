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
    { "reference": "p-0001", "experimentID": "mumtime", "status": "registered", "code": "K7QM-2XPD" },
    { "reference": "p-0002", "experimentID": "mumtime", "status": "already registered" }
  ]
}
```

- `registered`: a new Respondent. `code` is shown **only in this answer**. Store
  or send it now; it cannot be read back, only replaced.
- `already registered`: that study already has this `reference`. No code is
  returned and nothing changes, so a call that failed half way can be repeated
  safely, but a code lost this way can only be replaced by a reissue.

Any problem with any item (a missing or wrong field, a bad `experimentID`, the
same `reference` twice for one study, an empty list, more than 500 items, a body
that is not JSON) answers `400` with `{"error": "..."}` naming the item, and
**nothing is stored**.

The code can be typed with or without the hyphen, in any case.

## Logging in with the code

`POST /login` takes `{"code": "...", "experimentID": "mumtime"}`. A code registered for a
study works only for that study: for another study, with no `experimentID`, or after
it has been revoked, login answers `401 invalid code`, exactly as for a code that
does not exist, and counts as a failed attempt. A Respondent with no study (made by
the command line) works for any study, with or without `experimentID`. An
`experimentID` that does not match the pattern is a `400`.

## What is logged

One `registration_log` row per study in each call that registered someone: the
time, `register`, the `experimentID` and how many. Never a code, a key or a
reference.
