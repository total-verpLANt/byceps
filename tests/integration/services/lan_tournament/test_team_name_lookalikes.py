"""
tests.integration.services.lan_tournament.test_team_name_lookalikes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Team names and tags that look alike count as taken, and editing a team
survives its deletion by another request.
"""

# ruff: noqa: F811 -- the fixtures are imported

import unicodedata

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_repository,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import ContestantType

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)


NAME_TAKEN = 'A team with this name already exists in this tournament.'
TAG_TAKEN = 'A team with this tag already exists in this tournament.'
NAME = 'Blue Ärgers'
TAG = 'BLU'
LOOKALIKE_NAMES = [
    'Blue\u200b Ärgers',
    'Blue \u00adÄr\u200dgers',
    'Ｂｌｕｅ Ärgers',
    unicodedata.normalize('NFD', 'Blue Ärgers'),
    'BLUE ÄRGERS',
    '  Blue\u3000\u00a0 Ärgers ',
]
LOOKALIKE_TAGS = ['B\u200bLU', 'ＢＬＵ', 'blu']


@pytest.fixture
def setup(world):
    tournament = rb._tournament(
        world, 'Names', contestant_type=ContestantType.TEAM
    )
    for user in world.users[:4]:
        rb._join(tournament, user)
    team, _ = tournament_team_service.create_team(
        tournament.id, NAME, world.users[0].id, tag=TAG
    ).unwrap()
    return tournament, team


def _create(world, tournament, index, name, tag=None):
    return tournament_team_service.create_team(
        tournament.id, name, world.users[index].id, tag=tag
    )


def _update(team, *, name=None, tag=None, description=None):
    return tournament_team_service.update_team(
        team.id,
        name=team.name if name is None else name,
        tag=team.tag if tag is None else tag,
        description=description,
        image_url=None,
        join_code=None,
    )


@pytest.mark.parametrize('name', LOOKALIKE_NAMES)
def test_create_refuses_lookalike_name(world, setup, name):
    tournament, _ = setup

    result = _create(world, tournament, 1, name)

    assert result.is_err()
    assert result.unwrap_err() == NAME_TAKEN


@pytest.mark.parametrize('tag', LOOKALIKE_TAGS)
def test_create_refuses_lookalike_tag(world, setup, tag):
    tournament, _ = setup

    result = _create(world, tournament, 1, 'Other', tag=tag)

    assert result.is_err()
    assert result.unwrap_err() == TAG_TAKEN


@pytest.mark.parametrize('name', LOOKALIKE_NAMES)
def test_update_refuses_lookalike_name(world, setup, name):
    tournament, _ = setup
    other, _ = _create(world, tournament, 1, 'Other').unwrap()

    result = _update(other, name=name)

    assert result.is_err()
    assert result.unwrap_err() == NAME_TAKEN


@pytest.mark.parametrize('tag', LOOKALIKE_TAGS)
def test_update_refuses_lookalike_tag(world, setup, tag):
    tournament, _ = setup
    other, _ = _create(world, tournament, 1, 'Other', tag='OTH').unwrap()

    result = _update(other, tag=tag)

    assert result.is_err()
    assert result.unwrap_err() == TAG_TAKEN


def test_name_is_stored_as_typed(world, setup):
    tournament, _ = setup

    team, _ = _create(world, tournament, 1, 'Ｒｅｄ\u200b  Team').unwrap()

    assert tournament_repository.get_team(team.id).name == 'Ｒｅｄ\u200b  Team'


def test_team_keeping_its_name_stays_editable_beside_a_lookalike(world, setup):
    tournament, team = setup
    other, _ = _create(world, tournament, 1, 'Other', tag='OTH').unwrap()
    db_other = db.session.get(tournament_repository.DbTournamentTeam, other.id)
    db_other.name = 'Blue\u200b Ärgers'
    db_other.tag = 'B\u200bLU'
    db.session.commit()

    result = _update(team, description='still editable')

    assert result.is_ok(), result.unwrap_err()
    assert result.unwrap().description == 'still editable'


def test_update_returns_err_if_the_team_is_deleted_while_waiting(
    world, setup, monkeypatch
):
    tournament, team = setup
    real = tournament_repository.get_tournament_for_update
    real_lock = tournament_repository.lock_tournament_for_update
    deleted = []

    def delete_first():
        if not deleted:
            deleted.append(True)
            with db.engine.begin() as connection:
                connection.exec_driver_sql(
                    'UPDATE lan_tournament_participants SET team_id = NULL'
                    ' WHERE team_id = %(id)s',
                    {'id': team.id},
                )
                connection.exec_driver_sql(
                    'DELETE FROM lan_tournament_teams WHERE id = %(id)s',
                    {'id': team.id},
                )

    def patched(tournament_id):
        delete_first()
        return real(tournament_id)

    def patched_lock(tournament_id):
        delete_first()
        return real_lock(tournament_id)

    monkeypatch.setattr(
        tournament_repository, 'get_tournament_for_update', patched
    )
    monkeypatch.setattr(
        tournament_repository, 'lock_tournament_for_update', patched_lock
    )

    result = _update(team, description='too late')

    assert deleted
    assert result.is_err()
    assert result.unwrap_err() == 'Team not found.'
