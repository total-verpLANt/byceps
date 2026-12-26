"""
tests.integration.services.lan_tournament.test_team_delete_status
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A team cannot be deleted once the tournament has started.
"""

# ruff: noqa: F811 -- the fixtures are imported

from datetime import datetime, UTC

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_admin_people_pages import (  # noqa: F401
    _page,
    administrator,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)


REFUSED = (
    'A team cannot be deleted after the tournament has started.'
    ' Remove its members instead.'
)
ADMIN = 'http://admin.acmecon.test/lan-tournaments'
STARTED = [
    TournamentStatus.ONGOING,
    TournamentStatus.PAUSED,
    TournamentStatus.COMPLETED,
    TournamentStatus.CANCELLED,
]


def _set_status(tournament, status):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _snapshot(tournament):
    return (
        {
            t.id
            for t in tournament_repository.get_teams_for_tournament(
                tournament.id
            )
        },
        {
            (p.id, p.team_id)
            for p in tournament_repository.get_participants_for_tournament(
                tournament.id
            )
        },
        {
            match_id: sorted(str(c.team_id) for c in contestants)
            for match_id, contestants in (
                tournament_match_service.get_contestants_for_tournament(
                    tournament.id
                ).items()
            )
        },
    )


def _wait(tournament, team):
    tournament_waitlist_repository.create_entry_flush(
        tournament.id,
        team.captain_user_id,
        datetime.now(UTC),
        team_id=team.id,
    )
    db.session.commit()


@pytest.mark.parametrize('status', STARTED)
def test_delete_team_refused_after_the_start(world, status):
    tournament, (team, *_) = rb._team_world(world)
    _set_status(tournament, status)
    before = _snapshot(tournament)

    result = tournament_team_service.delete_team(team.id)

    assert result.is_err()
    assert result.unwrap_err() == REFUSED
    assert _snapshot(tournament) == before


def test_delete_team_before_the_start(world):
    tournament, (team, *_) = rb._team_world(world)

    result = tournament_team_service.delete_team(team.id)

    assert result.is_ok(), result.unwrap_err()
    assert tournament_repository.find_team(team.id) is None


@pytest.mark.parametrize('status', STARTED)
def test_delete_waiting_team_after_the_start(world, status):
    tournament, _ = rb._team_world(world, teams=3)
    waiting, _ = tournament_team_service.create_team(
        tournament.id, 'Waiting Team', world.users[6].id
    ).unwrap()
    _wait(tournament, waiting)
    _set_status(tournament, status)

    result = tournament_team_service.delete_team(waiting.id)

    assert result.is_ok(), result.unwrap_err()
    assert tournament_repository.find_team(waiting.id) is None


def test_delete_tournament_with_teams_still_works(world):
    tournament, _ = rb._team_world(world)
    rb._start(world, tournament)

    tournament_service.delete_tournament(tournament.id)

    assert tournament_repository.find_tournament(tournament.id) is None


def test_removing_all_members_gives_the_opponent_the_walkover(world):
    tournament, _ = rb._team_world(world)
    rb._start(world, tournament)
    match = rb._round_zero(tournament)[0]
    gone, opponent = (
        c.team_id
        for c in tournament_match_service.get_contestants_for_match(match.id)
    )
    members = sorted(
        tournament_repository.get_participants_for_team(gone),
        key=lambda p: (
            p.user_id == tournament_repository.get_team(gone).captain_user_id
        ),
    )

    for member in members:
        removed = tournament_participant_service.admin_remove_participant(
            tournament.id, member.id, initiator=world.admin
        )
        assert removed.is_ok(), removed.unwrap_err()

    emptied = tournament_repository.get_team(gone)
    assert emptied.removed_at is not None
    assert tournament_repository.get_participants_for_team(gone) == []
    assert rb._confirmed(match)
    next_match_id = tournament_repository.get_match(match.id).next_match_id
    assert opponent in {
        c.team_id
        for c in tournament_match_service.get_contestants_for_match(
            next_match_id
        )
    }


def test_admin_pages_hide_delete_after_the_start(
    world, admin_app, administrator
):
    tournament, (team, *_) = rb._team_world(world, teams=3)
    waiting, _ = tournament_team_service.create_team(
        tournament.id, 'Waiting Team', world.users[6].id
    ).unwrap()
    teams_url = f'{ADMIN}/tournaments/{tournament.id}/teams'
    participants_url = f'{ADMIN}/tournaments/{tournament.id}/participation'
    delete = f'/lan-tournaments/teams/{team.id}/delete'

    for url in (teams_url, participants_url):
        assert delete in _page(admin_app, administrator, url), url

    rb._start(world, tournament)
    _wait(tournament, waiting)

    for url in (teams_url, participants_url):
        assert delete not in _page(admin_app, administrator, url), url
    html = _page(admin_app, administrator, teams_url)
    assert f'/lan-tournaments/teams/{waiting.id}/delete' in html
