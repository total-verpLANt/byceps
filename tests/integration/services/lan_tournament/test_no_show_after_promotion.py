"""
tests.integration.services.lan_tournament.test_no_show_after_promotion
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A contestant who moves up from the waitlist after the end of the check-in
is no no-show.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
from uuid import uuid4

import pytest
from sqlalchemy import text, update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_checkin_service as service,
    tournament_coin_service as coins,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
    DbTournamentWaitlistEntry,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_checkin_service import (
    _audit,
    _END,
    _END_STORED,
    _join,
    _row,
    _set_end,
    _set_status,
    _team_ids,
    S,
)


PARTY_ID = PartyID('lan-party-2026-no-show-promotion')

COST = 3

MODES = [CheckinMode.EVERYONE, CheckinMode.CAPTAIN]


@pytest.fixture(scope='module', autouse=True)
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 No-show Promotion')


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'NoShowAdmin{uuid4().hex[:8]}')


@pytest.fixture(scope='module', autouse=True)
def coin_budget(party, admin):
    result = coins.set_party_coin_settings(
        party.id,
        enabled=True,
        default_coins=30,
        expected_revision=0,
        confirm_overbook=False,
        initiator=admin,
    )
    assert result.is_ok(), result.unwrap_err()


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'No-show Promotion Entry')


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    def _make():
        user = make_user()
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        return user

    return _make


def _tournament(*, mode=CheckinMode.EVERYONE, team=True, **limits):
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'No-show {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        min_players_in_team=1 if team else None,
        max_players_in_team=4 if team else None,
        details=TournamentDetails(
            checkin_mode=mode,
            no_show_rule=NoShowRule.REMOVE,
            checkin_closes_at=_END_STORED,
            waitlist_enabled=True,
        ),
        **limits,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(coin_cost=COST)
    )
    db.session.commit()
    _set_status(tournament, S.REGISTRATION_OPEN)
    return tournament


def _new_team(tournament, users):
    """Create a team the way players do; it waits if no place is free."""
    captain, *others = users
    _join(tournament, captain)
    created = tournament_team_service.create_team(
        tournament.id,
        f'Team {uuid4().hex[:8]}',
        captain.id,
        by_player=True,
    )
    assert created.is_ok(), created.unwrap_err()
    team = created.unwrap()[0]
    for user in others:
        participant = _join(tournament, user)
        joined = tournament_team_service.join_team(participant.id, team.id)
        assert joined.is_ok(), joined.unwrap_err()
    return team


def _delete_team(team):
    result = tournament_team_service.delete_team(team.id)
    assert result.is_ok(), result.unwrap_err()


def _waiting(tournament):
    return tournament_waitlist_repository.get_waiting_team_ids(tournament.id)


def _close_checkin_now(tournament):
    """End the check-in at this moment; return that end."""
    end = datetime.now(UTC)
    _set_end(tournament, end.replace(tzinfo=None))
    return end


def _bindings(tournament, users):
    return [_row(tournament, u).coin_cost_bound for u in users]


def _state(tournament):
    db.session.expire_all()
    participants = sorted(
        (str(p.id), str(p.team_id), p.coin_cost_bound)
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    )
    ledger = db.session.scalar(
        text(
            'SELECT count(*) FROM lan_tournament_coin_movements'
            ' WHERE party_id = :party_id'
        ),
        {'party_id': PARTY_ID},
    )
    return participants, _team_ids(tournament), _waiting(tournament), ledger


@contextmanager
def _record_all_signals():
    events = []

    def _receive(sender, **kwargs):
        events.append(kwargs.get('event'))

    connected = list(signals.lan_tournament_signals.values())
    for signal in connected:
        signal.connect(_receive)
    try:
        yield events
    finally:
        for signal in connected:
            signal.disconnect(_receive)


def _scenario(make_player, mode):
    """A regular no-show team, a place holder, and a waiting team."""
    tournament = _tournament(mode=mode, max_teams=2)
    absent, holder = make_player(), make_player()
    waiting_users = [make_player(), make_player()]
    _new_team(tournament, [absent])
    holder_team = _new_team(tournament, [holder])
    waiting_team = _new_team(tournament, waiting_users)
    assert _waiting(tournament) == {waiting_team.id}
    return tournament, absent, holder_team, waiting_team, waiting_users


@pytest.mark.parametrize('mode', MODES)
def test_team_promoted_after_the_check_in_is_no_no_show(make_player, mode):
    tournament, absent, holder_team, waiting_team, users = _scenario(
        make_player, mode
    )
    end = _close_checkin_now(tournament)
    _delete_team(holder_team)
    assert _waiting(tournament) == set()

    assert service.remove_no_shows(tournament.id, end) == 1

    assert _row(tournament, absent) is None
    assert _team_ids(tournament) == {waiting_team.id}
    assert [_row(tournament, u).team_id for u in users] == [waiting_team.id] * 2
    assert _bindings(tournament, users) == [COST, COST]

    before = _state(tournament)
    with _record_all_signals() as events:
        assert service.remove_no_shows(tournament.id, end) == 0
    assert _state(tournament) == before
    assert events == []


@pytest.mark.parametrize(
    ('shift', 'stays'),
    [(timedelta(0), True), (-timedelta(seconds=1), False)],
    ids=['at-the-end', 'before-the-end'],
)
def test_promotion_time_against_the_end(make_player, shift, stays):
    tournament, _, holder_team, waiting_team, users = _scenario(
        make_player, CheckinMode.EVERYONE
    )
    end = _close_checkin_now(tournament)
    _delete_team(holder_team)
    db.session.execute(
        update(DbTournamentWaitlistEntry)
        .where(DbTournamentWaitlistEntry.team_id == waiting_team.id)
        .values(closed_at=end + shift)
    )
    db.session.commit()

    assert service.remove_no_shows(tournament.id, end) == (1 if stays else 3)

    assert (waiting_team.id in _team_ids(tournament)) is stays
    assert all((_row(tournament, u) is not None) is stays for u in users)


def test_team_promoted_before_the_end_must_check_in(make_player):
    tournament, _, holder_team, waiting_team, users = _scenario(
        make_player, CheckinMode.EVERYONE
    )
    _delete_team(holder_team)
    assert _waiting(tournament) == set()

    assert service.remove_no_shows(tournament.id, _END) == 3

    assert waiting_team.id not in _team_ids(tournament)


class _Crash(BaseException):
    pass


def test_repeat_after_a_crash_keeps_the_promoted_team(make_player, monkeypatch):
    tournament = _tournament(max_teams=2)
    first, second = make_player(), make_player()
    users = [make_player(), make_player()]
    _new_team(tournament, [first])
    _new_team(tournament, [second])
    waiting_team = _new_team(tournament, users)
    end = _close_checkin_now(tournament)
    real = tournament_team_service.delete_team

    def crash(team_id, **kwargs):
        assert real(team_id, **kwargs).is_ok()
        raise _Crash

    monkeypatch.setattr(tournament_team_service, 'delete_team', crash)
    with pytest.raises(_Crash):
        service.remove_no_shows(tournament.id, end)
    monkeypatch.undo()
    assert _waiting(tournament) == set()

    assert service.remove_no_shows(tournament.id, end) == 0

    assert waiting_team.id in _team_ids(tournament)
    assert _bindings(tournament, users) == [COST, COST]
    assert len(_audit(tournament, 'participant-no-show-removed')) == 2


def test_reactivated_solo_player_promoted_after_the_end_stays(make_player):
    tournament = _tournament(team=False, max_players=1)
    returning, holder = make_player(), make_player()
    first = _join(tournament, returning)
    tournament_repository.soft_delete_participants_by_ids(
        {first.id}, datetime.now(UTC)
    )
    tournament_repository.commit_session()
    holding = _join(tournament, holder)
    queued = tournament_waitlist_service.join_waitlist(
        tournament.id, returning.id
    )
    assert queued.is_ok(), queued.unwrap_err()
    end = _close_checkin_now(tournament)
    left = tournament_participant_service.leave_tournament(
        tournament.id, holding.id
    )
    assert left.is_ok(), left.unwrap_err()
    assert _row(tournament, returning).id == first.id

    assert service.remove_no_shows(tournament.id, end) == 0

    assert _row(tournament, returning).coin_cost_bound == COST
    row = _row(tournament, returning)
    assert row.created_at > end.replace(tzinfo=None)
