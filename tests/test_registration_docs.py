import re
import shlex
from pathlib import Path

import pytest

from app import create_app

DOC = Path(__file__).parent.parent / 'docs' / 'registration-api.md'
KEY = 'a-long-registration-test-key'


# Every ```sh block in docs/registration-api.md that starts with curl is replayed
# against the app, so the documented calls cannot drift from the real ones.
def curl_examples():
    blocks = re.findall(r'```sh\n(.*?)```', DOC.read_text(encoding='utf-8'), re.S)
    return [block for block in blocks if block.lstrip().startswith('curl')]


def parse(command):
    words = shlex.split(command.replace('\\\n', ' ').strip())
    method, url, headers, body = 'GET', None, {}, None
    i = 1
    while i < len(words):
        word = words[i]
        if word == '-X':
            method = words[i + 1]
            i += 2
        elif word == '-H':
            name, _, value = words[i + 1].partition(': ')
            headers[name] = value
            i += 2
        elif word == '-d':
            body = words[i + 1]
            i += 2
        else:
            url = word
            i += 1
    return method, url, headers, body


def test_the_doc_has_curl_examples():
    assert curl_examples()


@pytest.mark.parametrize('command', curl_examples())
def test_each_curl_example_works(command, tmp_path, monkeypatch):
    monkeypatch.setenv('ELIDDI_REGISTRATION_KEY', KEY)
    app = create_app(data_dir=tmp_path / 'data', database=tmp_path / 'e.sqlite3')
    client = app.test_client()
    # reissue, revoke and erase act on someone who is already registered
    client.post(
        '/registration/respondents',
        json={'respondents': [{'reference': 'p-0001', 'experimentID': 'mumtime'}]},
        headers={'Authorization': f'Bearer {KEY}'},
    )
    method, url, headers, body = parse(command.replace('$KEY', KEY))
    path = url.replace('$BACKEND', '')
    response = client.open(path, method=method, headers=headers, data=body)
    assert response.status_code == 200, response.get_data(as_text=True)
    if path != '/registration/respondents':  # not 'already registered': the example reached someone
        assert response.get_json()['results'][0]['status'] != 'unknown reference'
