from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from math import isfinite

import pytest

from byceps.services.menu_card import (
    menu_card_layout_service as layout_service,
)
from byceps.services.menu_card.font_metrics import measure, SPARTAN_WIDTHS
from byceps.services.menu_card.menu_card_layout_service import (
    build_landscape,
    build_poster,
    LayoutProblemKind,
    PAPER_HEIGHT,
    PORTRAIT_SCREEN_HEIGHT,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
    TEMPLATES,
)
from byceps.services.menu_card.models import (
    MenuCode,
    MenuSectionIcon,
    MenuSectionKind,
)
from byceps.services.party.models import PartyID


def _card(key):
    return create_card_from_template(
        key, PartyID('party'), key, datetime(2026, 1, 1)
    )


def _with_rows(card, count, **changes):
    """Return the menu with one list section of equal rows."""
    section = card.sections[0]
    item = replace(section.items[0], **changes)
    items = tuple(replace(item, id=n) for n in range(count))
    return replace(card, sections=(replace(section, items=items),))


def _hide_last_rows(card, count):
    section = card.sections[0]
    keep = len(section.items) - count
    items = tuple(
        replace(item, hidden=n >= keep) for n, item in enumerate(section.items)
    )
    return replace(card, sections=(replace(section, items=items),))


def _problems(layout, kind):
    return [p for p in layout.problems if p.kind == kind]


# fmt: off
@pytest.mark.parametrize(
    ('key', 'row_scale', 'title_size', 'preset', 'ribbon', 'body', 'codes_top'),
    [
        ('catering',  1,     352, 'wide',        (567, 406, 1338, 80), (835, 2435), 3372),
        ('cocktails', 0.776, 242, 'wide_legend', (567, 296, 1338, 82), (930, 2546), 3372),
        ('pizza',     1,     372, 'compact',     (747, 300,  969, 90), (405, 2315), 3308),
    ],
)
# fmt: on
def test_templates_get_the_approved_poster_values(
    key, row_scale, title_size, preset, ribbon, body, codes_top
):
    layout = build_poster(_card(key))

    assert layout.problems == ()
    assert layout.preset == preset
    assert layout.row_scale == row_scale
    assert abs(layout.title_size - title_size) <= 4
    assert (
        layout.ribbon_left,
        layout.ribbon_top,
        layout.ribbon_width,
        layout.ribbon_text_size,
    ) == ribbon
    assert (layout.body_top, layout.body_height) == body
    assert layout.codes_top == codes_top


@pytest.mark.parametrize('key', list(TEMPLATES))
def test_a_portrait_screen_gives_the_added_height_to_the_rows(key):
    card = _card(key)
    paper = build_poster(card)
    screen = build_poster(card, page_height=PORTRAIT_SCREEN_HEIGHT)

    added_height = PORTRAIT_SCREEN_HEIGHT - PAPER_HEIGHT
    assert paper.page_height == PAPER_HEIGHT
    assert screen.page_height == PORTRAIT_SCREEN_HEIGHT
    assert screen.problems == ()
    assert screen.body_top == paper.body_top
    assert screen.body_height == paper.body_height + added_height
    assert screen.codes_top == paper.codes_top + added_height
    assert screen.extras_top == paper.extras_top + added_height
    assert screen.row_scale >= paper.row_scale


def test_rows_with_badges_are_larger_on_a_portrait_screen():
    card = _card('cocktails')

    screen = build_poster(card, page_height=PORTRAIT_SCREEN_HEIGHT)

    assert screen.row_scale > build_poster(card).row_scale


def test_pizza_extras_stay_at_their_approved_place():
    assert build_poster(_card('pizza')).extras_top == 2980


# fmt: off
@pytest.mark.parametrize(
    ('key', 'columns'),
    [
        ('catering',  [[('Drinks', 6, True)], [('Snacks', 5, True)]]),
        ('cocktails', [[('Cocktails', 10, True)], [('Shots', 2, True), ('Softdrinks', 1, True)]]),
        ('pizza',     [[('Pizza', 5, True)], [('Pizza', 4, False)]]),
    ],
)
# fmt: on
def test_templates_fit_the_landscape_screen(key, columns):
    layout = build_landscape(_card(key))

    assert layout.problems == ()
    assert 0.4 <= layout.unit <= 0.455
    assert [
        [
            (p.section.title, len(p.section.items), p.shows_heading)
            for p in column
        ]
        for column in layout.columns
    ] == columns


