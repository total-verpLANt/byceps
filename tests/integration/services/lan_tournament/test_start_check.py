"""
tests.integration.services.lan_tournament.test_start_check
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the start check against the real database.
"""

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import text, update
from sqlalchemy.exc import OperationalError

from byceps.database import db
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    signals,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_start_check_service as service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.result import Err


PARTY_ID = PartyID('lan-party-2026-start-check')
OTHER_PARTY_ID = PartyID('lan-party-2026-start-check-other')

S = TournamentStatus
R = service.MissingReason


@pytest.fixture(scope='module', autouse=True)
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Start Check')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party 2026 Start Check B')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Start Check Entry')


@pytest.fixture(scope='module')
def other_ticket_category(make_ticket_category, other_party):
    return make_ticket_category(other_party.id, 'Start Check B Entry')


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    """Make a user with a ticket, checked in at the party if `on_site`."""

    def _make(*, on_site=False):
        user = make_user(f'StartCheck{uuid4().hex[:8]}')
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        if on_site:
            _update_tickets(user, user_checked_in=True)
        return user

    return _make


def _update_tickets(user, **values):
    db.session.execute(
        update(DbTicket)
        .where(DbTicket.party_id == PARTY_ID, DbTicket.used_by_id == user.id)
        .values(**values)
    )
    db.session.commit()


def _check_in(user):
    _update_tickets(user, user_checked_in=True)


def _revoke(user):
    _update_tickets(user, revoked=True)


