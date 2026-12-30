"""
byceps.services.menu_card.poster_geometry
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The positions on the poster that the browser gets from the CSS. All
sizes are in ``u``, 1/2480 of the poster width.
"""

from dataclasses import dataclass
from enum import Enum
import re

from .menu_card_domain_service import format_price
from .menu_card_layout_service import (
    codes_text,
    group_lines,
    ICON_SIZES,
    PosterLayout,
    row_height,
    visible_sections,
)
from .models import (
    MenuCard,
    MenuCode,
    MenuItem,
    MenuSection,
    MenuSectionKind,
)
from .svg_primitives import (
    baseline,
    Font,
    SPARTAN,
    SPARTAN_BLACK,
    text_width,
)


_PAGE_WIDTH = 2480
_HYPHEN_BREAK = re.compile(r'(?<=[^\W\d_]-)(?=[^\W\d_])')
_FOOT_LEFT = 102  # of the codes and the extras
_FOOT_RIGHT = _PAGE_WIDTH - 130

_HEADING_TITLE_HEIGHT = 98 * 0.86 + 2 + 3  # line, padding and underline
_DEPOSIT_LINE_HEIGHT = 54 * 1.16
_SIZE_NOTE_HEIGHT = -20 + 72 + 18

_CODES_HEADING_SIZE = 41
_CODES_HEADING_GAP = 26
_CODES_SIZE = 32
_CODES_NUMBER_WIDTH = 34
_CODES_NUMBER_GAP = 8
_CODES_COLUMN_GAP = 30

_EXTRAS_GAP = 58
_EXTRAS_LINE_GAP = 36
_EXTRAS_SPACING = -0.018 * 59  # CSS hands down the length, not the factor
_EXTRAS_HEADING_SIZE = 78
_EXTRAS_HEADING_MARGIN = -30
_EXTRAS_NAME_SIZE = 59
_EXTRAS_SMALL_SIZE = 34
_EXTRAS_PRICE_SIZE = 48
_EXTRAS_MARK_SIZE = 0.85 * _EXTRAS_PRICE_SIZE
_EXTRAS_MARK_SPACING = -0.05 * _EXTRAS_MARK_SIZE
# The raise of a `sup` in the browser.
_EXTRAS_MARK_RAISE = _EXTRAS_PRICE_SIZE / 3 + 1
_EXTRAS_PART_GAP = 16
_EXTRAS_OWL_WIDTH = 68
_EXTRAS_OWL_HEIGHT = 72


@dataclass(frozen=True, kw_only=True)
class PlacedRow:
    item: MenuItem
    sold_out: bool
    top: float
    height: float  # with its share of the free room


@dataclass(frozen=True, kw_only=True)
class PlacedSection:
    section: MenuSection
    top: float
    heading_height: float
    rows: tuple[PlacedRow, ...]


@dataclass(frozen=True, kw_only=True)
class PlacedCode:
    code: MenuCode
    number_right: float
    text_x: float
    row: int


class ExtraPartKind(Enum):
    heading = 'heading'
    name = 'name'
    owl_virgin = 'owl_virgin'
    owl_vegan = 'owl_vegan'
    codes = 'codes'
    price = 'price'
    deposit_mark = 'deposit_mark'
    description = 'description'


@dataclass(frozen=True, kw_only=True)
class PlacedExtra:
    kind: ExtraPartKind
    text: str  # empty for an owl
    x: float
    y: float  # baseline of a text, top of an owl
    width: float
    sold_out: bool


@dataclass(frozen=True, kw_only=True)
class _Part:
    """A part of an extras entry before it has its place."""

    kind: ExtraPartKind
    text: str
    width: float
    gap: float = _EXTRAS_PART_GAP  # before the part
    ascent: float = 0
    descent: float = 0
    raise_: float = 0


