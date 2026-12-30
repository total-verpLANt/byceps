from dataclasses import replace
from datetime import datetime
from random import Random

import pytest

from byceps.services.menu_card.menu_card_layout_service import (
    build_poster,
    group_lines,
    row_height,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
    TEMPLATES,
)
from byceps.services.menu_card.models import MenuCode, MenuSectionKind
from byceps.services.menu_card.poster_geometry import (
    ExtraPartKind,
    place_codes,
    place_extras,
    place_sections,
    wrap_words,
)
from byceps.services.menu_card.svg_primitives import SPARTAN_BLACK, text_width
from byceps.services.party.models import PartyID


_NOW = datetime(2026, 1, 1)


def _card(key):
    return create_card_from_template(key, PartyID('party'), key, _NOW)


def _with_rows(card, count, **changes):
    """Return the menu with one list section of equal rows."""
    section = card.sections[0]
    item = replace(section.items[0], **changes)
    items = tuple(replace(item, id=n) for n in range(count))
    return replace(card, sections=(replace(section, items=items),))


def _rows(card):
    layout = build_poster(card)
    return layout, [
        row for section in place_sections(card, layout) for row in section.rows
    ]


def _extra_heights(card):
    layout, rows = _rows(card)
    return [
        row.height
        - row_height(
            row.item,
            layout.row_scale,
            layout.shows_badges,
            sold_out=row.sold_out,
        )
        for row in rows
    ]


@pytest.mark.parametrize('key', TEMPLATES)
def test_rows_fill_the_body(key):
    layout, rows = _rows(_card(key))

    end = rows[-1].top + rows[-1].height

    assert end == pytest.approx(layout.body_top + layout.body_height, abs=1)


@pytest.mark.parametrize('key', TEMPLATES)
def test_each_row_gets_the_same_extra_height(key):
    extra_heights = _extra_heights(_card(key))

    assert extra_heights[0] > 0
    assert extra_heights == pytest.approx(
        [extra_heights[0]] * len(extra_heights)
    )


def test_full_page_adds_no_extra_height():
    extra_heights = _extra_heights(_with_rows(_card('catering'), 60))

    assert extra_heights == pytest.approx([0] * 60)


def test_sold_out_row_without_description_is_lower():
    card = _with_rows(_card('catering'), 2, description='', codes=())
    section = card.sections[0]
    sold_out = replace(section.items[1], sold_out_at=_NOW)
    items = (section.items[0], sold_out)
    card = replace(card, sections=(replace(section, items=items),))

    _, (available, unavailable) = _rows(card)

    assert unavailable.sold_out
    assert not available.sold_out
    assert unavailable.height < available.height


def test_group_lines_counts_like_before():
    def count_before(widths, gap, line_width):
        lines = 0
        used = 0.0
        for width in widths:
            if lines and used + gap + width <= line_width:
                used += gap + width
            else:
                lines += 1
                used = width
        return lines

    random = Random(1)  # noqa: S311
    for _ in range(200):
        widths = [random.uniform(1, 700) for _ in range(random.randrange(20))]

        lines = group_lines(widths, 58, 1000)

        assert len(lines) == count_before(widths, 58, 1000)
        assert [i for line in lines for i in line] == list(range(len(widths)))


def test_codes_fill_columns_from_top_to_bottom():
    codes = tuple(MenuCode(code=n, text=f'Stoff {n}') for n in range(1, 9))
    card = replace(_card('catering'), codes=codes)
    layout = build_poster(card)
    rows = layout.codes_rows

    placed = place_codes(card, layout, 'Zusatzstoffe:')

    assert [p.code for p in placed] == list(codes)
    assert [p.row for p in placed] == [n % rows for n in range(len(codes))]
    columns = [placed[n : n + rows] for n in range(0, len(codes), rows)]
    assert all(len({p.text_x for p in column}) == 1 for column in columns)
    lefts = [column[0].text_x for column in columns]
    assert lefts == sorted(set(lefts))
    assert all(p.number_right < p.text_x for p in placed)


def test_extras_stand_in_centred_lines():
    card = _card('pizza')
    section = next(s for s in card.sections if s.kind == MenuSectionKind.extras)
    first = replace(section.items[0], sold_out_at=_NOW, has_deposit=True)
    items = (first, *section.items[1:])
    card = replace(card, sections=(replace(section, items=items),))
    layout = build_poster(card)

    placed = place_extras(card, layout, 'Ausverkauft')

    assert placed[0].kind == ExtraPartKind.heading
    prices = [p for p in placed if p.kind == ExtraPartKind.price]
    assert prices[0].text == 'Ausverkauft'
    assert prices[0].sold_out
    assert not prices[1].sold_out
    assert ExtraPartKind.deposit_mark not in {p.kind for p in placed}

    baselines = sorted({p.y for p in placed})
    assert len(baselines) > 1
    for y in baselines:
        line = [p for p in placed if p.y == y]
        left = line[0].x
        right = line[-1].x + line[-1].width
        # The heading has a negative margin on its right side only.
        assert (left + right) / 2 == pytest.approx((102 + 2350) / 2, abs=16)


def test_wrap_words_breaks_between_words():
    text = 'Bitte gebt das Geschirr wieder an der Theke ab'

    lines = wrap_words(text, 400, 35, SPARTAN_BLACK)

    assert len(lines) > 1
    assert ' '.join(lines) == text
    assert wrap_words(text, 5000, 35, SPARTAN_BLACK) == [text]


def test_wrap_words_breaks_after_a_hyphen_between_letters():
    room = text_width('Getränke-', SPARTAN_BLACK, 35) + 1

    assert wrap_words('Getränke-Theke', room, 35, SPARTAN_BLACK) == [
        'Getränke-',
        'Theke',
    ]
    assert wrap_words('Getränke-Theke', 5000, 35, SPARTAN_BLACK) == [
        'Getränke-Theke'
    ]
    assert wrap_words('A-1 - B', 1, 35, SPARTAN_BLACK) == ['A-1', '-', 'B']
