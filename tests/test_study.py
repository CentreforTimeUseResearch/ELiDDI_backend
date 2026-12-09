import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import create_app, study
from app.study import MAX_BYTES, StudyError, fetch_study

CONFIG = {'general': {'experimentID': 'mumtime'}, 'timeline': []}
MESSAGES = {'noJs.heading': 'Time use diary', 'noJs.progress': 'Diary progress: {chunk} of {total}'}


class FakeSite:
    """A real HTTP server on 127.0.0.1 standing in for a study's published site.

    `routes` maps a path to (status, headers, body-bytes); `delays` maps a path to
    seconds to wait before answering; `requests` records every path asked for.
    """

    def __init__(self):
        self.routes = {
            '/config.json': (200, {}, json.dumps(CONFIG).encode()),
            '/messages.json': (200, {}, json.dumps(MESSAGES).encode()),
        }
        self.delays = {}
        self.requests = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append(self.path)
                time.sleep(site.delays.get(self.path, 0))
                status, headers, body = site.routes.get(self.path, (404, {}, b'not found'))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        # a short poll interval, or every test waits half a second to stop the server
        threading.Thread(
            target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True
        ).start()

    def serve(self, path, value):
        self.routes[path] = (200, {}, json.dumps(value).encode())

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site():
    fake = FakeSite()
    yield fake
    fake.close()


@pytest.fixture
def app(tmp_path, site):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'eliddi.sqlite3', cors_origins=site.origin)
    app.testing = True
    return app


def fetch(app, url):
    with app.app_context():
        return fetch_study(url)


def refused(app, url, status):
    with pytest.raises(StudyError) as error:
        fetch(app, url)
    assert error.value.status == status
    return error.value


# --- who may be fetched -----------------------------------------------------


def test_fetches_config_and_messages_with_a_hash(app, site):
    config, messages, config_hash = fetch(app, site.origin)
    assert config == CONFIG
    assert messages == MESSAGES
    assert config_hash == hashlib.sha256(json.dumps(CONFIG).encode()).hexdigest()


def test_a_project_site_path_is_kept_and_a_trailing_slash_ignored(app, site):
    site.routes['/repo/config.json'] = site.routes['/config.json']
    site.routes['/repo/messages.json'] = site.routes['/messages.json']
    fetch(app, f'{site.origin}/repo/')
    fetch(app, f'{site.origin}/repo')
    assert site.requests.count('/repo/config.json') == 1  # the second call was cached


def test_a_site_that_is_not_listed_is_refused_without_a_request(tmp_path, site):
    app = create_app(
        data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins='https://other.example'
    )
    app.testing = True
    refused(app, site.origin, 400)
    assert site.requests == []


@pytest.mark.parametrize('origins', ['*', 'https://a.example,*', ''])
def test_a_wildcard_or_empty_list_never_makes_this_an_open_proxy(tmp_path, site, origins):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins=origins)
    app.testing = True
    refused(app, site.origin, 400)
    assert site.requests == []


def test_a_wildcard_still_allows_the_other_routes(tmp_path):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins='*')
    response = app.test_client().get('/', headers={'Origin': 'https://anywhere.example'})
    assert response.headers['Access-Control-Allow-Origin'] == '*'


def test_http_is_refused_outside_debug_and_testing(tmp_path, site):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins=site.origin)
    assert not app.debug and not app.testing
    refused(app, site.origin, 400)
    assert site.requests == []


def test_http_is_refused_for_a_host_that_is_not_localhost(tmp_path):
    app = create_app(
        data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins='http://study.example'
    )
    app.testing = True
    refused(app, 'http://study.example', 400)


@pytest.mark.parametrize('suffix', ['?a=1', '#frag', '?', '#'])
def test_a_query_or_fragment_is_refused(app, site, suffix):
    refused(app, site.origin + '/' + suffix, 400)
    assert site.requests == []


@pytest.mark.parametrize('url', ['', 'not a url', 'ftp://x.example', 'http://user:pw@127.0.0.1:1', None, 5])
def test_a_malformed_site_is_refused(app, url):
    refused(app, url, 400)


# --- what the site answers --------------------------------------------------


def test_a_redirect_to_another_origin_is_not_followed(app, site):
    other = f'http://localhost:{site.port}/config.json'
    site.routes['/config.json'] = (302, {'Location': other}, b'')
    refused(app, site.origin, 502)
    assert site.requests == ['/config.json']


def test_a_same_origin_redirect_is_followed(app, site):
    site.routes['/config.json'] = (302, {'Location': '/moved.json'}, b'')
    site.serve('/moved.json', CONFIG)
    assert fetch(app, site.origin)[0] == CONFIG


def test_redirects_stop_after_three(app, site):
    for n in range(10):
        site.routes[f'/{n}.json'] = (302, {'Location': f'/{n + 1}.json'}, b'')
    site.routes['/config.json'] = (302, {'Location': '/0.json'}, b'')
    refused(app, site.origin, 502)


