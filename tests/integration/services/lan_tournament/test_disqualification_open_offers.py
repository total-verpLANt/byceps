"""
tests.integration.services.lan_tournament.test_disqualification_open_offers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- the fixtures are imported

from dataclasses import replace

import pytest

from byceps.services.lan_tournament import (
    tournament_disqualification_service as disqualification,
    tournament_participant_service as participant_service,
    tournament_repository,
    tournament_substitute_repository,
    tournament_team_search_repository as search_repository,
    tournament_team_search_service as search,
)
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)

from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    MEMBER_A1,
    TEAMLESS,
    TICKETLESS,
    _accept,
    _ok,
    _request,
    _row,
    enqueue,
    events,
    users,
    world,
)
from tests.integration.services.lan_tournament.test_team_search_service import (  # noqa: F401
    _events,
    _invite,
    _listed,
    _participant,
    _status,
    _team,
    _tournament,
    admin,
    make_world,
)


REASON = 'The candidate was disqualified from this tournament.'


def _disqualify(tournament_id, initiator, **kwargs):
    result = disqualification.disqualify(
        tournament_id, public_text='Cheated.', initiator=initiator, **kwargs
    )
    assert result.is_ok(), result.unwrap_err()


def _search_state(world, player, team):
    return (
        search.get_open_invitations_for_user(world.party.id, player.id),
        search.get_board(_tournament(world), team.captain.id),
        search_repository.find_player_post(world.tournament_id, player.id),
    )


def test_disqualification_closes_invitations_and_search_post(make_world, admin):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    player = _listed(world)
    invitation = _invite(world, team, player)
    _ok(
        participant_service.admin_add_participant(
            world.tournament_id, player.id
        )
    )
    bystander = _listed(world, name='bystander')
    kept = _invite(world, other, bystander)

    _disqualify(
        world.tournament_id,
        admin,
        participant_id=_participant(world, player).id,
    )

    invitations, board, post = _search_state(world, player, team)
    assert invitations == []
    assert board.sent_invitations == ()
    assert player.id not in {p.user_id for p in board.players}
    assert post is None
    assert _status(invitation) == TeamInvitationStatus.EXPIRED
    assert _status(kept) == TeamInvitationStatus.OPEN
    assert 'team-search-post-cleared' in _events(world)


def test_disqualifying_a_team_closes_offers_that_name_its_members(world):
    w = world()
    offer = _ok(_request(w, MEMBER_A1, TEAMLESS))
    _set_team(w, TEAMLESS, w.team_b)

    _disqualify(w.tournament.id, w.users[TICKETLESS], team_id=w.team_b.id)

    stored = tournament_substitute_repository.find_substitution(
        w.tournament.id, offer.id
    )
    assert stored.status == SubstitutionStatus.REJECTED
    assert stored.review_reason == REASON


@pytest.mark.parametrize('accepted', [False, True])
def test_disqualification_closes_substitute_offers(accepted, world):
    w = world()
    candidate = w.users[TEAMLESS]
    offer = _ok(_request(w, MEMBER_A1, TEAMLESS))
    if accepted:
        _ok(_accept(w, offer, TEAMLESS))

    _disqualify(
        w.tournament.id,
        w.users[TICKETLESS],
        participant_id=_row(w, TEAMLESS).id,
    )

    stored = tournament_substitute_repository.find_substitution(
        w.tournament.id, offer.id
    )
    assert stored.status == SubstitutionStatus.REJECTED
    assert stored.review_reason == REASON
    assert (
        tournament_substitute_repository.get_open_offers_for_candidate(
            w.tournament.id, candidate.id
        )
        == []
    )


def test_normal_removal_leaves_the_search_alone(make_world):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)
    _ok(
        participant_service.admin_add_participant(
            world.tournament_id, player.id
        )
    )

    _ok(
        participant_service.admin_remove_participant(
            world.tournament_id, _participant(world, player).id
        )
    )

    assert _status(invitation) == TeamInvitationStatus.OPEN
    assert search_repository.find_player_post(world.tournament_id, player.id)


def _set_team(w, user_index, team):
    """Put the player into the team, as a join after the offer would."""
    tournament_repository.update_participant_flush(
        replace(_row(w, user_index), team_id=team.id)
    )
    tournament_repository.commit_session()
