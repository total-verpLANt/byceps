"""
tests.integration.services.lan_tournament.test_waitlist_concurrency
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Race the waitlist writers for the tournament row on real PostgreSQL.

Every contender runs in its own thread with its own session and backend. The
holder is parked inside its open transaction at a seam of the real code path.
The other contender is then observed in `pg_blocking_pids` as blocked by the
holder, on the `lan_tournaments` row, before the holder is released.
"""

from collections import Counter
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_participant_service as participants,
    tournament_repository as repo,
    tournament_service as lifecycle,
    tournament_waitlist_repository as waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
    DbTournamentWaitlistEntry,
)
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_readiness_concurrency import (
    Race,
)


PARTY_ID = PartyID('lan-party-2026-waitlist-concurrency')


# -- contender bodies --


def _outcome(result):
    if result.is_err():
        return SimpleNamespace(ok=False, error=result.unwrap_err(), value=None)
    return SimpleNamespace(ok=True, error=None, value=result.unwrap())


def leave(tournament_id, participant_id):
    def call():
        return _outcome(
            participants.leave_tournament(tournament_id, participant_id)
        )

    return call


def queue_up(tournament_id, user_id):
    def call():
        return _outcome(waitlist.join_waitlist(tournament_id, user_id))

    return call


# -- persisted facts, always read through a connection of their own --


def _facts(tournament_id):
    with Session(db.engine) as session:
        roster = set(
            session.scalars(
                select(DbTournamentParticipant.user_id).where(
                    DbTournamentParticipant.tournament_id == tournament_id,
                    DbTournamentParticipant.removed_at.is_(None),
                )
            )
        )
        rows = session.scalars(
            select(DbTournamentWaitlistEntry)
            .where(DbTournamentWaitlistEntry.tournament_id == tournament_id)
            .order_by(DbTournamentWaitlistEntry.created_at)
        ).all()
        entries = [
            SimpleNamespace(
                id=row.id,
                user_id=row.user_id,
                is_open=row.closed_at is None,
                reason=row.close_reason,
            )
            for row in rows
        ]
        logged = session.scalars(
            select(DbTournamentLogEntry).where(
                DbTournamentLogEntry.tournament_id == tournament_id
            )
        ).all()
        audit = [(row.event_type, row.data) for row in logged]
    return SimpleNamespace(roster=roster, entries=entries, audit=audit)


def _audited(facts, event_type):
    return [data for kind, data in facts.audit if kind == event_type]


