"""GET /diary and GET /diary/<n>: the no-JS diary, one 3-hour chunk per page.

`?site=<url>` names the study (its published config.json and messages.json,
fetched and checked by study.py). The page is a plain HTML form with no script.
Posting it is not handled yet (the drafts issue), so a POST answers 405.

The time arithmetic and the links are a port of the generator in ELiDDI's
`scripts/lib/generateNoJs.js`, except that a link to another chunk is a real
URL (`/diary/3?site=...#3_12`) rather than a `#fragment`.
"""

from html import escape
from urllib.parse import quote

from flask import Blueprint, request

from . import cards
from .. import study

diary = Blueprint('diary', __name__)

DAY_STARTS_AT_HOUR = 4
MINUTES_PER_SLOT = 10
SLOTS_PER_DAY = 24 * 60 // MINUTES_PER_SLOT  # 144
SLOTS_PER_CHUNK = 3 * 60 // MINUTES_PER_SLOT  # 18: the day is split into 3-hour chunks
NUM_CHUNKS = SLOTS_PER_DAY // SLOTS_PER_CHUNK  # 8
SLOTS_PER_HOUR = 60 // MINUTES_PER_SLOT  # 6

STYLE = """
body{font-family:system-ui,sans-serif;max-width:48rem;margin:0 auto;padding:1rem;line-height:1.4}
.card-threeHours{list-style:none;padding:0}
.card-tenMinutes{border-top:1px solid #999;padding:.5rem 0}
.gridCell{margin:.5rem 0}
.header,legend{font-weight:bold}
select,input[type=text]{max-width:100%}
nav{margin:.5rem 0}
"""


def slot_of(chunk, card_num):
    """The 1-based position in the whole day of card `card_num` of `chunk`."""
    return (chunk - 1) * SLOTS_PER_CHUNK + card_num


def chunk_and_card(slot):
    return (slot - 1) // SLOTS_PER_CHUNK + 1, (slot - 1) % SLOTS_PER_CHUNK + 1


def in_day(slot):
    return 1 <= slot <= SLOTS_PER_DAY


def _clock(slot, last_minute=False):
    """'HH:MM' of the start of a 1-based slot (or its last minute), the day starting at 04:00."""
    total = DAY_STARTS_AT_HOUR * 60 + (slot - 1) * MINUTES_PER_SLOT
    if last_minute:
        total += MINUTES_PER_SLOT - 1
    return f'{total // 60 % 24:02d}:{total % 60:02d}'


def time_slot(slot):
    return f'{_clock(slot)} - {_clock(slot, last_minute=True)}'


def chunk_heading(chunk):
    first = slot_of(chunk, 1)
    return f'{_clock(first)} - {_clock(first + SLOTS_PER_CHUNK - 1, last_minute=True)}'


def _url(chunk, site, card_num=None):
    path = '/diary' if chunk == 1 else f'/diary/{chunk}'
    fragment = f'#{chunk}_{card_num}' if card_num else ''
    return f'{path}?site={quote(site, safe="")}{fragment}'


def card_nav(chunk, card_num, label, messages, site):
    """Links to the slots an hour and ten minutes either side, where they exist."""
    slot = slot_of(chunk, card_num)
    links = ''
    for delta, key, lead, trail in (
        (-SLOTS_PER_HOUR, 'noJs.nav.backHour', '| ', ' | '),
        (-1, 'noJs.nav.backTenMinutes', '', ' | '),
        (1, 'noJs.nav.forwardTenMinutes', '', ' | '),
        (SLOTS_PER_HOUR, 'noJs.nav.forwardHour', '', ' |'),
    ):
        if in_day(slot + delta):
            target_chunk, target_card = chunk_and_card(slot + delta)
            href = escape(_url(target_chunk, site, target_card))
            links += f'{lead}<a href="{href}">{escape(cards.tr(messages, key))}</a>{trail}'
    return f'<nav aria-label="{escape(cards.tr(messages, "noJs.nav.slot", timeSlot=label))}">{links}</nav>'


def chunk_nav(chunk, messages, site):
    links = ''
    if chunk > 1:
        text = escape(cards.tr(messages, 'noJs.nav.backThreeHours'))
        links += f'| <a href="{escape(_url(chunk - 1, site))}">{text}</a> '
    if chunk < NUM_CHUNKS:
        text = escape(cards.tr(messages, 'noJs.nav.forwardThreeHours'))
        links += f'| <a href="{escape(_url(chunk + 1, site))}">{text}</a> '
    return f'<nav aria-label="{escape(cards.tr(messages, "noJs.nav.chunks"))}">{links}|</nav>'


def page_html(config, messages, chunk, site):
    dimensions = cards.prepare_dimensions(config['timeline'])
    language = config.get('general', {}).get('language')
    lang = f' lang="{escape(language)}"' if isinstance(language, str) and language else ''
    heading = escape(cards.tr(messages, 'noJs.heading'))
    progress = escape(cards.tr(messages, 'noJs.progress', chunk=chunk, total=NUM_CHUNKS))
    items = ''.join(
        cards.card_html(
            dimensions,
            time_slot(slot_of(chunk, n)),
            n,
            chunk,
            messages,
            nav=card_nav(chunk, n, time_slot(slot_of(chunk, n)), messages, site),
        )
        for n in range(1, SLOTS_PER_CHUNK + 1)
    )
    action = escape(_url(chunk, site))
    submit = escape(cards.tr(messages, 'noJs.submit'))
    return (
        f'<!doctype html><html{lang}><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{heading}</title><style>{STYLE}</style></head><body>'
        f'{cards.data_lists(dimensions)}'
        f'<header><h1>{heading}</h1></header>'
        f'<form method="post" action="{action}">'
        f'<label>{progress} <progress value="{chunk}" max="{NUM_CHUNKS}"></progress></label>'
        f'<h2 id="chunk_{chunk}">{chunk_heading(chunk)}</h2>'
        f'{chunk_nav(chunk, messages, site)}'
        f'<ol class="card-threeHours">{items}</ol>'
        f'<footer><input type="submit" value="{submit}"></footer>'
        '</form></body></html>'
    )


def error_page(error):
    message = escape(error.message)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<title>{error.status}</title></head><body><h1>{error.status}</h1><p>{message}</p></body></html>',
        error.status,
    )


# /diary is chunk 1 under a shorter address; both are served, not redirected
# (a `defaults=` route would make Flask redirect /diary/1 to /diary)
@diary.get('/diary')
def first_chunk():
    return show_chunk(1)


@diary.get('/diary/<int:chunk>')
def show_chunk(chunk):
    if not 1 <= chunk <= NUM_CHUNKS:
        return error_page(study.StudyError(404, 'There is no such part of the diary.'))
    site = request.args.get('site')
    try:
        config, messages, _config_hash = study.fetch_study(site)
    except study.StudyError as error:
        return error_page(error)
    return page_html(config, messages, chunk, site)
