"""
byceps.services.menu_card.svg_body
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The sections, rows and extras of a menu image. All sizes are in ``u``,
1/2480 of the poster width.
"""

from typing import cast

from .menu_card_domain_service import format_price
from .menu_card_layout_service import (
    codes_text,
    ICON_SIZES,
    ICON_WIDTHS,
    PosterLayout,
)
from .menu_card_page_service import MenuPage
from .models import MenuItem
from .poster_geometry import (
    ExtraPartKind,
    place_extras,
    place_sections,
    PlacedExtra,
    PlacedRow,
    PlacedSection,
)
from .svg_primitives import (
    baseline,
    Font,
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
_WHITE = '#fff'
_ORANGE = '#ff9d0a'
_SOLD_OUT_OPACITY = 0.42
_COLUMN_GAP = 18
_BADGE_CELL_WIDTH = 86
_BADGE_GAP = 5
_BADGE_HEIGHT = 109
_MARK_GAP = 6
_REMARK_OWL_GAP = 22

_EXTRAS_FONTS: dict[ExtraPartKind, tuple[Font, float, float, str, float]] = {
    # kind: font, size, spacing, fill, opacity
    ExtraPartKind.heading: (SPARTAN_BLACK, 78, -1.062, _WHITE, 0.45),
    ExtraPartKind.name: (SPARTAN, 59, -1.062, _WHITE, 1),
    ExtraPartKind.codes: (SPARTAN, 34, -1.062, _WHITE, 1),
    ExtraPartKind.price: (SPARTAN, 48, -1.062, _ORANGE, 1),
    ExtraPartKind.deposit_mark: (SPARTAN, 0.85 * 48, -2.04, _ORANGE, 1),
    ExtraPartKind.description: (SPARTAN, 34, -1.062, _WHITE, 1),
}


def draw_body(page: MenuPage, labels: SvgLabels) -> str:
    """Return the elements of the sections, rows and extras of a page."""
    layout = cast(PosterLayout, page.layout)
    elements = []

    for placed in place_sections(page.card, layout):
        elements.append(_heading(placed, layout))
        elements.extend(
            _row(row, layout, labels.sold_out) for row in placed.rows
        )

    elements.extend(
        _extra(part)
        for part in place_extras(page.card, layout, labels.sold_out)
    )

    return ''.join(elements)


def _heading(placed: PlacedSection, layout: PosterLayout) -> str:
    section = placed.section
    bottom = placed.top + placed.heading_height
    icon_width = ICON_WIDTHS[section.icon] if section.icon else 0
    icon_height = ICON_SIZES[section.icon] if section.icon else 0
    x = max(40, layout.text_left - 10 - (icon_width + 10 if icon_width else 0))
    elements = []

    if section.icon:
        image = picture(
            f'icon_{section.icon.value}',
            x,
            bottom - icon_height,
            icon_width,
            icon_height,
        )
        elements.append(_faded(image, 0.95))
        x += icon_width + 10

    title = f'- {section.title} -'
    title_width = text_width(title, SPARTAN_BLACK, 98, -3.43)
    title_height = 98 * 0.86 + 2 + 3  # line, padding and underline
    elements.append(
        text(
            title,
            x,
            baseline(bottom - title_height, 98, 0.86, SPARTAN_BLACK),
            font=SPARTAN_BLACK,
            size=98,
            spacing=-3.43,
            opacity=0.45,
        )
    )
    elements.append(
        line(x, bottom - 3, title_width, 3, fill=_WHITE, opacity=0.45)
    )

    if section.has_deposit:
        mark_top = bottom - max(icon_height, title_height)
        elements.append(
            text(
                '**',
                x + title_width + 10,
                baseline(mark_top, 98, 0.8, SPARTAN_BLACK),
                font=SPARTAN_BLACK,
                size=98,
                spacing=-4.9,
                fill=_ORANGE,
            )
        )

    if section.deposit_note:
        elements.append(
            _deposit_note(
                section.deposit_note,
                _PAGE_WIDTH - layout.heading_right,
                bottom,
            )
        )

    if section.size_note:
        top = bottom + layout.heading_bottom - 20
        elements.append(
            text(
                section.size_note,
                layout.text_left + 87,
                baseline(top, 72, 1, SPARTAN),
                font=SPARTAN,
                size=72,
                spacing=-1.44,
            )
        )

    return ''.join(elements)


def _deposit_note(note: str, right: float, bottom: float) -> str:
    lines = note.split(' / ')
    line_height = 54 * 1.16
    elements = []
    for number, content in enumerate(lines):
        top = bottom - (len(lines) - number) * line_height
        y = baseline(top, 54, 1.16, SPARTAN)
        width = text_width(content, SPARTAN, 54, -0.81)
        elements.append(
            text(
                content,
                right,
                y,
                font=SPARTAN,
                size=54,
                spacing=-0.81,
                fill=_ORANGE,
                anchor='end',
            )
        )
        elements.append(line(right - width, y + 7, width, 3, fill=_ORANGE))
    return ''.join(elements)


def _row(row: PlacedRow, layout: PosterLayout, sold_out_label: str) -> str:
    item = row.item
    scale = layout.row_scale
    middle = row.top + row.height / 2

    price_right = _PAGE_WIDTH - layout.price_right
    if row.sold_out:
        price = sold_out_label
        price_size = 62 * scale
        price_spacing = -0.03 * price_size
    else:
        price = f'{format_price(item.price)} EUR'
        price_size = 117 * scale
        price_spacing = -0.012 * price_size
    price_width = layout.price_width or text_width(
        price, SPARTAN, price_size, price_spacing
    )

    badge_room = layout.badge_width + _COLUMN_GAP if layout.badge_width else 0
    left = layout.list_left + badge_room
    right = price_right - price_width - _COLUMN_GAP

    name_size = 94 * scale
    name_height = name_size * 0.92
    has_line = bool(item.description or item.codes)
    line_height = 56 * scale * 1.06 if has_line else 16 * scale
    top = middle - (name_height + line_height) / 2
    bottom = top + name_height + line_height

    faded = []
    if layout.shows_badges:
        faded.append(_badges(item, layout.list_left, middle))
    faded.append(_name(item, left, top, scale, row.sold_out))
    faded.append(
        _description(item, left, right, top + name_height, line_height, scale)
    )

    elements = [''.join(faded)]
    if row.sold_out:
        elements = [_faded(elements[0], _SOLD_OUT_OPACITY)]

    if item.remark:
        elements.append(
            _remark(item.remark, right - layout.remark_right, bottom, layout)
        )

    price_top = middle - price_size / 2
    elements.append(
        text(
            price,
            price_right,
            baseline(price_top, price_size, 1, SPARTAN),
            font=SPARTAN,
            size=price_size,
            spacing=price_spacing,
            fill=_ORANGE if row.sold_out else _WHITE,
            anchor='end',
        )
    )
    if item.has_deposit and not row.sold_out:
        mark_size = 0.85 * price_size
        elements.append(
            text(
                '**',
                price_right + _MARK_GAP,
                baseline(price_top - 0.06 * mark_size, mark_size, 1, SPARTAN),
                font=SPARTAN,
                size=mark_size,
                spacing=-0.05 * mark_size,
                fill=_ORANGE,
            )
        )

    return ''.join(elements)


def _badges(item: MenuItem, left: float, middle: float) -> str:
    elements = []
    for number, (name, shown) in enumerate(
        (('owl_virgin', item.is_virgin), ('owl_vegan', item.is_vegan))
    ):
        if not shown:
            continue
        width = _owl_width(name, _BADGE_HEIGHT)
        cell = left + number * (_BADGE_CELL_WIDTH + _BADGE_GAP)
        elements.append(
            picture(
                name,
                cell + (_BADGE_CELL_WIDTH - width) / 2,
                middle - _BADGE_HEIGHT / 2,
                width,
                _BADGE_HEIGHT,
            )
        )
    return ''.join(elements)


def _name(
    item: MenuItem, x: float, top: float, scale: float, sold_out: bool
) -> str:
    size = 94 * scale
    spacing = -2.632 * scale
    y = baseline(top, size, 0.92, SPARTAN)
    width = text_width(item.name, SPARTAN, size, spacing)
    elements = [text(item.name, x, y, font=SPARTAN, size=size, spacing=spacing)]
    if sold_out:
        elements.append(_strike(x, y, width, size))
    if item.description and item.codes:
        elements.append(
            text(
                codes_text(item),
                x + width + 20,
                y - 0.55 * 38,
                font=SPARTAN,
                size=38,
            )
        )
    return ''.join(elements)


def _description(
    item: MenuItem,
    x: float,
    right: float,
    top: float,
    height: float,
    scale: float,
) -> str:
    size = 56 * scale
    spacing = -1.96 * scale
    content = item.description or codes_text(item)
    elements = []
    if content:
        elements.append(
            text(
                content,
                x,
                baseline(top, size, 1.06, SPARTAN),
                font=SPARTAN,
                size=size,
                spacing=spacing,
                fill=_ORANGE,
            )
        )

    start = x + text_width(content, SPARTAN, size, spacing) + 20
    width = max(20, right - start)
    elements.append(_dots(start, width, top + height / 2, scale))

    return ''.join(elements)


def _dots(x: float, width: float, middle: float, scale: float) -> str:
    """Return the dot row, which cuts the last dot as the CSS tiles do."""
    height = 16 * scale
    step = 23 * scale
    return (
        f'<svg x="{x:.2f}" y="{middle - height / 2:.2f}"'
        f' width="{width:.2f}" height="{height:.2f}">'
        f'<line x1="{step / 2:.2f}" y1="{height / 2:.2f}"'
        f' x2="{width + step:.2f}" y2="{height / 2:.2f}"'
        f' stroke="{_WHITE}" stroke-width="{14.2 * scale:.2f}"'
        f' stroke-linecap="round" stroke-dasharray="0 {step:.2f}"'
        ' opacity="0.3"/></svg>'
    )


def _remark(
    remark: str, right: float, text_bottom: float, layout: PosterLayout
) -> str:
    scale = layout.row_scale
    size = layout.remark_size * scale
    bottom = text_bottom - 30 * scale
    elements = []

    if 'vegan' in remark.lower():  # no other remark claims the owl
        height = 142 * scale
        width = _owl_width('owl_vegan', height)
        elements.append(
            picture(
                'owl_vegan',
                right - width,
                bottom + 14 * scale - height,
                width,
                height,
            )
        )
        right -= width + _REMARK_OWL_GAP

    elements.append(
        text(
            remark,
            right,
            baseline(bottom - size, size, 1, SPARTAN),
            font=SPARTAN,
            size=size,
            spacing=-0.018 * size,
            anchor='end',
        )
    )
    return ''.join(elements)


def _extra(part: PlacedExtra) -> str:
    if part.kind in (ExtraPartKind.owl_virgin, ExtraPartKind.owl_vegan):
        element = picture(part.kind.value, part.x, part.y, part.width, 72)
    else:
        font, size, spacing, fill, opacity = _EXTRAS_FONTS[part.kind]
        element = text(
            part.text,
            part.x,
            part.y,
            font=font,
            size=size,
            spacing=spacing,
            fill=fill,
            opacity=opacity,
        )
        if part.sold_out and part.kind == ExtraPartKind.name:
            element += _strike(part.x, part.y, part.width, size)

    if part.sold_out and part.kind in (
        ExtraPartKind.name,
        ExtraPartKind.owl_virgin,
        ExtraPartKind.owl_vegan,
    ):
        return _faded(element, _SOLD_OUT_OPACITY)
    return element


def _strike(x: float, y: float, width: float, size: float) -> str:
    """Return a line through a text of the Spartan font, as CSS draws it."""
    thickness = 0.09 * size
    middle = y - SPARTAN.ascent * size / 3
    return line(x, middle - thickness / 2, width, thickness, fill=_WHITE)


def _owl_width(name: str, height: float) -> float:
    width, natural_height = picture_size(name)
    return height * width / natural_height


def _faded(elements: str, opacity: float) -> str:
    return f'<g opacity="{opacity}">{elements}</g>'
