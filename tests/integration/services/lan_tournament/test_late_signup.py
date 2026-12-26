"""
tests.integration.services.lan_tournament.test_late_signup
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Late sign-up and the on-site rule at sign-up, against the real database.
"""

from datetime import datetime, timedelta, UTC
from threading import Thread
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_participant_service,
    tournament_repository,
    tournament_schedule_service,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user


PARTY_ID = PartyID('lan-party-2026-late-signup')
SITE = '/lan-tournaments'

S = TournamentStatus
CLOSED_TEXT = 'Registration is not open for this tournament.'
NOT_ON_SITE = 'You have not been checked in at the party yet.'


@pytest.fixture(scope='module', autouse=True)
def late_party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Late Sign-up')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, late_party):
    return make_ticket_category(late_party.id, 'Late Sign-up Entry')


@pytest.fixture(scope='module')
def site_ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, f'Late Route {uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    """Make a user with a ticket, checked in at the party if `on_site`."""

    def _make(*, on_site=False, category=None):
        user = make_user()
        ticket = ticket_creation_service.create_ticket(
            category or ticket_category, user, user=user
        )
        if on_site:
            db.session.get(DbTicket, ticket.id).user_checked_in = True
            db.session.commit()
        return user

    return _make


def _tournament(
    *,
    party_id=PARTY_ID,
    status=S.REGISTRATION_CLOSED,
    late=True,
    team=False,
    onsite_only=False,
    checkin=CheckinMode.OFF,
    opens=None,
    closes=None,
    **kwargs,
):
    result = tournament_service.create_tournament(
        party_id,
        f'Late {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        max_players_in_team=4 if team else None,
        details=TournamentDetails(
            late_signup=late,
            onsite_only=onsite_only,
            checkin_mode=checkin,
            registration_opens_at=opens,
            registration_closes_at=closes,
        ),
        tournament_status=S.DRAFT,
        **kwargs,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    if status is not S.DRAFT:
        _set_status(tournament, S.REGISTRATION_OPEN)
        if status is not S.REGISTRATION_OPEN:
            _set_status(tournament, status)
    return tournament


def _set_status(tournament, status):
    result = tournament_service.change_status(tournament.id, status)
    assert result.is_ok(), result.unwrap_err()


def _add_match(tournament):
    now = datetime.now(UTC).replace(tzinfo=None)
    db.session.add(
        DbTournamentMatch(
            generate_uuid7(), tournament.id, now, match_order=0, round=0
        )
    )
    db.session.commit()


def _join(tournament, user):
    return tournament_participant_service.join_tournament(
        tournament.id, user.id
    )


def _add_without_team(tournament, user):
    return tournament_participant_service.admin_add_participant(
        tournament.id, user.id
    )


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _row(tournament, user):
    db.session.expire_all()
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _create_team(tournament, captain, **kwargs):
    kwargs.setdefault('by_player', True)
    return tournament_team_service.create_team(
        tournament.id, f'T {uuid4().hex[:8]}', captain.id, **kwargs
    )


def _join_team(tournament, user, team, **kwargs):
    kwargs.setdefault('by_player', True)
    return tournament_team_service.join_team(
        _row(tournament, user).id, team.id, **kwargs
    )


# -------------------------------------------------------------------- #
# late sign-up


def test_join_after_closing_with_late_signup(make_player):
    tournament = _tournament()
    user = make_player()

    _ok(_join(tournament, user))

    row = _row(tournament, user)
    assert row is not None
    assert row.checked_in_at is None


def test_no_join_when_matches_exist(make_player):
    tournament = _tournament()
    _add_match(tournament)
    user = make_player()

    assert _join(tournament, user).unwrap_err() == CLOSED_TEXT
    assert _row(tournament, user) is None


def test_no_join_without_the_switch(make_player):
    tournament = _tournament(late=False)

    assert _join(tournament, make_player()).unwrap_err() == CLOSED_TEXT


def test_open_registration_ignores_matches(make_player):
    tournament = _tournament(status=S.REGISTRATION_OPEN, late=False)
    _add_match(tournament)

    _ok(_join(tournament, make_player()))


def test_leaving_stays_limited_to_open_registration(make_player):
    tournament = _tournament()
    user = make_player()
    participant, _ = _ok(_join(tournament, user))

    result = tournament_participant_service.leave_tournament(
        tournament.id, participant.id
    )

    assert result.is_err()
    assert _row(tournament, user) is not None


def test_full_tournament_uses_the_waitlist(make_player):
    tournament = _tournament(max_players=1)
    holder, waiting = make_player(), make_player()
    _ok(_join(tournament, holder))

    assert _join(tournament, waiting).is_err()
    _ok(tournament_waitlist_service.join_waitlist(tournament.id, waiting.id))

    holder_row = _row(tournament, holder)
    _ok(
        tournament_participant_service.admin_remove_participant(
            tournament.id, holder_row.id, initiator=None
        )
    )
    assert _row(tournament, waiting) is not None


@pytest.mark.parametrize('case', ['matches', 'no_switch'])
def test_waitlist_follows_the_same_rule(make_player, case):
    tournament = _tournament(max_players=1, late=case != 'no_switch')
    _set_status(tournament, S.REGISTRATION_OPEN)
    _ok(_join(tournament, make_player()))
    _set_status(tournament, S.REGISTRATION_CLOSED)
    if case == 'matches':
        _add_match(tournament)
    user = make_player()

    result = tournament_waitlist_service.join_waitlist(tournament.id, user.id)

    assert (
        result.unwrap_err()
        == tournament_waitlist_service.WAITLIST_NOT_OPEN_ERROR
    )
    assert not tournament_waitlist_repository.get_open_entries(tournament.id)


def test_late_join_binds_coins_like_a_normal_join(make_player, admin_user):
    tournament = _tournament(coin_cost=6)
    second = _tournament(coin_cost=6)
    _ok(
        tournament_coin_service.set_party_coin_settings(
            PARTY_ID,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=True,
            initiator=admin_user,
        )
    )
    try:
        user = make_player()

        participant, _ = _ok(_join(tournament, user))

        assert participant.coin_cost_bound == 6
        assert (
            _join(second, user).unwrap_err()
            == tournament_coin_service.COIN_INSUFFICIENT_ERROR
        )
    finally:
        db.session.rollback()
        settings_revision = 1
        _ok(
            tournament_coin_service.set_party_coin_settings(
                PARTY_ID,
                enabled=False,
                default_coins=10,
                expected_revision=settings_revision,
                confirm_overbook=True,
                initiator=admin_user,
            )
        )


def test_late_join_needs_a_ticket(make_user):
    result = _join(_tournament(), make_user())

    assert result.unwrap_err() == (
        'You must have a valid ticket for this party to join.'
    )


def test_late_join_makes_the_draft_stale(make_player, admin_user):
    tournament = _tournament(
        status=S.REGISTRATION_OPEN,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    for _ in range(4):
        _ok(_join(tournament, make_player()))
    _set_status(tournament, S.REGISTRATION_CLOSED)
    board = _ok(tournament_seeding_service.get_board(tournament.id))

    _ok(_join(tournament, make_player()))
    result = tournament_seeding_service.generate_from_seeding(
        tournament.id,
        expected_version=board.version,
        initiator_id=admin_user.id,
    )

    assert result.unwrap_err() == (
        'The roster changed since the seed code was made. Re-seed first.'
    )
    assert not tournament_repository.get_matches_for_tournament(tournament.id)


# -------------------------------------------------------------------- #
# teams


def test_team_create_and_join_follow_the_rule(make_player):
    tournament = _tournament(team=True)
    captain, member, late = make_player(), make_player(), make_player()

    team, _ = _ok(_create_team(tournament, captain))
    _ok(tournament_team_service.join_team_by_user(team.id, member.id))
    assert _row(tournament, member).team_id == team.id
    _ok(_add_without_team(tournament, late))

    _add_match(tournament)

    assert _join_team(tournament, late, team).unwrap_err() == (
        'Registration is not open.'
    )
    assert _create_team(tournament, late).unwrap_err() == (
        'Registration is not open.'
    )
    assert _row(tournament, late).team_id is None


@pytest.mark.parametrize('status', [S.ONGOING, S.CANCELLED])
def test_player_team_actions_need_an_accepting_status(make_player, status):
    tournament = _tournament(team=True, status=S.REGISTRATION_OPEN)
    captain, other = make_player(), make_player()
    team, _ = _ok(_create_team(tournament, captain))
    _ok(_add_without_team(tournament, other))
    if status is S.ONGOING:
        _set_status(tournament, S.REGISTRATION_CLOSED)
        _add_match(tournament)
        db.session.get(
            tournament_repository.DbTournament, tournament.id
        ).tournament_status = status.name
        db.session.commit()
    else:
        _set_status(tournament, status)

    assert _join_team(tournament, other, team).is_err()
    assert _create_team(tournament, other).is_err()


def test_orga_team_actions_are_not_limited(make_player, admin_user):
    tournament = _tournament(
        team=True, late=False, onsite_only=True, status=S.REGISTRATION_OPEN
    )
    captain, member, added = make_player(), make_player(), make_player()
    for user in (captain, member):
        _ok(
            tournament_participant_service.admin_add_participant(
                tournament.id, user.id
            )
        )
    _set_status(tournament, S.REGISTRATION_CLOSED)

    team, _ = _ok(_create_team(tournament, captain, by_player=False))
    _ok(_join_team(tournament, member, team, by_player=False))
    _ok(
        tournament_participant_service.admin_add_participant(
            tournament.id, added.id
        )
    )
    _ok(
        tournament_team_service.admin_create_team_with_members(
            tournament.id,
            f'A {uuid4().hex[:8]}',
            [make_player().id],
            initiator=admin_user,
        )
    )


# -------------------------------------------------------------------- #
# on site


def test_onsite_only_without_check_in_blocks_the_join(make_player):
    tournament = _tournament(
        status=S.REGISTRATION_OPEN, onsite_only=True, max_players=1
    )
    away, here, waiting = (
        make_player(),
        make_player(on_site=True),
        make_player(),
    )

    assert _join(tournament, away).unwrap_err() == NOT_ON_SITE
    assert _row(tournament, away) is None
    _ok(_join(tournament, here))
    result = tournament_waitlist_service.join_waitlist(
        tournament.id, waiting.id
    )
    assert result.unwrap_err() == NOT_ON_SITE
    assert not tournament_waitlist_repository.get_open_entries(tournament.id)


def test_onsite_only_blocks_the_team_actions(make_player):
    tournament = _tournament(team=True, status=S.REGISTRATION_OPEN)
    captain, away, away_captain = (
        make_player(on_site=True),
        make_player(),
        make_player(),
    )
    for user in (away, away_captain):
        _ok(_add_without_team(tournament, user))
    db_tournament = db.session.get(
        tournament_repository.DbTournament, tournament.id
    )
    db_tournament.details = db_tournament.details | {'onsite_only': True}
    db.session.commit()

    team, _ = _ok(_create_team(tournament, captain))

    assert _create_team(tournament, away_captain).unwrap_err() == NOT_ON_SITE
    assert _join_team(tournament, away, team).unwrap_err() == NOT_ON_SITE
    assert _row(tournament, away).team_id is None


def test_onsite_only_with_check_in_blocks_nothing_at_sign_up(make_player):
    tournament = _tournament(
        status=S.REGISTRATION_OPEN,
        onsite_only=True,
        checkin=CheckinMode.EVERYONE,
        team=True,
    )
    captain, member = make_player(), make_player()

    team, _ = _ok(_create_team(tournament, captain))
    _ok(tournament_team_service.join_team_by_user(team.id, member.id))
    assert _row(tournament, captain).team_id == team.id
    assert _row(tournament, member).team_id == team.id


# -------------------------------------------------------------------- #
# due actions


def _make_close_overdue(tournament, monkeypatch):
    later = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr(tournament_schedule_service, '_now', lambda: later)
    monkeypatch.setattr(
        tournament_participant_service,
        'datetime',
        type('D', (), {'now': staticmethod(lambda tz=None: later)}),
    )


def _soon():
    return (datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None)


@pytest.mark.parametrize('action', ['join', 'waitlist'])
def test_due_actions_run_before_a_sign_up(make_player, monkeypatch, action):
    tournament = _tournament(
        status=S.REGISTRATION_OPEN, late=False, closes=_soon(), max_players=1
    )
    if action == 'waitlist':
        _ok(_join(tournament, make_player()))
    user = make_player()
    _make_close_overdue(tournament, monkeypatch)

    if action == 'join':
        result = _join(tournament, user)
    else:
        result = tournament_waitlist_service.join_waitlist(
            tournament.id, user.id
        )

    assert result.is_err()
    assert (
        tournament_service.get_tournament(tournament.id).tournament_status
        is S.REGISTRATION_CLOSED
    )


def test_no_run_without_a_due_action(make_player, monkeypatch):
    tournament = _tournament(status=S.REGISTRATION_OPEN, closes=_soon())
    calls = []
    monkeypatch.setattr(tournament_schedule_service, 'run_due', calls.append)

    _ok(_join(tournament, make_player()))

    assert calls == []


def test_a_failing_run_does_not_break_the_join(make_player, monkeypatch):
    tournament = _tournament(status=S.REGISTRATION_OPEN, closes=_soon())
    _make_close_overdue(tournament, monkeypatch)

    def _fail(*args):
        raise RuntimeError('boom')

    monkeypatch.setattr(tournament_schedule_service, 'run_due', _fail)
    user = make_player()

    _ok(_join(tournament, user))

    assert _row(tournament, user) is not None


def test_a_failing_query_does_not_break_the_join(make_player, monkeypatch):
    tournament = _tournament(status=S.REGISTRATION_OPEN)

    def _fail(*args):
        db.session.execute(text('SELECT 1 FROM no_such_table'))

    monkeypatch.setattr(tournament_schedule_service, 'get_open_actions', _fail)
    user = make_player()

    _ok(_join(tournament, user))

    assert _row(tournament, user) is not None


# -------------------------------------------------------------------- #
# the lock


@pytest.mark.parametrize('change', ['matches', 'start'])
def test_a_late_join_waits_for_the_tournament_lock(
    make_player, admin_app, change
):
    """Generation or start holds the lock first: the join sees the result."""
    tournament = _tournament()
    user = make_player()
    results = []
    db.session.commit()

    def run():
        with admin_app.app_context():
            try:
                results.append(_join(tournament, user))
            finally:
                db.session.remove()

    thread = Thread(target=run)
    with db.engine.connect() as connection:
        connection.execute(
            text('SELECT id FROM lan_tournaments WHERE id = :id FOR UPDATE'),
            {'id': str(tournament.id)},
        )
        thread.start()
        thread.join(timeout=1)
        waited = thread.is_alive()
        if change == 'matches':
            connection.execute(
                DbTournamentMatch.__table__.insert().values(
                    id=generate_uuid7(),
                    tournament_id=tournament.id,
                    created_at=datetime.now(UTC).replace(tzinfo=None),
                    match_order=0,
                    round=0,
                )
            )
        else:
            connection.execute(
                text(
                    "UPDATE lan_tournaments SET tournament_status = 'ONGOING'"
                    ' WHERE id = :id'
                ),
                {'id': str(tournament.id)},
            )
        connection.commit()
    thread.join(timeout=60)

    assert waited
    assert results[0].unwrap_err() == CLOSED_TEXT
    assert _row(tournament, user) is None


# -------------------------------------------------------------------- #
# site


def _get(app, user, path):
    with http_client(app, user_id=user.id) as client:
        return client.get(path)


def _post(app, user, path, data=None):
    with http_client(app, user_id=user.id) as client:
        return client.post(path, data=data or {})


def _site_tournament(party, **kwargs):
    return _tournament(party_id=party.id, **kwargs)


def _site_player(make_player, category):
    user = make_player(category=category)
    log_in_user(user.id)
    return user


def test_site_offers_and_takes_a_late_sign_up(
    site_app, party, make_player, site_ticket_category
):
    tournament = _site_tournament(party)
    user = _site_player(make_player, site_ticket_category)
    path = f'{SITE}/{tournament.id}'

    page = _get(site_app, user, path).get_data(as_text=True)
    assert f'{path}/join' in page

    _post(site_app, user, f'{path}/join')

    assert _row(tournament, user) is not None


def test_site_hides_the_button_when_matches_exist(
    site_app, party, make_player, site_ticket_category
):
    tournament = _site_tournament(party)
    _add_match(tournament)
    user = _site_player(make_player, site_ticket_category)
    path = f'{SITE}/{tournament.id}'

    page = _get(site_app, user, path).get_data(as_text=True)
    assert f'{path}/join' not in page

    _post(site_app, user, f'{path}/join')

    assert _row(tournament, user) is None


def test_site_team_routes_follow_the_rule(
    site_app, party, make_player, site_ticket_category
):
    tournament = _site_tournament(party, team=True)
    captain = _site_player(make_player, site_ticket_category)
    member = _site_player(make_player, site_ticket_category)
    path = f'{SITE}/{tournament.id}'

    assert f'{path}/teams/create' in _get(
        site_app, captain, f'{path}/teams'
    ).get_data(as_text=True)
    assert _get(site_app, captain, f'{path}/teams/create').status_code == 200

    _post(site_app, captain, f'{path}/teams/create', {'name': 'Late Team'})
    team_id = _row(tournament, captain).team_id
    assert team_id is not None

    team_path = f'{SITE}/teams/{team_id}'
    assert f'{team_path}/join' in _get(site_app, member, team_path).get_data(
        as_text=True
    )
    _post(site_app, member, f'{team_path}/join')
    assert _row(tournament, member).team_id == team_id


def test_site_join_runs_an_overdue_opening_first(
    site_app, party, make_player, site_ticket_category, monkeypatch
):
    tournament = _site_tournament(party, status=S.DRAFT, opens=_soon())
    user = _site_player(make_player, site_ticket_category)
    _make_close_overdue(tournament, monkeypatch)

    _post(site_app, user, f'{SITE}/{tournament.id}/join')

    assert _row(tournament, user) is not None
