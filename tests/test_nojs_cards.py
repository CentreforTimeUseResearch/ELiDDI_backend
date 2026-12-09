import json
from html.parser import HTMLParser
from pathlib import Path

import pytest

from app.nojs.cards import card_html, data_lists, prepare_dimensions, tr

# A copy of ELiDDI's config/config.json (at ELiDDI commit 5c08598). Refresh it,
# and the names below, whenever the ADR 0004 contract changes.
CONFIG = json.loads((Path(__file__).parent / 'fixtures' / 'config.json').read_text(encoding='utf-8'))
MESSAGES = {
    'noJs.notAnswered': 'Not answered',
    'noJs.markAll': 'Mark all relevant boxes',
    'noJs.continueUntilNext': 'Continue this activity until next entry',
}

# what `node scripts/generate_no_js.js` writes as the name="" of card 1_1 for
# this config, found by hand and recorded in the PR
JS_FIELD_NAMES_1_1 = {
    '1_1-primary-activity',
    '1_1-secondary-activity',
    '1_1-location',
    '1_1-who',
    '1_1-device',
    '1_1-enjoyment',
    '1_1-activity_continued_until_next_entry',
}


class Page(HTMLParser):
    """Collects the elements of a card so tests can ask about them."""

    def __init__(self, html):
        super().__init__()
        self.tags = []  # (tag, {attribute: value})
        self.options = []  # the text of every <option>
        self._in_option = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_option = tag == 'option'
        if tag == 'option':
            self.options.append('')

    def handle_endtag(self, tag):
        self._in_option = False

    def handle_data(self, data):
        if self._in_option:
            self.options[-1] += data

    def find(self, tag, **attrs):
        return [a for t, a in self.tags if t == tag and all(a.get(k) == v for k, v in attrs.items())]

    def names(self):
        return {a['name'] for _, a in self.tags if 'name' in a}


def dimension(name='Place', mode='single-choice', free=False, categories=None, description='Where?'):
    return {
        'name': name,
        'mode': mode,
        'description': description,
        'allow_free_text': free,
        'categories': categories or [{'name': 'Home', 'activities': [{'name': 'Kitchen'}]}],
    }


def render(*timeline, chunk=1, card_num=1, messages=MESSAGES, slot='04:00 - 04:09'):
    return card_html(prepare_dimensions(list(timeline)), slot, card_num, chunk, messages)


# --- field names (ADR 0004) --------------------------------------------------


def test_the_field_names_match_what_the_javascript_generator_writes():
    html = card_html(prepare_dimensions(CONFIG['timeline']), '04:00 - 04:09', 1, 1, MESSAGES)
    assert Page(html).names() == JS_FIELD_NAMES_1_1


def test_the_chunk_and_card_number_are_in_every_name():
    html = card_html(prepare_dimensions(CONFIG['timeline']), '10:30 - 10:39', 7, 3, MESSAGES)
    assert {n.split('-')[0] for n in Page(html).names()} == {'3_7'}


def test_a_dimension_name_is_lower_cased_with_hyphens():
    page = Page(render(dimension(name='Who Was There')))
    assert page.names() >= {'1_1-who-was-there'}


def test_the_continued_checkbox_is_named_by_the_contract():
    boxes = Page(render(dimension())).find('input', type='checkbox')
    assert [b['name'] for b in boxes] == ['1_1-activity_continued_until_next_entry']


def test_the_card_is_an_li_with_its_id_and_slot_label():
    html = render(dimension(), chunk=2, card_num=5, slot='07:40 - 07:49')
    assert '<li id="2_5" class="card-tenMinutes gridRow">' in html
    assert '<h3>07:40 - 07:49</h3>' in html


def test_only_the_first_card_of_a_chunk_is_a_first_header():
    assert 'firstHeader' in render(dimension(), card_num=1)
    assert 'firstHeader' not in render(dimension(), card_num=2)


# --- the three kinds of input ------------------------------------------------


def test_a_single_choice_dimension_is_a_select_that_starts_on_not_answered():
    page = Page(render(dimension()))
    (select,) = page.find('select')
    assert select['name'] == '1_1-place'
    assert page.options == ['Not answered', 'Home - Kitchen']
    assert page.find('option')[0] == {'value': ''}  # the first choice submits an empty answer


def test_a_free_text_dimension_is_a_text_input_with_a_list():
    page = Page(render(dimension(free=True)))
    assert page.find('select') == []
    (text,) = page.find('input', type='text')
    assert text['name'] == '1_1-place'
    assert text['list'] == 'place'


def test_a_multiple_choice_dimension_has_one_checkbox_per_option():
    html = render(
        dimension(
            name='Who',
            mode='multiple-choice',
            categories=[
                {'name': 'Family', 'activities': [{'name': 'Mum'}, {'name': 'Dad'}]},
                {'name': 'Others', 'activities': [{'name': 'Alone'}]},
            ],
        )
    )
    boxes = Page(html).find('input', type='checkbox', name='1_1-who')
    assert [b['value'] for b in boxes] == ['Family - Mum', 'Family - Dad', 'Others - Alone']
    assert len({b['id'] for b in boxes}) == 3
    assert 'Mark all relevant boxes' in html


