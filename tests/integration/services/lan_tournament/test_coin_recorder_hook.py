"""
tests.integration.services.lan_tournament.test_coin_recorder_hook
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Who makes the coin recorder run, and until when players may leave.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.core.blueprints.site import views as core_site
from byceps.services.lan_tournament import (
    tournament_coin_history_service as coin_history,
    tournament_coin_repository as coin_repo,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_team_service as teams,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.party.models import PartyID

from tests.integration.services.lan_tournament.test_coin_routes import (
    _bound_to,
    _client,
    _enable,
    _get,
    _post,
    _tournament,
    ADMIN,
    administrator,  # noqa: F401
    any_site_app,  # noqa: F401
    extra,  # noqa: F401
    generic_app,  # noqa: F401
    generic_site,  # noqa: F401
    gv_app,  # noqa: F401
    gv_site,  # noqa: F401
    initiator,  # noqa: F401
    OPEN,
    SITE,
    site_apps,  # noqa: F401
    tv36_app,  # noqa: F401
    tv36_site,  # noqa: F401
    users,  # noqa: F401
    with_ticket,  # noqa: F401
    world,  # noqa: F401
)


CLOSED = TournamentStatus.REGISTRATION_CLOSED
ONGOING = TournamentStatus.ONGOING

REFUSED_TEAM = 'Cannot leave team after tournament has started or completed.'


@pytest.fixture
def other_party(brand, make_party, world):
    """Make a second party that binds coins nobody has recorded yet."""
    suffix = uuid4().hex[:8]
    party = make_party(
        brand,
        PartyID(f'lan-party-coin-hook-{suffix}'),
        f'LAN Party Coin Hook {suffix}',
    )
    _enable(world, party=party)
    created = tournament_service.create_tournament(
        party.id,
        f'Coin hook elsewhere {suffix}',
        contestant_type=ContestantType.SOLO,
        max_players=8,
        tournament_status=OPEN,
        coin_cost=2,
    )
    tournament, _ = created.unwrap()
    world.created.append(tournament.id)
    assert participants.join_tournament(
        tournament.id, world.users[7].id
    ).is_ok()
    return party


def _set_status(tournament, status) -> None:
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _movements(party_id) -> list:
    db.session.rollback()
    return coin_repo.get_recorded_bindings(party_id)


def _participant(tournament, user):
    db.session.rollback()
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


@pytest.mark.usefixtures('with_ticket')
@pytest.mark.parametrize('surface', ['site', 'admin'])
def test_anonymous_post_runs_no_recorder(
    world, generic_app, admin_app, surface
):
    _enable(world)
    if surface == 'site':
        app, url = generic_app, f'{SITE}/not-an-id/join'
    else:
        app, url = admin_app, f'{ADMIN}/tournaments/not-an-id/delete'

    with patch.object(
        coin_repo, 'lock_settings', wraps=coin_repo.lock_settings
    ) as lock:
        response = _client(app).post(url)

    assert response.status_code in {302, 403, 404}
    assert lock.call_count == 0


@pytest.mark.usefixtures('with_ticket')
def test_site_post_records_the_party_of_the_site_only(
    world, other_party, generic_app
):
    _enable(world)
    tournament = _tournament(world, 'Hook', cost=4)

    with patch.object(
        coin_repo, 'lock_settings', wraps=coin_repo.lock_settings
    ) as lock:
        response, _ = _post(
            generic_app, world.users[0], f'{SITE}/{tournament.id}/join'
        )

    assert response.status_code == 302
    assert [call.args for call in lock.call_args_list] == [(world.party.id,)]
    assert [b.cost for b in _movements(world.party.id)] == [4]
    assert _movements(other_party.id) == []


@pytest.mark.usefixtures('with_ticket')
def test_site_post_without_a_party_records_nothing(
    world, generic_app, generic_site
):
    _enable(world)
    _bound_to(generic_site, None)

    with patch.object(
        coin_repo, 'lock_settings', wraps=coin_repo.lock_settings
    ) as lock:
        _post(generic_app, world.users[0], f'{SITE}/not-an-id/join')

    assert lock.call_count == 0


@pytest.mark.usefixtures('with_ticket')
def test_post_to_a_disabled_site_is_a_404(world, generic_app):
    _enable(world)
    get_site = core_site._get_site

    with (
        patch.object(
            core_site,
            '_get_site',
            lambda: replace(get_site(), enabled=False),
        ),
        patch.object(
            coin_repo, 'lock_settings', wraps=coin_repo.lock_settings
        ) as lock,
    ):
        response = _client(generic_app).post(f'{SITE}/not-an-id/join')

    assert response.status_code == 404
    assert lock.call_count == 0


@pytest.mark.usefixtures('with_ticket')
def test_admin_post_records_every_party(
    world, other_party, admin_app, administrator
):
    _enable(world)

    _client(admin_app, administrator).post(f'{ADMIN}/tournaments/x/delete')

    assert [b.cost for b in _movements(other_party.id)] == [2]


def test_recorder_for_one_party_skips_a_party_without_coins(world):
    with patch.object(coin_repo, 'lock_settings') as lock:
        coin_history.record_party(world.party.id)

    assert lock.call_count == 0


def test_recorder_for_one_party_never_raises(world):
    _enable(world)

    with patch.object(
        coin_history, 'record_movements', side_effect=RuntimeError
    ) as record:
        coin_history.record_party(world.party.id)

    assert record.call_count == 1


@pytest.mark.usefixtures('with_ticket')
def test_player_leaves_after_registration_closed(world, any_site_app):
    app = any_site_app
    player = world.users[0]
    tournament = _tournament(world, 'Leave', cost=1)
    assert participants.join_tournament(tournament.id, player.id).is_ok()
    _set_status(tournament, CLOSED)
    view_url = f'{SITE}/{tournament.id}'
    button = f'action="{view_url}/leave"'

    assert button in _get(app, view_url, player)

    response, _ = _post(app, player, f'{view_url}/leave')

    assert response.status_code == 302
    assert _participant(tournament, player) is None


@pytest.mark.usefixtures('with_ticket')
def test_player_cannot_leave_a_running_tournament(world, any_site_app):
    app = any_site_app
    player = world.users[0]
    tournament = _tournament(world, 'Running', cost=1)
    assert participants.join_tournament(tournament.id, player.id).is_ok()
    _set_status(tournament, ONGOING)
    view_url = f'{SITE}/{tournament.id}'

    assert f'action="{view_url}/leave"' not in _get(app, view_url, player)

    response, flashes = _post(app, player, f'{view_url}/leave')

    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['danger']
    assert _participant(tournament, player) is not None


def _team_of_two(world):
    tournament = _tournament(
        world,
        'Team',
        cost=1,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=4,
        max_teams=4,
        max_players=None,
    )
    captain, member = world.users[:2]
    team, _ = teams.create_team(
        tournament.id, f'Team {uuid4().hex[:8]}', captain.id, by_player=True
    ).unwrap()
    assert teams.join_team_by_user(team.id, member.id).is_ok()
    return tournament, team, member


@pytest.mark.usefixtures('with_ticket')
def test_member_leaves_the_team_after_registration_closed(world, any_site_app):
    app = any_site_app
    tournament, team, member = _team_of_two(world)
    _set_status(tournament, CLOSED)
    team_url = f'{SITE}/teams/{team.id}'

    assert f'action="{team_url}/leave"' in _get(app, team_url, member)

    response, _ = _post(app, member, f'{team_url}/leave')

    assert response.status_code == 302
    assert _participant(tournament, member) is None


@pytest.mark.usefixtures('with_ticket')
def test_member_cannot_leave_the_team_of_a_running_tournament(
    world, any_site_app
):
    app = any_site_app
    tournament, team, member = _team_of_two(world)
    _set_status(tournament, ONGOING)
    team_url = f'{SITE}/teams/{team.id}'

    assert f'action="{team_url}/leave"' not in _get(app, team_url, member)

    response, flashes = _post(app, member, f'{team_url}/leave')

    assert response.status_code == 302
    assert flashes == [('danger', REFUSED_TEAM)]
    assert _participant(tournament, member) is not None
