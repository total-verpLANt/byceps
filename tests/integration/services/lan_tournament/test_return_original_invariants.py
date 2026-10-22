"""
tests.integration.services.lan_tournament.test_return_original_invariants
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Check what `return_original` refuses: a full team, an original without an
active account and an original without a ticket.
"""

# ruff: noqa: F811

from contextlib import contextmanager

from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_participant_service as participant_service,
    tournament_substitute_service as substitutes,
)
from byceps.services.ticketing import ticket_revocation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket
from byceps.services.user import user_command_service

from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    ACTIVE,
    CANDIDATE,
    MEMBER_A1,
    OTHER_CANDIDATE,
    TICKETLESS,
    _activated,
    _committed_status,
    _ok,
    _removed_row,
    _return,
    _row,
    _team_user_ids,
    enqueue,
    events,
    users,
    world,
)


@contextmanager
def _suspended(user, initiator):
    user_command_service.suspend_account(user, initiator, 'return check')
    db.session.commit()
    try:
        yield
    finally:
        user_command_service.unsuspend_account(user, initiator, 'restored')
        db.session.commit()


@contextmanager
def _ticket_revoked(w, user, initiator):
    tickets = db.session.scalars(
        select(DbTicket)
        .filter_by(party_id=w.tournament.party_id)
        .filter_by(used_by_id=user.id)
    ).all()
    ticket_ids = [t.id for t in tickets]
    for ticket_id in ticket_ids:
        ticket_revocation_service.revoke_ticket(ticket_id, initiator)
    try:
        yield
    finally:
        for ticket_id in ticket_ids:
            db.session.get(DbTicket, ticket_id).revoked = False
        db.session.commit()


def _assert_unchanged(w, activated, members):
    assert _committed_status(activated.id) is ACTIVE
    assert _removed_row(w, MEMBER_A1) is not None
    assert _row(w, MEMBER_A1) is None
    assert _team_user_ids(w.team_a) == members


def test_return_refuses_when_the_team_is_full(world, events):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    removed = participant_service.admin_remove_participant(
        w.tournament.id, _row(w, CANDIDATE).id, initiator=w.users[TICKETLESS]
    )
    assert removed.is_ok(), removed.unwrap_err()
    added = participant_service.admin_add_participant(
        w.tournament.id,
        w.users[OTHER_CANDIDATE].id,
        team_id=w.team_a.id,
        initiator=w.users[TICKETLESS],
    )
    assert added.is_ok(), added.unwrap_err()
    members = _team_user_ids(w.team_a)
    assert len(members) == 3

    result = _return(w, activated)

    assert result.is_err()
    assert result.unwrap_err() == substitutes.SUBSTITUTE_TEAM_FULL_ERROR
    _assert_unchanged(w, activated, members)
    assert len(members) == 3
    assert events.returned == []


def test_return_refuses_an_original_with_an_inactive_account(world, events):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    members = _team_user_ids(w.team_a)

    with _suspended(w.users[MEMBER_A1], w.users[TICKETLESS]):
        result = _return(w, activated)

    assert result.is_err()
    assert result.unwrap_err() == substitutes.SUBSTITUTE_ORIGINAL_INACTIVE_ERROR
    _assert_unchanged(w, activated, members)
    assert events.returned == []


def test_return_refuses_an_original_without_a_ticket(world, events):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    members = _team_user_ids(w.team_a)

    with _ticket_revoked(w, w.users[MEMBER_A1], w.users[TICKETLESS]):
        result = _return(w, activated)

    assert result.is_err()
    assert (
        result.unwrap_err() == substitutes.SUBSTITUTE_ORIGINAL_NO_TICKET_ERROR
    )
    _assert_unchanged(w, activated, members)
    assert events.returned == []


def test_return_still_works_in_a_team_with_room(world, events):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)

    returned = _ok(_return(w, activated))

    assert returned.status is substitutes.SubstitutionStatus.RETURNED
    assert _row(w, MEMBER_A1) is not None
    assert _row(w, CANDIDATE) is None
    assert w.users[MEMBER_A1].id in _team_user_ids(w.team_a)
    assert w.users[CANDIDATE].id not in _team_user_ids(w.team_a)
    assert len(_team_user_ids(w.team_a)) == 3
