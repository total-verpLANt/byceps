"""
tests.unit.services.lan_tournament.test_dashboard_conflicts
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from byceps.services.authn.session.models import CurrentUser
from byceps.services.lan_tournament import (
    tournament_dashboard_repository as repository,
    tournament_dashboard_service as service,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_dashboard import (
    DashboardMatchLocation,
    DashboardNonActionableCounts,
    DashboardQuery,
    DashboardRowState,
    DashboardScope,
    DashboardSettings,
    DashboardTierCounts,
)
from byceps.services.lan_tournament.tournament_dashboard_repository import (
    DashboardConflictRecord,
    DashboardConflictRefRecord,
    DashboardMatchRecord,
    DashboardPageData,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import User, UserID

from tests.helpers import generate_uuid


PARTY = PartyID('gv-36-conflicts')
NOW = datetime(2026, 10, 7, 12, 0, 0)

SETTINGS = DashboardSettings(
    yellow_minutes=15,
    red_minutes=45,
    poll_seconds=30,
    page_size=50,
    threshold_source='deployment',
)

T1 = generate_uuid()
T2 = generate_uuid()


def _user(name: str | None = 'Nori', *, deleted: bool = False) -> User:
    return User(
        id=UserID(generate_uuid()),
        screen_name=name,
        initialized=True,
        suspended=False,
        deleted=deleted,
        avatar_url='',
    )


def _query(**fields) -> DashboardQuery:
    fields.setdefault('per_page', 50)
    return DashboardQuery(**fields)


def _scope(*tournament_ids) -> DashboardScope:
    return DashboardScope(
        user_id=UserID(generate_uuid()),
        party_id=PARTY,
        kind='assigned',
        tournament_ids=tuple(tournament_ids),
        is_global_admin=False,
    )


def _record(**fields) -> DashboardMatchRecord:
    values: dict[str, Any] = dict(
        match_id=generate_uuid(),
        tournament_id=T1,
        tournament_name='Kupfer-Cup',
        game='Arena Five',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        location=DashboardMatchLocation(phase=1, round=1, match_order=1),
        state=DashboardRowState.DUE,
        confirmed=False,
        contestant_count=2,
        created_at=NOW - timedelta(hours=1),
        occupied_since=None,
        last_changed_at=None,
        episode_id=None,
        episode_opened_at=None,
        ack_revision=0,
        has_prior_episode=False,
        reopened_same_pairing=False,
        total_active_wait_us=None,
        alert_interval_us=None,
        closed_episode_wait_us=None,
        readiness_available=False,
        ready_at_a=None,
        ready_at_b=None,
        side_a_identity=None,
        pin_revision=0,
        pinned_at=None,
        pinned_by=None,
        earlier_open_round=None,
        lobby_size=None,
        has_conflict=True,
    )
    values.update(fields)
    return DashboardMatchRecord(**values)


def _ref(**fields) -> DashboardConflictRefRecord:
    values: dict[str, Any] = dict(
        match_id=generate_uuid(),
        tournament_id=T2,
        tournament_name='Neon-Duell',
        location=DashboardMatchLocation(
            phase=1, bracket=Bracket.WINNERS, round=2, match_order=3
        ),
        side_a_identity=None,
        via_team_name=None,
        list_page=None,
    )
    values.update(fields)
    return DashboardConflictRefRecord(**values)


def _conflict(match_id, user_id, **fields) -> DashboardConflictRecord:
    values: dict[str, Any] = dict(
        match_id=match_id,
        user_id=user_id,
        via_team_name=None,
        refs=(),
        has_external_conflict=False,
    )
    values.update(fields)
    return DashboardConflictRecord(**values)


def _data(records, **fields) -> DashboardPageData:
    values: dict[str, Any] = dict(
        total_count=len(records),
        view_total_count=len(records),
        tier_counts=DashboardTierCounts(),
        non_actionable_counts=DashboardNonActionableCounts(),
        records=tuple(records),
        contestants={},
        orga_user_ids={},
        acknowledgements={},
        tournament_choices=(),
        leaderboard_only_tournaments=(),
    )
    values.update(fields)
    return DashboardPageData(**values)


class FakeRepository:
    """Stands in for the dashboard repository."""

    def __init__(self, data: DashboardPageData) -> None:
        self.data = data

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        yield

    def get_dashboard_tournament_ids(self, party_id, user_id, *, include_all):
        return (T1,)

    def query_dashboard_matches(self, scope, query, *, now, settings):
        return self.data


@pytest.fixture
def build_page(monkeypatch):
    """Provide a function that assembles the page of the given data."""

    def _build(data: DashboardPageData, users: list[User], **query_fields):
        by_id = {user.id: user for user in users}
        monkeypatch.setattr(
            service, 'dashboard_repository', FakeRepository(data)
        )
        monkeypatch.setattr(
            service, 'get_permissions_for_user', lambda user_id: frozenset()
        )
        monkeypatch.setattr(
            service.user_service,
            'get_users_indexed_by_id',
            lambda user_ids: {u: by_id[u] for u in user_ids if u in by_id},
        )
        monkeypatch.setattr(
            service.tournament_repository, 'get_operation_time', lambda: NOW
        )
        monkeypatch.setattr(service, 'gettext', lambda text: f'T[{text}]')

        viewer = CurrentUser.create_authenticated(
            _user('Viewer'), None, frozenset()
        )
        return service.get_dashboard_page(
            viewer, PARTY, _query(**query_fields), settings=SETTINGS, now=NOW
        ).unwrap()

    return _build


def _sql(statement) -> str:
    return ' '.join(
        str(
            statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={'literal_binds': True},
            )
        ).split()
    )


def _relation(scope=None):
    scope = scope or _scope(T1, T2)
    demand = repository._party_demand(PARTY, NOW)
    users = repository._demand_users(demand)
    return users, repository._relation(scope, SETTINGS, demand, users)


def _conflicts_sql(query=None, match_ids=None) -> str:
    users, relation = _relation()
    return _sql(
        repository._conflicts_statement(
            relation,
            users,
            query or _query(),
            match_ids or [generate_uuid()],
        )
    )


def _db_row(match_id, user_id, **fields) -> SimpleNamespace:
    """Return a row of the conflicts statement; by default a hidden match."""
    values: dict[str, Any] = dict(
        kind='conflict',
        match_id=match_id,
        user_id=user_id,
        via_team_name=None,
        other_match_id=None,
        other_tournament_id=None,
        other_tournament_name=None,
        other_tournament_sort_name=None,
        other_phase=None,
        other_bracket=None,
        other_bracket_rank=None,
        other_round=None,
        other_group_order=None,
        other_match_order=None,
        other_format=None,
        other_side_a=None,
        other_via_team_name=None,
        position=None,
    )
    values.update(fields)
    return SimpleNamespace(**values)


def _db_counterpart(match_id, user_id, **fields) -> SimpleNamespace:
    """Return a row whose counterpart is a match of the scope."""
    values: dict[str, Any] = dict(
        other_match_id=generate_uuid(),
        other_tournament_id=T2,
        other_tournament_name='Neon-Duell',
        other_tournament_sort_name='neon-duell',
        other_phase=1,
        other_bracket='WB',
        other_bracket_rank=1,
        other_round=2,
        other_match_order=3,
        other_format='ONE_V_ONE',
    )
    values.update(fields)
    return _db_row(match_id, user_id, **values)


def _read_conflicts(rows, query=None):
    """Return what the reader makes of the given rows of the statement."""
    return repository._fold_conflicts(rows, (query or _query()).per_page)


# -- the position in the list --


# fmt: off
@pytest.mark.parametrize(('position', 'per_page', 'expected'), [
    (None, 50, None), (None, 1, None),
    (1, 50, 1), (50, 50, 1), (51, 50, 2), (100, 50, 2), (101, 50, 3),
    (1, 1, 1), (2, 1, 2), (7, 1, 7),
    (3, 3, 1), (4, 3, 2), (6, 3, 2), (7, 3, 3),
])
# fmt: on
def test_the_page_of_a_position(position, per_page, expected):
    assert repository._list_page(position, per_page) == expected


def test_the_list_page_reaches_the_reference_unchanged(build_page):
    mara = _user('Mara')
    row = _record()
    refs = tuple(
        _ref(tournament_name=f'Cup {page}', list_page=page)
        for page in (1, 4, None)
    )
    data = _data(
        [row],
        conflicts={row.match_id: (_conflict(row.match_id, mara.id, refs=refs),)},
    )

    page = build_page(data, [mara])

    (conflict,) = page.rows[0].conflicts
    assert [ref.list_page for ref in conflict.visible_refs] == [1, 4, None]
    # The order of the references is the one the repository decided.
    assert [ref.tournament_name for ref in conflict.visible_refs] == [
        'Cup 1',
        'Cup 4',
        'Cup None',
    ]


def test_a_counterpart_carries_its_game_format(build_page):
    # The reference is told apart as a lobby or a pairing by the effective
    # format of the counterpart's own phase, selected beside its position.
    sql = _conflicts_sql()
    assert 'counterpart.format AS other_format' in sql
    selected = sql.split(' SELECT DISTINCT ')[1].split(' FROM ')[0]
    assert 'other.' not in selected.replace('other_', '')

    mine, person = generate_uuid(), generate_uuid()
    rows = [
        _db_counterpart(mine, person, other_format='FREE_FOR_ALL'),
        _db_counterpart(mine, person, other_format='ONE_V_ONE'),
        _db_row(mine, person),  # a hidden match: nothing, not even a format
    ]

    result = _read_conflicts(rows)

    (record,) = result[mine]
    assert sorted(ref.game_format.name for ref in record.refs) == [
        'FREE_FOR_ALL',
        'ONE_V_ONE',
    ]
    assert record.has_external_conflict is True

    # The service hands it on to the DTO the views read.
    mara = _user('Mara')
    row = _record()
    refs = (
        _ref(tournament_name='Orbit', game_format=GameFormat.FREE_FOR_ALL),
        _ref(tournament_name='Neon', game_format=GameFormat.ONE_V_ONE),
        _ref(tournament_name='Old'),
    )
    data = _data(
        [row],
        conflicts={row.match_id: (_conflict(row.match_id, mara.id, refs=refs),)},
    )

    page = build_page(data, [mara])

    (conflict,) = page.rows[0].conflicts
    assert [ref.game_format for ref in conflict.visible_refs] == [
        GameFormat.FREE_FOR_ALL,
        GameFormat.ONE_V_ONE,
        None,
    ]


# -- naming the team --


def test_people_are_listed_by_name_and_a_deleted_one_is_named_as_such(
    build_page,
):
    zoe = _user('zoe')
    anna = _user('Anna')
    gone = _user(None, deleted=True)
    row = _record()
    data = _data(
        [row],
        conflicts={
            row.match_id: tuple(
                _conflict(row.match_id, user.id, has_external_conflict=True)
                for user in (zoe, gone, anna)
            )
        },
    )

    page = build_page(data, [zoe, anna, gone])

    assert [c.user_display_name for c in page.rows[0].conflicts] == [
        'Anna',
        'T[Deleted user]',
        'zoe',
    ]


# -- the filter and the weight --


def test_a_page_without_a_conflict_has_no_conflict_rows():
    # The conflicts ride in the page statement, which yields none for a
    # page of rows that are not in conflict.
    rows = [
        SimpleNamespace(kind=repository._COUNTS_KIND),
        SimpleNamespace(kind=repository._ROW_KIND),
    ]

    assert repository._fold_conflicts(rows, 50) == {}
    assert repository._fold_conflicts([], 50) == {}
