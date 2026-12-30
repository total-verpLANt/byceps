"""
byceps.services.menu_card.menu_card_page_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Split a menu into as few pages as are still easy to read.
"""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from .menu_card_layout_service import (
    build_landscape,
    build_poster,
    landscape_fill,
    LandscapeLayout,
    PageFill,
    PAPER_HEIGHT,
    PORTRAIT_SCREEN_HEIGHT,
    poster_fill,
    PosterLayout,
)
from .models import MenuCard, MenuItem, MenuSection, MenuSectionKind


# A page with less than this share of its room looks almost empty.
_THIN_FILL = 0.4
# Once this full, a page does not fit again when more entries follow.
_HOPELESS_FILL = 1.5

# Tightest and overall share of the room. The largest page is the one with
# the tightest column, because that one sets the size of the text of all.
_Size = tuple[float, float]
# Pages, lone entries, thin pages, cut sections and the size of the largest
# page; the smallest is the best.
_Rating = tuple[int, int, int, int, _Size]
_Cuts = tuple[_Rating, tuple[int, ...]]  # where the pages begin and end
_NO_CUTS: _Cuts = ((0, 0, 0, 0, (0, 0)), ())


@dataclass(frozen=True, kw_only=True)
class MenuPage:
    card: MenuCard  # holds only the sections and entries of this page
    layout: PosterLayout | LandscapeLayout
    number: int
    count: int


def build_poster_pages(card: MenuCard) -> tuple[MenuPage, ...]:
    """Split the printed poster into pages and calculate their sizes."""
    return _build_poster_pages(card, PAPER_HEIGHT)


def build_portrait_pages(card: MenuCard) -> tuple[MenuPage, ...]:
    """Split the portrait screen into pages and calculate their sizes."""
    return _build_poster_pages(card, PORTRAIT_SCREEN_HEIGHT)


def _build_poster_pages(
    card: MenuCard, page_height: int
) -> tuple[MenuPage, ...]:
    cards = _split(card, partial(poster_fill, page_height=page_height))
    menu = card if len(cards) > 1 else None
    layouts = _build_alike(
        cards,
        lambda page, size: build_poster(
            page, menu=menu, max_row_scale=size, page_height=page_height
        ),
        lambda layout: layout.row_scale,
    )
    return _number(cards, layouts)


def build_landscape_pages(card: MenuCard) -> tuple[MenuPage, ...]:
    """Split the landscape screen into pages and calculate their sizes."""
    cards = _split(card, landscape_fill)
    menu = card if len(cards) > 1 else None
    layouts = _build_alike(
        cards,
        lambda page, size: build_landscape(page, menu=menu, max_unit=size),
        lambda layout: layout.unit,
    )
    return _number(cards, layouts)


def _build_alike[Layout](
    cards: list[MenuCard],
    build: Callable[[MenuCard, float | None], Layout],
    size_of: Callable[[Layout], float],
) -> list[Layout]:
    """Build all pages with the size of the page that needs the smallest."""
    size = None
    while True:
        layouts = [build(card, size) for card in cards]
        sizes = [size_of(layout) for layout in layouts]
        if min(sizes) == max(sizes):
            return layouts
        size = min(sizes)


def _number(
    cards: list[MenuCard], layouts: Sequence[PosterLayout | LandscapeLayout]
) -> tuple[MenuPage, ...]:
    return tuple(
        MenuPage(card=card, layout=layout, number=number, count=len(cards))
        for number, (card, layout) in enumerate(
            zip(cards, layouts, strict=True), start=1
        )
    )


def _split(card: MenuCard, fill: Callable[..., PageFill]) -> list[MenuCard]:
    """Return the visible content of the menu as one card per page."""
    visible = []
    for section in card.sections:
        items = tuple(item for item in section.items if not item.hidden)
        if items and not section.hidden:
            visible.append(replace(section, items=items))
    whole = replace(card, sections=tuple(visible))

    lists = [s for s in visible if s.kind == MenuSectionKind.list]
    extras = tuple(s for s in visible if s.kind == MenuSectionKind.extras)
    entries = [
        (index, item)
        for index, section in enumerate(lists)
        for item in section.items
    ]
    if len(entries) < 2 or fill(whole).tightest <= 1:
        return [whole]

    def page(start: int, end: int) -> MenuCard:
        return _take(card, lists, extras, entries, start, end)

    fills = _rate_pages(len(entries), lambda s, e: fill(page(s, e), menu=card))
    cuts = _find_cuts(lists, entries, fills)

    return [
        page(start, end) for start, end in zip(cuts, cuts[1:], strict=False)
    ]


