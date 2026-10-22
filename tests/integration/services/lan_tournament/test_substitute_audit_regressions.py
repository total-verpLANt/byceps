"""
tests.integration.services.lan_tournament.test_substitute_audit_regressions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One regression test per finding of the F-12 audit, against the real
database. Every state is read back through a connection of its own, so an
uncommitted change cannot pass for a committed one.
"""

from contextlib import contextmanager
import re
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_elimination_service as elimination,
    tournament_invitation_service as invitations,
    tournament_match_service as matches,
    tournament_participant_service as participants,
    tournament_qualification_service as qualification,
    tournament_repository as repo,
    tournament_seeding_service as seeding,
    tournament_service as lifecycle,
    tournament_substitute_service as substitutes,
    tournament_team_service as teams,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)
from tests.integration.services.lan_tournament.test_substitute_concurrency import (
    accepted_of,
    activated_of,
    ADMIN,
    assert_waits_for_the_tournament_row,
    audited,
    build_world,
    CANDIDATE,
    CAPTAIN_A,
    capture,
    committed,
    contender,
    make_users,
    MEMBER_A1,
    MEMBER_A2,
    ok_value,
    OTHER_CANDIDATE,
    purge_tournament,
    request_of,
    row_of,
    rows_of_user,
    team_user_ids,
    wait_of,
)


NOT_ALLOWED = 'Only the team captain can update this team.'
NOT_ALLOWED_TO_DELETE = 'Only the team captain can delete this team.'


# -- fixtures and helpers --


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    return make_users(make_user, make_ticket_category, party, 'SubAudit')


@pytest.fixture
def world(party, users, monkeypatch):
    """Build running team tournaments and remove them afterwards."""
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def build():
        built = build_world(party, users, label='Substitute audit')
        created.append(built.tournament.id)
        return built

    yield build
    for tournament_id in created:
        purge_tournament(tournament_id)


@pytest.fixture
def playoff_world(party, users, monkeypatch):
    """Build running team round robins and remove them afterwards."""
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def build():
        return _build_playoff_world(party, users, users[ADMIN], created)

    yield build
    for tournament_id in created:
        purge_tournament(tournament_id)