@pytest.mark.parametrize('build', [build_poster, build_landscape])
def test_too_many_rows_are_reported_with_their_number(build):
    card = _with_rows(_card('catering'), 60)

    [problem] = build(card).problems

    assert problem.kind == LayoutProblemKind.too_many_rows
    amount = problem.amount
    assert 0 < amount < 60
    assert build(_hide_last_rows(card, amount)).problems == ()
    assert _problems(
        build(_hide_last_rows(card, amount - 1)),
        LayoutProblemKind.too_many_rows,
    )


def test_a_longer_menu_shrinks_in_steps():
    scales = [
        build_poster(_with_rows(_card('pizza'), n)).row_scale
        for n in (9, 20, 22)
    ]

    assert scales[0] == 1
    assert 1 > scales[1] > scales[2] >= 0.62
    assert round((1 - scales[1]) / 0.02, 6).is_integer()


@pytest.mark.parametrize('build', [build_poster, build_landscape])
def test_long_description_is_reported_with_the_characters_to_cut(build):
    description = 'Tomatensauce, ' * 20
    card = _with_rows(_card('pizza'), 1, description=description)

    [problem] = build(card).problems

    assert problem.kind == LayoutProblemKind.line_too_long
    assert problem.text == description
    shortened = _with_rows(
        _card('pizza'), 1, description=description[: -problem.amount]
    )
    assert build(shortened).problems == ()
    one_more = _with_rows(
        _card('pizza'), 1, description=description[: 1 - problem.amount]
    )
    assert build(one_more).problems


@pytest.mark.parametrize('build', [build_poster, build_landscape])
def test_long_name_is_reported(build):
    name = 'M' * 60
    card = _with_rows(_card('catering'), 1, name=name)

    [problem] = build(card).problems

    assert problem.kind == LayoutProblemKind.line_too_long
    assert problem.text == name
    assert problem.amount >= 1


@pytest.mark.parametrize('build', [build_poster, build_landscape])
def test_hidden_items_do_not_count(build):
    card = _card('catering')
    long_card = _with_rows(card, 60, description='x' * 300)
    hidden_items = tuple(
        replace(i, hidden=True) for i in long_card.sections[0].items
    )
    hidden_section = replace(long_card.sections[0], hidden=True)

    for section in (
        replace(long_card.sections[0], items=hidden_items),
        hidden_section,
    ):
        changed = replace(card, sections=(*card.sections, section))
        assert build(changed) == build(card)


# fmt: off
@pytest.mark.parametrize(
    ('title', 'count'),
    [
        ('W' * 40, 1),
        ('', 0),
        ('', 1),
        ('Pizza', 60),
    ],
)
# fmt: on
def test_edge_cases_give_finite_values(title, count):
    card = replace(_with_rows(_card('cocktails'), count), title=title)

    for layout in build_poster(card), build_landscape(card):
        numbers = [
            v for v in vars(layout).values() if isinstance(v, (int, float))
        ]
        assert all(isfinite(v) for v in numbers)
        kinds = {p.kind for p in layout.problems}
        assert (LayoutProblemKind.title_too_long in kinds) == (len(title) == 40)
        assert all(p.amount >= 1 for p in layout.problems)


@pytest.mark.parametrize('build', [build_poster, build_landscape])
def test_empty_and_fully_hidden_menus_have_no_problems(build):
    card = _card('pizza')
    hidden = tuple(replace(s, hidden=True) for s in card.sections)

    for sections in (), hidden:
        assert build(replace(card, sections=sections)).problems == ()


def test_long_ribbon_shrinks_and_then_is_reported():
    card = _card('catering')

    shrunk = build_poster(replace(card, ribbon_text='M' * 22))
    too_long = build_poster(replace(card, ribbon_text='M' * 40))

    assert 56 <= shrunk.ribbon_text_size < 80
    assert shrunk.problems == ()
    [problem] = too_long.problems
    assert problem.kind == LayoutProblemKind.ribbon_too_long
    assert too_long.ribbon_text_size == 56


@pytest.mark.parametrize(
    ('key', 'with_extras'),
    [('catering', True), ('cocktails', True), ('pizza', False)],
)
def test_body_ends_above_extras_and_codes(key, with_extras):
    card = _card(key)
    sections = tuple(
        s for s in card.sections if s.kind != MenuSectionKind.extras
    )
    if with_extras:
        sections += (_card('pizza').sections[1],)

    layout = build_poster(replace(card, sections=sections))

    bottom = layout.body_top + layout.body_height
    if with_extras:
        assert bottom < layout.extras_top < layout.codes_top
    else:
        assert 2720 < bottom < layout.codes_top


