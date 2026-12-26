"""
tests.integration.services.lan_tournament.test_waiting_team_moves_up_after_leave
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A waiting team moves up once the member who blocked it is gone.
"""

# Imported fixtures are also parameter names.
# ruff: noqa: F811

import pytest

from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service as coins,
    tournament_repository,
    tournament_team_service as teams,
    tournament_waitlist_service as waitlist,
)

from tests.integration.services.lan_tournament.test_team_waitlist_engine import (  # noqa: E501
    _bound,
    _free_place,
    _promote,
    _record,
    _team,
    _waiting,
    admin,  # noqa: F401
    COST,
    make_world,  # noqa: F401
    world,  # noqa: F401
)


def _leave(seated):
    return teams.leave_team(seated.members[1].id)


def _remove(seated):
    return teams.remove_team_member(seated.team.id, seated.users[1].id)


REMOVALS = pytest.mark.parametrize('remove', [_leave, _remove])


def _blocked_team(world, admin, *, free_place=True):
    """Add a waiting team that its second member blocks."""
    first = _team(world, 'Alpha')
    _team(world, 'Bravo')
    blocked = _team(world, 'Charlie', size=2, waiting=True)
    assert coins.adjust_user_coins(
        world.party.id,
        blocked.users[1].id,
        -9,
        expected_adjustment=0,
        reason='test',
        confirm_overbook=False,
        initiator=admin,
    ).is_ok()
    if free_place:
        _free_place(first)
        assert _promote(world).promoted_teams == ()
    return blocked


@REMOVALS
def test_waiting_team_moves_up_when_the_blocker_is_gone(world, admin, remove):
    blocked = _blocked_team(world, admin)

    with _record(signals.team_promoted) as events:
        assert remove(blocked).is_ok()

    assert _waiting(world) == set()
    assert [e.team_id for e in events] == [blocked.team.id]
    assert _bound(blocked) == [COST]


@REMOVALS
def test_no_move_without_a_free_place(world, admin, remove):
    blocked = _blocked_team(world, admin, free_place=False)

    with _record(signals.team_promoted) as events:
        assert remove(blocked).is_ok()

    assert _waiting(world) == {blocked.team.id}
    assert events == []


@REMOVALS
def test_no_move_with_the_automatic_off(make_world, admin, remove):
    world = make_world(auto=False)
    blocked = _blocked_team(world, admin)

    with _record(signals.team_promoted) as events:
        assert remove(blocked).is_ok()

    assert _waiting(world) == {blocked.team.id}
    assert events == []


@REMOVALS
def test_failing_queue_keeps_the_removal(world, admin, monkeypatch, remove):
    blocked = _blocked_team(world, admin)

    def _fail(*args, **kwargs):
        raise RuntimeError('queue is down')

    monkeypatch.setattr(waitlist, 'promote_pending', _fail)

    assert remove(blocked).is_ok()

    members = tournament_repository.get_participants_for_team(blocked.team.id)
    assert [m.user_id for m in members] == [blocked.users[0].id]
