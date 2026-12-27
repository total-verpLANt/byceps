"""
tests.integration.services.lan_tournament.test_team_delete_log
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Deleting a team writes one audit entry that keeps its name.
"""

# ruff: noqa: F811 -- the fixtures are imported

from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_repository,
    tournament_team_service,
)

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)


def _deletions(tournament):
    return [
        entry
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if entry.event_type == 'team-deleted'
    ]


def test_deleting_a_team_logs_name_members_and_actor(world):
    tournament, (team, *_) = rb._team_world(world)
    members = tournament_repository.get_participants_for_team(team.id)

    result = tournament_team_service.delete_team(
        team.id, initiator_id=world.users[0].id
    )

    assert result.is_ok(), result.unwrap_err()
    [entry] = _deletions(tournament)
    assert entry.initiator_id == world.users[0].id
    assert entry.data['team_id'] == str(team.id)
    assert entry.data['team_name'] == team.name
    assert sorted(entry.data['user_ids']) == sorted(
        str(member.user_id) for member in members
    )


def test_the_captain_is_the_actor_of_their_deletion(world):
    tournament, (team, *_) = rb._team_world(world)

    result = tournament_team_service.delete_team(
        team.id, current_user_id=team.captain_user_id
    )

    assert result.is_ok(), result.unwrap_err()
    [entry] = _deletions(tournament)
    assert entry.initiator_id == team.captain_user_id


def test_a_refused_deletion_logs_nothing(world):
    tournament, (team, *_) = rb._team_world(world)
    rb._start(world, tournament)

    assert tournament_team_service.delete_team(team.id).is_err()

    assert _deletions(tournament) == []