def test_a_short_menu_starts_at_the_full_unit():
    assert build_landscape(_with_rows(_card('catering'), 1)).unit == 0.44
    assert build_landscape(_with_rows(_card('cocktails'), 1)).unit == 0.455


def test_extras_that_fill_the_page_are_reported():
    card = _card('pizza')
    extras = card.sections[1]
    item = replace(extras.items[0], description='French oder Curry ' * 5)
    extras = replace(extras, items=(item,) * 60)

    layout = build_poster(replace(card, sections=(extras,)))

    rows, line = layout.problems  # equal lines are reported once
    assert rows.kind == LayoutProblemKind.too_many_rows
    assert line.kind == LayoutProblemKind.line_too_long
    assert 0 < rows.amount < 60


def test_long_codes_get_more_legend_rows():
    card = _card('catering')
    text = 'Kann Spuren von Nüssen enthalten'
    codes = tuple(MenuCode(code=n, text=text) for n in range(1, 31))

    layout = build_poster(replace(card, codes=codes))

    # Two of these columns fit next to the title, three do not.
    assert layout.codes_rows == 15
    assert layout.body_top + layout.body_height < layout.codes_top
    assert build_poster(card).codes_rows == 3


NOTICE = (
    'Allergene können auf Wunsch eingesehen werden!'
    ' Bitte an der Theke beim Team melden'
)[:80]
# Three words that need a line each on the landscape screen.
WIDE_WORDS = ' '.join(['W' * 26] * 3)


def _change_section(card, **changes):
    first = replace(card.sections[0], **changes)
    return replace(card, sections=(first,) + card.sections[1:])


def _change_items(card, index, **changes):
    section = card.sections[index]
    items = tuple(replace(item, **changes) for item in section.items)
    sections = list(card.sections)
    sections[index] = replace(section, items=items)
    return replace(card, sections=tuple(sections))


def _with_extras(card, count, **changes):
    """Return the menu with a number of extras of equal rows."""
    extras = _card('pizza').sections[1]
    item = replace(extras.items[0], **changes)
    items = tuple(replace(item, id=n) for n in range(count))
    return replace(
        card, sections=(card.sections[0], replace(extras, items=items))
    )


@pytest.mark.parametrize('key', ['catering', 'pizza'])
def test_an_icon_takes_room_from_the_heading(key):
    card = _change_section(_card(key), title='M' * 30, deposit_note='')

    def amount(icon):
        layout = build_poster(_change_section(card, icon=icon))
        [problem] = _problems(layout, LayoutProblemKind.heading_too_long)
        return problem.amount

    # The heading keeps a left margin, so the title moves to the right.
    assert amount(MenuSectionIcon.softdrink) > amount(None)


@pytest.mark.parametrize('build', [build_poster, build_landscape])
@pytest.mark.parametrize('field', ['title', 'deposit_note'])
def test_long_heading_is_reported_with_the_characters_to_cut(build, field):
    text = 'W' * (30 if field == 'title' else 60)
    card = _change_section(_card('catering'), **{field: text})

    [problem] = build(card).problems

    assert problem.kind == LayoutProblemKind.heading_too_long
    assert problem.text == card.sections[0].title
    shortened = _change_section(card, **{field: text[: -problem.amount]})
    assert build(shortened).problems == ()


# fmt: off
@pytest.mark.parametrize(
    ('build', 'notice'),
    [
        (build_poster,    'W' * 80),    # one word too wide
        (build_landscape, 'W' * 80),
        (build_landscape, WIDE_WORDS),  # three lines
    ],
)
# fmt: on
def test_long_notice_is_reported_with_the_characters_to_cut(build, notice):
    card = _card('catering')

    [problem] = build(replace(card, notice=notice)).problems

    assert problem.kind == LayoutProblemKind.notice_too_long
    assert problem.text == notice
    shortened = replace(card, notice=notice[: -problem.amount])
    assert build(shortened).problems == ()


# fmt: off
@pytest.mark.parametrize(
    ('key', 'compact', 'fits'),
    [
        ('catering',  False, True),   # full width
        ('cocktails', False, False),  # beside the legend, four lines
        ('cocktails', True,  True),   # full width below the legend
        ('pizza',     True,  True),   # beside the first heading
    ],
)
# fmt: on
def test_notice_gets_the_room_of_its_place(key, compact, fits):
    card = replace(_card(key), compact_header=compact, notice=NOTICE)

    layout = build_poster(card)

    assert (not _problems(layout, LayoutProblemKind.notice_too_long)) == fits


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'body_top'),
    [
        ({},                                                       495),
        ({'title': 'Pizza aus dem Steinofen'},                     611),
        ({'deposit_note': 'zuzüglich 0,50 EUR Pfand je Karton'},   611),
        ({'size_note': 'WWWWWWWWWW 24 cm'},                        611),
    ],
)
# fmt: on
def test_compact_notice_moves_the_body_below_a_wide_heading(changes, body_top):
    card = _change_section(_card('pizza'), **changes)

    assert build_poster(card).body_top == 405
    assert build_poster(replace(card, notice=NOTICE)).body_top == body_top