def place_sections(
    card: MenuCard, layout: PosterLayout
) -> tuple[PlacedSection, ...]:
    """Place the headings and rows of the list sections."""
    sections = visible_sections(card, MenuSectionKind.list)

    def heading_box(section: MenuSection) -> float:
        note = section.deposit_note
        return max(
            ICON_SIZES[section.icon] if section.icon else 0,
            _HEADING_TITLE_HEIGHT,
            len(note.split(' / ')) * _DEPOSIT_LINE_HEIGHT if note else 0,
        )

    def above_rows(section: MenuSection) -> float:
        size_note = _SIZE_NOTE_HEIGHT if section.size_note else 0
        return heading_box(section) + layout.heading_bottom + size_note

    def natural_height(item: MenuItem) -> float:
        return row_height(
            item,
            layout.row_scale,
            layout.shows_badges,
            sold_out=item.sold_out_at is not None,
        )

    used = layout.section_gap * max(0, len(sections) - 1) + sum(
        above_rows(section) + sum(map(natural_height, section.items))
        for section in sections
    )
    count = sum(len(section.items) for section in sections)
    extra = max(0, layout.body_height - used) / count if count else 0

    placed = []
    top: float = layout.body_top
    for section in sections:
        row_top = top + above_rows(section)
        rows = []
        for item in section.items:
            height = natural_height(item) + extra
            rows.append(
                PlacedRow(
                    item=item,
                    sold_out=item.sold_out_at is not None,
                    top=row_top,
                    height=height,
                )
            )
            row_top += height
        placed.append(
            PlacedSection(
                section=section,
                top=top,
                heading_height=heading_box(section),
                rows=tuple(rows),
            )
        )
        top = row_top + layout.section_gap

    return tuple(placed)


def wrap_words(
    text: str, room: float, font_size: float, font: Font
) -> list[str]:
    """Break a text into lines as wide as the room at most."""
    lines: list[str] = []
    for word in text.split():
        # A browser also breaks after a hyphen between letters.
        for number, part in enumerate(_HYPHEN_BREAK.split(word)):
            gap = '' if number else ' '
            longer = f'{lines[-1]}{gap}{part}' if lines else part
            if lines and text_width(longer, font, font_size) <= room:
                lines[-1] = longer
            else:
                lines.append(part)
    return lines


def place_codes(
    card: MenuCard, layout: PosterLayout, heading: str
) -> list[PlacedCode]:
    """Place the legend of the codes beside its heading."""
    if not card.codes:
        return []

    left = (
        _FOOT_LEFT
        + text_width(heading, SPARTAN, _CODES_HEADING_SIZE)
        + _CODES_HEADING_GAP
    )
    widths = [
        _CODES_NUMBER_WIDTH
        + _CODES_NUMBER_GAP
        + text_width(f'= {entry.text}', SPARTAN, _CODES_SIZE)
        for entry in card.codes
    ]
    rows = layout.codes_rows
    columns = [
        max(widths[start : start + rows])
        for start in range(0, len(widths), rows)
    ]
    # The free room goes between the columns.
    gap: float = _CODES_COLUMN_GAP
    if len(columns) > 1:
        free = _FOOT_RIGHT - left - sum(columns) - gap * (len(columns) - 1)
        gap += max(0, free) / (len(columns) - 1)

    placed = []
    for index, entry in enumerate(card.codes):
        column, row = divmod(index, rows)
        x = left + sum(columns[:column]) + gap * column
        placed.append(
            PlacedCode(
                code=entry,
                number_right=x + _CODES_NUMBER_WIDTH,
                text_x=x + _CODES_NUMBER_WIDTH + _CODES_NUMBER_GAP,
                row=row,
            )
        )
    return placed