def _tournament(*, team=False, max_players=None, max_teams=None, **kwargs):
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Start check {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        min_players_in_team=1 if team else None,
        max_players_in_team=4 if team else None,
        max_players=max_players,
        max_teams=max_teams,
        **kwargs,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _set_status(tournament, status):
    result = tournament_service.change_status(tournament.id, status)
    assert result.is_ok(), result.unwrap_err()


def _write_status(tournament, status):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _join(tournament, *users):
    for user in users:
        result = tournament_participant_service.admin_add_participant(
            tournament.id, user.id
        )
        assert result.is_ok(), result.unwrap_err()


def _team(tournament, admin, name, users):
    result = tournament_team_service.admin_create_team_with_members(
        tournament.id,
        name,
        [u.id for u in users],
        initiator=admin,
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _player_ids(tournament):
    db.session.expire_all()
    return {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }


def _participant(tournament, user):
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _missing(tournament):
    return service.get_missing_at_event(tournament)


def _listed(missing):
    return [(m.user.id, m.team_name, m.reason) for m in missing]


def _removal_entries(tournament):
    return [
        entry
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if entry.event_type == 'participant-removed'
    ]


def _outcome(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _is_locked(tournament):
    """Tell from a second connection if the tournament row is locked."""
    stmt = text(
        'SELECT id FROM lan_tournaments WHERE id = :id FOR UPDATE NOWAIT'
    )
    with db.engine.connect() as connection:
        try:
            connection.execute(stmt, {'id': str(tournament.id)})
        except OperationalError:
            return True
    return False


def _remove_then(monkeypatch, after):
    """Run `after` once, right after the first removal committed."""
    real = tournament_participant_service.admin_remove_participant
    calls = []

    def _wrapped(*args, **kwargs):
        result = real(*args, **kwargs)
        if not calls:
            after()
        calls.append(args)
        return result

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', _wrapped
    )
    return calls


def test_lists_no_ticket_and_not_checked_in(
    make_player, make_user, other_ticket_category, admin_user
):
    tournament = _tournament(
        team=True,
        max_teams=2,
        details=TournamentDetails(waitlist_enabled=True),
    )
    ready, unchecked = make_player(on_site=True), make_player()
    ticketless, elsewhere = make_player(on_site=True), make_player()
    swapped_out, loner = make_player(), make_player()
    waiting = make_player()

    _team(tournament, admin_user, 'Zulu', [ready, unchecked])
    _team(
        tournament,
        admin_user,
        'alpha',
        [ticketless, elsewhere, swapped_out],
    )
    _join(tournament, loner)
    created = tournament_team_service.create_team(
        tournament.id, 'Waiting', waiting.id, by_player=True
    )
    assert created.is_ok(), created.unwrap_err()
    waiting_team_id = created.unwrap()[0].id
    assert waiting_team_id in (
        tournament_waitlist_repository.get_waiting_team_ids(tournament.id)
    )

    _revoke(ticketless)
    _revoke(elsewhere)
    # A checked-in ticket of another party counts for nothing.
    foreign_ticket = ticket_creation_service.create_ticket(
        other_ticket_category, elsewhere, user=elsewhere
    )
    db.session.get(DbTicket, foreign_ticket.id).user_checked_in = True
    db.session.commit()
    # A substitution soft-deletes the outgoing member.
    tournament_repository.soft_delete_participants_by_ids(
        {_participant(tournament, swapped_out).id},
        tournament_repository.get_operation_time(),
    )
    db.session.commit()

    missing = _missing(tournament)

    by_name = sorted(
        [ticketless, elsewhere], key=lambda u: u.screen_name.casefold()
    )
    assert _listed(missing) == [
        (loner.id, None, R.NOT_CHECKED_IN),
        (by_name[0].id, 'alpha', R.NO_TICKET),
        (by_name[1].id, 'alpha', R.NO_TICKET),
        (unchecked.id, 'Zulu', R.NOT_CHECKED_IN),
    ]
    assert missing[0].user.screen_name == loner.screen_name
    assert R.NO_TICKET == 'no_ticket'
    assert R.NOT_CHECKED_IN == 'not_checked_in'


def test_nobody_missing_gives_an_empty_list(make_player):
    tournament = _tournament()
    _join(tournament, make_player(on_site=True))

    assert _missing(tournament) == []


def test_remove_only_still_missing(make_player, admin_user):
    tournament = _tournament()
    absent, late = make_player(), make_player()
    unlisted, present = make_player(), make_player(on_site=True)
    outsider = make_player()
    _join(tournament, absent, late, unlisted, present)
    shown = [m.user.id for m in _missing(tournament)]
    assert set(shown) == {absent.id, late.id, unlisted.id}

    _check_in(late)
    result = service.remove_missing(
        tournament.id,
        [str(absent.id), late.id, present.id, outsider.id],
        admin_user,
    )

    assert not _is_locked(tournament)
    assert _outcome(result) == service.RemovalOutcome(1, 2, ())
    assert _player_ids(tournament) == {late.id, unlisted.id, present.id}
    [entry] = _removal_entries(tournament)
    assert entry.initiator_id == admin_user.id
    assert entry.data['user_id'] == str(absent.id)


def test_player_who_checks_in_during_the_removal_stays(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament()
    first, second = make_player(), make_player()
    _join(tournament, first, second)
    calls = _remove_then(monkeypatch, lambda: _check_in(second))

    result = service.remove_missing(
        tournament.id, [first.id, second.id], admin_user
    )

    assert _outcome(result) == service.RemovalOutcome(1, 1, ())
    assert len(calls) == 1
    assert _player_ids(tournament) == {second.id}


def test_each_removal_starts_under_the_tournament_lock(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament()
    first, second = make_player(), make_player()
    _join(tournament, first, second)
    real = tournament_participant_service.admin_remove_participant
    locked = []

    def _wrapped(*args, **kwargs):
        locked.append(_is_locked(tournament))
        return real(*args, **kwargs)

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', _wrapped
    )

    result = service.remove_missing(
        tournament.id, [first.id, second.id], admin_user
    )

    assert _outcome(result) == service.RemovalOutcome(2, 0, ())
    assert locked == [True, True]


def test_removes_captains_last(make_player, admin_user):
    tournament = _tournament(team=True)
    captain, member = make_player(), make_player()
    team = _team(tournament, admin_user, 'Gone', [captain, member])
    assert team.captain_user_id == captain.id

    handovers = []

    def _on_handover(sender, *, event):
        handovers.append(event)

    signals.captain_transferred.connect(_on_handover, weak=False)
    try:
        result = service.remove_missing(
            tournament.id, [captain.id, member.id], admin_user
        )
    finally:
        signals.captain_transferred.disconnect(_on_handover)

    assert _outcome(result) == service.RemovalOutcome(2, 0, ())
    assert handovers == []
    assert [e.data['user_id'] for e in _removal_entries(tournament)] == [
        str(member.id),
        str(captain.id),
    ]
    assert tournament_repository.get_teams_for_tournament(tournament.id) == []


@pytest.mark.parametrize(
    'status', [S.ONGOING, S.PAUSED, S.COMPLETED, S.CANCELLED, S.DRAFT]
)
def test_removal_is_refused_outside_registration(
    make_player, admin_user, status
):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    _write_status(tournament, status)

    result = service.remove_missing(tournament.id, [user.id], admin_user)

    assert result == Err(service.REMOVAL_STATUS_ERROR)
    assert _player_ids(tournament) == {user.id}


def test_start_during_the_removal_stops_it(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament()
    first, second = make_player(), make_player()
    _join(tournament, first, second)
    _remove_then(monkeypatch, lambda: _write_status(tournament, S.ONGOING))

    result = service.remove_missing(
        tournament.id, [first.id, second.id], admin_user
    )

    assert _outcome(result) == service.RemovalOutcome(
        1, 0, ((second.id, service.REMOVAL_STATUS_ERROR),)
    )
    assert _player_ids(tournament) == {second.id}


@pytest.mark.parametrize(
    ('failure', 'msgid'),
    [
        (lambda: Err('Participant not found.'), 'Participant not found.'),
        (None, service.REMOVAL_FAILED_ERROR),
    ],
    ids=['error', 'exception'],
)
def test_failed_removal_is_reported_and_the_others_go(
    make_player, admin_user, monkeypatch, failure, msgid
):
    tournament = _tournament()
    broken, fine = make_player(), make_player()
    _join(tournament, broken, fine)
    broken_id = _participant(tournament, broken).id
    real = tournament_participant_service.admin_remove_participant

    def _wrapped(tournament_id, participant_id, **kwargs):
        if participant_id != broken_id:
            return real(tournament_id, participant_id, **kwargs)
        if failure is None:
            raise RuntimeError('boom')
        return failure()

    monkeypatch.setattr(
        tournament_participant_service, 'admin_remove_participant', _wrapped
    )

    result = service.remove_missing(
        tournament.id, [broken.id, fine.id], admin_user
    )

    assert _outcome(result) == service.RemovalOutcome(
        1, 0, ((broken.id, msgid),)
    )
    assert _player_ids(tournament) == {broken.id}


def test_failed_player_is_not_counted_as_present_too(
    make_player, admin_user, monkeypatch
):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)

    def _fail_and_check_in(*args, **kwargs):
        _check_in(user)
        return Err('Participant not found.')

    monkeypatch.setattr(
        tournament_participant_service,
        'admin_remove_participant',
        _fail_and_check_in,
    )

    result = service.remove_missing(tournament.id, [user.id], admin_user)

    assert _outcome(result) == service.RemovalOutcome(
        0, 0, ((user.id, 'Participant not found.'),)
    )


def test_waitlist_moves_up_and_seeding_is_stale(make_player, admin_user):
    tournament = _tournament(
        max_players=3,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        details=TournamentDetails(
            waitlist_enabled=True, waitlist_auto_promote=True
        ),
    )
    absent = make_player()
    stays = [make_player(on_site=True), make_player(on_site=True)]
    waiting = make_player()
    _join(tournament, absent, *stays)
    queued = tournament_waitlist_service.join_waitlist(
        tournament.id, waiting.id
    )
    assert queued.is_ok(), queued.unwrap_err()
    _set_status(tournament, S.REGISTRATION_CLOSED)
    board = tournament_seeding_service.get_board(tournament.id).unwrap()
    assert not board.stale

    result = service.remove_missing(tournament.id, [absent.id], admin_user)

    assert _outcome(result) == service.RemovalOutcome(1, 0, ())
    assert _player_ids(tournament) == {s.id for s in stays} | {waiting.id}
    assert tournament_waitlist_repository.get_open_entries(tournament.id) == []
    assert tournament_seeding_service.get_board(tournament.id).unwrap().stale
    # The newcomer is missing, too, but was not on the submitted list.
    assert [m.user.id for m in _missing(tournament)] == [waiting.id]


def test_changed_list_needs_new_confirmation(make_player):
    tournament = _tournament()
    first, second = make_player(), make_player()
    _join(tournament, first, second)
    shown = _missing(tournament)
    confirmed = service.fingerprint(shown)

    assert service.fingerprint(list(reversed(shown))) == confirmed
    assert service.fingerprint(_missing(tournament)) == confirmed
    assert len(confirmed) == 16
    # A renamed team does not change who is missing.
    renamed = [replace(m, team_name='Other') for m in shown]
    assert service.fingerprint(renamed) == confirmed

    _revoke(first)
    other_reason = service.fingerprint(_missing(tournament))
    third = make_player()
    _join(tournament, third)
    one_more = service.fingerprint(_missing(tournament))
    _check_in(second)
    one_less = service.fingerprint(_missing(tournament))

    assert len({confirmed, other_reason, one_more, one_less}) == 4
    assert service.fingerprint([]) != one_less


@pytest.mark.parametrize(('whole_team', 'expected'), [(False, False), (True, True)])
def test_removal_empties_a_team_only_if_all_its_members_are_missing(
    whole_team, expected, make_player, admin_user
):
    tournament = _tournament(team=True, max_teams=2)
    first = make_player(on_site=not whole_team)
    second = make_player()
    _team(tournament, admin_user, 'Zulu', [first, second])
    _team(tournament, admin_user, 'alpha', [make_player(on_site=True)])

    missing = _missing(tournament)

    assert service.removal_empties_team(tournament.id, missing) is expected


@pytest.mark.parametrize('whole_team', [False, True])
def test_seeding_sentence_in_a_team_tournament(
    whole_team, make_player, admin_user
):
    tournament = _tournament(
        team=True,
        max_teams=2,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    first = make_player(on_site=not whole_team)
    _team(tournament, admin_user, 'Zulu', [first, make_player()])

    check = view_helpers.build_start_check(tournament)

    assert check.has_seeding is whole_team
