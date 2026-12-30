"""
tests.unit.services.menu_card.test_page_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime
from functools import partial
from math import ceil

import pytest

from byceps.services.menu_card.menu_card_layout_service import (
    _next_size,
    build_landscape,
    build_poster,
    landscape_fill,
    LayoutProblemKind,
    PORTRAIT_SCREEN_HEIGHT,
    poster_fill,
    READABLE_ROW_SCALE,
    READABLE_UNIT_BADGES,
)
from byceps.services.menu_card.menu_card_page_service import (
    build_landscape_pages,
    build_portrait_pages,
    build_poster_pages,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
    TEMPLATES,
)
from byceps.services.menu_card.models import MenuSectionKind
from byceps.services.party.models import PartyID


BUILDERS = [build_poster_pages, build_portrait_pages, build_landscape_pages]
FILLS = {
    build_poster_pages: poster_fill,
    build_portrait_pages: partial(
        poster_fill, page_height=PORTRAIT_SCREEN_HEIGHT
    ),
    build_landscape_pages: landscape_fill,
}


def _card(key):
    return create_card_from_template(
        key, PartyID('party'), key, datetime(2026, 1, 1)
    )


def _equal_rows(section, count, prefix):
    item = section.items[0]
    return tuple(replace(item, id=f'{prefix}-{n}') for n in range(count))


def _sections(*counts, key='catering'):
    """Return a menu with sections of this many equal rows."""
    card = _card(key)
    first = card.sections[0]
    sections = tuple(
        replace(
            first,
            id=f'section-{index}',
            title=f'Teil {index}',
            deposit_note='',
            items=_equal_rows(first, count, index),
        )
        for index, count in enumerate(counts)
    )
    return replace(card, sections=sections)


def _long(key, count):
    """Return a menu of one section with this many equal rows."""
    card = _card(key)
    section = card.sections[0]
    section = replace(section, items=_equal_rows(section, count, 0))
    return replace(card, sections=(section,))


def _with_extras(card, count, **changes):
    extras = _card('pizza').sections[1]
    item = replace(extras.items[0], **changes)
    items = tuple(replace(item, id=f'extra-{n}') for n in range(count))
    return replace(
        card, sections=(*card.sections, replace(extras, items=items))
    )


def _counts(pages):
    """Return how many entries of which section each page holds."""
    return [
        [(section.title, len(section.items)) for section in page.card.sections]
        for page in pages
    ]


def _entry_ids(pages):
    return [
        item.id
        for page in pages
        for section in page.card.sections
        if section.kind == MenuSectionKind.list
        for item in section.items
    ]


def _size(layout):
    return getattr(layout, 'unit', layout.row_scale)


@pytest.mark.parametrize(
    ('build_pages', 'build'),
    [
        (build_poster_pages, build_poster),
        (
            build_portrait_pages,
            partial(build_poster, page_height=PORTRAIT_SCREEN_HEIGHT),
        ),
        (build_landscape_pages, build_landscape),
    ],
)
@pytest.mark.parametrize('key', list(TEMPLATES))
def test_each_template_stays_on_one_page(key, build_pages, build):
    card = _card(key)

    [page] = build_pages(card)

    assert (page.number, page.count) == (1, 1)
    assert page.card == card
    assert page.layout == build(card)


@pytest.mark.parametrize('build_pages', BUILDERS)
@pytest.mark.parametrize('key', list(TEMPLATES))
@pytest.mark.parametrize('count', [30, 40, 60])
def test_long_menu_gets_as_few_readable_pages_as_possible(
    count, key, build_pages
):
    card = _long(key, count)
    fill = FILLS[build_pages]

    pages = build_pages(card)

    def fits(rows):
        return fill(_long(key, rows), menu=card).tightest <= 1

    capacity = max(rows for rows in range(1, count + 1) if fits(rows))
    assert len(pages) == ceil(count / capacity) > 1
    assert [page.number for page in pages] == list(range(1, len(pages) + 1))
    assert {page.count for page in pages} == {len(pages)}
    assert _entry_ids(pages) == [item.id for item in card.sections[0].items]
    for page in pages:
        assert fill(page.card, menu=card).tightest <= 1
        assert page.layout.problems == ()
        assert page.card.sections[0].title == card.sections[0].title
    sizes = [len(page.card.sections[0].items) for page in pages]
    assert max(sizes) == ceil(count / len(pages))


def test_poster_pages_do_not_step_below_the_readable_size():
    pages = build_poster_pages(_long('catering', 36))

    assert len(pages) == 2
    # The steps of one page would go from 0.76 to 0.74.
    assert pages[0].layout.row_scale == READABLE_ROW_SCALE


def test_screen_pages_do_not_step_below_the_readable_size():
    # The steps of one page would go from 0.425 to 0.415.
    assert _next_size(0.425, 0.01, 0.32, READABLE_UNIT_BADGES) == 0.42

    for count in range(24, 50, 5):
        pages = build_landscape_pages(_long('cocktails', count))

        assert len(pages) > 1
        assert pages[0].layout.unit >= READABLE_UNIT_BADGES


def test_a_portrait_screen_holds_more_entries_than_paper():
    card = _long('catering', 24)

    assert len(build_poster_pages(card)) == 2
    assert len(build_portrait_pages(card)) == 1


def test_cuts_between_sections_come_first():
    pages = build_poster_pages(_sections(8, 8, 8, 8, 8))

    assert _counts(pages) == [
        [('Teil 0', 8), ('Teil 1', 8)],
        [('Teil 2', 8), ('Teil 3', 8)],
        [('Teil 4', 8)],
    ]


def test_a_section_is_not_cut_for_more_even_pages():
    pages = build_poster_pages(_sections(1, 2, 18))

    assert _counts(pages) == [
        [('Teil 0', 1), ('Teil 1', 2)],
        [('Teil 2', 18)],
    ]


@pytest.mark.parametrize(
    ('build_pages', 'counts'),
    [
        (build_poster_pages, (10, 10, 3)),
        (build_portrait_pages, (14, 14, 3)),
        (build_landscape_pages, (10, 10, 3)),
    ],
)
def test_the_most_even_pages_of_whole_sections_win(build_pages, counts):
    pages = build_pages(_sections(*counts))

    first, second, third = counts
    assert _counts(pages) == [
        [('Teil 0', first)],
        [('Teil 1', second), ('Teil 2', third)],
    ]


def test_no_single_entry_of_a_longer_section_is_left_alone():
    pages = build_poster_pages(_sections(9, 4, 20))

    assert _counts(pages) == [
        [('Teil 0', 9), ('Teil 1', 4), ('Teil 2', 2)],
        [('Teil 2', 18)],
    ]


def test_no_page_is_left_almost_empty():
    pages = build_poster_pages(_sections(14, 20, 1))

    assert _counts(pages) == [
        [('Teil 0', 14)],
        [('Teil 1', 14)],
        [('Teil 1', 6), ('Teil 2', 1)],
    ]


def test_a_section_is_cut_no_more_than_needed():
    pages = build_poster_pages(_sections(1, 20, 17))

    assert _counts(pages) == [
        [('Teil 0', 1), ('Teil 1', 9)],
        [('Teil 1', 11)],
        [('Teil 2', 17)],
    ]


def test_extras_are_on_the_last_page_only_and_take_room_there():
    without = build_poster_pages(_long('pizza', 40))
    pages = build_poster_pages(_with_extras(_long('pizza', 40), 20))

    kinds = [[section.kind for section in page.card.sections] for page in pages]
    assert kinds[:-1] == [[MenuSectionKind.list]] * (len(pages) - 1)
    assert kinds[-1] == [MenuSectionKind.list, MenuSectionKind.extras]
    last_entries = len(pages[-1].card.sections[0].items)
    assert last_entries < len(without[-1].card.sections[0].items)
    for page in pages:
        assert page.layout.problems == ()


@pytest.mark.parametrize('build_pages', BUILDERS)
def test_hidden_entries_and_sections_do_not_count(build_pages):
    card = _card('catering')
    long_card = _long('catering', 40)
    [section] = long_card.sections
    hidden_items = tuple(replace(item, hidden=True) for item in section.items)
    changed = replace(
        card,
        sections=(
            *card.sections,
            replace(section, items=hidden_items),
            replace(section, hidden=True),
        ),
    )

    assert build_pages(changed) == build_pages(card)

    half_hidden = tuple(
        replace(item, hidden=n % 2 == 1)
        for n, item in enumerate(_long('catering', 60).sections[0].items)
    )
    shown = [item.id for item in half_hidden if not item.hidden]
    card = replace(long_card, sections=(replace(section, items=half_hidden),))
    pages = build_pages(card)
    assert len(pages) > 1
    assert _entry_ids(pages) == shown


@pytest.mark.parametrize('build_pages', BUILDERS)
def test_one_long_line_adds_no_page(build_pages):
    def with_long_line(card):
        section = card.sections[0]
        first = replace(section.items[0], description='Tomatensauce, ' * 20)
        items = (first, *section.items[1:])
        return replace(
            card,
            sections=(replace(section, items=items), *card.sections[1:]),
        )

    short = _card('catering')
    long_card = _long('catering', 40)

    [page] = build_pages(with_long_line(short))
    assert page.layout.problems

    pages = build_pages(with_long_line(long_card))
    assert len(pages) == len(build_pages(long_card))
    # The other pages take the size of the page with the long line.
    assert len({_size(page.layout) for page in pages}) == 1
    assert _size(pages[1].layout) < _size(build_pages(long_card)[1].layout)


def test_all_pages_look_alike():
    # Only the last page has entries with badges and deposit marks.
    drinks = _long('catering', 30).sections[0]
    drinks = replace(
        drinks,
        items=tuple(replace(i, has_deposit=False) for i in drinks.items),
    )
    cocktails = _card('cocktails').sections[0]
    cocktails = replace(
        cocktails,
        items=(replace(cocktails.items[0], has_deposit=True),)
        + cocktails.items[1:],
    )
    for compact in False, True:
        card = replace(
            _card('catering'),
            compact_header=compact,
            sections=(drinks, cocktails),
        )

        poster = [page.layout for page in build_poster_pages(card)]
        screen = [page.layout for page in build_landscape_pages(card)]

        assert len(poster) > 1
        assert len(screen) > 1
        for attribute in (
            'preset',
            'row_scale',
            'badge_width',
            'price_width',
            'price_right',
            'shows_badges',
            'shows_legend',
        ):
            assert len({getattr(p, attribute) for p in poster}) == 1, attribute
        assert poster[0].shows_badges
        for attribute in 'unit', 'row_scale', 'price_right', 'column_weights':
            assert len({getattr(s, attribute) for s in screen}) == 1, attribute
        assert screen[0].shows_badges


def test_the_rows_of_numbered_pages_end_above_the_page_number():
    card = replace(_long('cocktails', 40), codes=())

    pages = build_poster_pages(card)

    assert len(pages) > 1
    for page in pages:
        layout = page.layout
        assert layout.preset == 'wide_legend'
        assert layout.body_top + layout.body_height <= 3420
    [page] = build_poster_pages(_long('cocktails', 5))
    assert page.layout.body_top + page.layout.body_height == 3476


def test_the_screen_title_leaves_room_for_the_page_number():
    title = 'Catering und Kantine'

    [one] = build_landscape_pages(replace(_long('catering', 5), title=title))
    many = build_landscape_pages(replace(_long('catering', 40), title=title))

    assert many[0].layout.title_size < one.layout.title_size


@pytest.mark.parametrize('build_pages', BUILDERS)
def test_menus_without_list_entries_have_one_page(build_pages):
    card = _card('pizza')

    for sections in (), (card.sections[1],):
        [page] = build_pages(replace(card, sections=sections))

        assert page.count == 1
        assert page.card.sections == sections


def test_extras_too_high_for_one_entry_are_reported():
    card = _with_extras(
        _long('pizza', 9), 51, name='Sehr lange Zutat mit vielen Worten ' * 2
    )

    pages = build_poster_pages(card)

    *others, last = pages
    assert len(last.card.sections[0].items) == 1
    for page in others:
        assert page.layout.problems == ()
    assert LayoutProblemKind.too_many_rows in {
        problem.kind for problem in last.layout.problems
    }
