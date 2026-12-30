"""
byceps.services.menu_card.svg_frame
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The parts of the poster around its body: background, owls, title, ribbon,
legend, notice, codes and page number.
"""

from typing import cast

from .menu_card_layout_service import PosterLayout
from .menu_card_page_service import MenuPage
from .models import MenuCard
from .poster_geometry import place_codes, wrap_words
from .svg_primitives import (
    baseline,
    BRUSH,
    line,
    picture,
    picture_size,
    SPARTAN,
    SPARTAN_BLACK,
    SvgLabels,
    text,
    text_width,
)


_PAGE_WIDTH = 2480
_CENTRE = _PAGE_WIDTH / 2
_FOOT_LEFT = 102
_FOOT_RIGHT = _PAGE_WIDTH - 130
_DARK = '#030303'
_BLUE = '#2cc8f5'

_RIBBON_SIZE = (1338, 291)
_RIBBON_SHAPE = (
    'M8 51C150 100 330 105 520 82S880 20 1336 77L1290 160L1333 260'
    'C1000 195 800 235 600 258S180 290 3 230L50 139Z'
)
_RIBBON_ARC = 'M40 186C300 212 500 205 680 188S1080 158 1300 170'
_RIBBON_ARC_ID = 'mc-arc'

_LEGEND_LEFT = 384
_LEGEND_SPACING = 0.175
_LEGEND_HEADING_SIZE = 54
_LEGEND_SIZE = 35
_LEGEND_OWL_LEFT = _LEGEND_LEFT + 78
_LEGEND_OWL_WIDTH = 92
_LEGEND_OWL_HEIGHT = 104
_LEGEND_TEXT_LEFT = _LEGEND_OWL_LEFT + _LEGEND_OWL_WIDTH + 26

_NOTICE_SIZE = 35
_NOTICE_LINE_HEIGHT = 1.08

_CODES_HEADING_SIZE = 41
_CODES_SIZE = 32
_CODES_LINE_HEIGHT = 1.24


def draw_frame(page: MenuPage, labels: SvgLabels) -> str:
    """Return the parts of the poster around its body."""
    card = page.card
    layout = cast(PosterLayout, page.layout)

    parts = [
        _background(card, layout),
        _owls(layout),
        _title(card, layout),
        _ribbon(card, layout),
        _legend(layout, labels),
        _notice(card, layout),
        _codes(card, layout, labels),
    ]
    if page.count > 1:
        parts.append(_page_number(page, layout))
    return ''.join(parts)


def _background(card: MenuCard, layout: PosterLayout) -> str:
    height = layout.page_height
    return (
        f'<rect width="{_PAGE_WIDTH}" height="{height}" fill="{_DARK}"/>'
    ) + picture(
        f'background-{card.theme.value}-small', 0, 0, _PAGE_WIDTH, height
    )


def _owls(layout: PosterLayout) -> str:
    pixel_width, pixel_height = picture_size('owl_sunglasses')
    width = layout.owl_width
    height = width * pixel_height / pixel_width
    x = layout.owl_left
    y = layout.owl_top
    turn = f'rotate(42 {x + width / 2:.2f} {y + height / 2:.2f})'
    owl = (
        f'<g transform="{turn}">'
        f'{picture("owl_sunglasses", x, y, width, height)}</g>'
    )
    return (
        f'{owl}<g transform="translate({_PAGE_WIDTH} 0) scale(-1 1)">{owl}</g>'
    )


def _title(card: MenuCard, layout: PosterLayout) -> str:
    size = layout.title_size
    return text(
        card.title,
        _CENTRE,
        baseline(layout.title_top, size, 1, BRUSH),
        font=BRUSH,
        size=size,
        anchor='middle',
    )


def _ribbon(card: MenuCard, layout: PosterLayout) -> str:
    if not card.ribbon_text:
        return ''

    view_width, view_height = _RIBBON_SIZE
    width = layout.ribbon_width
    height = width * view_height / view_width

    element = text(
        card.ribbon_text,
        0,
        0,
        font=SPARTAN_BLACK,
        size=layout.ribbon_text_size,
        fill='#0a0a0a',
        anchor='middle',
    )
    # The path alone places the text, so it must not have `x` and `y`.
    opening, _, rest = element.replace(' x="0" y="0"', '').partition('>')
    content = rest.removesuffix('</text>')

    return (
        f'<svg x="{layout.ribbon_left}" y="{layout.ribbon_top}"'
        f' width="{width}" height="{height:.2f}"'
        f' viewBox="0 0 {view_width} {view_height}" overflow="visible">'
        f'<path d="{_RIBBON_SHAPE}" fill="#ff9d0a"/>'
        f'<path id="{_RIBBON_ARC_ID}" d="{_RIBBON_ARC}" fill="none"/>'
        f'{opening} stroke="#0a0a0a" stroke-width="1.6">'
        f'<textPath href="#{_RIBBON_ARC_ID}" startOffset="50%">{content}'
        '</textPath></text></svg>'
    )


