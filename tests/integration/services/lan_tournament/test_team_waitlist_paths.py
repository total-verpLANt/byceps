"""
tests.integration.services.lan_tournament.test_team_waitlist_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The team and sign-up paths that create, free or refuse a place.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_team_service as teams,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket


COST = 3
FULL_ERROR = 'Maximum number of teams reached.'


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamPathsAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and an open team tournament."""
    created = []

    def _make(*, max_teams=1, waitlist=True, auto=True, solo_places=None):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'teampaths{suffix}', f'Team Paths Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-teampaths-{suffix}'),
            f'LAN Party Team Paths {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Paths Entry')

        def user(name):
            u = make_user(f'{name}{uuid4().hex[:8]}')
            ticket_creation_service.create_ticket(category, u, user=u)
            return u

        shape = (
            {'contestant_type': ContestantType.SOLO, 'max_players': solo_places}
            if solo_places
            else {
                'contestant_type': ContestantType.TEAM,
                'min_players_in_team': 1,
                'max_players_in_team': 4,
                'max_teams': max_teams,
            }
        )
        result = tournament_service.create_tournament(
            party.id,
            f'Team Paths {suffix}',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(
                waitlist_enabled=waitlist, waitlist_auto_promote=auto
            ),
            **shape,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == tournament_id)
            .values(coin_cost=COST)
        )
        db.session.commit()
        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()

        created.append(tournament_id)

        return SimpleNamespace(
            party=party, tournament_id=tournament_id, user=user
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _sign_up(world, label):
    user = world.user(label)
    result = participants.admin_add_participant(world.tournament_id, user.id)
    assert result.is_ok(), result.unwrap_err()
    return SimpleNamespace(user=user, id=result.unwrap()[0].id)


def _create(world, label, captain):
    return teams.create_team(
        world.tournament_id,
        f'Team {label}',
        captain.user.id,
        by_player=True,
    )


def _new_team(world, label):
    """Let a new player sign up and create a team."""
    captain = _sign_up(world, label)
    result = _create(world, label, captain)
    assert result.is_ok(), result.unwrap_err()
    return SimpleNamespace(id=result.unwrap()[0].id, captain=captain)


def _join(world, team, label):
    player = _sign_up(world, label)
    result = teams.join_team(player.id, team.id, by_player=True)
    assert result.is_ok(), result.unwrap_err()
    return player


def _waiting(world):
    db.session.rollback()
    return tournament_waitlist_repository.get_waiting_team_ids(
        world.tournament_id
    )


def _regular(world):
    return {
        t.id
        for t in tournament_repository.get_teams_for_tournament(
            world.tournament_id
        )
    }


def _signed_up(world, player):
    return (
        tournament_repository.find_participant_by_user(
            world.tournament_id, player.user.id
        )
        is not None
    )


def _bound(player):
    return tournament_repository.find_participant_fresh(
        player.id
    ).coin_cost_bound


def _update(world, **changes):
    tournament = tournament_repository.get_tournament(
        world.tournament_id, fresh=True
    )
    kwargs = {
        'name': tournament.name,
        'contestant_type': tournament.contestant_type,
        'min_players_in_team': tournament.min_players_in_team,
        'max_players_in_team': tournament.max_players_in_team,
        'max_teams': tournament.max_teams,
        'game_format': tournament.game_format,
        'elimination_mode': tournament.elimination_mode,
    }
    result = tournament_service.update_tournament(
        world.tournament_id, **kwargs | changes
    )
    assert result.is_ok(), result.unwrap_err()


@contextmanager
def _capture(signal):
    events = []

    def _receiver(sender, *, event):
        events.append(event)

    signal.connect(_receiver)
    try:
        yield events
    finally:
        signal.disconnect(_receiver)


def test_create_team_waits_when_full(make_world):
    world = make_world()
    first = _new_team(world, 'first')
    captain = _sign_up(world, 'second')
    tournament = tournament_repository.get_tournament(world.tournament_id)
    assert teams.check_team_creation(tournament, captain.user.id).unwrap()

    with (
        _capture(signals.team_waitlisted) as waitlisted,
        _capture(signals.team_created) as created,
    ):
        result = _create(world, 'second', captain)

    assert result.is_ok(), result.unwrap_err()
    second = result.unwrap()[0]
    assert _waiting(world) == {second.id}
    assert _regular(world) == {first.id}
    assert [e.team_id for e in waitlisted] == [second.id]
    assert created == []
    assert _bound(captain) == 0
    assert _bound(first.captain) == COST

    member = _join(world, second, 'joiner')

    assert _bound(member) == 0


def test_create_team_refused_when_waitlist_off(make_world):
    world = make_world(waitlist=False)
    first = _new_team(world, 'first')
    captain = _sign_up(world, 'second')
    tournament = tournament_repository.get_tournament(world.tournament_id)

    check = teams.check_team_creation(tournament, captain.user.id)
    result = _create(world, 'second', captain)

    assert check.unwrap_err() == FULL_ERROR
    assert result.unwrap_err() == FULL_ERROR
    assert _regular(world) == {first.id}
    assert _waiting(world) == set()


def test_orga_creation_never_waits(make_world, admin):
    world = make_world(max_teams=2, auto=False)
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')
    queued = _new_team(world, 'queued')
    captain = _sign_up(world, 'orga')

    full = teams.create_team(world.tournament_id, 'Orga', captain.user.id)
    full_with_members = teams.admin_create_team_with_members(
        world.tournament_id,
        'Orga Members',
        [world.user('named').id],
        initiator=admin,
    )

    assert full.unwrap_err() == FULL_ERROR
    assert full_with_members.unwrap_err() == FULL_ERROR
    assert _waiting(world) == {queued.id}

    # The free place is reserved for the queue, but not against an orga.
    assert teams.delete_team(second.id).is_ok()
    created = teams.create_team(world.tournament_id, 'Orga', captain.user.id)

    assert created.is_ok(), created.unwrap_err()
    assert _regular(world) == {first.id, created.unwrap()[0].id}
    assert _waiting(world) == {queued.id}


def test_leaving_waiting_team_signs_off(make_world):
    world = make_world()
    first = _new_team(world, 'first')
    waiting = _new_team(world, 'waiting')
    leaver = _join(world, waiting, 'leaver')
    kicked = _join(world, waiting, 'kicked')
    heir = _join(world, waiting, 'heir')

    with _capture(signals.participant_left) as left:
        assert teams.leave_team(leaver.id).is_ok()
        removed = teams.remove_team_member(
            waiting.id,
            kicked.user.id,
            acting_captain_id=waiting.captain.user.id,
        )

    assert removed.is_ok(), removed.unwrap_err()
    assert [e.participant_id for e in left] == [leaver.id, kicked.id]
    assert not _signed_up(world, leaver)
    assert not _signed_up(world, kicked)
    assert _waiting(world) == {waiting.id}

    # The captain hands over as in a regular team; the place stays.
    assert teams.leave_team(waiting.captain.id).is_err()
    assert teams.transfer_captain(waiting.id, heir.user.id).is_ok()
    assert teams.leave_team(waiting.captain.id).is_ok()
    assert not _signed_up(world, waiting.captain)
    assert _waiting(world) == {waiting.id}

    with _capture(signals.team_deleted) as deleted:
        assert teams.leave_team(heir.id).is_ok()

    assert [e.team_id for e in deleted] == [waiting.id]
    assert not _signed_up(world, heir)
    assert tournament_repository.find_team(waiting.id) is None
    assert _waiting(world) == set()
    assert _regular(world) == {first.id}


def test_deleted_team_promotes_next(make_world):
    world = make_world()
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')
    third = _new_team(world, 'third')
    mate = _join(world, third, 'mate')

    # A deleted waiting team signs its players off and promotes nobody.
    with _capture(signals.team_promoted) as promoted:
        assert teams.delete_team(
            third.id, current_user_id=third.captain.user.id
        ).is_ok()

    assert promoted == []
    assert not _signed_up(world, third.captain)
    assert not _signed_up(world, mate)
    assert _waiting(world) == {second.id}

    with _capture(signals.team_promoted) as promoted:
        assert teams.delete_team(first.id).is_ok()

    assert [e.team_id for e in promoted] == [second.id]
    assert _regular(world) == {second.id}
    assert _waiting(world) == set()
    assert _bound(second.captain) == COST
    # A regular team that goes during registration signs its players off.
    assert not _signed_up(world, first.captain)


@pytest.mark.parametrize(
    'empty',
    [
        lambda world, player: teams.leave_team(player.id),
        lambda world, player: participants.leave_tournament(
            world.tournament_id, player.id
        ),
        lambda world, player: participants.admin_remove_participant(
            world.tournament_id, player.id
        ),
    ],
    ids=['leave_team', 'leave_tournament', 'admin_remove_participant'],
)
def test_emptied_team_frees_place(make_world, empty):
    world = make_world()
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')

    with _capture(signals.team_promoted) as promoted:
        result = empty(world, first.captain)

    assert result.is_ok(), result.unwrap_err()
    db.session.rollback()
    assert tournament_repository.find_team(first.id) is None
    assert [e.team_id for e in promoted] == [second.id]
    assert _regular(world) == {second.id}
    assert _waiting(world) == set()


@pytest.mark.parametrize('max_teams', [2, None], ids=['raised', 'removed'])
def test_raised_max_teams_promotes(make_world, max_teams):
    world = make_world()
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')

    _update(world, max_teams=max_teams)

    assert _regular(world) == {first.id, second.id}
    assert _waiting(world) == set()


def test_turning_auto_on_promotes(make_world):
    world = make_world(auto=False)
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')
    assert teams.delete_team(first.id).is_ok()
    assert _waiting(world) == {second.id}

    _update(
        world,
        details=TournamentDetails(
            waitlist_enabled=True, waitlist_auto_promote=True
        ),
    )

    assert _regular(world) == {second.id}
    assert _waiting(world) == set()


def test_newcomer_cannot_overtake_queue(make_world):
    world = make_world(auto=False)
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')
    assert teams.delete_team(first.id).is_ok()

    third = _new_team(world, 'third')

    assert _regular(world) == set()
    assert _waiting(world) == {second.id, third.id}

    solo = make_world(solo_places=1, auto=False)
    holder = _sign_up(solo, 'holder')
    queued = solo.user('queued')
    tournament_waitlist_repository.create_entry_flush(
        solo.tournament_id, queued.id, db.func.now()
    )
    db.session.commit()
    assert participants.leave_tournament(solo.tournament_id, holder.id).is_ok()

    result = participants.join_tournament(
        solo.tournament_id, solo.user('newcomer').id
    )

    assert result.unwrap_err() == 'Tournament is full.'


def _revoke_tickets(*players):
    db.session.execute(
        update(DbTicket)
        .where(DbTicket.used_by_id.in_([p.user.id for p in players]))
        .values(revoked=True)
    )
    db.session.commit()


def _remove_ticketless(world):
    result = participants.remove_participants_without_tickets(
        world.tournament_id, world.party.id
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def test_ticketless_regular_team_gives_place_in_same_transaction(
    make_world, monkeypatch
):
    world = make_world()
    first = _new_team(world, 'first')
    second = _new_team(world, 'second')
    _revoke_tickets(first.captain)

    commits = []
    commit = tournament_repository.commit_session

    def _commit():
        commit()
        commits.append((_regular(world), _waiting(world)))

    monkeypatch.setattr(tournament_repository, 'commit_session', _commit)

    with _capture(signals.team_promoted) as promoted:
        assert _remove_ticketless(world) == 1

    assert commits == [({second.id}, set())]
    assert [e.team_id for e in promoted] == [second.id]
    assert tournament_repository.find_team(first.id) is None
    assert _bound(second.captain) == COST


def test_ticketless_members_leave_waiting_team_without_coin_gate(make_world):
    world = make_world()
    first = _new_team(world, 'first')
    waiting = _new_team(world, 'waiting')
    mate = _join(world, waiting, 'mate')
    _revoke_tickets(waiting.captain)

    assert _remove_ticketless(world) == 1

    assert not _signed_up(world, waiting.captain)
    assert _waiting(world) == {waiting.id}
    team = tournament_repository.find_team(waiting.id)
    assert team.captain_user_id == mate.user.id

    _revoke_tickets(mate)

    with _capture(signals.team_promoted) as promoted:
        assert _remove_ticketless(world) == 1

    assert promoted == []
    assert not _signed_up(world, mate)
    assert tournament_repository.find_team(waiting.id) is None
    assert (
        tournament_waitlist_repository.find_open_entry_by_team(waiting.id)
        is None
    )
    assert _regular(world) == {first.id}