def test_sold_out_extras_get_the_room_of_their_label():
    card = _with_extras(_card('pizza'), 10, name='Frisches Knoblauchöl')
    sold_out = _change_items(card, 1, sold_out_at=datetime(2026, 1, 1))

    assert build_poster(sold_out).extras_top < build_poster(card).extras_top
    assert layout_service._screen_extras_height(
        sold_out.sections[1:]
    ) > layout_service._screen_extras_height(card.sections[1:])


# fmt: off
@pytest.mark.parametrize(
    'changes',
    [
        {'codes': (3, 4)},
        {'has_deposit': True},
    ],
)
@pytest.mark.parametrize(
    'width',
    [layout_service._poster_extra_width, layout_service._screen_extra_width],
)
# fmt: on
def test_codes_and_deposit_marks_widen_an_extra(width, changes):
    item = _card('pizza').sections[1].items[0]

    assert width(replace(item, **changes)) > width(item)


def test_deposit_marks_get_room_on_a_compact_menu():
    pizza = _card('pizza')
    marked = _change_items(pizza, 0, has_deposit=True)
    hidden = _change_items(marked, 0, has_deposit=True, hidden=True)

    assert build_poster(pizza).price_right == 66
    assert build_poster(hidden).price_right == 66
    assert build_poster(marked).price_right == 100
    assert build_poster(_card('catering')).price_right == 90


@pytest.mark.parametrize('build', [build_poster, build_landscape])
@pytest.mark.parametrize('description', ['', 'Frisch'])
def test_wide_remark_is_blamed_itself(build, description):
    remark = 'W' * 60
    card = _with_rows(
        _card('catering'), 1, description=description, remark=remark
    )

    [problem] = build(card).problems

    assert problem.kind == LayoutProblemKind.remark_too_long
    assert problem.text == remark
    shortened = _with_rows(
        _card('catering'),
        1,
        description=description,
        remark=remark[: -problem.amount],
    )
    assert build(shortened).problems == ()


# The description fits alone, but not beside the remark.
@pytest.mark.parametrize(
    ('build', 'repeats'), [(build_poster, 6), (build_landscape, 5)]
)
def test_long_description_beside_a_short_remark_is_blamed(build, repeats):
    description = 'Tomatensauce, ' * repeats
    card = _with_rows(_card('catering'), 1, description=description)
    beside = _with_rows(
        _card('catering'), 1, description=description, remark='normal'
    )

    [problem] = build(beside).problems

    assert build(card).problems == ()
    assert problem.kind == LayoutProblemKind.line_too_long
    assert problem.text == description


def test_the_screen_reserves_each_line_of_the_notice():
    card = _card('catering')

    def unit(rows, notice):
        menu = replace(_with_rows(card, rows), notice=notice)
        return build_landscape(menu).unit

    assert any(unit(n, NOTICE) < unit(n, 'Nur bar') for n in range(12, 31))


def test_compact_legend_stays_below_the_ribbon():
    layout = build_poster(replace(_card('cocktails'), compact_header=True))

    ribbon_bottom = layout.ribbon_top + layout.ribbon_width * 291 / 1338
    first_line_top = layout.legend_top + 58 + (104 - 35) / 2
    assert first_line_top > ribbon_bottom


def test_rows_with_only_a_name_are_as_high_as_their_price():
    plain = {'description': '', 'codes': (), 'remark': ''}

    # 28 rows with a price of 117u each do not fit in full size.
    poster = build_poster(_with_rows(_card('catering'), 28, **plain))
    screen = build_landscape(_with_rows(_card('catering'), 30, **plain))

    assert 28 * 117 * poster.row_scale <= poster.body_height
    assert screen.unit < 0.42


def test_owls_of_extras_take_room():
    plain = _with_extras(_card('pizza'), 10, name='Frisches Knoblauchöl')
    marked = _with_extras(
        _card('pizza'),
        10,
        name='Frisches Knoblauchöl',
        is_virgin=True,
        is_vegan=True,
    )

    assert build_poster(marked).extras_top < build_poster(plain).extras_top
    assert layout_service._screen_extras_height(
        marked.sections[1:]
    ) > layout_service._screen_extras_height(plain.sections[1:])