def _legend(layout: PosterLayout, labels: SvgLabels) -> str:
    if not layout.shows_legend:
        return ''

    top = layout.legend_top
    heading_width = text_width(
        labels.legend, SPARTAN_BLACK, _LEGEND_HEADING_SIZE, _LEGEND_SPACING
    )
    virgin_top = top + 58
    vegan_top = top + 160
    virgin_width = text_width(
        f'{labels.virgin} ', SPARTAN_BLACK, _LEGEND_SIZE, _LEGEND_SPACING
    )
    vegan = labels.vegan_drink if layout.shows_badges else labels.vegan

    return ''.join(
        [
            _legend_text(
                labels.legend,
                _LEGEND_LEFT,
                top + 36.2,
                size=_LEGEND_HEADING_SIZE,
            ),
            line(_LEGEND_LEFT, top + 46.4, heading_width, 3, fill='#fff'),
            _legend_owl('owl_virgin', virgin_top),
            _legend_text(
                labels.virgin, _LEGEND_TEXT_LEFT, _legend_baseline(virgin_top)
            ),
            _legend_text(
                'Virgin',
                _LEGEND_TEXT_LEFT + virgin_width,
                _legend_baseline(virgin_top),
                fill=_BLUE,
            ),
            _legend_owl('owl_vegan', vegan_top),
            _legend_text(vegan, _LEGEND_TEXT_LEFT, _legend_baseline(vegan_top)),
        ]
    )


def _legend_owl(name: str, top: float) -> str:
    return picture(
        name, _LEGEND_OWL_LEFT, top, _LEGEND_OWL_WIDTH, _LEGEND_OWL_HEIGHT
    )


def _legend_baseline(top: float) -> float:
    """Return the baseline of a text beside an owl of the legend."""
    middle = top + _LEGEND_OWL_HEIGHT / 2
    return baseline(middle - _LEGEND_SIZE / 2, _LEGEND_SIZE, 1, SPARTAN_BLACK)


def _legend_text(
    content: str,
    x: float,
    y: float,
    *,
    size: float = _LEGEND_SIZE,
    fill: str = '#fff',
) -> str:
    return text(
        content,
        x,
        y,
        font=SPARTAN_BLACK,
        size=size,
        spacing=_LEGEND_SPACING,
        fill=fill,
    )


def _notice(card: MenuCard, layout: PosterLayout) -> str:
    if not card.notice:
        return ''

    top: float = layout.notice_top
    anchor = 'middle'
    if layout.preset == 'wide_legend':
        x, room, anchor = 1531.0, 540, 'start'
    elif layout.preset == 'compact' and not layout.shows_legend:
        top = 515
        x, room = _CENTRE, _PAGE_WIDTH - 2 * 690
    else:
        x = (_FOOT_LEFT + _FOOT_RIGHT) / 2
        room = _FOOT_RIGHT - _FOOT_LEFT

    lines = wrap_words(card.notice, room, _NOTICE_SIZE, SPARTAN_BLACK)
    return ''.join(
        text(
            content,
            x,
            baseline(
                top + number * _NOTICE_SIZE * _NOTICE_LINE_HEIGHT,
                _NOTICE_SIZE,
                _NOTICE_LINE_HEIGHT,
                SPARTAN_BLACK,
            ),
            font=SPARTAN_BLACK,
            size=_NOTICE_SIZE,
            anchor=anchor,
        )
        for number, content in enumerate(lines)
    )


def _codes(card: MenuCard, layout: PosterLayout, labels: SvgLabels) -> str:
    if not card.codes:
        return ''

    top = layout.codes_top
    heading_y = baseline(top, _CODES_HEADING_SIZE, 1, SPARTAN)
    heading_width = text_width(labels.codes, SPARTAN, _CODES_HEADING_SIZE)
    parts = [
        text(
            labels.codes,
            _FOOT_LEFT,
            heading_y,
            font=SPARTAN,
            size=_CODES_HEADING_SIZE,
        ),
        line(_FOOT_LEFT, heading_y + 5, heading_width, 2, fill='#fff'),
    ]

    for placed in place_codes(card, layout, labels.codes):
        y = baseline(
            top + placed.row * _CODES_SIZE * _CODES_LINE_HEIGHT,
            _CODES_SIZE,
            _CODES_LINE_HEIGHT,
            SPARTAN,
        )
        parts.append(
            text(
                str(placed.code.code),
                placed.number_right,
                y,
                font=SPARTAN,
                size=_CODES_SIZE,
                anchor='end',
            )
        )
        parts.append(
            text(
                f'= {placed.code.text}',
                placed.text_x,
                y,
                font=SPARTAN,
                size=_CODES_SIZE,
            )
        )

    return ''.join(parts)


def _page_number(page: MenuPage, layout: PosterLayout) -> str:
    size = 44
    return text(
        f'{page.number}/{page.count}',
        _FOOT_LEFT,
        baseline(layout.page_height - 24 - size, size, 1, SPARTAN),
        font=SPARTAN,
        size=size,
        opacity=0.6,
    )