def test_a_dimension_with_an_unknown_mode_renders_nothing():
    page = Page(render(dimension(mode='ranking')))
    assert page.names() == {'1_1-activity_continued_until_next_entry'}


# --- options -------------------------------------------------------------------


def test_an_option_is_category_activity_or_category_activity_child():
    timeline = dimension(
        categories=[
            {
                'name': 'Personal',
                'activities': [
                    {'name': 'Sleeping'},
                    {'name': 'Resting', 'childItems': [{'name': 'Sick in bed'}, {'name': 'Time out'}]},
                ],
            }
        ]
    )
    (prepared,) = prepare_dimensions([timeline])
    assert prepared['options'] == [
        'Personal - Sleeping',
        'Personal - Resting - Sick in bed',
        'Personal - Resting - Time out',
    ]


@pytest.mark.parametrize('name', ['', '   '])
def test_an_unnamed_category_adds_no_prefix(name):
    timeline = dimension(categories=[{'name': name, 'activities': [{'name': 'Alone'}]}])
    assert prepare_dimensions([timeline])[0]['options'] == ['Alone']


def test_an_empty_childitems_list_means_no_children():
    timeline = dimension(categories=[{'name': 'A', 'activities': [{'name': 'B', 'childItems': []}]}])
    assert prepare_dimensions([timeline])[0]['options'] == ['A - B']


def test_the_config_is_left_untouched():
    before = json.dumps(CONFIG)
    prepare_dimensions(CONFIG['timeline'])
    assert json.dumps(CONFIG) == before


# --- datalists -----------------------------------------------------------------


def test_datalists_are_made_only_for_free_text_dimensions():
    html = data_lists(prepare_dimensions(CONFIG['timeline']))
    page = Page(html)
    free = [d['name'].replace(' ', '-').lower() for d in CONFIG['timeline'] if d.get('allow_free_text')]
    assert free  # the fixture has some
    assert [a['id'] for a in page.find('datalist')] == free


def test_a_datalist_has_one_option_per_choice():
    (prepared,) = prepare_dimensions([dimension(free=True)])
    page = Page(data_lists([prepared]))
    assert page.find('option', value='Home - Kitchen') != []


def test_a_select_dimension_has_no_datalist():
    assert data_lists(prepare_dimensions([dimension()])) == ''


# --- words ---------------------------------------------------------------------


def test_words_come_from_the_messages():
    messages = {**MESSAGES, 'noJs.notAnswered': 'Non répondu'}
    page = Page(render(dimension(), messages=messages))
    assert page.options[0] == 'Non répondu'


def test_a_placeholder_is_filled():
    assert tr({'k': 'Part {chunk} of {total}'}, 'k', chunk=2, total=8) == 'Part 2 of 8'


def test_an_unknown_placeholder_is_left_and_a_missing_key_shows_the_key():
    assert tr({'k': 'Hi {who}'}, 'k') == 'Hi {who}'
    assert tr({}, 'noJs.heading') == 'noJs.heading'


def test_a_message_cannot_reach_into_an_object():
    assert tr({'k': '{0.__class__} {chunk.__class__}'}, 'k', chunk=1) == '{0.__class__} {chunk.__class__}'


# --- escaping ------------------------------------------------------------------

NASTY = '<b>"&\'</b>'


def test_nothing_from_the_config_reaches_the_page_unescaped():
    html = render(
        dimension(
            name=f'Pl{NASTY}ace',
            description=NASTY,
            categories=[{'name': NASTY, 'activities': [{'name': NASTY, 'childItems': [{'name': NASTY}]}]}],
        ),
        dimension(name='Who' + NASTY, mode='multiple-choice', description=NASTY),
        dimension(name='Free' + NASTY, free=True, description=NASTY),
        slot=NASTY,
    )
    assert '<b>' not in html and '</b>' not in html
    assert '&lt;b&gt;&quot;&amp;&#x27;&lt;/b&gt;' in html
    # the nasty text did not end an attribute early or open a tag: no element is named <b>
    assert 'b' not in {tag for tag, _ in Page(html).tags}


def test_nothing_from_the_messages_reaches_the_page_unescaped():
    messages = {key: NASTY for key in MESSAGES}
    html = render(dimension(), dimension(name='Who', mode='multiple-choice'), messages=messages)
    assert '<b>' not in html and '</b>' not in html


def test_a_datalist_is_escaped_too():
    (prepared,) = prepare_dimensions([dimension(name='A' + NASTY, free=True, categories=[
        {'name': NASTY, 'activities': [{'name': NASTY}]}
    ])])
    html = data_lists([prepared])
    assert '<b>' not in html
