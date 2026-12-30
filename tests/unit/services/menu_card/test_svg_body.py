from collections import Counter
from dataclasses import replace
from datetime import datetime
from xml.etree import ElementTree as ET

import pytest

from byceps.services.menu_card.menu_card_domain_service import format_price
from byceps.services.menu_card.menu_card_layout_service import build_poster
from byceps.services.menu_card.menu_card_page_service import (
    build_poster_pages,
    MenuPage,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
)
from byceps.services.menu_card.models import MenuSectionKind
from byceps.services.menu_card.svg_body import draw_body
from byceps.services.menu_card.svg_primitives import SvgLabels
from byceps.services.party.models import PartyID


_NOW = datetime(2026, 1, 1)
_SVG = '{http://www.w3.org/2000/svg}'
_LABELS = SvgLabels(
    sold_out='Ausverkauft',
    legend='Legende:',
    virgin='Virgin',
    vegan='Vegan',
    vegan_drink='Vegan',
    codes='Allergene:',
)


def _card(key):
    return create_card_from_template(key, PartyID('party'), key, _NOW)


def _draw(card, pages=None):
    """Return the drawn texts and pictures of all pages of the menu."""
    texts, pictures = [], []
    for page in pages or build_poster_pages(card):
        root = ET.fromstring(  # noqa: S314
            '<svg xmlns="http://www.w3.org/2000/svg">'
            f'{draw_body(page, _LABELS)}</svg>'
        )
        texts += [element.text for element in root.iter(f'{_SVG}text')]
        pictures += [e.get('href') for e in root.iter(f'{_SVG}use')]
    return Counter(texts), Counter(pictures)


def _items(card):
    return [item for section in card.sections for item in section.items]


def _change_items(card, change):
    sections = tuple(
        replace(section, items=tuple(map(change, section.items)))
        for section in card.sections
    )
    return replace(card, sections=sections)


def _price(item):
    return f'{format_price(item.price)} EUR'


@pytest.mark.parametrize('key', ['catering', 'cocktails', 'pizza'])
def test_all_visible_entries_and_prices_are_drawn(key):
    card = _card(key)

    texts, _ = _draw(card)

    items = _items(card)
    for item in items:
        assert texts[item.name.upper()] >= 1
    for price, count in Counter(map(_price, items)).items():
        assert texts[price] == count
    for section in card.sections:
        title = section.title.upper()
        if section.kind == MenuSectionKind.list:
            title = f'- {title} -'
        assert texts[title] == 1


def test_hidden_entries_and_sections_are_left_out():
    card = _card('pizza')
    first, extras = card.sections[0], card.sections[-1]
    hidden_item = replace(first.items[0], name='Secret <&">', hidden=True)
    hidden_section = replace(extras, title='Gone', hidden=True)
    shown_item = replace(first.items[1], name='Shown <&">')
    card = replace(
        card,
        sections=(
            replace(first, items=(hidden_item, shown_item, *first.items[2:])),
            *card.sections[1:-1],
            hidden_section,
        ),
    )

    # A page of the split has no hidden entries, so hand over all of them.
    page = MenuPage(card=card, layout=build_poster(card), number=1, count=1)
    texts, _ = _draw(card, [page])

    assert texts['SHOWN <&">'] == 1
    assert texts['SECRET <&">'] == 0
    assert texts['GONE'] == 0
    for item in extras.items:
        assert texts[item.name.upper()] == 0


def test_sold_out_replaces_the_price():
    card = _card('pizza')
    sold = [card.sections[0].items[0], card.sections[-1].items[0]]
    sold_ids = {item.id for item in sold}
    before, _ = _draw(card)

    after, _ = _draw(
        _change_items(
            card,
            lambda item: (
                replace(item, sold_out_at=_NOW) if item.id in sold_ids else item
            ),
        )
    )

    assert after['AUSVERKAUFT'] == 2
    removed = Counter(_price(item).upper() for item in sold)
    for price, count in removed.items():
        assert after[price] == before[price] - count
    for item in sold:
        assert after[item.name.upper()] == before[item.name.upper()]


@pytest.mark.parametrize(
    ('remark', 'owls'),
    [('Auch VEGAN möglich', 1), ('Sehr scharf', 0), ('', 0)],
)
def test_owl_only_after_a_remark_with_vegan(remark, owls):
    card = _change_items(
        _card('pizza'),
        lambda item: replace(item, remark='', is_vegan=False, is_virgin=False),
    )
    section = card.sections[0]
    item = replace(section.items[0], remark=remark)
    card = replace(
        card,
        sections=(
            replace(section, items=(item, *section.items[1:])),
            *card.sections[1:],
        ),
    )

    texts, pictures = _draw(card)

    assert pictures['#owl_vegan'] == owls
    if remark:
        assert texts[remark.upper()] == 1


def test_dot_row_cuts_the_last_dot():
    page = build_poster_pages(_card('cocktails'))[0]

    root = ET.fromstring(  # noqa: S314
        '<svg xmlns="http://www.w3.org/2000/svg">'
        f'{draw_body(page, _LABELS)}</svg>'
    )

    rows = root.findall(f'{_SVG}g/{_SVG}svg') + root.findall(f'{_SVG}svg')
    assert rows
    for row in rows:
        dots = row.find(f'{_SVG}line')
        # The line goes on past the window, which cuts what is outside.
        assert float(dots.get('x2')) > float(row.get('width'))


@pytest.mark.parametrize(
    ('flag', 'owl', 'other'),
    [
        ('is_virgin', '#owl_virgin', '#owl_vegan'),
        ('is_vegan', '#owl_vegan', '#owl_virgin'),
    ],
)
@pytest.mark.parametrize('key', ['cocktails', 'pizza'])
def test_owls_follow_the_marks_of_the_entries(key, flag, owl, other):
    """The pizza menu shows them at the extras, the cocktails at the rows."""
    plain = _change_items(
        _card(key),
        lambda item: replace(item, remark='', is_vegan=False, is_virgin=False),
    )
    kind = (
        MenuSectionKind.list if key == 'cocktails' else MenuSectionKind.extras
    )
    [marked, *_] = [
        section.items[0].id
        for section in plain.sections
        if section.kind == kind
    ]
    card = _change_items(
        plain,
        lambda item: replace(item, **{flag: item.id == marked}),
    )

    _, pictures = _draw(card)

    assert (pictures[owl], pictures[other]) == (1, 0)


@pytest.mark.parametrize('key', ['catering', 'pizza'])
def test_each_price_with_a_deposit_has_a_mark(key):
    card = _change_items(_card(key), lambda i: replace(i, has_deposit=False))
    unmarked, _ = _draw(card)

    marked, _ = _draw(
        _change_items(card, lambda item: replace(item, has_deposit=True))
    )

    assert marked['**'] - unmarked['**'] == len(_items(card))


def test_codes_of_the_entries_are_drawn():
    card = _card('pizza')

    texts, _ = _draw(card)

    for item in _items(card):
        if item.codes:
            assert texts[', '.join(f'*{code}' for code in item.codes)] >= 1


def test_name_of_a_sold_out_entry_is_struck_through():
    def count_lines(card):
        [page] = build_poster_pages(card)
        return draw_body(page, _LABELS).count('<rect')

    card = _card('pizza')
    sold_out = _change_items(card, lambda i: replace(i, sold_out_at=_NOW))

    assert count_lines(sold_out) - count_lines(card) == len(_items(card))