def test_an_unreachable_site_is_a_502(tmp_path, site):
    origin = site.origin
    site.close()
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins=origin)
    app.testing = True
    refused(app, origin, 502)


def test_a_slow_site_is_a_502(app, site):
    app.config['STUDY_TIMEOUT'] = 0.3
    site.delays['/config.json'] = 1.5
    refused(app, site.origin, 502)


def test_a_missing_file_is_a_502(app, site):
    del site.routes['/messages.json']
    refused(app, site.origin, 502)


def test_a_response_over_the_size_limit_is_a_502(app, site):
    site.routes['/config.json'] = (200, {}, b'{"pad": "' + b'x' * MAX_BYTES + b'"}')
    refused(app, site.origin, 502)


@pytest.mark.parametrize('body', [b'<html>', b'', b'[]', b'"text"', b'null', b'\xff\xfe'])
def test_a_file_that_is_not_a_json_object_is_a_502(app, site, body):
    site.routes['/config.json'] = (200, {}, body)
    refused(app, site.origin, 502)
    site.routes['/config.json'] = site.routes['/messages.json'] = (200, {}, body)
    refused(app, site.origin, 502)


@pytest.mark.parametrize(
    'config',
    [
        {},
        {'general': {}},
        {'general': {'experimentID': 5}},
        {'general': {'experimentID': '../etc'}},
        {'general': {'experimentID': ''}},
        {'general': 'x'},
    ],
)
def test_a_config_without_a_usable_experiment_id_is_a_502(app, site, config):
    site.serve('/config.json', config)
    refused(app, site.origin, 502)


def test_messages_must_all_be_strings(app, site):
    site.serve('/messages.json', {'noJs.heading': 'ok', 'noJs.submit': 3})
    refused(app, site.origin, 502)


# --- caching ----------------------------------------------------------------


def test_a_second_call_within_the_cache_time_makes_no_request(app, site):
    fetch(app, site.origin)
    fetch(app, site.origin)
    assert site.requests == ['/config.json', '/messages.json']


def test_after_the_cache_time_it_fetches_again(app, site, monkeypatch):
    app.config['STUDY_CACHE_SECONDS'] = 300
    clock = [1000.0]
    monkeypatch.setattr(study, '_now', lambda: clock[0])
    fetch(app, site.origin)
    clock[0] += 299
    fetch(app, site.origin)
    assert len(site.requests) == 2
    clock[0] += 2
    fetch(app, site.origin)
    assert len(site.requests) == 4


def test_a_cache_time_of_zero_never_caches(app, site):
    app.config['STUDY_CACHE_SECONDS'] = 0
    fetch(app, site.origin)
    fetch(app, site.origin)
    assert len(site.requests) == 4


def test_the_cache_stays_bounded_however_many_paths_are_asked_for(app, site, monkeypatch):
    # the address is chosen by whoever follows the link, so the cache cannot grow with it
    monkeypatch.setattr(study, 'MAX_CACHE_ENTRIES', 5)
    for n in range(12):
        site.routes[f'/s{n}/config.json'] = site.routes['/config.json']
        site.routes[f'/s{n}/messages.json'] = site.routes['/messages.json']
        fetch(app, f'{site.origin}/s{n}')
    assert len(app.extensions['study_cache']) == 5


def test_a_failed_fetch_is_not_cached(app, site):
    del site.routes['/config.json']
    refused(app, site.origin, 502)
    site.serve('/config.json', CONFIG)
    assert fetch(app, site.origin)[0] == CONFIG


def test_the_hash_changes_when_the_config_changes(app, site):
    app.config['STUDY_CACHE_SECONDS'] = 0
    first = fetch(app, site.origin)[2]
    site.serve('/config.json', {**CONFIG, 'day_boundary': '05:00'})
    second = fetch(app, site.origin)[2]
    assert first != second


def test_each_app_has_its_own_cache(tmp_path, site):
    apps = [
        create_app(data_dir=tmp_path, database=tmp_path / f'{n}.sqlite3', cors_origins=site.origin)
        for n in range(2)
    ]
    for app in apps:
        app.testing = True
        fetch(app, site.origin)
    assert len(site.requests) == 4


# --- settings ---------------------------------------------------------------


def test_the_settings_have_defaults(app):
    assert app.config['STUDY_TIMEOUT'] == 5
    assert app.config['STUDY_CACHE_SECONDS'] == 300


def test_the_settings_come_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv('ELIDDI_STUDY_TIMEOUT', '9')
    monkeypatch.setenv('ELIDDI_STUDY_CACHE_SECONDS', '60')
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3')
    assert app.config['STUDY_TIMEOUT'] == 9
    assert app.config['STUDY_CACHE_SECONDS'] == 60
