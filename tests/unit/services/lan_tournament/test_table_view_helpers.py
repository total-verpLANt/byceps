import pytest

from byceps.services.lan_tournament.table_view_helpers import (
    build_headers,
    build_suggestions,
    find_named,
    parse_search,
    parse_sort,
    rank_by_label,
    SortColumn,
    Suggestion,
    TableSort,
)


COLUMNS = (
    SortColumn(key='time', label='Date', starts_descending=True),
    SortColumn(key='name', label='Name'),
)


# fmt: off
@pytest.mark.parametrize(
    ('key', 'direction', 'expected'),
    [
        (None,    None,   ('time', True)),
        ('time',  'asc',  ('time', False)),
        ('name',  None,   ('name', False)),
        ('name',  'desc', ('name', True)),
        ('name',  'x',    ('name', False)),
        ('bogus', 'asc',  ('time', True)),
    ],
)
# fmt: on
def test_parse_sort(key, direction, expected):
    sort = parse_sort(key, direction, COLUMNS)

    assert (sort.key, sort.descending) == expected


# fmt: off
@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        (None,       ''),
        ('  Kim ',   'Kim'),
        ('x' * 70,   'x' * 64),
        ('a\x00b',   ''),
        ('a\ud800b', ''),
    ],
)
# fmt: on
def test_parse_search(value, expected):
    assert parse_search(value) == expected


def test_build_suggestions_drops_nameless_people_and_sorts_by_name():
    people = [('bob', '2'), (None, '9'), ('Ada', '1'), ('', '9'), ('Carl', '3')]

    assert build_suggestions(people) == [
        Suggestion(name='Ada', meta='1'),
        Suggestion(name='bob', meta='2'),
        Suggestion(name='Carl', meta='3'),
    ]


# fmt: off
@pytest.mark.parametrize(
    ('search', 'expected'),
    [
        ('x1',  {1}),
        ('X10', {2}),
        ('x',   set()),
        ('',    set()),
    ],
)
# fmt: on
def test_find_named_takes_whole_names_only(search, expected):
    people = [(1, 'X1'), (2, 'x10'), (3, None), (4, '')]

    assert find_named(search, people) == expected


def test_headers_reverse_the_sorted_column_only():
    headers = build_headers(
        COLUMNS,
        TableSort(key='name', descending=False),
        lambda sort: f'{sort.key}-{sort.direction}',
    )

    assert [(h['sorted'], h['url']) for h in headers] == [
        (None, 'time-desc'),
        ('asc', 'name-desc'),
    ]


def test_rank_by_label_shares_ranks_of_equal_labels():
    assert rank_by_label({'a': 'Zebra', 'b': 'apple', 'c': 'Apple'}) == {
        'a': 1,
        'b': 0,
        'c': 0,
    }
