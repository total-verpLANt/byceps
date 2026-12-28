"""
tests.integration.services.lan_tournament.test_skip_mail_limit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A skip reason is announced once per waitlist entry.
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
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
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
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.util.uuid import generate_uuid7


INCOMPLETE = waitlist.TEAM_SKIP_INCOMPLETE
NO_COINS = waitlist.TEAM_SKIP_NO_COINS

# More than any player owns.
UNAFFORDABLE = 100


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'SkipMailAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    created = []

    def _make(*, team=True):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'skipmail{suffix}', f'Skip Mail Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-skipmail-{suffix}'),
            f'LAN Party Skip Mail {suffix}',
        )
        category = make_ticket_category(party.id, 'Skip Mail Entry')
        tickets = {}

        def user():
            u = make_user(f'SkipMail{uuid4().hex[:8]}')
            tickets[u.id] = ticket_creation_service.create_ticket(
                category, u, user=u
            ).id
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Skip Mail {suffix}',
            contestant_type=(
                ContestantType.TEAM if team else ContestantType.SOLO
            ),
            min_players_in_team=2 if team else None,
            max_players_in_team=3 if team else None,
            max_teams=4 if team else None,
            max_players=None if team else 4,
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            details=TournamentDetails(waitlist_enabled=True),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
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
            tournament_id=tournament_id, user=user, tickets=tickets
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _set_cost(world, cost):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == world.tournament_id)
        .values(coin_cost=cost)
    )
    db.session.commit()


def _participant(world, user, team_id=None):
    participant = TournamentParticipant(
        id=TournamentParticipantID(generate_uuid7()),
        user_id=user.id,
        tournament_id=world.tournament_id,
        substitute_player=False,
        team_id=team_id,
        created_at=datetime.now(UTC),
    )
    tournament_repository.create_participant(participant)
    return participant


def _waiting_team(world, label):
    users = [world.user(), world.user()]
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
    members = [_participant(world, u, team.id) for u in users]
    tournament = tournament_repository.get_tournament_for_update(
        world.tournament_id
    )
    entry = waitlist.queue_team_flush(tournament, team, datetime.now(UTC), None)
    db.session.commit()
    return SimpleNamespace(team=team, members=members, entry=entry)


def _leave(seated):
    member = seated.members.pop()
    tournament_repository.delete_participants_by_ids({member.id})
    db.session.commit()
    return member.user_id


def _rejoin(world, seated, user_id):
    seated.members.append(
        _participant(world, SimpleNamespace(id=user_id), seated.team.id)
    )
    db.session.commit()


def _run(world):
    return waitlist.promote_pending(world.tournament_id, initiator_id=None)


def _entry(world, entry_id):
    return tournament_waitlist_repository.find_open_entry(
        world.tournament_id, entry_id
    )


def _logs(world, event_type):
    return [
        entry
        for entry in tournament_log_service.get_entries_for_tournament(
            world.tournament_id
        )
        if entry.event_type == event_type
    ]


@contextmanager
def _record(signal):
    events = []

    def _receive(sender, *, event=None):
        events.append(event)

    signal.connect(_receive)
    try:
        yield events
    finally:
        signal.disconnect(_receive)


def test_team_leave_and_rejoin_cycles_mail_each_reason_once(make_world):
    world = make_world()
    seated = _waiting_team(world, 'Alpha')
    _set_cost(world, UNAFFORDABLE)

    with _record(signals.team_promotion_skipped) as events:
        for _ in range(5):
            gone = _leave(seated)
            _run(world)
            assert _entry(world, seated.entry.id).last_skip_reason == INCOMPLETE
            _rejoin(world, seated, gone)
            _run(world)
            assert _entry(world, seated.entry.id).last_skip_reason == NO_COINS

    assert [e.reason for e in events] == [INCOMPLETE, NO_COINS]
    # The audit keeps every change.
    logged = _logs(world, 'team-promotion-skipped')
    assert sorted(e.data['reason'] for e in logged) == sorted(
        [INCOMPLETE, NO_COINS] * 5
    )


def test_another_team_entry_gets_its_own_mails(make_world):
    world = make_world()
    first = _waiting_team(world, 'Alpha')
    _set_cost(world, UNAFFORDABLE)
    _run(world)

    second = _waiting_team(world, 'Bravo')
    with _record(signals.team_promotion_skipped) as events:
        _run(world)

    assert [(e.entry_id, e.reason) for e in events] == [
        (second.entry.id, NO_COINS)
    ]
    assert _entry(world, first.entry.id).last_skip_reason == NO_COINS


def test_orga_still_gets_the_refusal_without_a_mail(make_world, admin):
    world = make_world()
    seated = _waiting_team(world, 'Alpha')
    _set_cost(world, UNAFFORDABLE)
    _run(world)

    with _record(signals.team_promotion_skipped) as events:
        for _ in range(2):
            refused = waitlist.admin_promote_entry(
                world.tournament_id,
                seated.entry.id,
                reason=None,
                initiator=admin,
            )
            assert refused.unwrap_err() == NO_COINS

    assert events == []
    assert len(_logs(world, 'team-promotion-skipped')) == 1


def test_solo_reasons_are_mailed_once(make_world):
    world = make_world(team=False)
    user = world.user()
    tournament = tournament_repository.get_tournament_for_update(
        world.tournament_id
    )
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, user.id, datetime.now(UTC)
    )
    db.session.commit()
    _set_cost(world, UNAFFORDABLE)

    def set_revoked(revoked):
        db.session.get(DbTicket, world.tickets[user.id]).revoked = revoked
        db.session.commit()

    with _record(signals.waitlist_promotion_skipped) as events:
        for _ in range(5):
            set_revoked(True)
            _run(world)
            assert (
                _entry(world, entry.id).last_skip_reason
                == waitlist.SKIP_NO_TICKET
            )
            set_revoked(False)
            _run(world)
            assert (
                _entry(world, entry.id).last_skip_reason
                == waitlist.SKIP_NO_COINS
            )

    assert [e.reason for e in events] == [
        waitlist.SKIP_NO_TICKET,
        waitlist.SKIP_NO_COINS,
    ]
    assert len(_logs(world, 'participant-promotion-skipped')) == 10
