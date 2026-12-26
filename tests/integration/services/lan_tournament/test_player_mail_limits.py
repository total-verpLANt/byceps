"""
tests.integration.services.lan_tournament.test_player_mail_limits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A captain cannot send one player a mail without end.
"""

# ruff: noqa: F811 -- the fixtures are imported

from uuid import uuid4

import pytest

from byceps.services.lan_tournament import (
    signals,
    tournament_substitute_service as substitutes,
    tournament_team_search_service as search,
    tournament_team_service as teams,
)
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    CANDIDATE,
    CAPTAIN_A,
    MEMBER_A1,
    MEMBER_A2,
    OTHER_CANDIDATE,
    TEAMLESS,
    THIRD_CANDIDATE,
    TICKETLESS,
    _offer,
    _ok,
    _request,
    enqueue,
    events,
    users,
    world,
)
from tests.integration.services.lan_tournament.test_team_search_service import (  # noqa: F401
    _capture,
    _invite,
    _listed,
    _participant,
    _team,
    admin,
    make_world,
)

DECLINED_REQUEST = 'This player has declined a substitute request of this team.'
ASKED_TOO_OFTEN = 'This team cannot ask this player again.'
TEAM_CAP = 'This team cannot send any more substitute requests.'
DECLINED_CAPTAIN = 'This player has declined one of your invitations.'
INVITED_TOO_OFTEN = 'You cannot invite this player again.'


@pytest.fixture(scope='module')
def more_candidates(make_user, make_ticket_category, party):
    token = uuid4().hex[:8]
    category = make_ticket_category(party.id, f'Mail Limits {token}')
    created = [make_user(f'MailLimit{i}-{token}') for i in range(3)]
    for user in created:
        ticket_creation_service.create_ticket(category, user, user=user)
    return created


def _cancel(w, substitution, *, requester=CAPTAIN_A):
    return _ok(
        substitutes.cancel_substitution_request(
            w.tournament.id, substitution.id, requester=w.users[requester]
        )
    )


def _decline(w, substitution, candidate):
    return _ok(
        substitutes.decline_substitution(
            w.tournament.id,
            substitution.id,
            candidate=w.users[candidate],
            reason=None,
        )
    )


def test_a_team_asks_the_same_player_twice_at_most(world, events):
    w = world()
    for _ in range(2):
        _cancel(w, _ok(_request(w, MEMBER_A1, CANDIDATE)))

    refused = _request(w, MEMBER_A2, CANDIDATE)

    assert refused.unwrap_err() == ASKED_TOO_OFTEN
    assert len(events.requested) == 2
    assert _request(w, MEMBER_A2, OTHER_CANDIDATE).is_ok()


def test_a_decline_stops_further_requests(world, events):
    w = world()
    _decline(w, _ok(_request(w, MEMBER_A1, CANDIDATE)), CANDIDATE)

    refused = _request(w, MEMBER_A1, CANDIDATE)

    assert refused.unwrap_err() == DECLINED_REQUEST
    assert len(events.requested) == 1


def test_a_team_sends_ten_requests_at_most(world, events, more_candidates):
    w = world()
    w.users = [*w.users, *more_candidates]
    first_extra = len(w.users) - len(more_candidates)
    candidates = [
        CANDIDATE,
        OTHER_CANDIDATE,
        THIRD_CANDIDATE,
        first_extra,
        first_extra + 1,
    ]
    for candidate in candidates:
        for _ in range(2):
            _cancel(w, _ok(_request(w, MEMBER_A1, candidate)))

    refused = _request(w, MEMBER_A1, first_extra + 2)

    assert refused.unwrap_err() == TEAM_CAP
    assert len(events.requested) == 10
    # Offers of the orga neither count nor are limited.
    assert _offer(w, MEMBER_A1, CANDIDATE).is_ok()


def _listed_and_captain(world):
    team = _team(world)
    player = _listed(world)
    return team, player


def _recreate(world, team):
    """Leave the team, which deletes it, and create the next one."""
    left = teams.leave_team(_participant(world, team.captain).id)
    assert left.is_ok(), left.unwrap_err()
    created = teams.create_team(
        world.tournament_id,
        f'Team {uuid4().hex[:8]}',
        team.captain.id,
        by_player=True,
    )
    assert created.is_ok(), created.unwrap_err()
    team.team = created.unwrap()[0]


def test_a_decline_survives_the_deletion_of_the_team(make_world):
    world = make_world()
    team, player = _listed_and_captain(world)
    invitation = _invite(world, team, player)
    assert search.decline(
        invitation.id, player.id, party_id=world.party.id
    ).is_ok()

    _recreate(world, team)
    with _capture(signals.team_invitation_sent) as sent:
        refused = search.invite(team.team.id, team.captain.id, player.id)

    assert refused.unwrap_err() == DECLINED_CAPTAIN
    assert sent == []
    other = _team(world, name='other')
    _invite(world, other, player)


def test_the_captain_limit_survives_the_deletion_of_the_team(make_world):
    world = make_world()
    team, player = _listed_and_captain(world)
    _invite(world, team, player)
    _recreate(world, team)
    _invite(world, team, player)
    _recreate(world, team)

    with _capture(signals.team_invitation_sent) as sent:
        refused = search.invite(team.team.id, team.captain.id, player.id)

    assert refused.unwrap_err() == INVITED_TOO_OFTEN
    assert sent == []
    _invite(world, _team(world, name='other'), player)
