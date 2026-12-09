"""Render one 10-minute time-slot card of the no-JS diary.

A Python port of `createCardHTML` and its helpers in ELiDDI's
`scripts/lib/generateNoJs.js`, kept to the ADR 0004 contract for field names:

    {chunk}_{cardNum}-{dimension}                     the Dimension's answer
    {chunk}_{cardNum}-activity_continued_until_next_entry

where {dimension} is the Dimension's name, lower-cased, every space a hyphen.

Pure: no routes, no state, standard library only. The config and the messages
come from a study's site, so they are untrusted: every value reaches the page
through `html.escape`, and the words come from `messages`, never from here.
"""

import re
from html import escape

CONTINUED = 'activity_continued_until_next_entry'
_PLACEHOLDER = re.compile(r'\{(\w+)\}')


def tr(messages, key, **values):
    """The study's words for `key`, with each {placeholder} filled from `values`.

    Not str.format: the text is the study's, so it must not be able to reach
    into an object (`{0.__class__}`). An unknown placeholder is left as written;
    a key the study did not translate shows as the key, so the gap is visible.
    """
    text = messages.get(key, key)
    return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), m.group(0))), text)


def dimension_id(name):
    return name.replace(' ', '-').lower()


def _flatten(dimension):
    """Every option a Respondent can pick: "Category - Activity[ - Child]"."""
    options = []
    for category in dimension.get('categories', []):
        prefix = category['name'] + ' - ' if category['name'].strip() else ''
        for activity in category.get('activities', []):
            children = activity.get('childItems') or []
            if children:
                options += [f'{prefix}{activity["name"]} - {child["name"]}' for child in children]
            else:
                options.append(prefix + activity['name'])
    return options


def prepare_dimensions(timeline):
    """The Dimension configs reduced to what the form needs (the input is untouched)."""
    return [
        {
            'name': dimension['name'],
            'id': dimension_id(dimension['name']),
            'mode': dimension.get('mode'),
            'description': dimension.get('description', ''),
            'allow_free_text': bool(dimension.get('allow_free_text')),
            'options': _flatten(dimension),
        }
        for dimension in timeline
    ]


def data_lists(dimensions):
    """A <datalist> for each free-text Dimension; the others have no use for one."""
    return ''.join(
        f'<datalist id="{escape(d["id"])}">'
        + ''.join(f'<option value="{escape(option)}"></option>' for option in d['options'])
        + '</datalist>'
        for d in dimensions
        if d['mode'] == 'single-choice' and d['allow_free_text']
    )


def _single_checkbox(field, text):
    f = escape(field)
    return (
        f'<div class="gridCell"><label for="{f}" class="header">{escape(text)}</label>'
        f'<span><input type="checkbox" id="{f}" name="{f}"/></span></div>'
    )


def _text_input(field, dimension):
    f = escape(field)
    return (
        f'<div class="gridCell"><label for="{f}" class="header">{escape(dimension["description"])}</label>'
        f'<span><input type="text" id="{f}" name="{f}" list="{escape(dimension["id"])}"></span></div>'
    )


def _select(field, dimension, messages):
    f = escape(field)
    empty = f'<option value="">{escape(tr(messages, "noJs.notAnswered"))}</option>'
    choices = ''.join(f'<option>{escape(option)}</option>' for option in dimension['options'])
    return (
        f'<div class="gridCell"><label for="{f}" class="header">{escape(dimension["description"])}</label>'
        f'<span><select id="{f}" name="{f}">{empty}{choices}</select></span></div>'
    )


def _checkboxes(field, dimension, messages):
    f = escape(field)
    hint = escape(tr(messages, 'noJs.markAll'))
    boxes = ''.join(
        f'<label><input type="checkbox" id="{f}-{index}" name="{f}" value="{escape(option)}"/>'
        f'{escape(option)}</label><br />'
        for index, option in enumerate(dimension['options'])
    )
    return (
        f'<div class="gridCell"><fieldset><legend>{escape(dimension["description"])} '
        f'<small>{hint}</small></legend>{boxes}</fieldset></div>'
    )


def _dimension_input(chunk, card_num, dimension, messages):
    field = f'{chunk}_{card_num}-{dimension["id"]}'
    if dimension['mode'] == 'single-choice':
        if dimension['allow_free_text']:
            return _text_input(field, dimension)
        return _select(field, dimension, messages)
    if dimension['mode'] == 'multiple-choice':
        return _checkboxes(field, dimension, messages)
    return ''


def card_html(dimensions, time_slot, card_num, chunk, messages, nav=''):
    """One card as an <li>: `dimensions` is prepare_dimensions' output, `time_slot`
    the label shown ("04:00 - 04:09"), `card_num` and `chunk` both 1-based, `nav`
    ready-made (escaped) HTML for the card's links, or none."""
    inputs = ''.join(_dimension_input(chunk, card_num, d, messages) for d in dimensions)
    continued = _single_checkbox(f'{chunk}_{card_num}-{CONTINUED}', tr(messages, 'noJs.continueUntilNext'))
    first = ' firstHeader' if card_num == 1 else ''
    return (
        f'<li id="{chunk}_{card_num}" class="card-tenMinutes gridRow{first}">'
        f'<h3>{escape(time_slot)}</h3>{inputs}{continued}{nav}</li>'
    )
