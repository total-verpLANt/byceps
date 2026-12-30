from dataclasses import replace
from datetime import datetime
from xml.etree import ElementTree as ET

import pytest

from byceps.services.menu_card.menu_card_page_service import (
    build_poster_pages,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
)
from byceps.services.menu_card.models import MenuCardTheme
from byceps.services.menu_card.svg_frame import draw_frame
from byceps.services.menu_card.svg_primitives import SvgLabels
from byceps.services.party.models import PartyID


_NOW = datetime(2026, 1, 1)
_SVG = '{http://www.w3.org/2000/svg}'

_LABELS = SvgLabels(
    sold_out='Sold out',
    legend='Legend:',
    virgin='Also alcohol-free as',
    vegan='Completely vegan',
    vegan_drink='This drink is completely vegan',
    codes='Additives:',
)

_LONG_NOTICE = ' '.join(['Allergens can be looked at on request'] * 4)


def _card(key, **changes):
    card = create_card_from_template(key, PartyID('party'), key, _NOW)
    return replace(card, **changes)


def _draw(page):
    frame = draw_frame(page, _LABELS)
    return ET.fromstring(  # noqa: S314
        f'<svg xmlns="http://www.w3.org/2000/svg">{frame}</svg>'
    )


def _with_vegan_extra(card):
    """Return the food menu with a vegan owl in its extras."""
    *sections, extras = card.sections
    first, *others = extras.items
    items = (replace(first, is_vegan=True), *others)
    return replace(
        card,
        legend_for_extras=True,
        sections=(*sections, replace(extras, items=items)),
    )


def _page(card):
    return build_poster_pages(card)[0]


def _texts(root):
    return [''.join(e.itertext()) for e in root.iter(f'{_SVG}text')]


def test_page_number_only_with_several_pages():
    page = _page(_card('pizza'))

    assert '1/1' not in _texts(_draw(page))
    assert '2/3' in _texts(_draw(replace(page, number=2, count=3)))


@pytest.mark.parametrize(
    ('card', 'expected', 'absent'),
    [
        (
            _card('cocktails'),
            'THIS DRINK IS COMPLETELY VEGAN',
            'COMPLETELY VEGAN',
        ),
        (
            _with_vegan_extra(_card('pizza')),
            'COMPLETELY VEGAN',
            'THIS DRINK IS COMPLETELY VEGAN',
        ),
    ],
)
def test_legend_text_for_drinks_and_for_food(card, expected, absent):
    texts = _texts(_draw(_page(card)))

    assert expected in texts
    assert absent not in texts
    assert 'VIRGIN' in texts


# fmt: off
@pytest.mark.parametrize(
    ('key', 'preset', 'x', 'anchor', 'first_y'),
    [
        ('cocktails', 'wide_legend', '1531',  None,     827.3),
        ('catering',  'wide',        '1226',  'middle', 862.3),
        ('pizza',     'compact',     '1240',  'middle', 542.3),
    ],
)
# fmt: on
def test_notice_lines(key, preset, x, anchor, first_y):
    page = _page(_card(key, notice=_LONG_NOTICE))
    assert page.layout.preset == preset

    lines = [
        e
        for e in _draw(page).iter(f'{_SVG}text')
        if 'REQUEST' in (e.text or '') or 'ALLERGENS' in (e.text or '')
    ]

    assert len(lines) > 1
    assert ' '.join(e.text for e in lines) == _LONG_NOTICE.upper()
    assert {(e.get('x'), e.get('text-anchor')) for e in lines} == {(x, anchor)}
    ys = [float(e.get('y')) for e in lines]
    assert ys[0] == pytest.approx(first_y, abs=1)
    assert ys[1] - ys[0] == pytest.approx(37.8, abs=0.01)


def test_frame_escapes_user_text_and_places_ribbon_text_on_arc():
    card = _card(
        'pizza',
        title='<a> & "b"',
        ribbon_text='x </textPath> & y',
        notice='<script>',
    )

    root = _draw(_page(card))

    assert '<A> & "B"' in _texts(root)
    assert '<SCRIPT>' in _texts(root)
    arc_text = root.find(f'.//{_SVG}textPath')
    assert arc_text.text == 'X </TEXTPATH> & Y'
    assert root.find(f".//{_SVG}path[@id='mc-arc']") is not None
    assert not list(root.iter(f'{_SVG}script'))


def test_each_code_is_explained():
    card = _card('pizza')

    texts = _texts(_draw(_page(card)))

    assert card.codes
    for code in card.codes:
        number = texts.index(f'= {code.text}'.upper()) - 1
        assert texts[number] == str(code.code)


@pytest.mark.parametrize('theme', list(MenuCardTheme))
def test_background_has_the_colour_of_the_menu(theme):
    root = _draw(_page(_card('pizza', theme=theme)))

    names = [use.get('href') for use in root.iter(f'{_SVG}use')]
    assert names[0] == f'#background-{theme.value}-small'
