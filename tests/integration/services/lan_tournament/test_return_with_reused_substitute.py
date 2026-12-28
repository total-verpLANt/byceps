"""
tests.integration.services.lan_tournament.test_return_with_reused_substitute
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A substitute who left the team and took another place in it holds that
newer place: returning the first original must not remove them.
"""

# ruff: noqa: F811 -- the fixtures are imported

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service as coins,
    tournament_participant_service as participant_service,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    ACTIVE,
    CANDIDATE,
    CAPTAIN_A,
    MEMBER_A1,
    MEMBER_A2,
    OTHER_CANDIDATE,
    SUSPENDED,
    TICKETLESS,
    _accept,
    _activated,
    _approve,
    _committed_status,
    _ok,
    _removed_row,
    _request,
    _return,
    _row,
    _team_user_ids,
    _user_ids,
    enqueue,
    events,
    world,
)


RETURNED = SubstitutionStatus.RETURNED
COST = 4


@pytest.fixture
def party(make_brand, make_party):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = generate_uuid7().hex[-8:]
    brand = make_brand(f'reuse{suffix}', f'Reuse Brand {suffix}')
    return make_party(
        brand,
        PartyID(f'lan-party-reuse-{suffix}'),
        f'LAN Party Reuse {suffix}',
    )


@pytest.fixture
def users(make_user, make_ticket_category, party):
    token = generate_uuid7().hex[-8:]
    created = [make_user(f'Reuse{i}-{token}') for i in range(SUSPENDED + 1)]
    category = make_ticket_category(party.id, f'Reuse {token}')
    for i, user in enumerate(created):
        if i != TICKETLESS:
            ticket_creation_service.create_ticket(category, user, user=user)
    return created


@pytest.fixture
def coin_world(world, users):
    """Build a running team tournament with coins and a cost."""

    def build():
        w = world()
        enabled = coins.set_party_coin_settings(
            w.tournament.party_id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=users[TICKETLESS],
        )
        assert enabled.is_ok(), enabled.unwrap_err()
        db.session.execute(
            update(DbTournament)
            .where(DbTournament.id == w.tournament.id)
            .values(coin_cost=COST)
        )
        db.session.commit()
        return w

    return build


def _remove_by_captain(w, user_index):
    removed = team_service.remove_team_member(
        w.team_a.id,
        w.users[user_index].id,
        initiator_id=w.users[CAPTAIN_A].id,
        acting_captain_id=w.users[CAPTAIN_A].id,
    )
    assert removed.is_ok(), removed.unwrap_err()


def _remove_by_admin(w, user_index):
    removed = participant_service.admin_remove_participant(
        w.tournament.id,
        _row(w, user_index).id,
        initiator=w.users[TICKETLESS],
    )
    assert removed.is_ok(), removed.unwrap_err()


REMOVALS = pytest.mark.parametrize(
    'remove', [_remove_by_captain, _remove_by_admin], ids=['captain', 'admin']
)


def _reused(w, remove):
    """Let the candidate replace A2, leave, and replace A1."""
    first = _activated(w, MEMBER_A2, CANDIDATE)
    remove(w, CANDIDATE)
    second = _activated(w, MEMBER_A1, CANDIDATE)
    assert second.substitute_participant_id == first.substitute_participant_id
    return first, second


def _bound(w, user_index):
    return coins.get_balance(
        w.tournament.party_id, w.users[user_index].id
    ).bound


@REMOVALS
def test_return_keeps_the_reused_substitute(coin_world, events, remove):
    w = coin_world()
    first, second = _reused(w, remove)
    assert _bound(w, CANDIDATE) == COST

    returned = _ok(_return(w, first))

    assert returned.status is RETURNED
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A2, CANDIDATE
    )
    assert _row(w, CANDIDATE).id == second.substitute_participant_id
    assert _bound(w, CANDIDATE) == COST
    assert _bound(w, MEMBER_A2) == COST
    assert _committed_status(second.id) is ACTIVE
    assert [
        (e.substitution_id, e.substitute_stays) for e, _ in events.returned
    ] == [(first.id, True)]


@REMOVALS
def test_return_of_the_newer_original_then_removes_the_substitute(
    coin_world, remove
):
    w = coin_world()
    first, second = _reused(w, remove)
    _ok(_return(w, first))

    returned = _ok(_return(w, second))

    assert returned.status is RETURNED
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A1, MEMBER_A2
    )
    assert _row(w, CANDIDATE) is None
    assert _removed_row(w, CANDIDATE) is not None
    assert _bound(w, CANDIDATE) == 0


def test_return_of_the_newer_original_first_removes_the_substitute(coin_world):
    w = coin_world()
    first, second = _reused(w, _remove_by_captain)

    _ok(_return(w, second))

    assert _row(w, CANDIDATE) is None
    assert _bound(w, CANDIDATE) == 0
    assert _committed_status(first.id) is ACTIVE


def test_newer_means_activated_later_not_requested_later(coin_world):
    w = coin_world()
    # Asked for first, approved after the other substitution.
    early = _ok(_request(w, MEMBER_A1, CANDIDATE))
    first = _activated(w, MEMBER_A2, CANDIDATE)
    _remove_by_captain(w, CANDIDATE)
    second = _ok(_approve(w, _ok(_accept(w, early, CANDIDATE))))

    _ok(_return(w, first))

    assert _row(w, CANDIDATE).id == second.substitute_participant_id
    assert _committed_status(second.id) is ACTIVE


def test_reused_substitute_counts_towards_the_team_size(coin_world, events):
    w = coin_world()
    first, second = _reused(w, _remove_by_captain)
    added = participant_service.admin_add_participant(
        w.tournament.id,
        w.users[OTHER_CANDIDATE].id,
        team_id=w.team_a.id,
        initiator=w.users[TICKETLESS],
    )
    assert added.is_ok(), added.unwrap_err()
    members = _team_user_ids(w.team_a)

    result = _return(w, first)

    assert result.is_err(), 'the team would have four members'
    assert result.unwrap_err() == substitutes.SUBSTITUTE_TEAM_FULL_ERROR
    assert _team_user_ids(w.team_a) == members
    assert _row(w, MEMBER_A2) is None
    assert _committed_status(first.id) is ACTIVE
    assert _committed_status(second.id) is ACTIVE
    assert events.returned == []


def test_reused_substitute_keeps_the_captaincy(coin_world, events):
    w = coin_world()
    first, second = _reused(w, _remove_by_captain)
    handed = team_service.transfer_captain(w.team_a.id, w.users[CANDIDATE].id)
    assert handed.is_ok(), handed.unwrap_err()
    events.captains.clear()

    _ok(_return(w, first))

    captain = team_service.get_team(w.team_a.id).captain_user_id
    assert captain == w.users[CANDIDATE].id
    assert events.captains == []


def test_normal_return_still_removes_the_substitute(coin_world, events):
    w = coin_world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)

    returned = _ok(_return(w, activated))

    assert returned.status is RETURNED
    assert [e.substitute_stays for e, _ in events.returned] == [False]
    assert _row(w, CANDIDATE) is None
    assert _bound(w, CANDIDATE) == 0
    assert _bound(w, MEMBER_A1) == COST
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A1, MEMBER_A2
    )
    assert [
        s.status
        for s in tournament_substitute_repository.get_substitutions_for_team(
            w.team_a.id
        )
    ] == [RETURNED]
