"""
tests.integration.services.lan_tournament.test_team_search_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_service,
    tournament_team_search_repository as repository,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from .test_migration_034 import (
    _apply,
    _build_schema_before_034,
    _snapshot,
    FORWARD,
    INVITATIONS,
    POSTS,
)


pytestmark = pytest.mark.usefixtures('admin_app')

PARTY_ID = PartyID('lan-party-2024-team-search-repo')
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('teamsearchrepobrand', 'Team Search Repo Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Team Search Repo')


@pytest.fixture(scope='module')
def captain(make_user):
    return make_user('TeamSearchRepoCaptain')


@pytest.fixture(scope='module')
def player(make_user):
    return make_user('TeamSearchRepoPlayer')


@pytest.fixture(scope='module')
def other_player(make_user):
    return make_user('TeamSearchRepoOther')


@pytest.fixture
def make_tournament(party):
    ids = []

    def _make():
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID,
            f'Team Search Repo {generate_uuid7()}',
            contestant_type=ContestantType.TEAM,
        ).unwrap()
        ids.append(tournament.id)
        return tournament.id

    yield _make

    db.session.rollback()
    for tournament_id in ids:
        for table in (
            'lan_tournament_participants',
            'lan_tournament_teams',
            'lan_tournament_log_entries',
        ):
            db.session.execute(
                text(f'DELETE FROM {table} WHERE tournament_id = :id'),  # noqa: S608
                {'id': tournament_id},
            )
        db.session.execute(
            text('DELETE FROM lan_tournaments WHERE id = :id'),
            {'id': tournament_id},
        )
    db.session.commit()


@pytest.fixture
def tournament_id(make_tournament):
    return make_tournament()


@pytest.fixture
def make_team(captain):
    def _make(tournament_id):
        team_id = generate_uuid7()
        db.session.execute(
            text(
                'INSERT INTO lan_tournament_teams '
                '(id, tournament_id, name, captain_user_id, created_at) '
                'VALUES (:id, :tournament_id, :name, :captain, :now)'
            ),
            {
                'id': team_id,
                'tournament_id': tournament_id,
                'name': f'Team {team_id}',
                'captain': captain.id,
                'now': NOW,
            },
        )
        db.session.commit()
        return team_id

    return _make


@pytest.fixture
def connection(tournament_id):
    """Yield a connection whose DDL is undone afterwards.

    Requests the tournament first, so its deletion runs after the rollback has
    released the locks.
    """
    db.session.close()
    database = os.environ.get('POSTGRES_DB', 'byceps_test')
    assert db.engine.url.database == database
    assert database.startswith('byceps_test')
    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def _violated_constraint(write):
    """Run the write and return the name of the constraint it violates."""
    with pytest.raises(IntegrityError) as excinfo:
        write()
    db.session.rollback()
    return excinfo.value.orig.diag.constraint_name


def test_one_post_per_player(make_tournament, make_team, player, other_player):
    tournament_id = make_tournament()
    other_tournament_id = make_tournament()
    team_id = make_team(tournament_id)

    def post(tournament, **subject):
        return repository.create_post_flush(tournament, 'note', NOW, **subject)

    player_post = post(tournament_id, user_id=player.id)
    post(tournament_id, user_id=other_player.id)
    post(other_tournament_id, user_id=player.id)
    team_post = post(tournament_id, team_id=team_id)
    db.session.commit()

    assert repository.find_player_post(tournament_id, player.id) == player_post
    assert repository.find_team_post(team_id) == team_post
    assert (player_post.note, player_post.team_id) == ('note', None)
    assert (team_post.user_id, team_post.created_at) == (None, NOW)
    assert len(repository.get_posts(tournament_id)) == 3

    assert (
        _violated_constraint(lambda: post(tournament_id, user_id=player.id))
        == f'uq_{POSTS}_user'
    )
    assert (
        _violated_constraint(lambda: post(tournament_id, team_id=team_id))
        == f'uq_{POSTS}_team'
    )
    assert (
        _violated_constraint(lambda: post(tournament_id))
        == f'ck_{POSTS}_one_subject'
    )

    assert repository.delete_player_post_flush(tournament_id, player.id)
    assert not repository.delete_player_post_flush(tournament_id, player.id)
    assert repository.delete_team_post_flush(team_id)
    assert not repository.delete_team_post_flush(team_id)
    db.session.commit()

    assert repository.find_player_post(tournament_id, player.id) is None
    assert repository.find_team_post(team_id) is None
    assert [p.user_id for p in repository.get_posts(tournament_id)] == [
        other_player.id
    ]
    assert repository.find_player_post(other_tournament_id, player.id)


def test_one_open_or_declined_invitation(
    tournament_id, make_team, captain, player, other_player
):
    team_id = make_team(tournament_id)
    second_team_id = make_team(tournament_id)

    def invite(team=team_id, user=player):
        return repository.create_invitation_flush(
            tournament_id, team, user.id, captain.id, NOW
        )

    def close(invitation, status):
        closed = repository.close_invitation_flush(
            invitation.id, status=status, closed_at=LATER
        )
        db.session.commit()
        return closed

    def blocking():
        return repository.find_open_or_declined_invitation(team_id, player.id)

    constraint = f'uq_{INVITATIONS}_open_or_declined'

    first = invite()
    db.session.commit()
    assert first.status == TeamInvitationStatus.OPEN
    assert first.closed_at is None
    assert blocking() == first
    assert _violated_constraint(invite) == constraint

    # Withdrawn and expired invitations allow another one.
    for status in (
        TeamInvitationStatus.WITHDRAWN,
        TeamInvitationStatus.EXPIRED,
    ):
        invitation = blocking()
        assert close(invitation, status)
        assert blocking() is None
        invite()
        db.session.commit()

    # A closed invitation cannot be closed again.
    assert not close(first, TeamInvitationStatus.DECLINED)
    assert (
        repository.find_invitation(first.id).status
        == TeamInvitationStatus.WITHDRAWN
    )

    declined = blocking()
    assert close(declined, TeamInvitationStatus.DECLINED)
    assert blocking().status == TeamInvitationStatus.DECLINED
    assert blocking().closed_at == LATER
    assert repository.count_open_invitations_for_team(team_id) == 0
    assert _violated_constraint(invite) == constraint

    second = invite(team=second_team_id)
    others = invite(user=other_player)
    db.session.commit()
    assert repository.count_open_invitations_for_team(team_id) == 1
    assert repository.get_open_invitations_for_team(team_id) == [others]
    assert repository.get_open_invitations_for_user(
        player.id, [tournament_id]
    ) == [second]
    assert repository.get_open_invitations_for_user(player.id, []) == []
    assert (
        repository.get_open_invitations_for_user(player.id, [generate_uuid7()])
        == []
    )

    assert (
        repository.close_open_invitations_for_user_flush(
            tournament_id,
            player.id,
            status=TeamInvitationStatus.EXPIRED,
            closed_at=LATER,
        )
        == 1
    )
    db.session.commit()

    assert (
        repository.find_invitation(second.id).status
        == TeamInvitationStatus.EXPIRED
    )
    assert repository.find_invitation(others.id) == others
    assert (
        repository.find_invitation(declined.id).status
        == TeamInvitationStatus.DECLINED
    )


@pytest.mark.parametrize('deleted', ['team', 'tournament'])
def test_rows_go_with_team_and_tournament(
    make_tournament, make_team, captain, player, deleted
):
    tournament_id = make_tournament()
    team_id = make_team(tournament_id)
    kept_team_id = make_team(tournament_id)
    player_post = repository.create_post_flush(
        tournament_id, 'note', NOW, user_id=player.id
    )
    for team in (team_id, kept_team_id):
        repository.create_post_flush(tournament_id, 'note', NOW, team_id=team)
    invitation, kept_invitation = (
        repository.create_invitation_flush(
            tournament_id, team, player.id, captain.id, NOW
        )
        for team in (team_id, kept_team_id)
    )
    db.session.commit()

    if deleted == 'team':
        tournament_repository.delete_team(team_id)
    else:
        db.session.execute(
            text('DELETE FROM lan_tournament_teams WHERE tournament_id = :id'),
            {'id': tournament_id},
        )
        db.session.execute(
            text(
                'DELETE FROM lan_tournament_log_entries '
                'WHERE tournament_id = :id'
            ),
            {'id': tournament_id},
        )
        db.session.execute(
            text('DELETE FROM lan_tournaments WHERE id = :id'),
            {'id': tournament_id},
        )
    db.session.commit()

    assert repository.find_team_post(team_id) is None
    assert repository.find_invitation(invitation.id) is None
    if deleted == 'team':
        assert repository.find_team_post(kept_team_id) is not None
        assert repository.find_invitation(kept_invitation.id) is not None
        assert repository.find_player_post(tournament_id, player.id) == (
            player_post
        )
    else:
        assert repository.get_posts(tournament_id) == []
        assert repository.find_invitation(kept_invitation.id) is None


def test_model_matches_migration(connection):
    model = _snapshot(connection)

    _build_schema_before_034(connection)
    _apply(connection, FORWARD)
    migrated = _snapshot(connection)

    for table in (POSTS, INVITATIONS):
        assert all(model[table])
        assert model[table] == migrated[table]
