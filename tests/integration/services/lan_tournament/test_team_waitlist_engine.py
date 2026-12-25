"""
tests.integration.services.lan_tournament.test_team_waitlist_engine
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Promote, skip and end waiting teams against the real database.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_log_service,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
    tournament_waitlist_service as waitlist,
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
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


COST = 3


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TeamEngineAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and a team tournament with `max_teams=2`."""
    created = []

    def _make(*, auto=True):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'teamengine{suffix}', f'Team Engine Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-teamengine-{suffix}'),
            f'LAN Party Team Engine {suffix}',
        )
        category = make_ticket_category(party.id, 'Team Engine Entry')

        def user(name, *, ticket=True):
            u = make_user(f'{name}{uuid4().hex[:8]}')
            if ticket:
                ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Team Engine {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=3,
            max_teams=2,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            details=TournamentDetails(waitlist_auto_promote=auto),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        _set_coin_cost(tournament_id, COST)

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


@pytest.fixture
def world(make_world):
    return make_world()


def _set_coin_cost(tournament_id, cost):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament_id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def _team(world, label, *, size=1, waiting=False, users=None):
    """Add a team, waiting or not, and return it with its players."""
    users = users or [world.user(f'{label}{i}') for i in range(size)]
    team = TournamentTeam(
        id=TournamentTeamID(generate_uuid7()),
        tournament_id=world.tournament_id,
        name=f'Team {label}',
        tag=label[:3].upper(),
        description=None,
        image_url=None,
        captain_user_id=users[0].id,
        join_code=None,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_team(team)
    members = []
    for u in users:
        participant = TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=u.id,
            tournament_id=world.tournament_id,
            substitute_player=False,
            team_id=team.id,
            created_at=datetime.now(UTC),
            coin_cost_bound=0 if waiting else COST,
        )
        tournament_repository.create_participant(participant)
        members.append(participant)

    entry = None
    if waiting:
        tournament = tournament_repository.get_tournament_for_update(
            world.tournament_id
        )
        entry = waitlist.queue_team_flush(
            tournament, team, datetime.now(UTC), None
        )
    db.session.commit()

    return SimpleNamespace(team=team, users=users, members=members, entry=entry)


def _free_place(seated):
    """Drop a regular team without any hook."""
    tournament_repository.delete_participants_by_ids(
        {m.id for m in seated.members}
    )
    tournament_repository.delete_team_flush(seated.team.id)
    db.session.commit()


def _bound(team):
    rows = tournament_repository.get_participants_for_team(team.team.id)
    return sorted(m.coin_cost_bound for m in rows)


def _waiting(world):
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


def _logs(world, event_type):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            world.tournament_id
        )
        if e.event_type == event_type
    ]


def _promote(world):
    return waitlist.promote_pending(world.tournament_id, initiator_id=None)


@contextmanager
def _record(signal):
    events = []

    def receive(sender, *, event):
        events.append(event)

    signal.connect(receive)
    try:
        yield events
    finally:
        signal.disconnect(receive)


def test_free_place_promotes_first_team(world):
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    first = _team(world, 'Charlie', size=2, waiting=True)
    second = _team(world, 'Delta', waiting=True)

    assert _promote(world) == waitlist.PromotionOutcome()

    _free_place(seated)
    with _record(signals.team_promoted) as events:
        outcome = _promote(world)

    assert [e.id for e, _ in outcome.promoted_teams] == [first.entry.id]
    assert first.team.id in _regular(world)
    assert _waiting(world) == {second.team.id}
    assert _bound(first) == [COST, COST]
    assert _bound(second) == [0]
    assert [e.team_id for e in events] == [first.team.id]
    assert set(events[0].participant_ids) == {m.id for m in first.members}
    assert [e.data['team_id'] for e in _logs(world, 'team-promoted')] == [
        str(first.team.id)
    ]


def test_skips_team_with_poor_member_and_keeps_place(world, admin):
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    poor = _team(world, 'Charlie', size=2, waiting=True)
    rich = _team(world, 'Delta', waiting=True)
    broke = poor.users[1]
    assert coins.adjust_user_coins(
        world.party.id,
        broke.id,
        -9,
        expected_adjustment=0,
        reason='test',
        confirm_overbook=False,
        initiator=admin,
    ).is_ok()
    _free_place(seated)

    with _record(signals.team_promotion_skipped) as events:
        outcome = _promote(world)

    assert [r for _, r in outcome.skipped_teams] == [
        waitlist.TEAM_SKIP_NO_COINS
    ]
    assert [e.id for e, _ in outcome.promoted_teams] == [rich.entry.id]
    assert _waiting(world) == {poor.team.id}
    assert _bound(poor) == [0, 0]
    entry = tournament_waitlist_repository.find_open_entry_by_team(poor.team.id)
    assert entry.created_at == poor.entry.created_at
    assert entry.last_skip_reason == waitlist.TEAM_SKIP_NO_COINS

    # Neither the event nor the log says which player is short.
    logged = _logs(world, 'team-promotion-skipped')
    assert len(logged) == 1
    told = f'{events[0]!r} {logged[0].data!r}'
    assert str(broke.id) not in told
    assert broke.screen_name not in told


