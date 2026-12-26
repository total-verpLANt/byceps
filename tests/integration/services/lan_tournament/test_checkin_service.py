"""
tests.integration.services.lan_tournament.test_checkin_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the check-in service and the no-show removal against the real
database.
"""

from dataclasses import replace
from datetime import datetime, timedelta, UTC
from threading import Barrier, Thread
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_checkin_service as service,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_schedule_domain_service as schedule_domain,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.models import TournamentStatus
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
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.uuid import generate_uuid7


PARTY_ID = PartyID('lan-party-2026-checkin-service')

S = TournamentStatus

# The end of the check-in of every tournament here, after every join.
_END = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
_END_STORED = _END.replace(tzinfo=None)


@pytest.fixture(scope='module', autouse=True)
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Check-in Service')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Check-in Service Entry')


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    """Make a user with a ticket, checked in at the party if `on_site`."""

    def _make(*, on_site=False):
        user = make_user()
        ticket = ticket_creation_service.create_ticket(
            ticket_category, user, user=user
        )
        if on_site:
            db.session.get(DbTicket, ticket.id).user_checked_in = True
            db.session.commit()
        return user

    return _make


def _tournament(
    *,
    mode=CheckinMode.EVERYONE,
    rule=NoShowRule.REMOVE,
    team=False,
    min_in_team=None,
    max_players=None,
    max_teams=None,
    onsite_only=False,
    opens=None,
    closes=_END_STORED,
):
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Check-in {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        min_players_in_team=min_in_team,
        max_players_in_team=4 if team else None,
        max_players=max_players,
        max_teams=max_teams,
        details=TournamentDetails(
            checkin_mode=mode,
            no_show_rule=rule,
            onsite_only=onsite_only,
            checkin_opens_at=opens,
            checkin_closes_at=closes,
        ),
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    return tournament


def _set_status(tournament, status):
    result = tournament_service.change_status(tournament.id, status)
    assert result.is_ok(), result.unwrap_err()


def _join(tournament, user):
    sign_up = (
        tournament_participant_service.admin_add_participant
        if tournament.contestant_type == ContestantType.TEAM
        else tournament_participant_service.join_tournament
    )
    result = sign_up(tournament.id, user.id)
    assert result.is_ok(), result.unwrap_err()
    participant, _ = result.unwrap()
    return participant


def _team(tournament, admin, users):
    result = tournament_team_service.admin_create_team_with_members(
        tournament.id,
        f'Team {uuid4().hex[:8]}',
        [u.id for u in users],
        initiator=admin,
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _row(tournament, user):
    db.session.expire_all()
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _checked(tournament, *users):
    return [_row(tournament, u).checked_in_at is not None for u in users]


def _audit(tournament, event_type):
    return [
        entry
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if entry.event_type == event_type
    ]


def _count(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _due():
    """Return the end of the check-in, as the removal gets it."""
    return _END


def test_solo_check_in_and_undo(make_player):
    tournament = _tournament()
    user, other = make_player(), make_player()
    _join(tournament, user)
    _join(tournament, other)

    assert _count(service.check_in(tournament.id, user.id)) == 1
    row = _row(tournament, user)
    assert row.checked_in_by == user.id
    assert _checked(tournament, user, other) == [True, False]
    assert _count(service.check_in(tournament.id, user.id)) == 0
    assert _row(tournament, user).checked_in_at == row.checked_in_at
    assert len(_audit(tournament, 'participant-checked-in')) == 1

    assert _count(service.undo_check_in(tournament.id, user.id)) == 1
    assert _checked(tournament, user) == [False]
    assert _count(service.undo_check_in(tournament.id, user.id)) == 0
    assert len(_audit(tournament, 'participant-check-in-undone')) == 1


def test_captain_checks_in_the_team(make_player, admin_user):
    tournament = _tournament(mode=CheckinMode.CAPTAIN, team=True)
    captain, member, late = make_player(), make_player(), make_player()
    team = _team(tournament, admin_user, [captain, member])

    assert _count(service.check_in(tournament.id, captain.id)) == 2
    assert _checked(tournament, captain, member) == [True, True]

    _join(tournament, late)
    joined = tournament_team_service.admin_add_member(
        team.id, late.id, initiator_id=admin_user.id
    )
    assert joined.is_ok(), joined.unwrap_err()
    assert _count(service.check_in(tournament.id, captain.id)) == 1
    assert _count(service.check_in(tournament.id, captain.id)) == 0
    assert len(_audit(tournament, 'participant-checked-in')) == 2

    assert _count(service.undo_check_in(tournament.id, captain.id)) == 3
    assert _checked(tournament, captain, member, late) == [False] * 3


def test_captain_mode_player_without_team_checks_in_alone(make_player):
    tournament = _tournament(mode=CheckinMode.CAPTAIN, team=True)
    user = make_player()
    _join(tournament, user)

    assert _count(service.check_in(tournament.id, user.id)) == 1


def test_member_is_refused_in_captain_mode(make_player, admin_user):
    tournament = _tournament(mode=CheckinMode.CAPTAIN, team=True)
    captain, member = make_player(), make_player()
    _team(tournament, admin_user, [captain, member])

    refused = service.check_in(tournament.id, member.id)
    assert refused.unwrap_err() == service.NOT_CAPTAIN_ERROR
    assert _checked(tournament, captain, member) == [False, False]

    _count(service.check_in(tournament.id, captain.id))
    refused = service.undo_check_in(tournament.id, member.id)
    assert refused.unwrap_err() == service.NOT_CAPTAIN_UNDO_ERROR
    assert _checked(tournament, captain, member) == [True, True]


def test_everyone_mode_counts_members(make_player, admin_user):
    tournament = _tournament(team=True, min_in_team=2)
    captain, member, third = (make_player() for _ in range(3))
    _team(tournament, admin_user, [captain, member, third])

    assert _count(service.check_in(tournament.id, member.id)) == 1
    assert _checked(tournament, captain, member, third) == [False, True, False]
    assert _count(service.check_in(tournament.id, third.id)) == 1
    assert _count(service.undo_check_in(tournament.id, member.id)) == 1
    assert _checked(tournament, captain, member, third) == [False, False, True]


def test_unregistered_user_is_refused(make_player):
    tournament = _tournament()

    refused = service.check_in(tournament.id, make_player().id)

    assert refused.unwrap_err() == service.NOT_REGISTERED_ERROR


@pytest.mark.parametrize('action', [service.check_in, service.undo_check_in])
def test_check_in_outside_the_window_is_refused(make_player, action):
    now = datetime.now(UTC).replace(tzinfo=None)
    tournament = _tournament(opens=now + timedelta(hours=1))
    user = make_player()
    _join(tournament, user)

    refused = action(tournament.id, user.id)

    assert refused.unwrap_err() == 'Check-in has not started yet.'


def test_onsite_only_refuses_and_names_the_missing(make_player, admin_user):
    tournament = _tournament(
        mode=CheckinMode.CAPTAIN, team=True, onsite_only=True
    )
    captain = make_player(on_site=True)
    present, absent = make_player(on_site=True), make_player()
    _team(tournament, admin_user, [captain, present, absent])

    refused = service.check_in(tournament.id, captain.id)

    assert refused.unwrap_err() == service.TEAM_NOT_ON_SITE_ERROR
    assert _checked(tournament, captain, present, absent) == [False] * 3
    assert service.get_missing_on_site(
        PARTY_ID, [captain.id, present.id, absent.id]
    ) == {absent.id}


def test_onsite_only_in_everyone_mode_judges_the_user_alone(make_player):
    tournament = _tournament(onsite_only=True)
    present, absent = make_player(on_site=True), make_player()
    _join(tournament, present)
    _join(tournament, absent)

    assert _count(service.check_in(tournament.id, present.id)) == 1
    refused = service.check_in(tournament.id, absent.id)
    assert refused.unwrap_err() == service.NOT_ON_SITE_ERROR


def test_orga_overrides_window_and_onsite(make_player, admin_user):
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    tournament = _tournament(onsite_only=True)
    first, second = make_player(), make_player()
    ids = [_join(tournament, u).id for u in (first, second)]
    _set_end(tournament, past)
    _set_status(tournament, S.REGISTRATION_CLOSED)

    args = (tournament.id, [str(i) for i in ids], True, admin_user.id)
    assert _count(service.set_by_orga(*args)) == 2
    assert _row(tournament, first).checked_in_by == admin_user.id
    assert _count(service.set_by_orga(*args)) == 0
    entries = _audit(tournament, 'participant-checked-in')
    assert [e.initiator_id for e in entries] == [admin_user.id]
    assert sorted(entries[0].data['participant_ids']) == sorted(
        str(i) for i in ids
    )

    cleared = service.set_by_orga(tournament.id, ids[:1], False, admin_user.id)
    assert _count(cleared) == 1
    assert _checked(tournament, first, second) == [False, True]


@pytest.mark.parametrize('kind', ['other', 'unknown', 'removed'])
def test_foreign_participant_is_refused(make_player, admin_user, kind):
    tournament, other = _tournament(), _tournament()
    own = _join(tournament, make_player())
    if kind == 'other':
        foreign_id = _join(other, make_player()).id
    elif kind == 'unknown':
        foreign_id = generate_uuid7()
    else:
        foreign_id = _join(tournament, make_player()).id
        _set_status(tournament, S.REGISTRATION_CLOSED)
        removed = tournament_participant_service.admin_remove_participant(
            tournament.id, foreign_id, initiator=admin_user
        )
        assert removed.is_ok(), removed.unwrap_err()

    refused = service.set_by_orga(
        tournament.id, [own.id, foreign_id], True, admin_user.id
    )

    assert refused.unwrap_err() == service.FOREIGN_PARTICIPANT_ERROR
    db.session.expire_all()
    rows = tournament_repository.get_participants_for_tournament(tournament.id)
    assert all(p.checked_in_at is None for p in rows)
    assert not _audit(tournament, 'participant-checked-in')


def test_orga_is_refused_without_check_in_or_after_start(
    make_player, admin_user
):
    off = _tournament(mode=CheckinMode.OFF)
    participant = _join(off, make_player())
    refused = service.set_by_orga(off.id, [participant.id], True, admin_user.id)
    assert refused.unwrap_err() == 'This tournament has no check-in.'

    running = _tournament()
    participant = _join(running, make_player())
    _set_status(running, S.REGISTRATION_CLOSED)
    _set_status(running, S.ONGOING)
    refused = service.set_by_orga(
        running.id, [participant.id], True, admin_user.id
    )
    assert refused.unwrap_err() == (
        'Check-in is not possible in this tournament status.'
    )


def test_no_shows_are_removed_and_waitlist_moves_up(make_player):
    tournament = _tournament(max_players=2)
    present, absent, waiting = (make_player() for _ in range(3))
    _join(tournament, present)
    _join(tournament, absent)
    queued = tournament_waitlist_service.join_waitlist(
        tournament.id, waiting.id
    )
    assert queued.is_ok(), queued.unwrap_err()
    _count(service.check_in(tournament.id, present.id))
    _set_status(tournament, S.REGISTRATION_CLOSED)

    # A closing time in the future must still spare who moves up.
    assert service.remove_no_shows(tournament.id, _due()) == 1

    assert _row(tournament, absent) is None
    assert _row(tournament, present) is not None
    assert _row(tournament, waiting) is not None
    entries = _audit(tournament, 'participant-no-show-removed')
    assert [e.data['user_id'] for e in entries] == [str(absent.id)]
    assert entries[0].initiator_id is None


@pytest.mark.parametrize('min_in_team', [None, 3])
def test_no_show_team_is_removed_completely(
    make_player, admin_user, min_in_team
):
    tournament = _tournament(team=True, min_in_team=min_in_team)
    captain, member, third = (make_player() for _ in range(3))
    _team(tournament, admin_user, [captain, member, third])
    _count(service.check_in(tournament.id, captain.id))
    handovers = []

    def record(sender, *, event):
        handovers.append(event)

    signals.captain_transferred.connect(record)
    try:
        assert service.remove_no_shows(tournament.id, _due()) == 3
    finally:
        signals.captain_transferred.disconnect(record)

    assert [_row(tournament, u) for u in (captain, member, third)] == [None] * 3
    assert not handovers


@pytest.mark.parametrize('blocker', ['orga-rule', 'matches', 'ongoing'])
def test_no_removal_with_matches_or_orga_rule(make_player, blocker):
    rule = (
        NoShowRule.ORGA_DECIDES if blocker == 'orga-rule' else NoShowRule.REMOVE
    )
    tournament = _tournament(rule=rule)
    user = make_player()
    _join(tournament, user)
    if blocker == 'matches':
        _add_match(tournament)
    elif blocker == 'ongoing':
        _set_status(tournament, S.REGISTRATION_CLOSED)
        _set_status(tournament, S.ONGOING)

    assert service.remove_no_shows(tournament.id, _due()) == 0

    assert _row(tournament, user) is not None


def _add_match(tournament):
    now = datetime.now(UTC).replace(tzinfo=None)
    db.session.add(
        DbTournamentMatch(
            generate_uuid7(), tournament.id, now, match_order=0, round=0
        )
    )
    db.session.commit()


def _after_first_removal(monkeypatch, action):
    """Run `action` once, right after the first removal committed."""
    real = tournament_participant_service.admin_remove_participant
    calls = []

    def wrapper(tournament_id, participant_id, **kwargs):
        result = real(tournament_id, participant_id, **kwargs)
        calls.append(participant_id)
        if len(calls) == 1:
            action(participant_id)
        return result

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', wrapper
    )


def test_check_in_during_the_removal_is_kept(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament()
    ids = [_join(tournament, make_player()).id for _ in range(3)]
    spared = []

    def orga_checks_in(removed_id):
        spared.append(next(i for i in ids if i != removed_id))
        _count(service.set_by_orga(tournament.id, spared, True, admin_user.id))

    _after_first_removal(monkeypatch, orga_checks_in)

    assert service.remove_no_shows(tournament.id, _due()) == 2

    rows = tournament_repository.get_participants_for_tournament(tournament.id)
    assert [p.id for p in rows] == spared


def test_member_who_checks_in_during_the_removal_is_kept(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament(team=True)
    users = [make_player() for _ in range(3)]
    _team(tournament, admin_user, users)
    ids = [_row(tournament, u).id for u in users]
    spared = []

    def orga_checks_in(removed_id):
        spared.append(next(i for i in ids if i != removed_id))
        _count(service.set_by_orga(tournament.id, spared, True, admin_user.id))

    _after_first_removal(monkeypatch, orga_checks_in)

    # The team stays short, but the one who checked in stays.
    assert service.remove_no_shows(tournament.id, _due()) == 2

    rows = tournament_repository.get_participants_for_tournament(tournament.id)
    assert [p.id for p in rows] == spared


@pytest.mark.parametrize('change', ['match', 'rule'])
def test_each_removal_checks_again(make_player, monkeypatch, change):
    tournament = _tournament()
    _join(tournament, make_player())
    _join(tournament, make_player())

    def block(removed_id):
        if change == 'match':
            _add_match(tournament)
        else:
            _set_status(tournament, S.REGISTRATION_CLOSED)
            _set_status(tournament, S.ONGOING)

    _after_first_removal(monkeypatch, block)

    assert service.remove_no_shows(tournament.id, _due()) == 1


def _set_end(tournament, closes):
    current = tournament_repository.get_tournament(tournament.id, fresh=True)
    result = tournament_service.update_tournament(
        current.id,
        name=current.name,
        contestant_type=current.contestant_type,
        max_players_in_team=current.max_players_in_team,
        details=replace(current.details, checkin_closes_at=closes),
    )
    assert result.is_ok(), result.unwrap_err()


@pytest.mark.parametrize(
    ('shift', 'removed'),
    [
        (timedelta(hours=1), 1),
        (None, 1),
        (timedelta(0), 3),
        (-timedelta(minutes=1), 3),
    ],
    ids=['later', 'removed', 'equal', 'earlier'],
)
def test_end_moved_during_the_removal(make_player, monkeypatch, shift, removed):
    tournament = _tournament()
    for _ in range(3):
        _join(tournament, make_player())
    closes = None if shift is None else (_END + shift).replace(tzinfo=None)
    _after_first_removal(monkeypatch, lambda _: _set_end(tournament, closes))

    assert service.remove_no_shows(tournament.id, _due()) == removed

    rows = tournament_repository.get_participants_for_tournament(tournament.id)
    assert len(rows) == 3 - removed


def test_emptied_team_stays_once_the_end_is_moved(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament(team=True)
    team = _team(tournament, admin_user, [make_player()])
    later = (_END + timedelta(hours=1)).replace(tzinfo=None)
    _after_removals(monkeypatch, 1, lambda: _set_end(tournament, later))

    assert service.remove_no_shows(tournament.id, _due()) == 1

    assert team.id in _team_ids(tournament)


@pytest.mark.parametrize('failure', ['err', 'exception'])
def test_removal_goes_on_after_one_failure(make_player, monkeypatch, failure):
    tournament = _tournament()
    users = [make_player(), make_player(), make_player()]
    ids = [_join(tournament, u).id for u in users]
    real = tournament_participant_service.admin_remove_participant

    def flaky(tournament_id, participant_id, **kwargs):
        if participant_id != ids[0]:
            return real(tournament_id, participant_id, **kwargs)
        if failure == 'exception':
            raise RuntimeError('boom')
        tournament_repository.rollback_session()
        return service.Err('boom')

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', flaky
    )

    failed = []
    assert service.remove_no_shows(tournament.id, _due(), failed) == 2

    assert failed == [ids[0]]
    assert _row(tournament, users[0]) is not None
    entries = _audit(tournament, 'participant-no-show-removed')
    assert str(ids[0]) not in [e.data['participant_id'] for e in entries]
    assert len(entries) == 2


def test_rejoin_resets_the_check_in(make_player):
    tournament = _tournament()
    user = make_player()
    participant = _join(tournament, user)
    _count(service.check_in(tournament.id, user.id))
    left = tournament_participant_service.leave_tournament(
        tournament.id, participant.id
    )
    assert left.is_ok(), left.unwrap_err()

    _join(tournament, user)

    assert _checked(tournament, user) == [False]


def test_team_move_clears_the_check_in(make_player, admin_user):
    tournament = _tournament(team=True)
    captain, mover = make_player(), make_player()
    team = _team(tournament, admin_user, [captain])
    _join(tournament, mover)
    _count(service.check_in(tournament.id, mover.id))

    # The move that a substitution makes.
    tournament_repository.lock_tournament_for_update(tournament.id)
    tournament_participant_service._attach_member_flush(
        tournament, team, mover.id, now=datetime.now(UTC)
    )
    tournament_repository.commit_session()

    assert _row(tournament, mover).team_id == team.id
    assert _checked(tournament, mover) == [False]


def _team_ids(tournament):
    db.session.expire_all()
    return {
        t.id
        for t in tournament_repository.get_teams_for_tournament(tournament.id)
    }


def _after_removals(monkeypatch, number, action):
    """Run `action` once, after that many removals committed."""
    real = tournament_participant_service.admin_remove_participant
    calls = []

    def wrapper(tournament_id, participant_id, **kwargs):
        result = real(tournament_id, participant_id, **kwargs)
        calls.append(participant_id)
        if len(calls) == number:
            action()
        return result

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', wrapper
    )


def test_emptied_team_is_deleted_and_frees_its_slot(make_player, admin_user):
    tournament = _tournament(team=True, max_teams=1)
    team = _team(tournament, admin_user, [make_player(), make_player()])

    assert service.remove_no_shows(tournament.id, _due()) == 2

    assert team.id not in _team_ids(tournament)
    _team(tournament, admin_user, [make_player()])


def test_team_joined_meanwhile_is_kept(make_player, admin_user, monkeypatch):
    tournament = _tournament(team=True)
    team = _team(tournament, admin_user, [make_player(), make_player()])
    joiner = make_player()

    def join():
        _join(tournament, joiner)
        joined = tournament_team_service.admin_add_member(
            team.id, joiner.id, initiator_id=admin_user.id
        )
        assert joined.is_ok(), joined.unwrap_err()

    _after_removals(monkeypatch, 2, join)

    assert service.remove_no_shows(tournament.id, _due()) == 2

    assert team.id in _team_ids(tournament)
    assert _row(tournament, joiner).team_id == team.id


def test_team_that_was_empty_before_is_kept(make_player, admin_user):
    tournament = _tournament(team=True)
    user = make_player()
    empty = _team(tournament, admin_user, [user])
    removed = tournament_participant_service.admin_remove_participant(
        tournament.id,
        _row(tournament, user).id,
        initiator=admin_user,
        delete_emptied_team=False,
    )
    assert removed.is_ok(), removed.unwrap_err()
    gone = _team(tournament, admin_user, [make_player()])

    assert service.remove_no_shows(tournament.id, _due()) == 1

    assert _team_ids(tournament) == {empty.id}
    assert gone.id != empty.id


def test_emptied_team_stays_once_matches_exist(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament(team=True)
    team = _team(tournament, admin_user, [make_player()])
    _after_removals(monkeypatch, 1, lambda: _add_match(tournament))

    assert service.remove_no_shows(tournament.id, _due()) == 1

    assert team.id in _team_ids(tournament)


@pytest.mark.parametrize('failure', ['err', 'exception'])
def test_team_deletion_goes_on_after_one_failure(
    make_player, admin_user, monkeypatch, failure
):
    tournament = _tournament(team=True)
    for _ in range(2):
        _team(tournament, admin_user, [make_player()])
    real = tournament_team_service.delete_team
    calls = []

    def flaky(team_id, **kwargs):
        calls.append(team_id)
        if len(calls) > 1:
            return real(team_id, **kwargs)
        if failure == 'exception':
            raise RuntimeError('boom')
        tournament_repository.rollback_session()
        return service.Err('boom')

    monkeypatch.setattr(tournament_team_service, 'delete_team', flaky)

    assert service.remove_no_shows(tournament.id, _due()) == 2

    assert _team_ids(tournament) == {calls[0]}


@pytest.mark.parametrize('path', ['admin_add_member', 'join_team'])
def test_joining_a_team_clears_the_check_in(make_player, admin_user, path):
    tournament = _tournament(mode=CheckinMode.CAPTAIN, team=True)
    captain, loose = make_player(), make_player()
    team = _team(tournament, admin_user, [captain])
    participant = _join(tournament, loose)
    _count(service.check_in(tournament.id, loose.id))

    if path == 'admin_add_member':
        joined = tournament_team_service.admin_add_member(
            team.id, loose.id, initiator_id=admin_user.id
        )
    else:
        joined = tournament_team_service.join_team(participant.id, team.id)
    assert joined.is_ok(), joined.unwrap_err()

    assert _row(tournament, loose).team_id == team.id
    assert _checked(tournament, captain, loose) == [False, False]
    assert service.remove_no_shows(tournament.id, _due()) == 2


def test_update_without_team_change_keeps_the_check_in(make_player, admin_user):
    tournament = _tournament(team=True)
    user = make_player()
    _team(tournament, admin_user, [user])
    _count(service.check_in(tournament.id, user.id))
    before = _row(tournament, user)

    tournament_repository.update_participant_flush(
        replace(before, substitute_player=True, team_id=str(before.team_id))
    )
    tournament_repository.commit_session()

    after = _row(tournament, user)
    assert after.substitute_player
    assert after.checked_in_at == before.checked_in_at
    assert after.checked_in_by == user.id


def _run_together(app, *calls):
    barrier = Barrier(len(calls))
    results = [None] * len(calls)

    def run(index, call):
        with app.app_context():
            barrier.wait(timeout=30)
            try:
                results[index] = call()
            finally:
                db.session.remove()

    db.session.commit()
    threads = [
        Thread(target=run, args=(i, call)) for i, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


def test_parallel_check_ins_count_once(make_player, admin_app):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)

    def call():
        return _count(service.check_in(tournament.id, user.id))

    assert sorted(_run_together(admin_app, call, call)) == [0, 1]
    assert len(_audit(tournament, 'participant-checked-in')) == 1


def test_check_in_against_removal_is_consistent(make_player, admin_app):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    due_at = _due()

    checked, removed = _run_together(
        admin_app,
        lambda: service.check_in(tournament.id, user.id),
        lambda: service.remove_no_shows(tournament.id, due_at),
    )

    # Either the check-in came first and protects, or the user is gone.
    assert checked.is_ok() == (removed == 0)
    assert (_row(tournament, user) is not None) == checked.is_ok()


@pytest.mark.parametrize('writer', ['check_in', 'undo', 'orga', 'removal'])
def test_writers_wait_for_the_tournament_lock(
    make_player, admin_app, admin_user, writer
):
    tournament = _tournament()
    user = make_player()
    participant_id = _join(tournament, user).id
    if writer == 'undo':
        _count(service.check_in(tournament.id, user.id))
    calls = {
        'check_in': lambda: service.check_in(tournament.id, user.id),
        'undo': lambda: service.undo_check_in(tournament.id, user.id),
        'orga': lambda: service.set_by_orga(
            tournament.id, [participant_id], True, admin_user.id
        ),
        'removal': lambda: service.remove_no_shows(tournament.id, _due()),
    }

    def run():
        with admin_app.app_context():
            try:
                calls[writer]()
            finally:
                db.session.remove()

    db.session.commit()
    thread = Thread(target=run)
    with db.engine.connect() as connection:
        connection.execute(
            text('SELECT id FROM lan_tournaments WHERE id = :id FOR UPDATE'),
            {'id': str(tournament.id)},
        )
        thread.start()
        thread.join(timeout=1)
        waited = thread.is_alive()
        connection.rollback()
    thread.join(timeout=60)

    assert waited
    assert not thread.is_alive()


def test_created_at_is_naive_utc_whatever_the_session_zone(make_player):
    tournament = _tournament()
    user = make_player()
    joined_at = datetime.now(UTC).replace(microsecond=0)

    def write():
        db.session.execute(text("SET LOCAL TIME ZONE 'Europe/Berlin'"))
        participant = (
            tournament_participant_service._create_or_reactivate_participant(
                tournament.id,
                user.id,
                substitute_player=False,
                team_id=None,
                now=joined_at,
            )
        )
        tournament_repository.commit_session()
        assert participant.created_at == joined_at
        return participant.id

    def stored():
        row = _row(tournament, user)
        no_shows = schedule_domain.no_shows(
            tournament_repository.get_tournament(tournament.id),
            [row],
            joined_at + timedelta(minutes=1),
        )
        return row.created_at, len(no_shows)

    expected = (joined_at.replace(tzinfo=None), 1)

    participant_id = write()
    assert stored() == expected

    tournament_repository.soft_delete_participants_by_ids(
        {participant_id}, joined_at
    )
    tournament_repository.commit_session()

    assert write() == participant_id
    assert stored() == expected


def test_orga_removal_deletes_the_emptied_team(make_player, admin_user):
    tournament = _tournament(team=True)
    user = make_player()
    team = _team(tournament, admin_user, [user])

    removed = tournament_participant_service.admin_remove_participant(
        tournament.id, _row(tournament, user).id, initiator=admin_user
    )

    assert removed.is_ok(), removed.unwrap_err()
    assert team.id not in _team_ids(tournament)


def test_removed_no_show_team_gives_its_place_to_the_queue(
    make_player, admin_user
):
    tournament = _tournament(team=True, max_teams=1)
    team = _team(tournament, admin_user, [make_player()])
    captain = make_player(on_site=True)
    _join(tournament, captain)
    created = tournament_team_service.create_team(
        tournament.id,
        f'Team {uuid4().hex[:8]}',
        captain.id,
        by_player=True,
    )
    assert created.is_ok(), created.unwrap_err()
    waiting = created.unwrap()[0]
    assert waiting.id not in _team_ids(tournament)

    left, deleted = [], []

    def _left(sender, *, event):
        left.append(event.participant_id)

    def _deleted(sender, *, event):
        deleted.append(event.team_id)

    signals.participant_left.connect(_left)
    signals.team_deleted.connect(_deleted)
    try:
        assert service.remove_no_shows(tournament.id, _due()) == 1
    finally:
        signals.participant_left.disconnect(_left)
        signals.team_deleted.disconnect(_deleted)

    # The no-show leaves once, and the emptied team goes once.
    assert len(left) == 1
    assert deleted == [team.id]
    assert _team_ids(tournament) == {waiting.id}
    assert tournament_repository.find_team(team.id) is None
    assert _row(tournament, captain).team_id == waiting.id
