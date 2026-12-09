"""Fetch a study's published config, for the no-JS diary.

A study's site (a GitHub Pages site, say) publishes `config.json` and
`messages.json` beside its pages (ELiDDI#333). The backend renders the no-JS
diary from them, so it has to fetch them, and the address it fetches comes from
a link a Respondent clicks: it is **untrusted input**. This module is the only
place that turns that address into a request, and it refuses everything that is
not an origin the operator listed in ELIDDI_CORS_ORIGINS (ELiDDI ADR 0010).

    config, messages, config_hash = fetch_study('https://org.github.io/repo/')

raises StudyError(status, message) for anything wrong: 400 when the address is
not acceptable (nothing is requested), 502 when the site's answer is not usable.
Standard library only.
"""

import hashlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

from flask import current_app

from .submissions import EXPERIMENT_ID

# the largest file accepted from a study's site (a config is about 100 kB)
MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
# the cache is keyed by an address a Respondent can vary, so it is bounded
MAX_CACHE_ENTRIES = 64
LOCAL_HOSTS = ('localhost', '127.0.0.1')

_lock = threading.Lock()


def _now():
    return time.monotonic()


class StudyError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _origin_of(url):
    parts = urlsplit(url)
    return f'{parts.scheme}://{parts.netloc}'.lower()


# (origin, base) of a study's site: the base is the address the two files sit
# under, with no trailing slash. Raises 400 for anything that is not a plain
# http(s) address with no credentials, query or fragment.
def _parse_site(site):
    if not isinstance(site, str) or not site:
        raise StudyError(400, 'The study address is missing.')
    # urlsplit drops an empty "?" or "#", so look for them first
    if '?' in site or '#' in site:
        raise StudyError(400, 'The study address must not have a query or fragment.')
    try:
        parts = urlsplit(site)
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        raise StudyError(400, 'The study address is not valid.') from None
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise StudyError(400, 'The study address must be an http or https address.')
    if '@' in parts.netloc:
        raise StudyError(400, 'The study address must not contain a login.')
    origin = f'{parts.scheme}://{parts.netloc}'.lower()
    return origin, origin + parts.path.rstrip('/'), parts


def _check_allowed(origin, parts):
    allowed = [item.lower() for item in current_app.config['CORS_ORIGINS']]
    if '*' in allowed or not allowed:
        # with "*" (or nothing) listed, any address would be fetched for anyone
        raise StudyError(
            400,
            'This server fetches study pages only from origins named in ELIDDI_CORS_ORIGINS, '
            'and "*" is not accepted for that.',
        )
    if origin not in allowed:
        raise StudyError(400, 'That study is not on an origin this server serves.')
    if parts.scheme == 'http':
        local = parts.hostname in LOCAL_HOSTS and (current_app.debug or current_app.testing)
        if not local:
            raise StudyError(400, 'The study address must be https.')


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, origin):
        self.origin = origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin_of(urljoin(req.full_url, newurl)) != self.origin:
            raise StudyError(502, "The study's site redirected to another site.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _get_json_object(url, origin, timeout, what):
    opener = urllib.request.build_opener(_SameOriginRedirects(origin))
    request = urllib.request.Request(
        url, headers={'Accept': 'application/json', 'User-Agent': 'ELiDDI_backend'}
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException):
        # URLError, HTTPError (a 404, say) and timeouts are all OSErrors
        raise StudyError(502, f"The study's {what} could not be fetched.") from None
    if len(body) > MAX_BYTES:
        raise StudyError(502, f"The study's {what} is too large.")
    try:
        value = json.loads(body.decode('utf-8'))
    except ValueError:
        raise StudyError(502, f"The study's {what} is not valid JSON.") from None
    if not isinstance(value, dict):
        raise StudyError(502, f"The study's {what} is not a JSON object.")
    return value, body


def _check_study(config, messages):
    general = config.get('general')
    experiment_id = general.get('experimentID') if isinstance(general, dict) else None
    if not isinstance(experiment_id, str) or not EXPERIMENT_ID.fullmatch(experiment_id):
        raise StudyError(502, "The study's config has no usable general.experimentID.")
    if not all(isinstance(value, str) for value in messages.values()):
        raise StudyError(502, "The study's messages are not all text.")


def _remember(cache, key, value, expires):
    now = _now()
    for stale in [name for name, (when, _) in cache.items() if when <= now]:
        del cache[stale]
    while len(cache) >= MAX_CACHE_ENTRIES:
        del cache[min(cache, key=lambda name: cache[name][0])]
    cache[key] = (expires, value)


def fetch_study(site):
    """The study at `site` as (config, messages, config_hash), cached for a while.

    config_hash is the SHA-256 of the config file's bytes, so a draft can tell
    whether the study was redeployed under it.
    """
    origin, base, parts = _parse_site(site)
    _check_allowed(origin, parts)

    cache = current_app.extensions.setdefault('study_cache', {})
    with _lock:
        cached = cache.get(base)
    if cached and cached[0] > _now():
        return cached[1]

    timeout = current_app.config['STUDY_TIMEOUT']
    config, config_bytes = _get_json_object(f'{base}/config.json', origin, timeout, 'config')
    messages, _ = _get_json_object(f'{base}/messages.json', origin, timeout, 'messages')
    _check_study(config, messages)
    result = (config, messages, hashlib.sha256(config_bytes).hexdigest())

    seconds = current_app.config['STUDY_CACHE_SECONDS']
    if seconds > 0:
        with _lock:
            _remember(cache, base, result, _now() + seconds)
    return result