def test_skip_is_logged_once_per_reason(world):
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    users = [world.user('Cap'), world.user('NoTicket', ticket=False)]
    waiting = _team(world, 'Charlie', waiting=True, users=users)
    _free_place(seated)

    with _record(signals.team_promotion_skipped) as events:
        first = _promote(world)
        second = _promote(world)

    assert [r for _, r in first.skipped_teams] == [waitlist.TEAM_SKIP_NO_TICKET]
    assert second == waitlist.PromotionOutcome()
    assert len(events) == 1
    assert len(_logs(world, 'team-promotion-skipped')) == 1

    # The orga action still says why, without a second announcement.
    result = waitlist.admin_promote_entry(
        world.tournament_id,
        waiting.entry.id,
        reason=None,
        initiator=SimpleNamespace(id=users[0].id),
    )
    assert result.unwrap_err() == waitlist.TEAM_SKIP_NO_TICKET
    assert len(_logs(world, 'team-promotion-skipped')) == 1

    # A changed reason is announced again.
    _set_coin_cost(world.tournament_id, 100)
    tournament_repository.delete_participants_by_ids({waiting.members[1].id})
    db.session.commit()
    third = _promote(world)
    assert [r for _, r in third.skipped_teams] == [waitlist.TEAM_SKIP_NO_COINS]
    assert len(_logs(world, 'team-promotion-skipped')) == 2


def test_auto_off_promotes_nobody(make_world, admin):
    world = make_world(auto=False)
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    waiting = _team(world, 'Charlie', waiting=True)
    _free_place(seated)

    assert _promote(world) == waitlist.PromotionOutcome()

    prioritized = waitlist.admin_prioritize_entry(
        world.tournament_id,
        waiting.entry.id,
        reason='Next in line',
        initiator=admin,
    )
    assert prioritized.unwrap().closed_at is None
    assert _waiting(world) == {waiting.team.id}

    promoted = waitlist.admin_promote_entry(
        world.tournament_id, waiting.entry.id, reason='  ', initiator=admin
    )
    assert promoted.unwrap().close_reason == WaitlistCloseReason.PROMOTED
    assert _waiting(world) == set()
    assert _bound(waiting) == [COST]
    assert _logs(world, 'team-promoted')[0].data['reason'] is None


def test_admin_promote_entry_needs_free_place(world, admin):
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    first = _team(world, 'Charlie', waiting=True)
    second = _team(world, 'Delta', waiting=True)

    full = waitlist.admin_promote_entry(
        world.tournament_id, second.entry.id, reason=None, initiator=admin
    )
    assert full.unwrap_err() == waitlist.WAITLIST_NO_PLACE_ERROR
    assert _waiting(world) == {first.team.id, second.team.id}

    _free_place(seated)
    result = waitlist.admin_promote_entry(
        world.tournament_id, second.entry.id, reason='Asked', initiator=admin
    )

    assert result.is_ok(), result.unwrap_err()
    # Exactly this entry, not the head of the queue.
    assert _waiting(world) == {first.team.id}
    assert _logs(world, 'team-promoted')[0].data['reason'] == 'Asked'


def test_expire_dissolves_waiting_teams(world, admin):
    regular = _team(world, 'Alpha')
    _team(world, 'Bravo')
    waiting = _team(world, 'Charlie', size=2, waiting=True)
    removed = _team(world, 'Delta', waiting=True)

    assert waitlist.admin_remove_entry(
        world.tournament_id, removed.entry.id, reason='Gone', initiator=admin
    ).is_ok()

    tournament = tournament_repository.get_tournament_for_update(
        world.tournament_id
    )
    count = waitlist.expire_open_entries_flush(
        tournament, now=datetime.now(UTC), initiator_id=admin.id
    )
    tournament_repository.commit_session()

    assert count == 1
    for gone in (waiting, removed):
        assert tournament_repository.find_team(gone.team.id) is None
        for u in gone.users:
            assert (
                tournament_repository.find_participant_by_user(
                    world.tournament_id, u.id
                )
                is None
            )
    assert tournament_repository.find_team(regular.team.id) is not None
    assert (
        tournament_waitlist_repository.count_open_entries(world.tournament_id)
        == 0
    )
    expired = _logs(world, 'team-waitlist-expired')
    assert [e.data['team_name'] for e in expired] == ['Team Charlie']
    assert expired[0].data['member_names'] == sorted(
        u.screen_name for u in waiting.users
    )
    assert _logs(world, 'team-waitlist-removed')[0].data['reason'] == 'Gone'
    assert _logs(world, 'participant-waitlist-expired') == []


def test_promotion_binds_current_coin_cost(world):
    seated = _team(world, 'Alpha')
    _team(world, 'Bravo')
    waiting = _team(world, 'Charlie', size=3, waiting=True)
    for u in waiting.users:
        assert coins.get_balance(world.party.id, u.id).free == 10
    _set_coin_cost(world.tournament_id, 7)
    _free_place(seated)

    outcome = _promote(world)

    assert _bound(waiting) == [7, 7, 7]
    assert [
        m.coin_cost_bound for _, ms in outcome.promoted_teams for m in ms
    ] == [7, 7, 7]
    for u in waiting.users:
        assert coins.get_balance(world.party.id, u.id).free == 3