def _build_playoff_world(party, users, admin, created_ids):
    """Make a running team round robin, two teams of the group go on.

    Four teams of two share one group. The lower the team's index, the more
    matches it wins, so teams 0 and 1 qualify and teams 2 and 3 do not.
    """
    result = lifecycle.create_tournament(
        party.id,
        f'Substitute audit playoffs {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=1,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players_in_team=2,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    created_ids.append(tournament.id)

    created = []
    for captain, member in zip(users[0:8:2], users[1:8:2], strict=True):
        added = participants.admin_add_participant(tournament.id, captain.id)
        assert added.is_ok(), added.unwrap_err()
        team, _ = ok_value(
            teams.create_team(
                tournament.id, f'Team {generate_uuid7()}', captain.id
            )
        )
        added = participants.admin_add_participant(
            tournament.id, member.id, team_id=team.id
        )
        assert added.is_ok(), added.unwrap_err()
        created.append(team)

    ok_value(
        lifecycle.change_status(
            tournament.id, TournamentStatus.REGISTRATION_CLOSED
        )
    )
    ok_value(matches.generate_round_robin_bracket(tournament.id))
    ok_value(
        lifecycle.change_status(
            tournament.id, TournamentStatus.ONGOING, admin.id
        )
    )

    strength = {team.id: -index for index, team in enumerate(created)}
    for match in repo.get_matches_for_tournament(tournament.id):
        sides = matches.get_contestants_for_match(match.id)
        winner, loser = sorted(
            (side.team_id for side in sides), key=strength.get, reverse=True
        )
        ok_value(
            matches.admin_set_and_confirm_match(
                match.id, admin.id, {winner: 2, loser: 1}
            )
        )
    return tournament, created


def _release_playoffs(tournament, admin):
    board = ok_value(seeding.ensure_playoff_draft(tournament.id))
    ok_value(
        qualification.release_playoffs(
            tournament.id, expected_version=board.version, initiator_id=admin.id
        )
    )


# -- CRIT 1: the original player could never return --


def test_original_can_return_after_swap(world, users):
    w = world()
    tid = w.tournament.id
    original = row_of(w, users[MEMBER_A1])
    owners_before = {m.id: m.user_id for m in committed(tid).members}

    swapped = activated_of(w, users, MEMBER_A1, CANDIDATE)

    held = committed(tid)
    [kept] = rows_of_user(held, users[MEMBER_A1])
    [substitute] = rows_of_user(held, users[CANDIDATE])
    # The original's row stays, apart from the substitute's own row.
    assert kept.id == original.id and kept.removed
    assert kept.team_id == w.team_a.id
    assert substitute.id != original.id
    assert substitute.id == swapped.substitute_participant_id
    assert substitute.team_id == w.team_a.id and not substitute.removed
    assert team_user_ids(held, w.team_a) == {
        users[i].id for i in (CAPTAIN_A, MEMBER_A2, CANDIDATE)
    }

    returned = ok_value(
        substitutes.return_original(
            tid, swapped.id, initiator=users[ADMIN], reason='back'
        )
    )

    after = committed(tid)
    [back] = rows_of_user(after, users[MEMBER_A1])
    [gone] = rows_of_user(after, users[CANDIDATE])
    assert returned.status is SubstitutionStatus.RETURNED
    assert [s.status for s in after.substitutions] == [
        SubstitutionStatus.RETURNED
    ]
    assert back.id == original.id and not back.removed
    assert back.team_id == w.team_a.id
    assert gone.id == substitute.id and gone.removed
    assert team_user_ids(after, w.team_a) == {
        users[i].id for i in (CAPTAIN_A, MEMBER_A1, MEMBER_A2)
    }
    # No row was ever handed to another user, and none was deleted.
    owners_after = {m.id: m.user_id for m in after.members}
    assert {i: owners_after.get(i) for i in owners_before} == owners_before
    assert len(audited(after, 'participant-substitute-returned')) == 1
    assert row_of(w, users[MEMBER_A1]).id == original.id


# -- CRIT 2: no lock on any writer --


def _prepare_writer(name, w, users):
    """Return the writer's contender body and the status its row ends in."""
    tid = w.tournament.id
    outgoing = row_of(w, users[MEMBER_A1])
    candidate, admin = users[CANDIDATE], users[ADMIN]
    if name == 'request_substitute':
        body = contender(
            substitutes.request_substitute,
            tid,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=candidate.id,
            note=None,
            requester=users[CAPTAIN_A],
        )
        return body, SubstitutionStatus.REQUESTED
    if name == 'admin_insert_substitute':
        body = contender(
            substitutes.admin_insert_substitute,
            tid,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=candidate.id,
            initiator=admin,
            reason='by decree',
        )
        return body, SubstitutionStatus.REQUESTED

    if name in (
        'accept_substitution',
        'decline_substitution',
        'cancel_substitution_request',
    ):
        requested = ok_value(request_of(w, users, MEMBER_A1, CANDIDATE))
    elif name in ('approve_substitution', 'reject_substitution'):
        requested = accepted_of(w, users, MEMBER_A1, CANDIDATE)
    else:
        requested = activated_of(w, users, MEMBER_A1, CANDIDATE)

    writers = {
        'accept_substitution': (
            substitutes.accept_substitution,
            {'candidate': candidate},
            SubstitutionStatus.ACCEPTED,
        ),
        'decline_substitution': (
            substitutes.decline_substitution,
            {'candidate': candidate, 'reason': 'no time'},
            SubstitutionStatus.DECLINED,
        ),
        'cancel_substitution_request': (
            substitutes.cancel_substitution_request,
            {'requester': users[CAPTAIN_A]},
            SubstitutionStatus.CANCELLED,
        ),
        'approve_substitution': (
            substitutes.approve_substitution,
            {'reviewer': admin, 'reason': None},
            SubstitutionStatus.ACTIVE,
        ),
        'reject_substitution': (
            substitutes.reject_substitution,
            {'reviewer': admin, 'reason': 'not now'},
            SubstitutionStatus.REJECTED,
        ),
        'return_original': (
            substitutes.return_original,
            {'initiator': admin, 'reason': 'back'},
            SubstitutionStatus.RETURNED,
        ),
    }
    function, arguments, status = writers[name]
    return contender(function, tid, requested.id, **arguments), status


# The harness runs these in every transaction of a contender.
_HARNESS_STATEMENTS = ('SET LOCAL', 'SHOW ', 'SELECT pg_backend_pid')


@contextmanager
def _recorded_statements():
    """Record what each contender thread sends to the database."""
    statements = {}

    def record(connection, cursor, statement, parameters, context, many):
        name = threading.current_thread().name
        statements.setdefault(name, []).append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)


def _first_statement(statements, label):
    """Return the first statement the contender sent on its own."""
    return next(
        statement
        for statement in statements[f'race-{label}']
        if not statement.startswith(_HARNESS_STATEMENTS)
    )


