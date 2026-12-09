import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from app import create_app, study
from app.nojs.pages import NUM_CHUNKS, SLOTS_PER_CHUNK

CONFIG = json.loads((Path(__file__).parent / 'fixtures' / 'config.json').read_text(encoding='utf-8'))
MESSAGES = {
    'noJs.heading': 'Time use diary',
    'noJs.submit': 'Diary Complete',
    'noJs.progress': 'Diary progress: {chunk} of {total}',
    'noJs.notAnswered': 'Not answered',
    'noJs.markAll': 'Mark all relevant boxes',
    'noJs.continueUntilNext': 'Continue this activity until next entry',
    'noJs.nav.slot': '{timeSlot} time slot navigation',
    'noJs.nav.backHour': 'Skip backwards one hour',
    'noJs.nav.backTenMinutes': 'Skip backwards ten minutes',
    'noJs.nav.forwardTenMinutes': 'Skip forward ten minutes',
    'noJs.nav.forwardHour': 'Skip forward one hour',
    'noJs.nav.chunks': 'Jump to time chunk',
    'noJs.nav.backThreeHours': 'Skip backwards three hours',
    'noJs.nav.forwardThreeHours': 'Skip forward three hours',
}
SITE = 'https://org.github.io/study'


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.cards = []  # (id, [hrefs inside it], time label)
        self._card = None
        self._in_h3 = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == 'li' and 'card-tenMinutes' in attrs.get('class', ''):
            self._card = [attrs['id'], [], '']
            self.cards.append(self._card)
        if tag == 'a' and self._card is not None:
            self._card[1].append(attrs['href'])
        self._in_h3 = tag == 'h3'

    def handle_endtag(self, tag):
        if tag == 'li':
            self._card = None
        self._in_h3 = False

    def handle_data(self, data):
        if self._in_h3 and self._card is not None:
            self._card[2] += data

    def find(self, tag):
        return [a for t, a in self.tags if t == tag]


@pytest.fixture
def messages():
    return dict(MESSAGES)


@pytest.fixture
def client(tmp_path, monkeypatch, messages):
    calls = []

    def fake_fetch(site):
        calls.append(site)
        return CONFIG, messages, 'hash'

    monkeypatch.setattr(study, 'fetch_study', fake_fetch)
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3')
    client = app.test_client()
    client.calls = calls
    return client


def get(client, path, site=SITE):
    return client.get(path, query_string={'site': site} if site is not None else None)


def page(client, chunk):
    response = get(client, f'/diary/{chunk}')
    assert response.status_code == 200
    return Page(response.get_data(as_text=True))


# --- which page ------------------------------------------------------------------


def test_diary_and_chunk_one_are_the_same_page(client):
    assert get(client, '/diary').data == get(client, '/diary/1').data


@pytest.mark.parametrize('chunk', [0, 9, 100, -1])
def test_a_chunk_outside_one_to_eight_is_a_404(client, chunk):
    assert get(client, f'/diary/{chunk}').status_code == 404


def test_a_chunk_that_is_not_a_number_is_a_404(client):
    assert get(client, '/diary/two').status_code == 404


@pytest.mark.parametrize('chunk', range(1, NUM_CHUNKS + 1))
def test_each_chunk_has_eighteen_cards_numbered_from_one(client, chunk):
    cards = page(client, chunk).cards
    assert [c[0] for c in cards] == [f'{chunk}_{n}' for n in range(1, SLOTS_PER_CHUNK + 1)]


def test_the_times_run_from_0400_to_0359(client):
    first, last = page(client, 1), page(client, NUM_CHUNKS)
    assert first.cards[0][2] == '04:00 - 04:09'
    assert first.cards[-1][2] == '06:50 - 06:59'
    assert last.cards[0][2] == '01:00 - 01:09'
    assert last.cards[-1][2] == '03:50 - 03:59'


def test_the_chunk_heading_gives_its_three_hours(client):
    html = get(client, '/diary/3').get_data(as_text=True)
    assert '<h2 id="chunk_3">10:00 - 12:59</h2>' in html


def test_the_progress_is_in_the_page(client):
    assert 'Diary progress: 3 of 8' in get(client, '/diary/3').get_data(as_text=True)


# --- links -------------------------------------------------------------------------


def hrefs(card):
    return card[1]


def target(href):
    parts = urlsplit(href)
    return parts.path, parse_qs(parts.query), parts.fragment


def test_the_last_card_of_a_chunk_links_forward_to_the_first_of_the_next(client):
    last = page(client, 2).cards[-1]
    path, query, fragment = target(hrefs(last)[-1])  # forward one hour
    assert (path, fragment) == ('/diary/3', '3_6')
    last_but_ten_minutes = target(hrefs(last)[-2])  # forward ten minutes
    assert last_but_ten_minutes[0] == '/diary/3' and last_but_ten_minutes[2] == '3_1'
    assert query == {'site': [SITE]}


def test_the_first_card_of_a_chunk_links_back_to_the_last_of_the_previous(client):
    first = page(client, 3).cards[0]
    back_hour, back_ten = (target(h) for h in hrefs(first)[:2])
    assert (back_ten[0], back_ten[2]) == ('/diary/2', '2_18')
    assert (back_hour[0], back_hour[2]) == ('/diary/2', '2_13')
    assert back_ten[1] == {'site': [SITE]}


