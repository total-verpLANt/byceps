"""
tests.integration.services.lan_tournament.test_waitlist_type_change
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A change of the contestant type must not promote the waitlist.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, UTC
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
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import log_in_user

from .edit_form_helpers import opened_fingerprint


COST = 3
TYPE_CHANGE_ERROR = (
    'The contestant type cannot be changed while the waitlist has entries.'
)


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'TypeChangeAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and an open tournament."""
    created = []

    def _make(contestant_type, *, places=1):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'typechange{suffix}', f'Type Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-typechange-{suffix}'),
            f'LAN Party Type Change {suffix}',
        )
        category = make_ticket_category(party.id, 'Type Change Entry')

        def user():
            u = make_user(f'TypeChange{uuid4().hex[:8]}')
            ticket_creation_service.create_ticket(category, u, user=u)
            return u

        shape = (
            {'max_players': places}
            if contestant_type == ContestantType.SOLO
            else {
                'min_players_in_team': 1,
                'max_players_in_team': 4,
                'max_teams': places,
            }
        )
        result = tournament_service.create_tournament(
            party.id,
            f'Type Change {suffix}',
            contestant_type=contestant_type,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(
                waitlist_enabled=True, waitlist_auto_promote=True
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

        return SimpleNamespace(tournament_id=tournament_id, user=user)

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _sign_up(world):
    result = participants.admin_add_participant(
        world.tournament_id, world.user().id
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0].id


def _solo_world_with_queue(make_world):
    """One signed-up player, two waiting."""
    world = make_world(ContestantType.SOLO)
    _sign_up(world)
    for _ in range(2):
        result = waitlist.join_waitlist(world.tournament_id, world.user().id)
        assert result.is_ok(), result.unwrap_err()
    return world


def _team_world_with_queue(make_world):
    """One team, two waiting."""
    world = make_world(ContestantType.TEAM)
    for number in range(3):
        captain_id = world.user().id
        assert participants.admin_add_participant(
            world.tournament_id, captain_id
        ).is_ok()
        result = teams.create_team(
            world.tournament_id,
            f'Team {number}',
            captain_id,
            by_player=True,
        )
        assert result.is_ok(), result.unwrap_err()
    return world


def _update(world, **changes):
    tournament = tournament_repository.get_tournament(
        world.tournament_id, fresh=True
    )
    kwargs = {
        'name': tournament.name,
        'contestant_type': tournament.contestant_type,
        'max_players': tournament.max_players,
        'min_players_in_team': tournament.min_players_in_team,
        'max_players_in_team': tournament.max_players_in_team,
        'max_teams': tournament.max_teams,
        'game_format': tournament.game_format,
        'elimination_mode': tournament.elimination_mode,
    }
    return tournament_service.update_tournament(
        world.tournament_id, **kwargs | changes
    )


TO_TEAM = {
    'contestant_type': ContestantType.TEAM,
    'max_players': None,
    'min_players_in_team': 1,
    'max_players_in_team': 4,
    'max_teams': 8,
}

TO_SOLO = {
    'contestant_type': ContestantType.SOLO,
    'max_players': 8,
    'min_players_in_team': None,
    'max_players_in_team': None,
    'max_teams': None,
}


def _state(world):
    db.session.rollback()
    tournament = tournament_repository.get_tournament(
        world.tournament_id, fresh=True
    )
    return (
        tournament.contestant_type,
        {
            entry.id
            for entry in tournament_waitlist_repository.get_open_entries(
                world.tournament_id
            )
        },
        {
            (p.id, p.coin_cost_bound)
            for p in tournament_repository.get_participants_for_tournament(
                world.tournament_id
            )
        },
        tournament_waitlist_repository.get_waiting_team_ids(
            world.tournament_id
        ),
    )


@contextmanager
def _capture_all():
    events = []

    def _receiver(sender, *, event):
        events.append(event)

    captured = [
        signals.participant_joined,
        signals.participant_promoted,
        signals.team_promoted,
        signals.tournament_updated,
    ]
    for signal in captured:
        signal.connect(_receiver)
    try:
        yield events
    finally:
        for signal in captured:
            signal.disconnect(_receiver)


@pytest.mark.parametrize(
    ('make_queue', 'changes'),
    [
        (_solo_world_with_queue, TO_TEAM),
        (_team_world_with_queue, TO_SOLO),
    ],
    ids=['solo-to-team', 'team-to-solo'],
)
def test_type_change_with_waiting_entries_is_refused(
    make_world, make_queue, changes
):
    world = make_queue(make_world)
    before = _state(world)
    assert len(before[1]) == 2

    with _capture_all() as events:
        result = _update(world, **changes)

    assert result.is_err()
    assert result.unwrap_err() == TYPE_CHANGE_ERROR
    assert _state(world) == before
    assert events == []


def test_edit_page_shows_the_refusal_and_keeps_the_input(
    make_world, make_admin, make_client, admin_app
):
    world = _solo_world_with_queue(make_world)
    editor = make_admin({'admin.access', 'lan_tournament.update'})
    log_in_user(editor.id)
    client = make_client(admin_app, user_id=editor.id)
    name = f'Renamed {uuid4().hex[:8]}'

    response = client.post(
        f'http://admin.acmecon.test/lan-tournaments/tournaments/'
        f'{world.tournament_id}',
        data={
            'category': 'MAIN',
            'name': name,
            'contestant_type': 'TEAM',
            'game_format': 'ONE_V_ONE',
            'elimination_mode': 'SINGLE_ELIMINATION',
            'min_players_in_team': '1',
            'max_players_in_team': '4',
            'max_teams': '8',
            'coin_cost': str(COST),
            'image_id': '',
            'settings_fingerprint': opened_fingerprint(world.tournament_id),
        },
    )

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert TYPE_CHANGE_ERROR in body
    assert name in body


@pytest.mark.parametrize(
    ('contestant_type', 'changes'),
    [
        (ContestantType.SOLO, TO_TEAM),
        (ContestantType.TEAM, TO_SOLO),
    ],
    ids=['solo-to-team', 'team-to-solo'],
)
def test_type_change_without_waiting_entries_works(
    make_world, contestant_type, changes
):
    world = make_world(contestant_type)

    result = _update(world, **changes)

    assert result.is_ok(), result.unwrap_err()
    assert result.unwrap().contestant_type == changes['contestant_type']


def test_raised_maximum_without_type_change_still_promotes(make_world):
    world = _solo_world_with_queue(make_world)

    result = _update(world, max_players=3)

    assert result.is_ok(), result.unwrap_err()
    _, open_entries, roster, _ = _state(world)
    assert open_entries == set()
    assert len(roster) == 3


@pytest.mark.parametrize(
    ('make_queue', 'changes'),
    [
        (_solo_world_with_queue, TO_TEAM),
        (_team_world_with_queue, TO_SOLO),
    ],
    ids=['players', 'teams'],
)
def test_engine_skips_entries_of_the_wrong_kind(
    make_world, make_queue, changes
):
    world = make_queue(make_world)
    before = _state(world)
    tournament = tournament_repository.get_tournament_for_update(
        world.tournament_id
    )
    other_type = replace(
        tournament,
        **changes | {'max_players': None, 'max_teams': None},
    )

    outcome = waitlist.promote_after_free_slot_flush(
        other_type, now=datetime.now(UTC), initiator_id=None
    )

    assert outcome == waitlist.PromotionOutcome()
    tournament_repository.commit_session()
    assert _state(world) == before