@pytest.mark.parametrize(
    'name',
    [
        'request_substitute',
        'admin_insert_substitute',
        'accept_substitution',
        'decline_substitution',
        'cancel_substitution_request',
        'approve_substitution',
        'reject_substitution',
        'return_original',
    ],
)
def test_writers_take_tournament_lock(
    admin_app, monkeypatch, world, users, name
):
    """Park a holder on the tournament row; each of the eight writers waits.

    Every public writer of the service is listed, so a new one has to be
    added here. An insert that references the tournament also waits on its
    row (foreign key), so the first statement is checked as well.
    """
    w = world()
    tid = w.tournament.id
    body, final_status = _prepare_writer(name, w, users)

    with _recorded_statements() as statements:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(repo, 'get_tournament_for_update', only='holder')
            holder, waiter, blocked = race.hold_and_wait(
                seam, lambda: repo.get_tournament_for_update(tid), body, name
            )
            wait = wait_of(waiter, holder) if blocked else None
            seam.release.set()
            race.join(holder)
            done = race.join(waiter)
    assert blocked, f'{name} never waited for the tournament row'
    assert_waits_for_the_tournament_row(wait)
    # The lock comes first: the writer read nothing and wrote nothing before.
    first = _first_statement(statements, name)
    assert re.search(r'FROM lan_tournaments\b', first), first[-100:]
    assert first.rstrip().endswith('FOR UPDATE'), first[-100:]

    assert done.ok, done.error
    assert [s.status for s in committed(tid).substitutions] == [final_status]


# -- HIGH 3: a duplicate request was a 500 --


def test_duplicate_request_returns_err_not_500(world, users):
    w = world()
    tid = w.tournament.id
    outgoing = row_of(w, users[MEMBER_A1])

    with capture(signals.substitution_requested) as requested_events:
        first = ok_value(request_of(w, users, MEMBER_A1, CANDIDATE))
        same = request_of(w, users, MEMBER_A1, CANDIDATE)
        other_candidate = request_of(
            w, users, MEMBER_A1, OTHER_CANDIDATE, requester=MEMBER_A1
        )
        offered = substitutes.admin_insert_substitute(
            tid,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=users[OTHER_CANDIDATE].id,
            initiator=users[ADMIN],
            reason='again',
        )
        ok_value(
            substitutes.accept_substitution(
                tid, first.id, candidate=users[CANDIDATE]
            )
        )
        after_acceptance = request_of(w, users, MEMBER_A1, OTHER_CANDIDATE)

    duplicates = [same, other_candidate, offered, after_acceptance]
    assert [r.unwrap_err() for r in duplicates] == (
        [substitutes.SUBSTITUTION_OPEN_ERROR] * len(duplicates)
    )
    facts = committed(tid)
    assert [(s.id, s.status) for s in facts.substitutions] == [
        (first.id, SubstitutionStatus.ACCEPTED)
    ]
    assert len(audited(facts, 'participant-substitute-requested')) == 1
    assert [e.substitution_id for e in requested_events] == [first.id]

    # The refusals left the session and the slot usable.
    ok_value(
        substitutes.cancel_substitution_request(
            tid, first.id, requester=users[CAPTAIN_A]
        )
    )
    again = ok_value(request_of(w, users, MEMBER_A1, OTHER_CANDIDATE))
    assert [(s.id, s.status) for s in committed(tid).substitutions] == [
        (first.id, SubstitutionStatus.CANCELLED),
        (again.id, SubstitutionStatus.REQUESTED),
    ]


# -- HIGH 7: the departed captain kept control of the team --


def _captain_writers(team, as_user, target, *, delete=True):
    """Run the captain-only writers as the user; return the refusals."""
    update = teams.update_team(
        team.id,
        name=f'Renamed {generate_uuid7()}',
        tag=None,
        description=None,
        image_url=None,
        join_code=None,
        current_user_id=as_user.id,
    )
    transfer = teams.transfer_captain(
        team.id, target.id, acting_captain_id=as_user.id
    )
    remove = teams.remove_team_member(
        team.id, target.id, acting_captain_id=as_user.id
    )
    results = [update, transfer, remove]
    if delete:
        results.append(teams.delete_team(team.id, current_user_id=as_user.id))
    return [r.unwrap_err() if r.is_err() else 'allowed' for r in results]


