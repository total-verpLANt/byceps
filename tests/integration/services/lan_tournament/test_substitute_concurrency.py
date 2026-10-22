"""
tests.integration.services.lan_tournament.test_substitute_concurrency
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Race the substitute writers for the tournament row on real PostgreSQL.

Every contender runs in its own thread with its own session and backend. The
holder is parked inside its open transaction at a seam of the real code path.
The other contender is then observed in `pg_blocking_pids` as blocked by the
holder, on the `lan_tournaments` row, before the holder is released. Every
persisted fact is read back through a connection of its own.

The world builder, the readers and the race helpers are shared with
`test_substitute_audit_regressions`.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import delete, text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_invitation_service as invitations,
    tournament_participant_service as participants,
    tournament_repository as repo,
    tournament_service as lifecycle,
    tournament_substitute_repository as substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_service as teams,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.match_readiness import (
    DbMatchInvitation,
    DbMatchPairing,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)


# 0 captains team A with 1 and 2, 3 captains team B with 4. 5 and 6 are free
# candidates with a ticket, 9 holds no ticket and plays the admin.
CAPTAIN_A, MEMBER_A1, MEMBER_A2, CAPTAIN_B, MEMBER_B = range(5)
CANDIDATE, OTHER_CANDIDATE, ADMIN = 5, 6, 9


# -- world, shared with the audit regressions --


def make_users(make_user, make_ticket_category, party, label):
    """Create ten users, nine of them with a ticket for the party."""
    suffix = uuid4().hex[:8]
    created = [make_user(f'{label}{i}-{suffix}') for i in range(10)]
    category = make_ticket_category(party.id, f'{label} {suffix}')
    for user in created[:ADMIN]:
        ticket_creation_service.create_ticket(category, user, user=user)
    return created


def set_status(tournament_id, status):
    db.session.get(DbTournament, tournament_id).tournament_status = status.name
    db.session.commit()


def add_match(tournament_id, teams_in_match):
    now = datetime.now(UTC).replace(tzinfo=None)
    match = DbTournamentMatch(
        generate_uuid7(), tournament_id, now, match_order=0, round=0
    )
    db.session.add(match)
    db.session.flush()
    for team in teams_in_match:
        db.session.add(
            DbTournamentMatchToContestant(
                generate_uuid7(), match.id, now, team_id=team.id
            )
        )
    db.session.commit()
    return match.id


def build_world(party, users, *, label):
    """Make a running team tournament: two teams and a match between them."""
    result = lifecycle.create_tournament(
        party.id,
        f'{label} {generate_uuid7()}',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players_in_team=3,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()

    created = []
    for captain, *members in (users[:3], users[3:5]):
        added = participants.admin_add_participant(tournament.id, captain.id)
        assert added.is_ok(), added.unwrap_err()
        made = teams.create_team(
            tournament.id, f'Team {generate_uuid7()}', captain.id
        )
        assert made.is_ok(), made.unwrap_err()
        team, _ = made.unwrap()
        for member in members:
            added = participants.admin_add_participant(
                tournament.id, member.id, team_id=team.id
            )
            assert added.is_ok(), added.unwrap_err()
        created.append(team)

    set_status(tournament.id, TournamentStatus.ONGOING)
    return SimpleNamespace(
        tournament=tournament,
        team_a=created[0],
        team_b=created[1],
        match_id=add_match(tournament.id, created),
    )


def purge_tournament(tournament_id):
    """Remove what the world and its threads committed outside any fixture."""
    db.session.rollback()
    if repo.find_tournament(tournament_id) is not None:
        lifecycle.delete_tournament(tournament_id)
    for model in (DbMatchInvitation, DbMatchPairing, DbTournamentLogEntry):
        db.session.execute(
            delete(model).where(model.tournament_id == tournament_id)
        )
    db.session.commit()


def row_of(world, user):
    return repo.find_participant_by_user(world.tournament.id, user.id)


def ok_value(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def request_of(world, users, outgoing, candidate, *, requester=CAPTAIN_A):
    return substitutes.request_substitute(
        world.tournament.id,
        outgoing_participant_id=row_of(world, users[outgoing]).id,
        candidate_user_id=users[candidate].id,
        note=None,
        requester=users[requester],
    )


def accepted_of(world, users, outgoing, candidate):
    substitution = ok_value(request_of(world, users, outgoing, candidate))
    return ok_value(
        substitutes.accept_substitution(
            world.tournament.id, substitution.id, candidate=users[candidate]
        )
    )


def activated_of(world, users, outgoing, candidate, *, requester=CAPTAIN_A):
    substitution = ok_value(
        request_of(world, users, outgoing, candidate, requester=requester)
    )
    ok_value(
        substitutes.accept_substitution(
            world.tournament.id, substitution.id, candidate=users[candidate]
        )
    )
    return ok_value(
        substitutes.approve_substitution(
            world.tournament.id,
            substitution.id,
            reviewer=users[ADMIN],
            reason=None,
        )
    )


def committed(tournament_id):
    """Read the persisted facts through a connection of its own."""
    params = {'tournament_id': tournament_id}
    with db.engine.connect() as connection:

        def rows(sql):
            return connection.execute(text(sql), params).all()

        substitutions = [
            SimpleNamespace(
                id=id_,
                status=SubstitutionStatus(status),
                outgoing_id=outgoing_id,
                substitute_id=substitute_id,
            )
            for id_, status, outgoing_id, substitute_id in rows(
                'SELECT id, status, outgoing_participant_id,'
                ' substitute_participant_id FROM lan_tournament_substitutions'
                ' WHERE tournament_id = :tournament_id'
                ' ORDER BY requested_at, id'
            )
        ]
        members = [
            SimpleNamespace(
                id=id_,
                user_id=user_id,
                team_id=team_id,
                removed=removed_at is not None,
            )
            for id_, user_id, team_id, removed_at in rows(
                'SELECT id, user_id, team_id, removed_at'
                ' FROM lan_tournament_participants'
                ' WHERE tournament_id = :tournament_id'
            )
        ]
        captains = {
            team_id: captain_user_id
            for team_id, captain_user_id in rows(
                'SELECT id, captain_user_id FROM lan_tournament_teams'
                ' WHERE tournament_id = :tournament_id'
            )
        }
        audit = [
            (event_type, data)
            for event_type, data in rows(
                'SELECT event_type, data FROM lan_tournament_log_entries'
                ' WHERE tournament_id = :tournament_id ORDER BY occurred_at'
            )
        ]
    return SimpleNamespace(
        substitutions=substitutions,
        members=members,
        captains=captains,
        audit=audit,
    )


def team_user_ids(facts, team):
    """Return the users who sit on the team and are not removed."""
    return {
        m.user_id
        for m in facts.members
        if m.team_id == team.id and not m.removed
    }


def rows_of_user(facts, user):
    return [m for m in facts.members if m.user_id == user.id]


def audited(facts, event_type):
    return [data for kind, data in facts.audit if kind == event_type]


@contextmanager
def capture(signal):
    events = []

    def receiver(sender, event):
        events.append(event)

    signal.connect(receiver)
    try:
        yield events
    finally:
        signal.disconnect(receiver)


# -- race helpers, shared with the audit regressions --


def outcome(result):
    if result.is_err():
        return SimpleNamespace(ok=False, error=result.unwrap_err(), value=None)
    return SimpleNamespace(ok=True, error=None, value=result.unwrap())


def contender(function, *args, **kwargs):
    """Return a contender body that runs the writer and reports its outcome."""

    def call():
        return outcome(function(*args, **kwargs))

    return call


def wait_of(waiter, holder):
    """Return what the waiter's backend waits for, and who blocks it.

    `pg_stat_activity.query` is cut at 1 kB, so the row is identified by the
    tuple lock on its relation in `pg_locks` instead. Call it while the
    holder is parked: a worker's pid is overwritten by its next transaction.
    """
    with db.engine.connect().execution_options(
        isolation_level='AUTOCOMMIT'
    ) as connection:
        wait_event_type = connection.scalar(
            text(
                'SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid'
            ),
            {'pid': waiter.pid},
        )
        blockers = connection.scalar(
            text('SELECT pg_blocking_pids(:pid)'), {'pid': waiter.pid}
        )
        relations = set(
            connection.scalars(
                text(
                    'SELECT c.relname FROM pg_locks l'
                    ' JOIN pg_class c ON c.oid = l.relation'
                    " WHERE l.pid = :pid AND l.locktype = 'tuple'"
                ),
                {'pid': waiter.pid},
            )
        )
    return SimpleNamespace(
        wait_event_type=wait_event_type,
        blocked_by_holder=holder.pid in blockers,
        tuple_relations=relations,
    )


def assert_waits_for_the_tournament_row(wait):
    assert wait.wait_event_type == 'Lock', wait
    assert wait.blocked_by_holder, wait
    assert 'lan_tournaments' in wait.tuple_relations, wait


# -- fixtures --


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    return make_users(make_user, make_ticket_category, party, 'SubRace')


@pytest.fixture
def world(party, users, monkeypatch):
    """Build running team tournaments and remove them afterwards."""
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def build():
        built = build_world(party, users, label='Substitute race')
        created.append(built.tournament.id)
        return built

    yield build
    for tournament_id in created:
        purge_tournament(tournament_id)


# -- the named races --


@pytest.mark.parametrize('holder_side', ['accept', 'review'])
@pytest.mark.parametrize('review', ['approve', 'reject'])
def test_concurrent_approve_and_accept_of_offer_one_wins(
    admin_app, monkeypatch, world, users, review, holder_side
):
    """Race the candidate's answer against a review of an admin's offer.

    Either one holds the tournament row, parked after it loaded the row. The
    other waits, then finds the committed outcome and gets a plain `Err`.
    """
    w = world()
    tid = w.tournament.id
    outgoing = row_of(w, users[MEMBER_A1])
    offer = ok_value(
        substitutes.admin_insert_substitute(
            tid,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=users[CANDIDATE].id,
            initiator=users[ADMIN],
            reason='by decree',
        )
    )
    accepting = contender(
        substitutes.accept_substitution,
        tid,
        offer.id,
        candidate=users[CANDIDATE],
    )
    if review == 'approve':
        reviewing = contender(
            substitutes.approve_substitution,
            tid,
            offer.id,
            reviewer=users[ADMIN],
            reason=None,
        )
    else:
        reviewing = contender(
            substitutes.reject_substitution,
            tid,
            offer.id,
            reviewer=users[ADMIN],
            reason='not this one',
        )
    calls = {'accept': accepting, review: reviewing}
    holder_name = 'accept' if holder_side == 'accept' else review
    waiter_name = review if holder_side == 'accept' else 'accept'

    with capture(signals.substitution_activated) as activated_events:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(
                substitute_repository, 'find_substitution', only=holder_name
            )
            holder, waiter, blocked = race.hold_and_wait(
                seam, calls[holder_name], calls[waiter_name], waiter_name
            )
            wait = wait_of(waiter, holder) if blocked else None
            seam.release.set()
            outcomes = {
                holder_name: race.join(holder),
                waiter_name: race.join(waiter),
            }
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    assert_waits_for_the_tournament_row(wait)

    accepted, reviewed = outcomes['accept'], outcomes[review]
    # An approval needs the candidate's answer, so it never wins an offer.
    accept_wins = review == 'approve' or holder_side == 'accept'
    assert accepted.ok is accept_wins, (accepted, reviewed)
    assert reviewed.ok is not accept_wins, (accepted, reviewed)
    if accept_wins:
        # The approval that ran first found no answer yet.
        assert reviewed.error == (
            substitutes.SUBSTITUTE_AWAITING_CANDIDATE_ERROR
            if review == 'approve' and holder_side == 'review'
            else substitutes.SUBSTITUTION_STATUS_ERROR
        )
    else:
        assert accepted.error == substitutes.SUBSTITUTION_STATUS_ERROR

    facts = committed(tid)
    [row] = facts.substitutions
    assert row.id == offer.id and row.outgoing_id == outgoing.id
    [original] = rows_of_user(facts, users[MEMBER_A1])
    assert original.id == outgoing.id
    if accept_wins:
        [substitute] = rows_of_user(facts, users[CANDIDATE])
        assert row.status is SubstitutionStatus.ACTIVE
        assert row.substitute_id == substitute.id
        assert substitute.team_id == w.team_a.id and not substitute.removed
        assert original.removed
        assert [e.substitution_id for e in activated_events] == [offer.id]
        assert len(audited(facts, 'participant-substitute-inserted')) == 1
        assert audited(facts, 'participant-substitute-rejected') == []
        assert team_user_ids(facts, w.team_a) == {
            users[i].id for i in (CAPTAIN_A, MEMBER_A2, CANDIDATE)
        }
    else:
        assert row.status is SubstitutionStatus.REJECTED
        assert row.substitute_id is None
        assert rows_of_user(facts, users[CANDIDATE]) == []
        assert not original.removed
        assert activated_events == []
        assert audited(facts, 'participant-substitute-inserted') == []
        assert len(audited(facts, 'participant-substitute-rejected')) == 1
        assert team_user_ids(facts, w.team_a) == {
            users[i].id for i in (CAPTAIN_A, MEMBER_A1, MEMBER_A2)
        }
    assert audited(facts, 'participant-substitute-approved') == []


def test_concurrent_requests_same_slot_one_open(
    admin_app, monkeypatch, world, users
):
    """Race two requests for one member: one row opens, the other is refused."""
    w = world()
    tid = w.tournament.id
    outgoing = row_of(w, users[MEMBER_A1])
    by_captain = contender(
        substitutes.request_substitute,
        tid,
        outgoing_participant_id=outgoing.id,
        candidate_user_id=users[CANDIDATE].id,
        note=None,
        requester=users[CAPTAIN_A],
    )
    by_member = contender(
        substitutes.request_substitute,
        tid,
        outgoing_participant_id=outgoing.id,
        candidate_user_id=users[OTHER_CANDIDATE].id,
        note=None,
        requester=users[MEMBER_A1],
    )

    with capture(signals.substitution_requested) as requested_events:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(substitute_repository, 'create_substitution_flush')
            holder, waiter, blocked = race.simultaneous(
                seam, by_captain, by_member, ('captain', 'member')
            )
            wait = wait_of(waiter, holder) if blocked else None
            seam.release.set()
            won = race.join(holder)
            lost = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    assert_waits_for_the_tournament_row(wait)

    assert won.ok, won.error
    assert not lost.ok
    assert lost.error == substitutes.SUBSTITUTION_OPEN_ERROR
    facts = committed(tid)
    [row] = facts.substitutions
    assert row.id == won.value.id
    assert row.status is SubstitutionStatus.REQUESTED
    assert row.outgoing_id == outgoing.id
    assert len(audited(facts, 'participant-substitute-requested')) == 1
    assert [e.substitution_id for e in requested_events] == [row.id]
    assert team_user_ids(facts, w.team_a) == {
        users[i].id for i in (CAPTAIN_A, MEMBER_A1, MEMBER_A2)
    }