def place_extras(
    card: MenuCard, layout: PosterLayout, sold_out_label: str
) -> list[PlacedExtra]:
    """Place the parts of the extras in centred lines."""
    entries: list[tuple[list[_Part], bool]] = []
    for section in visible_sections(card, MenuSectionKind.extras):
        heading = _text_part(
            ExtraPartKind.heading,
            section.title,
            SPARTAN_BLACK,
            _EXTRAS_HEADING_SIZE,
            gap=0,
        )
        entries.append(([heading], False))
        for item in section.items:
            sold_out = item.sold_out_at is not None
            parts = _entry_parts(item, sold_out_label if sold_out else None)
            entries.append((parts, sold_out))

    widths = []
    for parts, _ in entries:
        width = sum(part.gap + part.width for part in parts)
        if parts[0].kind == ExtraPartKind.heading:
            width += _EXTRAS_HEADING_MARGIN
        widths.append(width)

    placed = []
    line_top: float = layout.extras_top
    room = _FOOT_RIGHT - _FOOT_LEFT
    for line in group_lines(widths, _EXTRAS_GAP, room):
        parts_of_line = [part for index in line for part in entries[index][0]]
        ascent = max(part.ascent for part in parts_of_line)
        descent = max(part.descent for part in parts_of_line)
        used = sum(widths[index] for index in line)
        used += _EXTRAS_GAP * (len(line) - 1)

        x = _FOOT_LEFT + (room - used) / 2
        for index in line:
            parts, sold_out = entries[index]
            above = max(part.ascent for part in parts)
            height = above + max(part.descent for part in parts)
            top = line_top + ascent - above
            part_x = x
            for part in parts:
                part_x += part.gap
                if part.kind in (
                    ExtraPartKind.owl_virgin,
                    ExtraPartKind.owl_vegan,
                ):
                    y = top + (height - _EXTRAS_OWL_HEIGHT) / 2
                else:
                    y = line_top + ascent - part.raise_
                placed.append(
                    PlacedExtra(
                        kind=part.kind,
                        text=part.text,
                        x=part_x,
                        y=y,
                        width=part.width,
                        sold_out=sold_out,
                    )
                )
                part_x += part.width
            x += widths[index] + _EXTRAS_GAP
        line_top += ascent + descent + _EXTRAS_LINE_GAP

    return placed


def _entry_parts(item: MenuItem, sold_out_label: str | None) -> list[_Part]:
    parts = [
        _text_part(
            ExtraPartKind.name, item.name, SPARTAN, _EXTRAS_NAME_SIZE, gap=0
        )
    ]

    owls = []
    if item.is_virgin:
        owls.append(ExtraPartKind.owl_virgin)
    if item.is_vegan:
        owls.append(ExtraPartKind.owl_vegan)
    # The owls stand side by side and do not make the entry higher.
    for number, kind in enumerate(owls):
        parts.append(
            _Part(
                kind=kind,
                text='',
                width=_EXTRAS_OWL_WIDTH,
                gap=0 if number else _EXTRAS_PART_GAP,
            )
        )

    if item.codes:
        parts.append(
            _text_part(
                ExtraPartKind.codes,
                codes_text(item),
                SPARTAN,
                _EXTRAS_SMALL_SIZE,
            )
        )

    price = sold_out_label or f'{format_price(item.price)} EUR'
    parts.append(
        _text_part(ExtraPartKind.price, price, SPARTAN, _EXTRAS_PRICE_SIZE)
    )
    if item.has_deposit and sold_out_label is None:
        parts.append(
            _text_part(
                ExtraPartKind.deposit_mark,
                '**',
                SPARTAN,
                _EXTRAS_MARK_SIZE,
                spacing=_EXTRAS_MARK_SPACING,
                gap=0,
                raise_=_EXTRAS_MARK_RAISE,
            )
        )

    if item.description:
        parts.append(
            _text_part(
                ExtraPartKind.description,
                item.description,
                SPARTAN,
                _EXTRAS_SMALL_SIZE,
            )
        )

    return parts


def _text_part(
    kind: ExtraPartKind,
    text: str,
    font: Font,
    size: float,
    *,
    spacing: float = _EXTRAS_SPACING,
    gap: float = _EXTRAS_PART_GAP,
    raise_: float = 0,
) -> _Part:
    """Return a part with a line height of 1."""
    ascent = baseline(0, size, 1, font)
    return _Part(
        kind=kind,
        text=text,
        width=text_width(text, font, size, spacing),
        gap=gap,
        ascent=ascent + raise_,
        descent=size - ascent - raise_,
        raise_=raise_,
    )
