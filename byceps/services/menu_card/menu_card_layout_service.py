"""
byceps.services.menu_card.menu_card_layout_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Poster sizes are in ``u``, 1/2480 of the poster width. The poster has the
format of the paper or of a portrait screen. Landscape sizes are
pixels of a 1920 x 1080 screen.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import Enum
from functools import lru_cache
from math import ceil, inf

from .font_metrics import (
    BRUSH_WIDTHS,
    measure,
    SPARTAN_BLACK_WIDTHS,
    SPARTAN_WIDTHS,
)
from .menu_card_domain_service import format_price
from .models import (
    MenuCard,
    MenuItem,
    MenuSection,
    MenuSectionIcon,
    MenuSectionKind,
)


class LayoutProblemKind(Enum):
    too_many_rows = 'too_many_rows'
    line_too_long = 'line_too_long'
    title_too_long = 'title_too_long'
    ribbon_too_long = 'ribbon_too_long'
    heading_too_long = 'heading_too_long'
    notice_too_long = 'notice_too_long'
    remark_too_long = 'remark_too_long'


@dataclass(frozen=True, kw_only=True)
class LayoutProblem:
    kind: LayoutProblemKind
    text: str
    amount: int  # rows or characters to remove


@dataclass(frozen=True, kw_only=True)
class PosterLayout:
    preset: str  # 'wide', 'wide_legend' or 'compact'
    page_height: int
    title_size: int
    title_top: int
    ribbon_left: int
    ribbon_top: int
    ribbon_width: int
    ribbon_text_size: int  # in units of the ribbon's viewBox
    owl_left: int  # the right owl mirrors it
    owl_top: int
    owl_width: int
    body_top: int
    body_height: int
    section_gap: int
    row_scale: float
    text_left: int  # section headings
    list_left: int  # item lists
    price_right: int
    badge_width: int  # badge column, 0 without badges
    price_width: int  # price column, 0 for automatic width
    heading_right: int
    heading_bottom: int
    remark_size: int
    remark_right: int
    shows_badges: bool
    shows_legend: bool
    legend_top: int
    notice_top: int
    extras_top: int
    codes_top: int
    codes_rows: int
    problems: tuple[LayoutProblem, ...]


@dataclass(frozen=True, kw_only=True)
class LandscapeSection:
    section: MenuSection  # holds only the items of this part
    shows_heading: bool  # if not, leave the room of the heading empty


@dataclass(frozen=True, kw_only=True)
class LandscapeLayout:
    unit: float  # pixels per ``u``
    row_scale: float
    title_size: int
    ribbon_text_size: int
    columns: tuple[tuple[LandscapeSection, ...], ...]
    column_weights: tuple[float, float]
    extras: tuple[MenuSection, ...]
    shows_badges: bool
    shows_legend: bool
    price_right: int
    remark_size: int
    problems: tuple[LayoutProblem, ...]


@dataclass(frozen=True, kw_only=True)
class PageFill:
    """Shares of the room that rows of the smallest readable size take."""

    tightest: float  # of the fullest column; over 1 is not readable
    overall: float  # of the whole page, to compare pages


@dataclass(frozen=True, kw_only=True)
class _Preset:
    name: str
    title_size: int
    title_width: int
    title_top: int
    ribbon_left: int
    ribbon_top: int
    ribbon_width: int
    ribbon_text_size: int
    owl_left: int
    owl_top: int
    owl_width: int
    body_top: int
    body_bottom: int
    section_gap: int
    row_scale: float
    text_left: int
    list_left: int
    price_right: int
    price_width: int
    heading_right: int
    heading_bottom: int
    remark_size: int
    remark_right: int
    codes_top: int


@dataclass(frozen=True, kw_only=True)
class _PosterFrame:
    """The room of a poster page, whatever the size of the text."""

    preset: _Preset
    added_height: int  # compared to the paper
    sections: list[MenuSection]  # of kind list, on this page
    extras: list[MenuSection]
    shared: list[MenuSection]  # list sections of the whole menu
    shows_badges: bool
    shows_legend: bool
    numbered: bool  # one page of several
    has_codes: bool
    notice_room: int
    notice_lines: int
    legend_top: int
    notice_top: int
    body_top: int
    codes_rows: int
    codes_top: int

    def body_box(self, extras: list[MenuSection]) -> tuple[int, int]:
        """Return the bottom of the body and the top of the extras."""
        page_bottom = _PAGE_BOTTOM + self.added_height
        body_bottom = self.preset.body_bottom + self.added_height
        lowest_extras_top = _EXTRAS_TOP + self.added_height

        floor = self.codes_top - _FOOT_GAP if self.has_codes else page_bottom
        if extras:
            extras_top = floor - _poster_extras_height(extras)
            if self.preset is _COMPACT:
                extras_top = min(lowest_extras_top, extras_top)
            bottom = min(body_bottom, extras_top - _BODY_GAP)
            return bottom, extras_top

        if self.preset is _COMPACT:
            bottom = (
                self.codes_top - _CODES_GAP if self.has_codes else page_bottom
            )
        elif self.has_codes:
            bottom = min(body_bottom, self.codes_top - _CODES_GAP)
        else:
            bottom = body_bottom
            if self.numbered:
                # The page number stands below.
                bottom = min(bottom, page_bottom)
        return bottom, lowest_extras_top

    def height(self, sections: list[MenuSection], scale: float) -> float:
        return _poster_body_height(
            sections, self.preset, scale, self.shows_badges
        )

    def room(self, extras: list[MenuSection]) -> int:
        return self.body_box(extras)[0] - self.body_top

    def overflow(
        self,
        sections: list[MenuSection],
        extras: list[MenuSection],
        scale: float,
    ) -> float:
        needed = self.height(sections, scale)
        if not needed and not extras:
            return 0
        return max(0, needed - self.room(extras))


@dataclass(frozen=True, kw_only=True)
class _LandscapeFrame:
    """The room of a landscape screen, whatever the size of the text."""

    sections: list[MenuSection]  # of kind list, on this page
    extras: list[MenuSection]
    shared: list[MenuSection]  # list sections of the whole menu
    shows_badges: bool
    shows_legend: bool
    row_scale: float
    column_widths: list[float]
    legend_height: float
    codes_height: float

    def columns(
        self, sections: list[MenuSection], unit: float
    ) -> tuple[tuple[LandscapeSection, ...], ...]:
        return _split_columns(sections, unit, self.row_scale, self.shows_badges)

    def heights(self, sections: list[MenuSection], unit: float) -> list[float]:
        heights = [
            _screen_column_height(
                column, unit, self.row_scale, self.shows_badges
            )
            for column in self.columns(sections, unit)
        ]
        heights[1] += self.legend_height
        return heights

    def room(self, extras: list[MenuSection]) -> float:
        return (
            _SCREEN_HEIGHT
            - _SCREEN_TOP_HEIGHT
            - self.codes_height
            - _screen_extras_height(extras)
        )

    def overflows(
        self,
        sections: list[MenuSection],
        extras: list[MenuSection],
        unit: float,
    ) -> list[float]:
        """Return how much each column is too high."""
        room = self.room(extras)
        return [max(0, h - room) for h in self.heights(sections, unit)]


_WIDE = _Preset(
    name='wide',
    title_size=352,
    title_width=2140,
    title_top=50,
    ribbon_left=567,
    ribbon_top=406,
    ribbon_width=1338,
    ribbon_text_size=80,
    owl_left=-215,
    owl_top=285,
    owl_width=560,
    body_top=835,
    body_bottom=3270,
    section_gap=80,
    row_scale=1,
    text_left=110,
    list_left=110,
    price_right=90,
    price_width=0,
    heading_right=55,
    heading_bottom=4,
    remark_size=76,
    remark_right=190,
    codes_top=3372,
)

_WIDE_LEGEND = replace(
    _WIDE,
    name='wide_legend',
    title_size=242,
    title_top=92,
    ribbon_top=296,
    ribbon_text_size=82,
    body_top=930,
    body_bottom=3476,
    section_gap=26,
    row_scale=0.776,
    text_left=343,
    list_left=106,
    price_right=106,
    price_width=400,
    heading_bottom=2,
)

_COMPACT = replace(
    _WIDE,
    name='compact',
    title_size=372,
    title_width=1900,
    title_top=-6,
    ribbon_left=747,
    ribbon_top=300,
    ribbon_width=969,
    ribbon_text_size=90,
    owl_left=-167,
    owl_top=15,
    owl_width=432,
    body_top=405,
    body_bottom=2720,
    section_gap=0,
    price_right=66,
    heading_right=140,
    heading_bottom=20,
    remark_size=47,
    remark_right=150,
    codes_top=3308,
)

ICON_SIZES = {
    MenuSectionIcon.cocktail: 159,
    MenuSectionIcon.shot: 117,
    MenuSectionIcon.softdrink: 192,
}
# The widths of the icons at these heights.
ICON_WIDTHS = {
    MenuSectionIcon.cocktail: 97,
    MenuSectionIcon.shot: 108,
    MenuSectionIcon.softdrink: 170,
}

_FONTS = {
    id(widths): widths
    for widths in (BRUSH_WIDTHS, SPARTAN_BLACK_WIDTHS, SPARTAN_WIDTHS)
}

PAPER_HEIGHT = 3508  # A4 and A3
PORTRAIT_SCREEN_HEIGHT = 4409  # 9:16

_PAGE_WIDTH = 2480
_PRICE_SIZE = 117
_BADGE_WIDTH = 219
_COLUMN_GAP = 18
_MIN_TITLE_SIZE = 150
_MIN_RIBBON_TEXT_SIZE = 56
_RIBBON_TEXT_WIDTH = 1240
_MIN_ROW_SCALE = 0.62
_ROW_SCALE_STEP = 0.02
_BADGES_ROW_SCALE = 0.776
_ROW_GAP = 24  # keeps the dots of an umlaut off the row above

_LEGEND_TOP = 634
_LEGEND_HEIGHT = 280
_COMPACT_LEGEND_GAP = 30  # keeps the first line below the ribbon
_NOTICE_TOP = 800
_NOTICE_HEIGHT = 90
_EXTRAS_TOP = 2980
_EXTRAS_WIDTH = 2248
_BODY_GAP = 80
_CODES_GAP = 102
_FOOT_GAP = 60
_PAGE_BOTTOM = 3420
_CODE_ROW_HEIGHT = 40

_HEADING_SIZE = 98
_HEADING_GAP = 10  # between icon, title and mark
_HEADING_MIN_MARGIN = 40
_HEADING_CLEARANCE = 40  # between title and deposit note
_DEPOSIT_SIZE = 54
# Tracking, size and widths of the notice.
_NOTICE_STYLE = (0, 35, SPARTAN_BLACK_WIDTHS)
_NOTICE_LINE_HEIGHT = 35 * 1.08
_NOTICE_SIDE = 690  # free at both sides of the compact notice
_NOTICE_BELOW_TOP = 515
_NOTICE_GAP = 20
_COMPACT_DEPOSIT_PRICE_RIGHT = 100  # holds the `**` behind a price

_SCREEN_TITLE_SIZE = 170
_SCREEN_MIN_TITLE_SIZE = 72
_SCREEN_TITLE_WIDTH = 1125
_SCREEN_WIDTH = 1832
_SCREEN_HEIGHT = 1032
_SCREEN_TOP_HEIGHT = 176
_SCREEN_COLUMN_GAP = 56
_SCREEN_SECTION_GAP = 30
_SCREEN_DEPOSIT_SIZE = 24
_SCREEN_NOTICE_STYLE = (-10, 25, SPARTAN_WIDTHS)
_UNIT_STEP = 0.01
_MIN_UNIT = 0.32
_SCREEN_NUMBER_WIDTH = 80  # of the page number beside the ribbon

# The smallest sizes that are still easy to read. A menu that needs smaller
# rows is split into pages.
READABLE_ROW_SCALE = 0.75
READABLE_UNIT = 0.38
READABLE_UNIT_BADGES = 0.42


def _poster_frame(
    card: MenuCard, menu: MenuCard | None, page_height: int
) -> _PosterFrame:
    added_height = page_height - PAPER_HEIGHT
    sections = visible_sections(card, MenuSectionKind.list)
    shared = visible_sections(menu or card, MenuSectionKind.list)
    shows_badges = _has_badges(shared)
    shows_legend = shows_badges or _wants_extras_legend(menu or card)

    if card.compact_header:
        preset = _COMPACT
    elif shows_badges:
        preset = _WIDE_LEGEND
    else:
        preset = _WIDE

    beside_heading = preset is _COMPACT and not shows_legend
    if preset is _WIDE_LEGEND:
        notice_room, notice_lines = 540, 3
    elif beside_heading:
        notice_room, notice_lines = _PAGE_WIDTH - 2 * _NOTICE_SIDE, 2
    else:
        notice_room, notice_lines = _EXTRAS_WIDTH, 2

    body_top = preset.body_top
    legend_top = _LEGEND_TOP
    notice_top = _NOTICE_TOP
    if preset is not _WIDE_LEGEND:
        if shows_legend:
            if preset.name == 'compact':
                body_top += _COMPACT_LEGEND_GAP
            legend_top = body_top
            body_top += _LEGEND_HEIGHT
        if card.notice:
            notice_top = body_top
            body_top += _NOTICE_HEIGHT
            if beside_heading and sections and _reaches_notice(sections[0]):
                lines, _ = _wrap(card.notice, notice_room, *_NOTICE_STYLE)
                bottom = _NOTICE_BELOW_TOP + lines * _NOTICE_LINE_HEIGHT
                body_top = ceil(bottom) + _NOTICE_GAP

    codes_rows = _count_poster_code_rows(card)

    return _PosterFrame(
        preset=preset,
        added_height=added_height,
        sections=sections,
        extras=visible_sections(card, MenuSectionKind.extras),
        shared=shared,
        shows_badges=shows_badges,
        shows_legend=shows_legend,
        numbered=menu is not None,
        has_codes=bool(card.codes),
        notice_room=notice_room,
        notice_lines=notice_lines,
        legend_top=legend_top,
        notice_top=notice_top,
        body_top=body_top,
        codes_rows=codes_rows,
        codes_top=preset.codes_top
        + added_height
        - (codes_rows - 3) * _CODE_ROW_HEIGHT,
    )


def poster_fill(
    card: MenuCard,
    *,
    menu: MenuCard | None = None,
    page_height: int = PAPER_HEIGHT,
) -> PageFill:
    """Return how full a poster page is at the smallest readable size."""
    frame = _poster_frame(card, menu, page_height)
    share = _share(
        frame.height(frame.sections, READABLE_ROW_SCALE),
        frame.room(frame.extras),
    )
    return PageFill(tightest=share, overall=share)


def build_poster(
    card: MenuCard,
    *,
    menu: MenuCard | None = None,
    max_row_scale: float | None = None,
    page_height: int = PAPER_HEIGHT,
) -> PosterLayout:
    """Calculate the sizes of the poster on paper or on a portrait screen.

    Pass the whole menu as `menu` if `card` is one of several pages.
    """
    frame = _poster_frame(card, menu, page_height)
    preset = frame.preset
    sections = frame.sections
    extras = frame.extras
    shows_badges = frame.shows_badges

    full_scale = preset.row_scale
    if shows_badges:
        # A screen has the room for larger rows.
        full_scale = 1 if frame.added_height else _BADGES_ROW_SCALE
    start_scale = min(full_scale, max_row_scale or full_scale)
    badge_width = _BADGE_WIDTH if shows_badges else 0
    price_right = preset.price_right
    if preset is _COMPACT and _has_deposit(frame.shared):
        price_right = _COMPACT_DEPOSIT_PRICE_RIGHT

    def price_column_width(scale: float) -> float:
        if not preset.price_width:
            return 0
        widths = [
            _price_width(item, _PRICE_SIZE * scale)
            for section in frame.shared
            for item in section.items
        ]
        return max([preset.price_width, *widths])

    def text_room(item: MenuItem, scale: float) -> float:
        price = price_column_width(scale)
        price = price or _price_width(item, _PRICE_SIZE * scale)
        return (
            _PAGE_WIDTH
            - preset.list_left
            - price_right
            - price
            - _COLUMN_GAP
            - (badge_width + _COLUMN_GAP if badge_width else 0)
        )

    def room_beside_remark(item: MenuItem, scale: float, size: int) -> float:
        remark_width = _width(item.remark, -18, size) + 22 + 114
        return text_room(item, scale) - preset.remark_right - remark_width - 20

    # A large remark reaches up to the name line.
    remark_size = preset.remark_size
    if any(
        _name_line_width(item, full_scale, 1)
        > room_beside_remark(item, full_scale, remark_size)
        for section in frame.shared
        for item in section.items
        if item.remark
    ):
        remark_size = _COMPACT.remark_size

    def overlap_with_remark(item: MenuItem, scale: float) -> float:
        """Return how far the name reaches into the remark."""
        # The sizes on the page, so that no row shrinks without need.
        size = remark_size * scale
        remark_width = _width(item.remark, -18, size)
        if 'vegan' in item.remark.lower():  # only this remark has an owl
            remark_width += 22 + 114 * scale
        room = text_room(item, scale) - preset.remark_right - remark_width - 20
        # The raised codes may stand above the remark.
        return max(0, _width(item.name, -28, 94 * scale) - room)

    def line_problems(scale: float) -> list[LayoutProblem]:
        problems = []
        for section in sections:
            for item in section.items:
                available = text_room(item, scale)
                remark_room = inf
                overlap = 0.0
                if item.remark:
                    remark_room = room_beside_remark(item, scale, remark_size)
                    overlap = overlap_with_remark(item, scale)
                problems += _item_problems(
                    item,
                    scale,
                    1,
                    available,
                    available - 40,
                    remark_room,
                    remark_size,
                    overlap,
                )
        return problems + _poster_extras_problems(extras)

    scale = start_scale
    while True:
        problems = line_problems(scale)
        excess = frame.overflow(sections, extras, scale)
        if (not problems and not excess) or scale <= _MIN_ROW_SCALE:
            break
        scale = _next_size(
            scale,
            _ROW_SCALE_STEP,
            _MIN_ROW_SCALE,
            READABLE_ROW_SCALE if menu else None,
        )

    if excess:
        amount = _count_rows_to_hide(
            sections,
            extras,
            lambda sections, extras: frame.overflow(sections, extras, scale),
        )
        problems.insert(0, _too_many_rows(amount))

    title_size, title_problems = _fit_title(
        card.title, preset.title_size, preset.title_width, _MIN_TITLE_SIZE
    )
    ribbon_size, ribbon_problems = _fit_ribbon(
        card.ribbon_text, preset.ribbon_text_size
    )
    notice_problems = _notice_problems(
        card.notice, frame.notice_room, frame.notice_lines, _NOTICE_STYLE
    )
    heading_problems = [
        problem
        for section in sections
        for problem in _heading_problems(
            section,
            _PAGE_WIDTH
            - _heading_margin(section, preset)
            - preset.heading_right,
            1,
            _DEPOSIT_SIZE,
        )
    ]
    body_bottom, extras_top = frame.body_box(extras)
    body_top = frame.body_top

    return PosterLayout(
        preset=preset.name,
        page_height=page_height,
        title_size=title_size,
        title_top=preset.title_top,
        ribbon_left=preset.ribbon_left,
        ribbon_top=preset.ribbon_top,
        ribbon_width=preset.ribbon_width,
        ribbon_text_size=ribbon_size,
        owl_left=preset.owl_left,
        owl_top=preset.owl_top,
        owl_width=preset.owl_width,
        body_top=body_top,
        body_height=max(0, int(body_bottom - body_top)),
        section_gap=preset.section_gap,
        row_scale=scale,
        text_left=preset.text_left,
        list_left=preset.list_left,
        price_right=price_right,
        badge_width=badge_width,
        price_width=ceil(price_column_width(scale)),
        heading_right=preset.heading_right,
        heading_bottom=preset.heading_bottom,
        remark_size=remark_size,
        remark_right=preset.remark_right,
        shows_badges=shows_badges,
        shows_legend=frame.shows_legend,
        legend_top=frame.legend_top,
        notice_top=frame.notice_top,
        extras_top=max(body_top, int(extras_top)),
        codes_top=frame.codes_top,
        codes_rows=frame.codes_rows,
        problems=_unique(
            title_problems
            + ribbon_problems
            + notice_problems
            + heading_problems
            + problems
        ),
    )


def _landscape_frame(card: MenuCard, menu: MenuCard | None) -> _LandscapeFrame:
    shared = visible_sections(menu or card, MenuSectionKind.list)
    shows_badges = _has_badges(shared)
    shows_legend = shows_badges or _wants_extras_legend(menu or card)
    weights = _screen_weights(shows_badges)
    column_widths = [
        (_SCREEN_WIDTH - _SCREEN_COLUMN_GAP) * weight / sum(weights)
        for weight in weights
    ]

    legend_height = 166 if shows_legend else 0
    if card.notice:
        # The foot of the second column holds the notice.
        lines, _ = _wrap(card.notice, column_widths[1], *_SCREEN_NOTICE_STYLE)
        legend_height += 43 + (lines - 1) * 25

    return _LandscapeFrame(
        sections=visible_sections(card, MenuSectionKind.list),
        extras=visible_sections(card, MenuSectionKind.extras),
        shared=shared,
        shows_badges=shows_badges,
        shows_legend=shows_legend,
        row_scale=_BADGES_ROW_SCALE if shows_badges else 1,
        column_widths=column_widths,
        legend_height=legend_height,
        codes_height=_screen_codes_height(card),
    )


def landscape_fill(card: MenuCard, *, menu: MenuCard | None = None) -> PageFill:
    """Return how full a screen page is at the smallest readable size."""
    frame = _landscape_frame(card, menu)
    unit = READABLE_UNIT_BADGES if frame.shows_badges else READABLE_UNIT
    heights = frame.heights(frame.sections, unit)
    room = frame.room(frame.extras)
    return PageFill(
        tightest=_share(max(heights), room),
        overall=_share(sum(heights) / len(heights), room),
    )


def build_landscape(
    card: MenuCard,
    *,
    menu: MenuCard | None = None,
    max_unit: float | None = None,
) -> LandscapeLayout:
    """Calculate the sizes of the landscape screen.

    Pass the whole menu as `menu` if `card` is one of several pages.
    """
    frame = _landscape_frame(card, menu)
    sections = frame.sections
    extras = frame.extras
    shows_badges = frame.shows_badges
    row_scale = frame.row_scale
    column_widths = frame.column_widths
    price_right = 34 if _has_deposit(frame.shared) else 0
    remark_size = 52 if card.compact_header else 70

    def line_problems(unit: float) -> list[LayoutProblem]:
        columns = frame.columns(sections, unit)
        problems = []
        for column, column_width in zip(columns, column_widths, strict=True):
            for part in column:
                if part.shows_heading:
                    problems += _heading_problems(
                        part.section, column_width, unit, _SCREEN_DEPOSIT_SIZE
                    )
                for item in part.section.items:
                    price = max(
                        _price_width(item, _PRICE_SIZE * row_scale * unit),
                        # A sold-out item shows this label instead.
                        _width('Ausverkauft', -30, 62 * row_scale * unit),
                    )
                    available = (
                        column_width - price_right - price - 18 * unit
                    ) - (218 * unit if shows_badges else 0)
                    description_room = available - 40 * unit
                    remark_room = inf
                    if item.remark:
                        remark_width = (
                            _width(item.remark, -18, 60 * unit) + 10 + 47 + 14
                        )
                        remark_room = (
                            description_room - 20 * unit - remark_width
                        )
                    problems += _item_problems(
                        item,
                        row_scale,
                        unit,
                        available,
                        description_room,
                        remark_room,
                        60 * unit,
                    )
        return problems

    unit = 0.455 if shows_badges else 0.44
    if max_unit is not None:
        unit = min(unit, max_unit)
    readable = READABLE_UNIT_BADGES if shows_badges else READABLE_UNIT
    while True:
        problems = line_problems(unit)
        excess = any(frame.overflows(sections, extras, unit))
        if (not problems and not excess) or unit <= _MIN_UNIT:
            break
        unit = _next_size(
            unit, _UNIT_STEP, _MIN_UNIT, readable if menu else None
        )

    if excess:
        amount = _count_screen_rows_to_hide(
            sections,
            extras,
            lambda sections, extras: frame.overflows(sections, extras, unit),
            lambda sections: frame.columns(sections, unit),
        )
        problems.insert(0, _too_many_rows(amount))

    title_size, title_problems = _fit_title(
        card.title,
        _SCREEN_TITLE_SIZE,
        _SCREEN_TITLE_WIDTH - (_SCREEN_NUMBER_WIDTH if menu else 0),
        _SCREEN_MIN_TITLE_SIZE,
    )
    ribbon_size, ribbon_problems = _fit_ribbon(card.ribbon_text, 82)
    notice_problems = _notice_problems(
        card.notice, column_widths[1], 2, _SCREEN_NOTICE_STYLE
    )

    return LandscapeLayout(
        unit=unit,
        row_scale=row_scale,
        title_size=title_size,
        ribbon_text_size=ribbon_size,
        columns=frame.columns(sections, unit),
        column_weights=_screen_weights(shows_badges),
        extras=tuple(extras),
        shows_badges=shows_badges,
        shows_legend=frame.shows_legend,
        price_right=price_right,
        remark_size=remark_size,
        problems=_unique(
            title_problems + ribbon_problems + notice_problems + problems
        ),
    )


def _screen_weights(shows_badges: bool) -> tuple[float, float]:
    return (1.1, 1.0) if shows_badges else (1.0, 1.0)


def _share(needed: float, room: float) -> float:
    """Return the share of the room that is needed; over 1 is too much."""
    if needed <= 0 and room >= 0:
        return 0
    return needed / room if room > 0 else inf


def _next_size(
    size: float, step: float, minimum: float, stop: float | None
) -> float:
    """Return the next smaller size; do not step over `stop`."""
    smaller = max(minimum, round(size - step, 3))
    if stop is not None and size > stop > smaller:
        return stop
    return smaller


def _unique(problems: list[LayoutProblem]) -> tuple[LayoutProblem, ...]:
    return tuple(dict.fromkeys(problems))


def visible_sections(
    card: MenuCard, kind: MenuSectionKind
) -> list[MenuSection]:
    sections = (
        replace(s, items=tuple(i for i in s.items if not i.hidden))
        for s in card.sections
        if s.kind == kind and not s.hidden
    )
    return [s for s in sections if s.items]


def _wants_extras_legend(card: MenuCard) -> bool:
    return card.legend_for_extras and _has_badges(
        visible_sections(card, MenuSectionKind.extras)
    )


def _has_badges(sections: list[MenuSection]) -> bool:
    return any(i.is_virgin or i.is_vegan for s in sections for i in s.items)


def _has_deposit(sections: list[MenuSection]) -> bool:
    return any(i.has_deposit for s in sections for i in s.items)


def _width(
    text: str,
    tracking: int,
    size: float,
    widths: Mapping[str, int] = SPARTAN_WIDTHS,
) -> float:
    return _units(text, id(widths), tracking) * size / 1000


# Splitting a menu into pages measures the same texts many times.
@lru_cache(maxsize=4096)
def _units(text: str, font: int, tracking: int) -> float:
    return measure(text, _FONTS[font], tracking)


def _price_width(item: MenuItem, size: float) -> float:
    return _width(f'{format_price(item.price)} EUR', -12, size)


def _count_characters_to_cut(
    text: str,
    excess: float,
    tracking: int,
    size: float,
    widths: Mapping[str, int] = SPARTAN_WIDTHS,
) -> int:
    for count in range(1, len(text)):
        if _width(text[-count:], tracking, size, widths) >= excess:
            return count
    return max(1, len(text))


def _line_too_long(text: str, amount: int) -> LayoutProblem:
    return LayoutProblem(
        kind=LayoutProblemKind.line_too_long, text=text, amount=amount
    )


def _too_many_rows(amount: int) -> LayoutProblem:
    return LayoutProblem(
        kind=LayoutProblemKind.too_many_rows, text='', amount=amount
    )


def codes_text(item: MenuItem) -> str:
    return ', '.join(f'*{code}' for code in item.codes)


def _name_line_width(item: MenuItem, scale: float, unit: float) -> float:
    width = _width(item.name, -28, 94 * scale * unit)
    if item.description and item.codes:
        width += 20 * unit + _width(codes_text(item), 0, 38 * unit)
    return width


def _item_problems(
    item: MenuItem,
    scale: float,
    unit: float,
    name_room: float,
    description_room: float,
    remark_room: float,  # of the description, beside the remark
    remark_size: float,
    overlap: float = 0,  # of the name and the remark
) -> list[LayoutProblem]:
    """Check the name line, the description line and the remark of a row."""
    problems = []
    name_size = 94 * scale * unit
    description_size = 56 * scale * unit
    codes = codes_text(item)

    # Shorten the wider one of the name and the remark.
    page_remark_size = remark_size * scale
    shortens_name = _width(item.name, -28, name_size) > _width(
        item.remark, -18, page_remark_size
    )
    remark_cut = 0
    if overlap and not shortens_name:
        remark_cut = _count_characters_to_cut(
            item.remark, overlap, -18, page_remark_size
        )

    name_excess = _name_line_width(item, scale, unit) - name_room
    if shortens_name:
        name_excess = max(name_excess, overlap)
    if name_excess > 0:
        amount = _count_characters_to_cut(
            item.name, name_excess, -28, name_size
        )
        problems.append(_line_too_long(item.name, amount))

    text = item.description or codes
    text_width = _width(text, -35, description_size)
    fits_alone = text_width <= description_room
    # Blame the remark if it is too wide by itself or the wider of the two.
    if remark_room < 0 or (
        fits_alone
        and remark_room < text_width
        and (
            not item.description
            or _width(item.remark, -18, remark_size) > text_width
        )
    ):
        excess = (text_width if fits_alone else 0) - remark_room
        amount = _count_characters_to_cut(item.remark, excess, -18, remark_size)
        remark_cut = max(remark_cut, amount)
    else:
        description_room = min(description_room, remark_room)

    if remark_cut:
        problems.append(
            LayoutProblem(
                kind=LayoutProblemKind.remark_too_long,
                text=item.remark,
                amount=remark_cut,
            )
        )

    if text and text_width > description_room:
        amount = _count_characters_to_cut(
            text, text_width - description_room, -35, description_size
        )
        problems.append(_line_too_long(item.description or item.name, amount))

    return problems


def _fit_title(
    title: str, maximum: int, max_width: int, minimum: int
) -> tuple[int, list[LayoutProblem]]:
    width = measure(title, BRUSH_WIDTHS)
    size = min(maximum, max_width * 1000 // width) if width else maximum
    if size >= minimum:
        return size, []

    excess = (width * minimum / 1000) - max_width
    amount = _count_characters_to_cut(title, excess, 0, minimum, BRUSH_WIDTHS)
    problem = LayoutProblem(
        kind=LayoutProblemKind.title_too_long, text=title, amount=amount
    )
    return minimum, [problem]


def _fit_ribbon(text: str, maximum: int) -> tuple[int, list[LayoutProblem]]:
    width = measure(text, SPARTAN_BLACK_WIDTHS)
    size = (
        min(maximum, _RIBBON_TEXT_WIDTH * 1000 // width) if width else maximum
    )
    if size >= _MIN_RIBBON_TEXT_SIZE:
        return size, []

    excess = (width * _MIN_RIBBON_TEXT_SIZE / 1000) - _RIBBON_TEXT_WIDTH
    amount = _count_characters_to_cut(
        text, excess, 0, _MIN_RIBBON_TEXT_SIZE, SPARTAN_BLACK_WIDTHS
    )
    problem = LayoutProblem(
        kind=LayoutProblemKind.ribbon_too_long, text=text, amount=amount
    )
    return _MIN_RIBBON_TEXT_SIZE, [problem]


def _heading_margin(section: MenuSection, preset: _Preset) -> int:
    """Return the left margin of a poster heading."""
    icon_space = ICON_WIDTHS[section.icon] + _HEADING_GAP if section.icon else 0
    return max(_HEADING_MIN_MARGIN, preset.text_left - 10 - icon_space)


def _heading_title_width(section: MenuSection, unit: float) -> float:
    """Return the width of the icon, the title and the mark."""
    size = _HEADING_SIZE * unit
    width = _width(f'- {section.title} -', -35, size, SPARTAN_BLACK_WIDTHS)
    if section.icon:
        width += (ICON_WIDTHS[section.icon] + _HEADING_GAP) * unit
    if section.has_deposit:
        width += _HEADING_GAP * unit
        width += _width('**', -50, size, SPARTAN_BLACK_WIDTHS)
    return width


def _widest_note_line(section: MenuSection) -> str:
    return max(
        section.deposit_note.split(' / '),
        key=lambda line: measure(line, SPARTAN_WIDTHS, -15),
    )


def _heading_problems(
    section: MenuSection, room: float, unit: float, note_size: float
) -> list[LayoutProblem]:
    """Check that title and deposit note fit side by side."""
    title_width = _heading_title_width(section, unit)
    line = _widest_note_line(section)
    note_width = _width(line, -15, note_size)
    excess = title_width - room
    if line:
        excess += _HEADING_CLEARANCE * unit + note_width
    if excess <= 0:
        return []

    if note_width > title_width:
        amount = _count_characters_to_cut(line, excess, -15, note_size)
    else:
        amount = _count_characters_to_cut(
            section.title,
            excess,
            -35,
            _HEADING_SIZE * unit,
            SPARTAN_BLACK_WIDTHS,
        )

    problem = LayoutProblem(
        kind=LayoutProblemKind.heading_too_long,
        text=section.title,
        amount=amount,
    )
    return [problem]


def _reaches_notice(section: MenuSection) -> bool:
    """Tell if a compact heading needs the room of the notice beside it."""
    left_end = _heading_margin(section, _COMPACT) + _heading_title_width(
        section, 1
    )
    if section.size_note:
        size_width = _width(section.size_note, -20, 72)
        left_end = max(left_end, _COMPACT.text_left + 87 + size_width)

    right_start = (
        _PAGE_WIDTH
        - _COMPACT.heading_right
        - _width(_widest_note_line(section), -15, _DEPOSIT_SIZE)
    )

    return (
        left_end > _NOTICE_SIDE - _NOTICE_GAP
        or right_start < _PAGE_WIDTH - _NOTICE_SIDE + _NOTICE_GAP
    )


def _wrap(
    text: str,
    room: float,
    tracking: int,
    size: float,
    widths: Mapping[str, int],
) -> tuple[int, float]:
    """Return the number of lines and the widest word of wrapped text."""
    words = [_width(w, tracking, size, widths) for w in text.split()]
    space = _width(' ', tracking, size, widths)
    return _count_lines(words, space, room), max(words, default=0)


def _notice_problems(
    notice: str,
    room: float,
    max_lines: int,
    style: tuple[int, int, Mapping[str, int]],
) -> list[LayoutProblem]:
    def fits(text: str) -> bool:
        lines, widest = _wrap(text, room, *style)
        return lines <= max_lines and widest <= room

    if fits(notice):
        return []

    amount = next(n for n in range(1, len(notice) + 1) if fits(notice[:-n]))
    problem = LayoutProblem(
        kind=LayoutProblemKind.notice_too_long, text=notice, amount=amount
    )
    return [problem]


def _note_lines(note: str) -> int:
    return len(note.split(' / ')) if note else 0


def _poster_body_height(
    sections: list[MenuSection],
    preset: _Preset,
    scale: float,
    shows_badges: bool,
) -> float:
    height: float = preset.section_gap * max(0, len(sections) - 1)

    for section in sections:
        height += heading_height(section)
        height += preset.heading_bottom
        if section.size_note:
            height += 70

        for item in section.items:
            height += row_height(item, scale, shows_badges) + _ROW_GAP * scale

    return height


def heading_height(section: MenuSection) -> float:
    """Return the room that a poster heading takes."""
    icon_height = ICON_SIZES.get(section.icon, 0) + 2 if section.icon else 0
    return max(89, icon_height, _note_lines(section.deposit_note) * 54 * 1.16)


def row_height(
    item: MenuItem,
    scale: float,
    shows_badges: bool,
    *,
    sold_out: bool = False,
) -> float:
    """Return the height of a poster row, without the gap between rows."""
    row = 94 * 0.92 * scale
    if item.description or item.codes:
        row += 56 * 1.06 * scale
    else:
        row += 16 * scale
    # The label "sold out" is smaller than a price.
    row = max(row, (62 if sold_out else _PRICE_SIZE) * scale)
    if shows_badges and (item.is_virgin or item.is_vegan):
        row = max(row, 109)
    return row


def group_lines(
    widths: list[float], gap: float, line_width: float
) -> list[list[int]]:
    """Return the indices of the items on each line of wrapped items."""
    lines: list[list[int]] = []
    used = 0.0
    for index, width in enumerate(widths):
        if lines and used + gap + width <= line_width:
            used += gap + width
            lines[-1].append(index)
        else:
            lines.append([index])
            used = width
    return lines


def _count_lines(widths: list[float], gap: float, line_width: float) -> int:
    return len(group_lines(widths, gap, line_width))


def _extra_price_width(item: MenuItem, tracking: int, size: float) -> float:
    """Return the width of the price or of the label that replaces it."""
    width = _width(f'{format_price(item.price)} EUR', tracking, size)
    if item.has_deposit:
        width += _width('**', -50, 0.85 * size)
    if item.sold_out_at:
        width = max(width, _width('Ausverkauft', tracking, size))
    return width


def _poster_extra_width(item: MenuItem) -> float:
    width = _width(item.name, -18, 59) + 16 + _extra_price_width(item, -12, 48)
    for small_text in codes_text(item), item.description:
        if small_text:
            width += 16 + _width(small_text, -18, 34)
    if owls := item.is_virgin + item.is_vegan:
        width += 16 + owls * 68
    return width


def _screen_extra_width(item: MenuItem) -> float:
    width = _width(f'{item.name} ', -20, 26)
    width += _extra_price_width(item, -20, 26)
    if item.codes:
        width += 0.25 * 26 + _width(codes_text(item), -20, 17)
    if owls := item.is_virgin + item.is_vegan:
        width += 0.25 * 26 + owls * 30
    return width


def _poster_extras_height(sections: list[MenuSection]) -> int:
    widths = []
    for section in sections:
        # The heading pulls the first entry closer.
        widths.append(_width(section.title, -18, 78, SPARTAN_BLACK_WIDTHS) - 30)
        widths += [_poster_extra_width(item) for item in section.items]

    lines = _count_lines(widths, 58, _EXTRAS_WIDTH)
    return lines * 78 + (lines - 1) * 36


def _poster_extras_problems(
    sections: list[MenuSection],
) -> list[LayoutProblem]:
    problems = []
    for section in sections:
        for item in section.items:
            excess = _poster_extra_width(item) - _EXTRAS_WIDTH
            if excess <= 0:
                continue

            text, size = (
                (item.description, 34) if item.description else (item.name, 59)
            )
            amount = _count_characters_to_cut(text, excess, -18, size)
            problems.append(_line_too_long(text, amount))
    return problems


def _without_item(
    sections: list[MenuSection], section_index: int, item_index: int
) -> list[MenuSection]:
    section = sections[section_index]
    items = section.items[:item_index] + section.items[item_index + 1 :]
    rest = [replace(section, items=items)] if items else []
    return sections[:section_index] + rest + sections[section_index + 1 :]


def _count_rows_to_hide(
    sections: list[MenuSection],
    extras: list[MenuSection],
    overflow: Callable[[list[MenuSection], list[MenuSection]], float],
) -> int:
    """Hide the row that helps most until the rest fits."""
    count = 0
    while overflow(sections, extras):
        candidates = [
            (_without_item(sections, s, i), extras, len(section.items))
            for s, section in enumerate(sections)
            for i in range(len(section.items))
        ] + [
            (sections, _without_item(extras, s, i), len(section.items))
            for s, section in enumerate(extras)
            for i in range(len(section.items))
        ]
        sections, extras, _ = min(
            reversed(candidates),
            key=lambda c: (overflow(c[0], c[1]), c[2]),
        )
        count += 1
    return count


def _heading_height(section: MenuSection, unit: float) -> float:
    icon_height = ICON_SIZES.get(section.icon, 0) if section.icon else 0
    return (
        max(
            78,
            icon_height * unit,
            89 * unit,
            _note_lines(section.deposit_note) * 24 * 1.16,
        )
        + 14 * unit
    )


def _screen_row_height(
    item: MenuItem, unit: float, scale: float, shows_badges: bool
) -> float:
    second_line = 56 * 1.06 * scale if item.description or item.codes else 0
    second_line = max(second_line, 16 * scale) * unit
    if item.remark:
        second_line = max(second_line, 60 * unit, 26)

    row = 94 * 0.92 * scale * unit + second_line
    row = max(row, _PRICE_SIZE * scale * unit)
    if shows_badges and (item.is_virgin or item.is_vegan):
        row = max(row, 109 * unit)
    return row + _ROW_GAP * scale * unit


def _screen_column_height(
    column: tuple[LandscapeSection, ...],
    unit: float,
    scale: float,
    shows_badges: bool,
) -> float:
    height: float = _SCREEN_SECTION_GAP * max(0, len(column) - 1)
    for part in column:
        height += _heading_height(part.section, unit)
        height += sum(
            _screen_row_height(item, unit, scale, shows_badges)
            for item in part.section.items
        )
    return height


def _split_columns(
    sections: list[MenuSection],
    unit: float,
    scale: float,
    shows_badges: bool,
) -> tuple[tuple[LandscapeSection, ...], ...]:
    parts = tuple(
        LandscapeSection(section=s, shows_heading=True) for s in sections
    )

    if not parts:
        return (), ()

    if len(parts) == 1:
        section = sections[0]
        half = ceil(len(section.items) / 2)
        first = replace(section, items=section.items[:half])
        second = replace(section, items=section.items[half:])
        left = (LandscapeSection(section=first, shows_heading=True),)
        if not second.items:
            return left, ()
        return left, (LandscapeSection(section=second, shows_heading=False),)

    def difference(index: int) -> float:
        left, right = (
            _screen_column_height(column, unit, scale, shows_badges)
            for column in (parts[:index], parts[index:])
        )
        return abs(left - right)

    index = min(range(1, len(parts)), key=difference)
    return parts[:index], parts[index:]


def _count_poster_code_rows(card: MenuCard) -> int:
    """Return the fewest legend rows whose columns fit next to its title."""
    title_width = _width('Zusatzstoffe & Allergene:', 0, 41)
    available = _EXTRAS_WIDTH - title_width - 26
    widths = [42 + _width(f'= {code.text}', 0, 32) for code in card.codes]

    rows = max(3, ceil(len(widths) / 4))
    while rows < len(widths):
        columns = [
            max(widths[start : start + rows])
            for start in range(0, len(widths), rows)
        ]
        if sum(columns) + 30 * (len(columns) - 1) <= available:
            break
        rows += 1
    return rows


def _screen_codes_height(card: MenuCard) -> float:
    if not card.codes:
        return 0

    widths = [_width('Zusatzstoffe & Allergene:', -10, 19)]
    widths += [_width(f'{c.code} = {c.text}', -10, 19) for c in card.codes]
    lines = _count_lines(widths, 28, _SCREEN_WIDTH)
    return 14 + lines * 22 + (lines - 1) * 10


def _screen_extras_height(sections: list[MenuSection]) -> float:
    if not sections:
        return 0

    widths = []
    for section in sections:
        widths.append(_width(section.title, -20, 34, SPARTAN_BLACK_WIDTHS))
        widths += [_screen_extra_width(item) for item in section.items]
    lines = _count_lines(widths, 30, _SCREEN_WIDTH)
    return 10 + lines * 34 + (lines - 1) * 6


def _count_screen_rows_to_hide(
    sections: list[MenuSection],
    extras: list[MenuSection],
    overflows: Callable[[list[MenuSection], list[MenuSection]], list[float]],
    split: Callable[
        [list[MenuSection]], tuple[tuple[LandscapeSection, ...], ...]
    ],
) -> int:
    """Hide the last row of the higher column until the rest fits."""
    count = 0
    while any(excess := overflows(sections, extras)):
        column = split(sections)[excess.index(max(excess))]
        if column:
            item = column[-1].section.items[-1]
            s, i = next(
                (s, i)
                for s, section in enumerate(sections)
                for i, other in enumerate(section.items)
                if other.id == item.id
            )
            sections = _without_item(sections, s, i)
        elif extras:
            extras = _without_item(
                extras, len(extras) - 1, len(extras[-1].items) - 1
            )
        else:
            break
        count += 1
    return count
