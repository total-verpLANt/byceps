"""
tests.integration.services.lan_tournament.test_substitution_team_removal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A team that is deleted or emptied takes its open and active
substitutions with it: nobody stays held as an original.
"""

# ruff: noqa: F811 -- the fixtures are imported

from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_participant_service as participant_service,
    tournament_substitute_repository,
    tournament_repository,
    tournament_service,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.party.models import PartyID

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    account_locks,
    admin,
    extra,
)
from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    ACTIVE,
    CANDIDATE,
    CAPTAIN_A,
    CAPTAIN_B,
    MEMBER_A1,
    MEMBER_A2,
    MEMBER_B,
    OTHER_CANDIDATE,
    TEAMLESS,
    TICKETLESS,
    _accepted,
    _activated,
    _committed_status,
    _removed_row,
    _request,
    _return,
    _row,
    enqueue,
    events,
    users,
    world,
)

REMOVED = substitutes.SUBSTITUTE_TEAM_REMOVED_REASON
RETURNED = SubstitutionStatus.RETURNED
REJECTED = SubstitutionStatus.REJECTED


@pytest.fixture(scope='module')
def coin_users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'TeamRemoval{i}x{token}') for i in range(8)]


@pytest.fixture
def coin_world(make_brand, make_party, coin_users, admin, extra):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'teamremoval{suffix}', f'Team Removal Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-teamremoval-{suffix}'),
        f'LAN Party Team Removal {suffix}',
    )
    created = []
    yield SimpleNamespace(
        party=party, users=coin_users, admin=admin, extra=extra, created=created
    )
    db.session.rollback()
    for tournament_id in created:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


def _substitution(team, substitution_id):
    (found,) = [
        s
        for s in tournament_substitute_repository.get_substitutions_for_team(
            team.id
        )
        if s.id == substitution_id
    ]
    return found


def _closing_entries(w, event_type):
    return [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            w.tournament.id
        )
        if e.event_type == event_type and e.data.get('reason') == REMOVED
    ]


def _delete_team(w, team):
    return team_service.delete_team(
        team.id, initiator_id=w.users[TICKETLESS].id
    )


def _orphan_captain(w):
    """Make the captain of team A somebody outside it."""
    db.session.execute(
        update(DbTournamentTeam)
        .where(DbTournamentTeam.id == w.team_a.id)
        .values(captain_user_id=w.users[TEAMLESS].id)
    )
    db.session.commit()


def test_delete_team_closes_the_active_substitution(world, events):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    assert activated.status is ACTIVE

    deleted = _delete_team(w, w.team_a)

    assert deleted.is_ok(), deleted.unwrap_err()
    closed = _substitution(w.team_a, activated.id)
    assert closed.status is RETURNED
    assert _committed_status(activated.id) is RETURNED
    assert closed.return_reason == REMOVED
    assert closed.returned_by == w.users[TICKETLESS].id
    assert closed.returned_at is not None
    assert _row(w, MEMBER_A1) is None
    assert _removed_row(w, MEMBER_A1) is not None
    (entry,) = _closing_entries(w, 'participant-substitute-returned')
    assert entry.data['substitution_id'] == str(activated.id)
    assert entry.initiator_id == w.users[TICKETLESS].id
    assert events.returned == []

    again = _return(w, activated)
    assert again.is_err()

    readd = participant_service.admin_add_participant(
        w.tournament.id,
        w.users[MEMBER_A1].id,
        team_id=w.team_b.id,
        initiator=w.users[TICKETLESS],
    )
    assert readd.is_ok(), readd.unwrap_err()


def test_remove_team_member_closes_the_substitution_of_an_emptied_team(
    world,
):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    _orphan_captain(w)

    for index in (MEMBER_A2, CANDIDATE, CAPTAIN_A):
        assert _substitution(w.team_a, activated.id).status is ACTIVE
        removed = team_service.remove_team_member(
            w.team_a.id,
            w.users[index].id,
            initiator_id=w.users[TICKETLESS].id,
        )
        assert removed.is_ok(), removed.unwrap_err()

    closed = _substitution(w.team_a, activated.id)
    assert closed.status is RETURNED
    assert _committed_status(activated.id) is RETURNED
    assert closed.return_reason == REMOVED
    assert len(_closing_entries(w, 'participant-substitute-returned')) == 1


