"""
byceps.services.lan_tournament.table_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Search and sortable columns of the paginated admin tables.
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from byceps.services.user.models import UserID

from .text_validation import has_unstorable_character


SEARCH_LENGTH = 64


@dataclass(frozen=True, kw_only=True)
class SortColumn:
    key: str
    label: str
    is_number: bool = False
    # The direction of the first click.
    starts_descending: bool = False


@dataclass(frozen=True, kw_only=True)
class Suggestion:
    name: str
    meta: str


@dataclass(frozen=True, kw_only=True)
class TableSort:
    key: str
    descending: bool

    @property
    def direction(self) -> str:
        return 'desc' if self.descending else 'asc'


def parse_search(value: str | None) -> str:
    """Return the search text; one the database cannot hold is empty."""
    text = (value or '')[:SEARCH_LENGTH].strip()
    return '' if has_unstorable_character(text) else text


def build_suggestions(
    people: Iterable[tuple[str | None, str]],
) -> list[Suggestion]:
    """Return the screen names to suggest, each with its meta text, case
    ignored order. People without a name are left out.
    """
    return sorted(
        (Suggestion(name=name, meta=meta) for name, meta in people if name),
        key=lambda s: (s.name.casefold(), s.name),
    )


def find_named(
    search: str, people: Iterable[tuple[UserID, str | None]]
) -> set[UserID]:
    """Return the people whose screen name is the whole search text."""
    needle = search.casefold()
    return {
        user_id
        for user_id, name in people
        if needle and name and name.casefold() == needle
    }


def parse_sort(
    key: str | None, direction: str | None, columns: Sequence[SortColumn]
) -> TableSort:
    """Return the requested order.

    An unknown column is the first one, an unknown direction the one
    the column starts with.
    """
    column = next((c for c in columns if c.key == key), columns[0])
    if direction not in ('asc', 'desc') or column.key != key:
        return TableSort(key=column.key, descending=column.starts_descending)
    return TableSort(key=column.key, descending=direction == 'desc')


def is_default_sort(sort: TableSort, columns: Sequence[SortColumn]) -> bool:
    return sort == parse_sort(None, None, columns)


def build_headers(
    columns: Iterable[SortColumn],
    sort: TableSort,
    url_for_sort: Callable[[TableSort], str],
) -> list[dict]:
    """Return the header cells; the sorted one links to the reverse order."""
    headers = []
    for column in columns:
        is_current = column.key == sort.key
        target = TableSort(
            key=column.key,
            descending=(
                not sort.descending if is_current else column.starts_descending
            ),
        )
        headers.append(
            {
                'label': column.label,
                'is_number': column.is_number,
                'sorted': sort.direction if is_current else None,
                'url': url_for_sort(target),
            }
        )
    return headers


def rank_by_label(labels: dict[str, str]) -> dict[str, int]:
    """Return the alphabetical position of each key's label.

    Keys with the same label share a rank.
    """
    ordered = sorted({label.casefold() for label in labels.values()})
    ranks = {label: rank for rank, label in enumerate(ordered)}
    return {key: ranks[label.casefold()] for key, label in labels.items()}