def test_links_to_chunk_one_use_the_short_address(client):
    first_of_two = page(client, 2).cards[0]
    assert target(hrefs(first_of_two)[1])[0] == '/diary'


def test_the_first_and_last_slots_of_the_day_have_no_link_past_the_ends(client):
    assert len(hrefs(page(client, 1).cards[0])) == 2  # forward only
    assert len(hrefs(page(client, 8).cards[-1])) == 2  # back only
    assert len(hrefs(page(client, 1).cards[7])) == 4  # in the middle: all four


def test_chunk_navigation_goes_to_the_neighbouring_chunks(client):
    html = get(client, '/diary/4').get_data(as_text=True)
    nav = re.search(r'<nav aria-label="Jump to time chunk">(.*?)</nav>', html).group(1)
    found = re.findall(r'href="([^"]+)"', nav)
    assert [target(h)[0] for h in found] == ['/diary/3', '/diary/5']
    assert all(target(h)[1] == {'site': [SITE]} for h in found)


def test_the_first_and_last_chunks_have_one_way_to_go(client):
    def chunk_links(n):
        html = get(client, f'/diary/{n}').get_data(as_text=True)
        nav = re.search(r'<nav aria-label="Jump to time chunk">(.*?)</nav>', html).group(1)
        return re.findall(r'href="([^"]+)"', nav)

    assert len(chunk_links(1)) == 1 and len(chunk_links(8)) == 1


def test_a_site_with_special_characters_is_kept_exactly_in_every_link(client):
    site = 'https://org.github.io/my study&x'
    response = get(client, '/diary/2', site=site)
    links = re.findall(r'href="([^"]+)"', response.get_data(as_text=True))
    assert links
    for link in links:
        assert link.replace('&amp;', '&')  # decoded by the browser
        assert parse_qs(urlsplit(link.replace('&amp;', '&')).query) == {'site': [site]}
    assert f'site={quote(site, safe="")}' in response.get_data(as_text=True)


def test_the_form_posts_to_its_own_address(client):
    html = get(client, '/diary/3').get_data(as_text=True)
    action = re.search(r'<form method="post" action="([^"]+)"', html).group(1)
    assert target(action)[0] == '/diary/3' and target(action)[1] == {'site': [SITE]}


def test_posting_is_not_handled_yet(client):
    assert client.post('/diary/3', query_string={'site': SITE}).status_code == 405


# --- the study ------------------------------------------------------------------------


def test_the_site_is_passed_on_to_the_fetch(client):
    get(client, '/diary/2')
    assert client.calls == [SITE]


@pytest.mark.parametrize('status', [400, 502])
def test_a_study_error_becomes_a_page_with_that_status(tmp_path, monkeypatch, status):
    def refuse(site):
        raise study.StudyError(status, 'No <study> here')

    monkeypatch.setattr(study, 'fetch_study', refuse)
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3')
    response = get(app.test_client(), '/diary')
    html = response.get_data(as_text=True)
    assert response.status_code == status
    assert 'No &lt;study&gt; here' in html and '<study>' not in html
    assert 'card-tenMinutes' not in html


def test_a_missing_site_is_a_400_without_a_fetch(tmp_path):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins=SITE)
    assert get(app.test_client(), '/diary', site=None).status_code == 400


def test_a_site_that_is_not_listed_is_a_400(tmp_path):
    app = create_app(data_dir=tmp_path, database=tmp_path / 'e.sqlite3', cors_origins='https://other.example')
    assert get(app.test_client(), '/diary').status_code == 400


# --- words -------------------------------------------------------------------------------


def test_every_word_comes_from_the_messages(client, messages):
    for key in messages:
        messages[key] = f'«{key}»'
    html = get(client, '/diary/3').get_data(as_text=True)
    assert '«noJs.heading»' in html and '«noJs.submit»' in html
    assert '«noJs.progress»' in html and '«noJs.nav.backThreeHours»' in html
    assert '«noJs.nav.slot»' in html and '«noJs.notAnswered»' in html
    assert '«noJs.continueUntilNext»' in html and '«noJs.markAll»' in html
    for english in ('Time use diary', 'Diary Complete', 'Not answered', 'Skip forward', 'Jump to'):
        assert english not in html


def test_the_page_language_is_the_studys(client):
    assert '<html lang="en">' in get(client, '/diary').get_data(as_text=True)


def test_messages_are_escaped(client, messages):
    messages['noJs.heading'] = '<b>Hi</b> & "bye"'
    html = get(client, '/diary').get_data(as_text=True)
    assert '<b>Hi' not in html and '&lt;b&gt;Hi&lt;/b&gt;' in html


# --- the page itself --------------------------------------------------------------------


def test_the_page_has_no_script_and_no_external_resources(client):
    for n in (1, 8):
        html = get(client, f'/diary/{n}').get_data(as_text=True).lower()
        assert '<script' not in html and 'javascript:' not in html
        assert ' onclick' not in html and 'src="http' not in html and 'href="http' not in html


def test_the_page_has_one_form_and_a_submit_button(client):
    p = page(client, 5)
    assert len(p.find('form')) == 1
    assert [a for a in p.find('input') if a.get('type') == 'submit'][0]['value'] == 'Diary Complete'


def test_datalists_are_on_the_page(client):
    ids = [a['id'] for a in page(client, 1).find('datalist')]
    assert ids == ['secondary-activity', 'location']