def test_admin_remove_participant_closes_the_substitution_of_an_emptied_team(
    world,
):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)

    for index in (MEMBER_A2, CANDIDATE, CAPTAIN_A):
        assert _substitution(w.team_a, activated.id).status is ACTIVE
        removed = participant_service.admin_remove_participant(
            w.tournament.id,
            _row(w, index).id,
            initiator=w.users[TICKETLESS],
        )
        assert removed.is_ok(), removed.unwrap_err()

    closed = _substitution(w.team_a, activated.id)
    assert closed.status is RETURNED
    assert _committed_status(activated.id) is RETURNED
    assert closed.return_reason == REMOVED
    assert closed.returned_by == w.users[TICKETLESS].id
    assert len(_closing_entries(w, 'participant-substitute-returned')) == 1


def test_delete_team_rejects_an_open_request(world):
    w = world()
    requested = _request(w, MEMBER_A1, CANDIDATE).unwrap()
    accepted = _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    assert requested.status is SubstitutionStatus.REQUESTED
    assert accepted.status is SubstitutionStatus.ACCEPTED

    deleted = _delete_team(w, w.team_a)

    assert deleted.is_ok(), deleted.unwrap_err()
    for substitution in (requested, accepted):
        closed = _substitution(w.team_a, substitution.id)
        assert closed.status is REJECTED
        assert _committed_status(substitution.id) is REJECTED
        assert closed.review_reason == REMOVED
        assert closed.reviewed_by == w.users[TICKETLESS].id
        assert closed.reviewed_at is not None
    assert len(_closing_entries(w, 'participant-substitute-rejected')) == 2
    assert _closing_entries(w, 'participant-substitute-returned') == []


def test_closing_leaves_the_substitution_of_another_team_alone(world):
    w = world()
    in_a = _activated(w, MEMBER_A1, CANDIDATE)
    in_b = _activated(w, MEMBER_B, OTHER_CANDIDATE, requester=CAPTAIN_B)

    deleted = _delete_team(w, w.team_a)

    assert deleted.is_ok(), deleted.unwrap_err()
    assert _committed_status(in_a.id) is RETURNED
    assert _committed_status(in_b.id) is ACTIVE
    untouched = _substitution(w.team_b, in_b.id)
    assert untouched.return_reason is None
    assert untouched.returned_by is None
    assert len(_closing_entries(w, 'participant-substitute-returned')) == 1


def test_close_team_substitutions_flush_counts_and_skips_finished_rows(world):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    returned = _return(w, activated)
    assert returned.is_ok(), returned.unwrap_err()
    open_request = _request(w, MEMBER_A2, CANDIDATE).unwrap()

    count = substitutes.close_team_substitutions_flush(
        w.tournament.id,
        w.team_a.id,
        now=datetime.now(UTC),
        initiator_id=None,
    )
    db.session.commit()

    assert count == 1
    assert _committed_status(activated.id) is RETURNED
    assert _committed_status(open_request.id) is REJECTED
    assert _substitution(w.team_a, activated.id).return_reason != REMOVED
    closed = _substitution(w.team_a, open_request.id)
    assert closed.reviewed_by is None
    assert closed.review_reason == REMOVED


def test_deleting_a_team_with_a_held_original_needs_no_acknowledgement(
    coin_world,
):
    w = rb._delete_team_world(coin_world, held=True)
    assert rb._participant(w.tournament, w.victim).removed_at is not None
    assert rb._free(coin_world, w.victim) == rb.FREE_BEFORE

    deleted = rb._delete_team(coin_world, w, w.loser)

    assert deleted.is_ok(), deleted.unwrap_err()
    assert rb._marked(w.tournament) == set()
    assert rb._overbook_entries(w.tournament) == []
    assert rb._free(coin_world, w.victim) >= rb.FREE_BEFORE
    (closed,) = [
        s
        for s in tournament_substitute_repository.get_substitutions_for_team(
            w.loser
        )
    ]
    assert closed.status is RETURNED
    assert closed.return_reason == REMOVED


def test_ticket_purge_closes_the_substitution_of_an_emptied_team(
    world, monkeypatch
):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    ticketless = {w.users[i].id for i in (CAPTAIN_A, MEMBER_A2, CANDIDATE)}
    monkeypatch.setattr(
        participant_service.ticket_service,
        'select_ticket_users_for_party',
        lambda user_ids, party_id: {
            u for u in user_ids if u not in ticketless
        },
    )

    purged = participant_service.remove_participants_without_tickets(
        w.tournament.id,
        w.tournament.party_id,
        initiator_id=w.users[TICKETLESS].id,
    )

    assert purged.is_ok(), purged.unwrap_err()
    assert purged.unwrap() == 3
    closed = _substitution(w.team_a, activated.id)
    assert closed.status is RETURNED
    assert _committed_status(activated.id) is RETURNED
    assert closed.return_reason == REMOVED
    assert closed.returned_by == w.users[TICKETLESS].id
    assert len(_closing_entries(w, 'participant-substitute-returned')) == 1