def _take(
    card: MenuCard,
    lists: list[MenuSection],
    extras: tuple[MenuSection, ...],
    entries: list[tuple[int, MenuItem]],
    start: int,
    end: int,
) -> MenuCard:
    """Return the menu with the entries from `start` to before `end`."""
    items: dict[int, list[MenuItem]] = {}
    for index, item in entries[start:end]:
        items.setdefault(index, []).append(item)

    sections = tuple(
        replace(lists[index], items=tuple(chosen))
        for index, chosen in items.items()
    )
    if end == len(entries):
        sections += extras

    return replace(card, sections=sections)


def _rate_pages(
    count: int, fill: Callable[[int, int], PageFill]
) -> dict[tuple[int, int], PageFill]:
    """Return how full each page is that may be used.

    A single entry may always have a page, even if it is too full.
    """
    fills = {}
    for start in range(count):
        for end in range(start + 1, count + 1):
            value = fill(start, end)
            if value.tightest <= 1 or end == start + 1:
                fills[start, end] = value
            if value.tightest > _HOPELESS_FILL:
                break
    return fills


def _find_cuts(
    lists: list[MenuSection],
    entries: list[tuple[int, MenuItem]],
    fills: dict[tuple[int, int], PageFill],
) -> tuple[int, ...]:
    """Return where the pages begin and end.

    The pages are as few as possible. Cuts between sections come first. If
    a section must be cut, avoid a single entry of it on a page, then a
    page that is almost empty, then more cuts.
    """
    count = len(entries)

    def size(start: int, end: int) -> _Size:
        value = fills[start, end]
        if value.tightest > 1:
            # A single entry that never fits says nothing about other pages.
            return 0, 0
        return value.tightest, value.overall

    def between_sections(start: int, end: int) -> _Rating | None:
        if (start, end) not in fills:
            return None
        return 1, 0, 0, 0, size(start, end)

    def anywhere(start: int, end: int) -> _Rating | None:
        if (start, end) not in fills:
            return None
        on_page = Counter(index for index, _ in entries[start:end])
        lone = sum(
            1
            for index, number in on_page.items()
            if number == 1 and len(lists[index].items) > 1
        )
        thin = int(fills[start, end].overall < _THIN_FILL)
        cut = int(start > 0 and entries[start - 1][0] == entries[start][0])
        return 1, lone, thin, cut, size(start, end)

    starts = [n for n in range(1, count) if entries[n - 1][0] != entries[n][0]]
    whole_sections = _best_cuts([0, *starts, count], between_sections)
    # A page per entry is always allowed, so this finds a way.
    any_entries = _best_cuts(range(count + 1), anywhere)

    # The first part of a rating is the number of pages.
    if whole_sections[0][0] == any_entries[0][0]:
        return whole_sections[1]
    return any_entries[1]


def _best_cuts(
    positions: Sequence[int], rate: Callable[[int, int], _Rating | None]
) -> _Cuts:
    """Return the best rated way to cut at some of the positions."""
    best: dict[int, _Cuts] = {
        positions[0]: ((0, 0, 0, 0, (0, 0)), (positions[0],))
    }
    for end in positions[1:]:
        options = []
        for start, (so_far, cuts) in best.items():
            page = rate(start, end)
            if page is not None:
                options.append((_add(so_far, page), (*cuts, end)))
        if options:
            # Of equally good ones, fill the earlier pages more.
            best[end] = min(reversed(options), key=lambda option: option[0])
    return best.get(positions[-1], _NO_CUTS)


def _add(first: _Rating, second: _Rating) -> _Rating:
    return (
        first[0] + second[0],
        first[1] + second[1],
        first[2] + second[2],
        first[3] + second[3],
        max(first[4], second[4]),
    )