def _wait_of(waiter, holder):
    """Return what the waiter's backend waits for, and who blocks it.

    `pg_stat_activity.query` is cut at 1 kB, so the row is identified by the
    tuple lock on its relation in `pg_locks` instead.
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


def _assert_waits_for_the_tournament_row(wait):
    assert wait.wait_event_type == 'Lock', wait
    assert wait.blocked_by_holder, wait
    assert 'lan_tournaments' in wait.tuple_relations, wait


@contextmanager
def _capture(signal):
    events = []

    def receiver(sender, event):
        events.append(event)

    signal.connect(receiver)
    try:
        yield events
    finally:
        signal.disconnect(receiver)


# -- fixtures --


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Waitlist Concurrency')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Waitlist Concurrency Entry')


@pytest.fixture(scope='module')
def ticketed_user(make_user, ticket_category):
    def _make():
        user = make_user()
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        return user

    return _make


def _purge(tournament_id):
    """Remove what the world and its threads committed outside any fixture."""
    db.session.rollback()
    if repo.find_tournament(tournament_id) is not None:
        lifecycle.delete_tournament(tournament_id)
    db.session.execute(
        delete(DbTournamentLogEntry).where(
            DbTournamentLogEntry.tournament_id == tournament_id
        )
    )
    db.session.commit()


@pytest.fixture
def make_world(admin_app, ticketed_user):
    """Build an open tournament with seated, waiting and spare users."""
    created = []

    def _make(*, max_players, seated=0, waiting=0, spare=0):
        result = lifecycle.create_tournament(
            PARTY_ID,
            f'Waitlist Race {uuid4().hex[:8]}',
            max_players=max_players,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
        created.append(tournament.id)
        opened = lifecycle.change_status(
            tournament.id, TournamentStatus.REGISTRATION_OPEN
        )
        assert opened.is_ok(), opened.unwrap_err()

        seats = []
        for _ in range(seated):
            user = ticketed_user()
            joined = participants.join_tournament(tournament.id, user.id)
            assert joined.is_ok(), joined.unwrap_err()
            seats.append(
                SimpleNamespace(user=user, participant=joined.unwrap()[0])
            )

        queue = []
        for _ in range(waiting):
            user = ticketed_user()
            queued = waitlist.join_waitlist(tournament.id, user.id)
            assert queued.is_ok(), queued.unwrap_err()
            queue.append(SimpleNamespace(user=user, entry=queued.unwrap()[0]))

        return SimpleNamespace(
            tournament_id=tournament.id,
            max_players=max_players,
            seated=seats,
            waiting=queue,
            spare=[ticketed_user() for _ in range(spare)],
        )

    yield _make
    for tournament_id in created:
        _purge(tournament_id)


# -- the named races --


def test_two_concurrent_leaves_promote_two_distinct_entries(
    admin_app, monkeypatch, make_world
):
    world = make_world(max_players=2, seated=2, waiting=2)
    first, second = world.seated
    head, next_in_line = world.waiting
    with _capture(signals.participant_promoted) as promoted_events:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(waitlist, 'promote_after_free_slot_flush')
            holder, waiter, blocked = race.simultaneous(
                seam,
                leave(world.tournament_id, first.participant.id),
                leave(world.tournament_id, second.participant.id),
                ('leave-first', 'leave-second'),
            )
            wait = _wait_of(waiter, holder) if blocked else None
            seam.release.set()
            held = race.join(holder)
            waited = race.join(waiter)
    assert blocked, 'the second leave never waited for the first'
    _assert_waits_for_the_tournament_row(wait)

    assert held.ok, held.error
    assert waited.ok, waited.error
    facts = _facts(world.tournament_id)
    assert facts.roster == {head.user.id, next_in_line.user.id}
    assert [(e.id, e.is_open, e.reason) for e in facts.entries] == [
        (head.entry.id, False, 'promoted'),
        (next_in_line.entry.id, False, 'promoted'),
    ]
    promoted_ids = [
        d['entry_id'] for d in _audited(facts, 'participant-promoted')
    ]
    assert Counter(promoted_ids) == {
        str(head.entry.id): 1,
        str(next_in_line.entry.id): 1,
    }
    assert len(_audited(facts, 'participant-left')) == 2
    assert Counter(e.entry_id for e in promoted_events) == {
        head.entry.id: 1,
        next_in_line.entry.id: 1,
    }


def test_concurrent_join_waitlist_same_user_creates_one_entry(
    admin_app, monkeypatch, make_world
):
    world = make_world(max_players=1, seated=1, spare=1)
    newcomer = world.spare[0]
    with _capture(signals.participant_waitlisted) as waitlisted_events:
        with Race(admin_app, monkeypatch) as race:
            seam = race.seam(waitlist_repository, 'create_entry_flush')
            holder, waiter, blocked = race.simultaneous(
                seam,
                queue_up(world.tournament_id, newcomer.id),
                queue_up(world.tournament_id, newcomer.id),
                ('join-first', 'join-second'),
            )
            wait = _wait_of(waiter, holder) if blocked else None
            seam.release.set()
            winner = race.join(holder)
            loser = race.join(waiter)
    assert blocked, 'the second join never waited for the first'
    _assert_waits_for_the_tournament_row(wait)

    assert winner.ok, winner.error
    assert not loser.ok
    assert loser.error == waitlist.WAITLIST_ALREADY_ERROR
    facts = _facts(world.tournament_id)
    [entry] = facts.entries
    assert entry.user_id == newcomer.id and entry.is_open
    assert winner.value[0].id == entry.id
    assert [
        d['entry_id'] for d in _audited(facts, 'participant-waitlisted')
    ] == [str(entry.id)]
    assert [e.entry_id for e in waitlisted_events] == [entry.id]


@pytest.mark.parametrize('queued', [False, True])
@pytest.mark.parametrize('holder_label', ['leave', 'join'])
def test_concurrent_leave_and_join_waitlist_leaves_no_open_entry_with_free_slot(
    admin_app, monkeypatch, make_world, holder_label, queued
):
    world = make_world(max_players=1, seated=1, waiting=int(queued), spare=1)
    seat = world.seated[0]
    newcomer = world.spare[0]
    leaving = leave(world.tournament_id, seat.participant.id)
    queueing = queue_up(world.tournament_id, newcomer.id)
    with Race(admin_app, monkeypatch) as race:
        if holder_label == 'leave':
            seam = race.seam(
                waitlist, 'promote_after_free_slot_flush', only='leave'
            )
            holder, waiter, blocked = race.hold_and_wait(
                seam, leaving, queueing, 'join'
            )
        else:
            seam = race.seam(
                waitlist_repository, 'create_entry_flush', only='join'
            )
            holder, waiter, blocked = race.hold_and_wait(
                seam, queueing, leaving, 'leave'
            )
        wait = _wait_of(waiter, holder) if blocked else None
        seam.release.set()
        held = race.join(holder)
        waited = race.join(waiter)
    assert blocked, f'{waiter.label} never waited for {holder.label}'
    _assert_waits_for_the_tournament_row(wait)

    assert held.ok, held.error
    facts = _facts(world.tournament_id)
    open_entries = [e for e in facts.entries if e.is_open]
    free_slot = len(facts.roster) < world.max_players
    assert not (open_entries and free_slot), (open_entries, facts.roster)
    by_user = {e.user_id: e for e in facts.entries}
    if holder_label == 'leave' and not queued:
        # The join waited for the commit of the leave and saw the free slot.
        assert not waited.ok
        assert waited.error == waitlist.WAITLIST_NOT_FULL_ERROR
        assert facts.entries == []
        assert facts.roster == set()
        return
    assert waited.ok, waited.error
    if queued:
        # The head of the queue took the slot; the newcomer waits behind it.
        head = world.waiting[0]
        assert facts.roster == {head.user.id}
        assert by_user[head.user.id].reason == 'promoted'
        assert by_user[newcomer.id].is_open
    else:
        # The leave waited for the commit of the entry and promoted it.
        assert facts.roster == {newcomer.id}
        assert by_user[newcomer.id].reason == 'promoted'