def test_departed_captain_loses_control(world, users):
    w = world()
    tid = w.tournament.id
    team = w.team_a
    departed, successor, other = (
        users[CAPTAIN_A],
        users[MEMBER_A1],
        users[MEMBER_A2],
    )

    with capture(signals.captain_transferred) as handovers:
        swapped = activated_of(w, users, CAPTAIN_A, CANDIDATE)

    # The captaincy went to the longest-standing member, not the substitute.
    assert swapped.outgoing_was_captain is True
    facts = committed(tid)
    assert facts.captains[team.id] == successor.id
    assert [
        (e.old_captain_user_id, e.new_captain_user_id) for e in handovers
    ] == [(departed.id, successor.id)]
    assert team_user_ids(facts, team) == {
        successor.id,
        other.id,
        users[CANDIDATE].id,
    }

    # Nothing of the team is theirs any more.
    assert _captain_writers(team, departed, other) == [
        NOT_ALLOWED,
        NOT_ALLOWED,
        NOT_ALLOWED,
        NOT_ALLOWED_TO_DELETE,
    ]
    assert committed(tid).captains[team.id] == successor.id
    assert team_user_ids(committed(tid), team) == team_user_ids(facts, team)

    # The new captain acts as captain, so the refusals are about the person.
    ok_value(
        teams.transfer_captain(
            team.id, other.id, acting_captain_id=successor.id
        )
    )
    assert committed(tid).captains[team.id] == other.id

    # A pointer that still names the departed captain gives no control either.
    repo.update_team_captain_flush(team.id, departed.id)
    repo.commit_session()
    assert _captain_writers(team, departed, successor, delete=False) == [
        NOT_ALLOWED,
        NOT_ALLOWED,
        NOT_ALLOWED,
    ]
    assert team_user_ids(committed(tid), team) == team_user_ids(facts, team)


# -- HIGH 8: a team that is out in a group phase could not supply a substitute --


def test_group_phase_out_team_member_eligible(playoff_world, users):
    tournament, groups = playoff_world()
    tid = tournament.id
    first, qualified, out_one, out_two = groups
    # The world seats users 0 to 7 as four teams of two, in this order.
    captain, outgoing, from_qualified, candidate, other_out = (
        users[0],
        users[1],
        users[3],
        users[5],
        users[7],
    )

    def eligible(user):
        return substitutes.is_eligible_candidate(
            repo.get_tournament(tid, fresh=True),
            user.id,
            outgoing_team_id=first.id,
        )

    # The group phase decided nothing yet: nobody is out.
    assert set(elimination.get_out_states(tid).values()) == {OutReason.NOT_OUT}
    assert eligible(candidate).unwrap_err() == (
        substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )

    _release_playoffs(tournament, users[ADMIN])

    states = elimination.get_out_states(tid)
    assert states[str(out_one.id)] is OutReason.NOT_QUALIFIED
    assert states[str(out_two.id)] is OutReason.NOT_QUALIFIED
    assert states[str(first.id)] is OutReason.NOT_OUT
    assert states[str(qualified.id)] is OutReason.NOT_OUT
    assert eligible(candidate).is_ok()
    assert eligible(other_out).is_ok()
    assert eligible(from_qualified).unwrap_err() == (
        substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )

    swapped = activated_of(
        SimpleNamespace(tournament=tournament),
        users,
        users.index(outgoing),
        users.index(candidate),
        requester=users.index(captain),
    )

    facts = committed(tid)
    [substitute] = rows_of_user(facts, candidate)
    [original] = rows_of_user(facts, outgoing)
    assert swapped.substitute_participant_id == substitute.id
    assert substitute.team_id == first.id and not substitute.removed
    assert original.removed
    assert team_user_ids(facts, first) == {captain.id, candidate.id}
    assert team_user_ids(facts, out_one) == {users[4].id}


# -- MED 9: a slot that was removed meanwhile could still be approved --


def test_removed_slot_cannot_be_approved(world, users):
    w = world()
    tid = w.tournament.id
    accepted = accepted_of(w, users, MEMBER_A1, CANDIDATE)
    outgoing = row_of(w, users[MEMBER_A1])

    with capture(signals.substitution_activated) as activated_events:
        ok_value(
            participants.admin_remove_participant(
                tid, outgoing.id, initiator=users[ADMIN]
            )
        )
        refused = substitutes.approve_substitution(
            tid, accepted.id, reviewer=users[ADMIN], reason=None
        )

    assert refused.unwrap_err() == substitutes.SUBSTITUTE_STALE_ERROR
    facts = committed(tid)
    assert [(s.id, s.status, s.substitute_id) for s in facts.substitutions] == [
        (accepted.id, SubstitutionStatus.ACCEPTED, None)
    ]
    assert rows_of_user(facts, users[CANDIDATE]) == []
    assert team_user_ids(facts, w.team_a) == {
        users[CAPTAIN_A].id,
        users[MEMBER_A2].id,
    }
    assert activated_events == []
    assert audited(facts, 'participant-substitute-approved') == []

    # The refusal rolled back, so the stale request can be closed at once.
    closed = ok_value(
        substitutes.reject_substitution(
            tid, accepted.id, reviewer=users[ADMIN], reason='the slot is gone'
        )
    )
    assert closed.status is SubstitutionStatus.REJECTED
    assert [s.status for s in committed(tid).substitutions] == [
        SubstitutionStatus.REJECTED
    ]