@pytest.mark.parametrize('compact', [False, True])
def test_owls_on_extras_bring_the_legend_only_if_wished(compact):
    plain = replace(_card('pizza'), compact_header=compact)
    marked = _with_extras(plain, 3, is_vegan=True)
    wished = replace(marked, legend_for_extras=True)

    for build in build_poster, build_landscape:
        assert not build(marked).shows_legend
        assert not build(replace(plain, legend_for_extras=True)).shows_legend
        assert build(wished).shows_legend
        assert not build(wished).shows_badges

    poster = build_poster(wished)
    assert poster.body_top >= build_poster(marked).body_top + 200
    assert poster.legend_top + 264 <= poster.body_top


def test_a_remark_that_reaches_the_name_line_gets_smaller():
    catering = build_poster(_card('catering'))
    pizza = build_poster(replace(_card('pizza'), compact_header=False))

    assert (catering.preset, catering.remark_size) == ('wide', 76)
    assert (pizza.preset, pizza.remark_size) == ('wide', 47)


def _spaghetti(**changes):
    """Return nine rows with a name that reaches far towards the remark."""
    values = {
        'name': 'Spaghetti Bolognese vegan',
        'description': 'Tomate, Käse',
        'price': Decimal('9.50'),
        'remark': 'auch vegan',
        'codes': (),
        'has_deposit': False,
    }
    return _with_rows(_card('catering'), 9, **values | changes)


def _room_beside_name(card, layout, scale):
    """Return the room between name and remark, as menu_card.css sets them."""
    item = card.sections[0].items[0]

    def width(text, size, tracking):
        return measure(text, SPARTAN_WIDTHS, tracking) * size / 1000

    price = layout.price_width or width('9,50 EUR', 117 * scale, -12)
    badges = layout.badge_width + 18 if layout.badge_width else 0
    cell = 2480 - layout.list_left - layout.price_right - price - 18 - badges
    remark = width(item.remark, layout.remark_size * scale, -18)
    if 'vegan' in item.remark:
        remark += 22 + 114 * scale  # the owl
    name = width(item.name, 94 * scale, -28)
    return cell - layout.remark_right - remark - name


# fmt: off
@pytest.mark.parametrize(
    ('is_vegan', 'page_height', 'remark'),
    [
        (True,  PORTRAIT_SCREEN_HEIGHT, 'auch vegan'),
        (False, PAPER_HEIGHT,           'auch vegan'),
        (False, PAPER_HEIGHT,           'mit Salat und Brot'),
    ],
)
# fmt: on
def test_rows_shrink_until_the_name_ends_left_of_the_remark(
    is_vegan, page_height, remark
):
    card = _spaghetti(is_vegan=is_vegan, remark=remark)

    layout = build_poster(card, page_height=page_height)

    assert layout.problems == ()
    assert _room_beside_name(card, layout, layout.row_scale) >= 20
    # No smaller than needed.
    assert _room_beside_name(card, layout, layout.row_scale + 0.02) < 20


def test_a_long_name_that_still_covers_the_remark_is_reported():
    name = 'M' * 26

    layout = build_poster(_spaghetti(name=name, is_vegan=True))

    [problem] = layout.problems  # equal rows are reported once
    assert layout.row_scale == 0.62
    assert problem.kind == LayoutProblemKind.line_too_long
    assert problem.text == name
    shortened = _spaghetti(name=name[: -problem.amount], is_vegan=True)
    assert build_poster(shortened).problems == ()


def test_a_remark_wider_than_the_name_is_reported_instead():
    name, remark = 'M' * 16, 'W' * 29

    layout = build_poster(
        _spaghetti(name=name, remark=remark, description='', is_vegan=True)
    )

    [problem] = layout.problems
    assert problem.kind == LayoutProblemKind.remark_too_long
    assert problem.text == remark
    shortened = _spaghetti(
        name=name,
        remark=remark[: -problem.amount],
        description='',
        is_vegan=True,
    )
    assert build_poster(shortened).problems == ()


def test_rows_on_the_landscape_screen_keep_a_gap():
    card = _with_rows(
        _card('catering'), 30, description='', codes=(), remark=''
    )
    section = replace(card.sections[0], icon=None, deposit_note='')

    layout = build_landscape(replace(card, sections=(section,), codes=()))

    # Per column: a heading of 78px and 14u, 15 rows of 117u and their gaps
    # of 24u, in 856px. Without the gaps the unit would be 0.43.
    assert layout.unit == 0.36
