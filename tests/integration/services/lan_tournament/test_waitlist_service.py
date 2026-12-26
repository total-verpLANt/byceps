"""
tests.integration.services.lan_tournament.test_waitlist_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the waitlist writers, the promotion hooks and the mails against the
real database.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
from typing import NamedTuple
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tournament_log_service,
    tournament_notification_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.user import user_command_service


PARTY_ID = PartyID('lan-party-2026-waitlist-service')

S = TournamentStatus


@pytest.fixture(scope='module', autouse=True)
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Waitlist Service')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Waitlist Service Entry')


@pytest.fixture(scope='module')
def ticketed_user(make_user, ticket_category):
    def _make(**kwargs):
        user = make_user(**kwargs)
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        return user

    return _make


class SentMail(NamedTuple):
    kind: str
    tournament_id: object
    user_id: object
    reason: str | None
    committed: bool


@pytest.fixture(autouse=True)
def sent_mails(monkeypatch):
    """Record the waitlist mails instead of sending them.

    Each record says whether the change behind the mail was already
    committed when the mail was handed over.
    """
    mails: list[SentMail] = []

    def promoted(tournament_id, user_id):
        committed = _committed_participant_count(tournament_id, user_id) == 1
        mails.append(
            SentMail('promoted', tournament_id, user_id, None, committed)
        )

    def skipped(tournament_id, user_id, reason):
        committed = _committed_skip_reason(tournament_id, user_id) == reason
        mails.append(
            SentMail('skipped', tournament_id, user_id, reason, committed)
        )

    monkeypatch.setattr(
        tournament_notification_service,
        'send_waitlist_promoted_email',
        promoted,
    )
    monkeypatch.setattr(
        tournament_notification_service, 'send_waitlist_skipped_email', skipped
    )
    # Idempotent: the app has usually connected the handlers already.
    notification_handlers.enable_match_notifications()
    return mails


@pytest.fixture
def engine_calls(monkeypatch):
    """Record the initiator of every engine pass."""
    calls = []
    real = tournament_waitlist_service.promote_after_free_slot_flush

    def spy(*args, **kwargs):
        calls.append(kwargs.get('initiator_id'))
        return real(*args, **kwargs)

    monkeypatch.setattr(
        tournament_waitlist_service, 'promote_after_free_slot_flush', spy
    )
    return calls


def _open_tournament(max_players):
    result = tournament_service.create_tournament(
        PARTY_ID, f'Waitlist Service {uuid4().hex[:8]}', max_players=max_players
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    return tournament


def _set_status(tournament, status):
    result = tournament_service.change_status(tournament.id, status)
    assert result.is_ok(), result.unwrap_err()


def _start(tournament):
    _set_status(tournament, S.REGISTRATION_CLOSED)
    _set_status(tournament, S.ONGOING)


def _join(tournament, user):
    result = tournament_participant_service.join_tournament(
        tournament.id, user.id
    )
    assert result.is_ok(), result.unwrap_err()
    participant, _ = result.unwrap()
    return participant


def _wait(tournament, user):
    result = tournament_waitlist_service.join_waitlist(tournament.id, user.id)
    assert result.is_ok(), result.unwrap_err()
    entry, _ = result.unwrap()
    return entry


def _queue_entry(tournament, user):
    """Queue a user directly, whatever the status and the ticket say.

    For a user without a ticket this is the state after the ticket was taken
    away, and during a running tournament the state after a late sweep.
    """
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, user.id, datetime.now(UTC)
    )
    tournament_repository.commit_session()
    return entry


def _leave(tournament, participant):
    result = tournament_participant_service.leave_tournament(
        tournament.id, participant.id
    )
    assert result.is_ok(), result.unwrap_err()


def _free_slot(participant):
    """Free a slot without any hook running."""
    tournament_repository.soft_delete_participants_by_ids(
        {participant.id}, datetime.now(UTC)
    )
    tournament_repository.commit_session()


def _promote(tournament):
    return tournament_waitlist_service.promote_pending(
        tournament.id, initiator_id=None
    )


def _active(tournament, user):
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _entry_state(tournament, user):
    """Return `open`, or the name of the reason the latest entry closed."""
    open_entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament.id, user.id
    )
    if open_entry is not None:
        return 'open'
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, user.id
    )
    return None if closed is None else closed.close_reason.name


def _open_users(tournament):
    entries = tournament_waitlist_repository.get_open_entries(tournament.id)
    return [e.user_id for e in entries]


def _audit(tournament, event_type=None):
    entries = tournament_log_service.get_entries_for_tournament(tournament.id)
    if event_type is None:
        return [e.event_type for e in entries]
    return [e for e in entries if e.event_type == event_type]


def _committed(sql, **params):
    """Read through a connection of its own: only committed rows count."""
    with db.engine.connect() as connection:
        return connection.execute(text(sql), params).scalar_one_or_none()


def _committed_participant_count(tournament_id, user_id):
    return _committed(
        'SELECT count(*) FROM lan_tournament_participants'
        ' WHERE tournament_id = CAST(:tournament_id AS uuid)'
        ' AND user_id = CAST(:user_id AS uuid) AND removed_at IS NULL',
        tournament_id=str(tournament_id),
        user_id=str(user_id),
    )


def _committed_skip_reason(tournament_id, user_id):
    return _committed(
        'SELECT last_skip_reason FROM lan_tournament_waitlist_entries'
        ' WHERE tournament_id = CAST(:tournament_id AS uuid)'
        ' AND user_id = CAST(:user_id AS uuid) AND closed_at IS NULL',
        tournament_id=str(tournament_id),
        user_id=str(user_id),
    )


def _committed_audit_count(tournament_id, event_type):
    return _committed(
        'SELECT count(*) FROM lan_tournament_log_entries'
        ' WHERE tournament_id = CAST(:tournament_id AS uuid)'
        ' AND event_type = :event_type',
        tournament_id=str(tournament_id),
        event_type=event_type,
    )


def _mails(sent_mails, kind):
    return [m for m in sent_mails if m.kind == kind]


@contextmanager
def _capture(*sigs):
    events = {s.name: [] for s in sigs}
    receivers = []
    for sig in sigs:

        def receiver(sender, event, _name=sig.name):
            events[_name].append(event)

        sig.connect(receiver)
        receivers.append((sig, receiver))
    try:
        yield events
    finally:
        for sig, receiver in receivers:
            sig.disconnect(receiver)


# -- joining and leaving the waitlist --------------------------------


def test_join_waitlist_only_when_full(ticketed_user):
    tournament = _open_tournament(max_players=2)
    first, second, third = ticketed_user(), ticketed_user(), ticketed_user()
    not_full = tournament_waitlist_service.WAITLIST_NOT_FULL_ERROR

    _join(tournament, first)
    result = tournament_waitlist_service.join_waitlist(tournament.id, third.id)
    assert result.unwrap_err() == not_full
    assert _open_users(tournament) == []

    _join(tournament, second)
    with _capture(signals.participant_waitlisted) as events:
        entry = _wait(tournament, third)
    assert _open_users(tournament) == [third.id]
    assert [e.entry_id for e in events['participant-waitlisted']] == [entry.id]

    unlimited = _open_tournament(max_players=None)
    result = tournament_waitlist_service.join_waitlist(unlimited.id, first.id)
    assert result.unwrap_err() == not_full

    closed = _open_tournament(max_players=1)
    _join(closed, ticketed_user())
    _set_status(closed, S.REGISTRATION_CLOSED)
    result = tournament_waitlist_service.join_waitlist(closed.id, first.id)
    assert (
        result.unwrap_err()
        == tournament_waitlist_service.WAITLIST_NOT_OPEN_ERROR
    )


def test_join_waitlist_requires_ticket(make_user, ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    ticketless = make_user()

    result = tournament_waitlist_service.join_waitlist(
        tournament.id, ticketless.id
    )

    assert (
        result.unwrap_err()
        == tournament_waitlist_service.WAITLIST_TICKET_REQUIRED_ERROR
    )
    assert _open_users(tournament) == []
    assert 'participant-waitlisted' not in _audit(tournament)


def test_leave_waitlist_closes_entry_left(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)

    result = tournament_waitlist_service.leave_waitlist(
        tournament.id, waiting.id
    )

    assert result.is_ok(), result.unwrap_err()
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, waiting.id
    )
    assert closed.id == entry.id
    assert closed.close_reason is WaitlistCloseReason.LEFT
    assert closed.closed_by == waiting.id
    [logged] = _audit(tournament, 'participant-waitlist-left')
    assert logged.initiator_id == waiting.id

    again = tournament_waitlist_service.leave_waitlist(
        tournament.id, waiting.id
    )
    assert (
        again.unwrap_err()
        == tournament_waitlist_service.WAITLIST_NO_ENTRY_ERROR
    )
    assert _wait(tournament, waiting).id != entry.id


# -- promotion through the hooks -------------------------------------


def test_leave_frees_slot_and_promotes_head_fcfs(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first = ticketed_user()
    head, behind = ticketed_user(), ticketed_user()
    first_participant = _join(tournament, first)
    head_entry = _wait(tournament, head)
    _wait(tournament, behind)

    with _capture(
        signals.participant_promoted, signals.participant_joined
    ) as events:
        _leave(tournament, first_participant)

    assert _active(tournament, first) is None
    promoted = _active(tournament, head)
    assert promoted is not None
    assert _active(tournament, behind) is None
    assert _entry_state(tournament, head) == 'PROMOTED'
    assert _open_users(tournament) == [behind.id]
    assert [e.entry_id for e in events['participant-promoted']] == [
        head_entry.id
    ]
    assert promoted.id in [
        e.participant_id for e in events['participant-joined']
    ]
    [logged] = _audit(tournament, 'participant-promoted')
    assert logged.initiator_id == first.id
    assert logged.data['participant_id'] == str(promoted.id)


def test_admin_remove_promotes_head(ticketed_user, admin_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    head, behind = ticketed_user(), ticketed_user()
    head_entry = _wait(tournament, head)
    _wait(tournament, behind)

    with _capture(signals.participant_promoted) as events:
        result = tournament_participant_service.admin_remove_participant(
            tournament.id, first_participant.id, initiator=admin_user
        )
    assert result.is_ok(), result.unwrap_err()

    assert _active(tournament, head) is not None
    assert _active(tournament, behind) is None
    assert _open_users(tournament) == [behind.id]
    [event] = events['participant-promoted']
    assert event.entry_id == head_entry.id
    assert event.initiator == admin_user
    [logged] = _audit(tournament, 'participant-promoted')
    assert logged.initiator_id == admin_user.id


def test_ticket_purge_promotes_once_after_all_removals(
    make_user, ticketed_user, admin_user, engine_calls
):
    tournament = _open_tournament(max_players=2)
    ticketless = [make_user(), make_user()]
    for user in ticketless:
        added = tournament_participant_service.admin_add_participant(
            tournament.id, user.id, initiator=admin_user
        )
        assert added.is_ok(), added.unwrap_err()
    first, second = ticketed_user(), ticketed_user()
    _wait(tournament, first)
    _wait(tournament, second)
    engine_calls.clear()

    with _capture(signals.participant_promoted) as events:
        result = (
            tournament_participant_service.remove_participants_without_tickets(
                tournament.id, PARTY_ID, initiator_id=admin_user.id
            )
        )
    assert result.is_ok(), result.unwrap_err()
    assert result.unwrap() == 2

    assert all(_active(tournament, user) is None for user in ticketless)
    assert [e.user_id for e in events['participant-promoted']] == [
        first.id,
        second.id,
    ]
    for user in (first, second):
        assert _active(tournament, user) is not None
        assert _entry_state(tournament, user) == 'PROMOTED'
    assert len(_audit(tournament, 'participant-promoted')) == 2
    assert engine_calls == [admin_user.id]


def test_raising_max_players_promotes_n_waiting(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    waiting = [ticketed_user() for _ in range(3)]
    for user in waiting:
        _wait(tournament, user)

    with _capture(signals.participant_promoted) as events:
        result = tournament_service.update_tournament(
            tournament.id, name=tournament.name, max_players=3
        )
    assert result.is_ok(), result.unwrap_err()

    # Discard anything that was not committed with the update.
    tournament_repository.rollback_session()
    first, second, last = waiting
    assert [e.user_id for e in events['participant-promoted']] == [
        first.id,
        second.id,
    ]
    assert _active(tournament, first) is not None
    assert _active(tournament, second) is not None
    assert _active(tournament, last) is None
    assert _open_users(tournament) == [last.id]


def test_reopening_registration_promotes(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)
    _set_status(tournament, S.REGISTRATION_CLOSED)
    _free_slot(first_participant)
    assert _active(tournament, waiting) is None

    with _capture(signals.participant_promoted) as events:
        _set_status(tournament, S.REGISTRATION_OPEN)

    # Discard anything that was not committed with the status change.
    tournament_repository.rollback_session()
    assert _active(tournament, waiting) is not None
    assert _entry_state(tournament, waiting) == 'PROMOTED'
    assert [e.entry_id for e in events['participant-promoted']] == [entry.id]


def test_no_promotion_in_ongoing_or_paused(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    _start(tournament)
    waiting = ticketed_user()
    _queue_entry(tournament, waiting)
    _free_slot(first_participant)

    for status in (S.ONGOING, S.PAUSED):
        if status is S.PAUSED:
            _set_status(tournament, S.PAUSED)

        outcome = _promote(tournament)

        assert outcome == tournament_waitlist_service.PromotionOutcome()
        assert _active(tournament, waiting) is None
        assert _open_users(tournament) == [waiting.id]


def test_promotion_skips_ticketless_entry_and_keeps_it_queued(
    make_user, ticketed_user
):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    ticketless = make_user()
    head = _queue_entry(tournament, ticketless)
    behind = ticketed_user()
    _wait(tournament, behind)
    skip_reason = tournament_waitlist_service.SKIP_NO_TICKET

    with _capture(
        signals.participant_promoted, signals.waitlist_promotion_skipped
    ) as events:
        _leave(tournament, first_participant)

    assert _active(tournament, behind) is not None
    assert _active(tournament, ticketless) is None
    assert [e.entry_id for e in events['waitlist-promotion-skipped']] == [
        head.id
    ]
    assert [e.reason for e in events['waitlist-promotion-skipped']] == [
        skip_reason
    ]
    still_open = tournament_waitlist_repository.find_open_entry(
        tournament.id, head.id
    )
    assert still_open is not None
    assert still_open.last_skip_reason == skip_reason
    [logged] = _audit(tournament, 'participant-promotion-skipped')
    assert logged.data['reason'] == skip_reason


# -- prioritizing ----------------------------------------------------


def test_prioritize_requires_reason_and_moves_entry_to_head(
    ticketed_user, admin_user
):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    early, middle, late = ticketed_user(), ticketed_user(), ticketed_user()
    for user in (early, middle):
        _wait(tournament, user)
    late_entry = _wait(tournament, late)

    blank = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, late_entry.id, reason='  ', initiator=admin_user
    )
    assert (
        blank.unwrap_err()
        == tournament_waitlist_service.WAITLIST_REASON_REQUIRED_ERROR
    )
    assert _open_users(tournament) == [early.id, middle.id, late.id]
    assert 'participant-waitlist-prioritized' not in _audit(tournament)

    result = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id,
        late_entry.id,
        reason=' Was here first ',
        initiator=admin_user,
    )

    assert result.is_ok(), result.unwrap_err()
    prioritized = result.unwrap()
    assert prioritized.prioritized_by == admin_user.id
    assert prioritized.closed_at is None
    assert _open_users(tournament) == [late.id, early.id, middle.id]
    [logged] = _audit(tournament, 'participant-waitlist-prioritized')
    assert logged.initiator_id == admin_user.id
    assert logged.data['reason'] == 'Was here first'
    assert logged.data['entry_id'] == str(late_entry.id)


def test_prioritized_entry_takes_next_free_slot(ticketed_user, admin_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    a, b, c = ticketed_user(), ticketed_user(), ticketed_user()
    _wait(tournament, a)
    _wait(tournament, b)
    c_entry = _wait(tournament, c)
    prioritized = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, c_entry.id, reason='Was here first', initiator=admin_user
    )
    assert prioritized.is_ok(), prioritized.unwrap_err()
    assert _active(tournament, c) is None

    _leave(tournament, first_participant)

    assert _active(tournament, c) is not None
    assert _entry_state(tournament, c) == 'PROMOTED'
    assert _active(tournament, a) is None
    assert _active(tournament, b) is None
    assert _open_users(tournament) == [a.id, b.id]


def test_prioritize_refused_in_ongoing(ticketed_user, admin_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    _start(tournament)
    entry = _queue_entry(tournament, ticketed_user())

    result = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, entry.id, reason='Was here first', initiator=admin_user
    )

    assert (
        result.unwrap_err()
        == tournament_waitlist_service.WAITLIST_NOT_OPEN_ERROR
    )
    untouched = tournament_waitlist_repository.find_open_entry(
        tournament.id, entry.id
    )
    assert untouched.prioritized_at is None
    assert 'participant-waitlist-prioritized' not in _audit(tournament)


def test_prioritized_ticketless_entry_is_skipped(
    make_user, ticketed_user, admin_user
):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    ticketless = make_user()
    ticketless_entry = _queue_entry(tournament, ticketless)
    ticketed = ticketed_user()
    _wait(tournament, ticketed)
    prioritized = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id,
        ticketless_entry.id,
        reason='Was here first',
        initiator=admin_user,
    )
    assert prioritized.is_ok(), prioritized.unwrap_err()
    assert _open_users(tournament) == [ticketless.id, ticketed.id]

    _leave(tournament, first_participant)

    assert _active(tournament, ticketless) is None
    assert _active(tournament, ticketed) is not None
    assert _open_users(tournament) == [ticketless.id]
    still_open = tournament_waitlist_repository.find_open_entry(
        tournament.id, ticketless_entry.id
    )
    assert still_open.prioritized_by == admin_user.id
    assert still_open.last_skip_reason == (
        tournament_waitlist_service.SKIP_NO_TICKET
    )


def test_inactive_account_skipped_without_mail(ticketed_user, sent_mails):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    suspended = ticketed_user(suspended=True)
    active = ticketed_user()
    suspended_entry = _wait(tournament, suspended)
    _wait(tournament, active)
    inactive_reason = tournament_waitlist_service.SKIP_ACCOUNT_INACTIVE

    with _capture(signals.waitlist_promotion_skipped) as events:
        _leave(tournament, first_participant)

    assert _active(tournament, active) is not None
    assert _active(tournament, suspended) is None
    assert _open_users(tournament) == [suspended.id]
    open_entry = tournament_waitlist_repository.find_open_entry(
        tournament.id, suspended_entry.id
    )
    assert open_entry.last_skip_reason == inactive_reason
    [logged] = _audit(tournament, 'participant-promotion-skipped')
    assert logged.data['reason'] == inactive_reason
    assert events['waitlist-promotion-skipped'] == []
    assert _mails(sent_mails, 'skipped') == []
    assert [m.user_id for m in _mails(sent_mails, 'promoted')] == [active.id]


def test_join_promotes_eligible_waiting_player_first(
    make_user, ticketed_user, ticket_category
):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    head = make_user()
    head_entry = _queue_entry(tournament, head)
    newcomer = ticketed_user()

    # The slot frees up, but the head has no ticket: the engine skips it.
    _leave(tournament, first_participant)
    assert _entry_state(tournament, head) == 'open'
    assert _active(tournament, head) is None

    ticket_creation_service.create_ticket(ticket_category, head, user=head)
    result = tournament_participant_service.join_tournament(
        tournament.id, newcomer.id
    )

    assert result.is_err()
    assert result.unwrap_err() == 'Tournament is full.'
    assert _active(tournament, newcomer) is None
    assert _active(tournament, head) is not None
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, head.id
    )
    assert closed.id == head_entry.id
    assert closed.close_reason is WaitlistCloseReason.PROMOTED


# -- audit, mail and cleanup -----------------------------------------


def test_audit_entries_staged_before_commit(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)
    _free_slot(first_participant)

    locked = tournament_repository.get_tournament_for_update(tournament.id)
    outcome = tournament_waitlist_service.promote_after_free_slot_flush(
        locked, now=datetime.now(UTC), initiator_id=None
    )

    assert [e.id for e, _ in outcome.promoted] == [entry.id]
    # Staged in the open transaction, and visible to nobody else yet.
    assert len(_audit(tournament, 'participant-promoted')) == 1
    assert _committed_audit_count(tournament.id, 'participant-promoted') == 0
    assert _committed_participant_count(tournament.id, waiting.id) == 0

    tournament_repository.rollback_session()

    # Nothing was lost and nothing leaked: the rollback took audit entry,
    # participant and entry state back together.
    assert _audit(tournament, 'participant-promoted') == []
    assert _active(tournament, waiting) is None
    assert _entry_state(tournament, waiting) == 'open'

    _promote(tournament)

    assert _committed_audit_count(tournament.id, 'participant-promoted') == 1
    assert _committed_participant_count(tournament.id, waiting.id) == 1


@pytest.mark.parametrize('path', ['promote_pending', 'leave'])
def test_promotion_mail_sent_after_commit(
    path, ticketed_user, sent_mails, monkeypatch
):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    waiting = ticketed_user()
    _wait(tournament, waiting)

    if path == 'leave':
        _leave(tournament, first_participant)
    else:
        _free_slot(first_participant)
        _promote(tournament)

    [mail] = _mails(sent_mails, 'promoted')
    assert (mail.tournament_id, mail.user_id) == (tournament.id, waiting.id)
    assert mail.committed

    # An engine that fails rolls the removal back, and nothing is mailed.
    other = _open_tournament(max_players=1)
    other_participant = _join(other, ticketed_user())
    _wait(other, ticketed_user())
    sent_mails.clear()

    def boom(*args, **kwargs):
        raise RuntimeError('engine down')

    monkeypatch.setattr(
        tournament_waitlist_service, 'promote_after_free_slot_flush', boom
    )
    with pytest.raises(RuntimeError, match='engine down'):
        if path == 'leave':
            _leave(other, other_participant)
        else:
            _free_slot(other_participant)
            _promote(other)

    assert sent_mails == []


def test_delete_tournament_with_waitlist_succeeds(ticketed_user, admin_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    _wait(tournament, ticketed_user())
    leaver = ticketed_user()
    _wait(tournament, leaver)
    left = tournament_waitlist_service.leave_waitlist(tournament.id, leaver.id)
    assert left.is_ok(), left.unwrap_err()

    result = tournament_service.delete_tournament_if_allowed(
        tournament.id, admin_user.id
    )

    assert result.is_ok(), result.unwrap_err()
    assert (
        _committed(
            'SELECT count(*) FROM lan_tournament_waitlist_entries'
            ' WHERE tournament_id = CAST(:tournament_id AS uuid)',
            tournament_id=str(tournament.id),
        )
        == 0
    )
    assert (
        _committed(
            'SELECT count(*) FROM lan_tournaments'
            ' WHERE id = CAST(:tournament_id AS uuid)',
            tournament_id=str(tournament.id),
        )
        == 0
    )
    # The audit entries outlive the tournament.
    types = _audit(tournament)
    assert 'participant-waitlisted' in types
    assert 'tournament-deleted' in types


# -- entries of waiting teams ----------------------------------------


def _waiting_team(ticketed_user):
    """Return a team tournament, a team of it and the team's open entry."""
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Waitlist Service {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    captain = ticketed_user()
    added = tournament_participant_service.admin_add_participant(
        tournament.id, captain.id
    )
    assert added.is_ok(), added.unwrap_err()
    result = tournament_team_service.create_team(
        tournament.id, f'Team {uuid4().hex[:8]}', captain.id
    )
    assert result.is_ok(), result.unwrap_err()
    team, _ = result.unwrap()
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, captain.id, datetime.now(UTC), team_id=team.id
    )
    tournament_repository.commit_session()
    return tournament, team, entry


def test_team_entry_is_read_by_team_not_by_player(make_user, ticketed_user):
    tournament, team, entry = _waiting_team(ticketed_user)
    repository = tournament_waitlist_repository
    captain_id = entry.user_id

    assert entry.team_id == team.id
    assert repository.find_open_entry_by_team(team.id) == entry
    assert repository.get_waiting_team_ids(tournament.id) == {team.id}
    assert repository.get_open_team_entries_for_user(
        captain_id, [tournament.id]
    ) == [entry]
    assert (
        repository.get_open_team_entries_for_user(
            make_user().id, [tournament.id]
        )
        == []
    )
    assert repository.find_open_entry_by_user(tournament.id, captain_id) is None
    assert (
        repository.get_open_entries_for_user(captain_id, [tournament.id]) == []
    )

    # The player's own entry stands beside the team's one.
    own = _queue_entry(tournament, make_user())
    assert own.team_id is None
    assert repository.get_waiting_team_ids(tournament.id) == {team.id}

    assert repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.LEFT,
        closed_at=datetime.now(UTC),
        closed_by=captain_id,
    )
    tournament_repository.commit_session()

    assert repository.find_open_entry_by_team(team.id) is None
    assert repository.get_waiting_team_ids(tournament.id) == set()
    assert (
        repository.get_open_team_entries_for_user(captain_id, [tournament.id])
        == []
    )
    assert (
        repository.find_latest_closed_entry_by_user(tournament.id, captain_id)
        is None
    )


def test_deleting_team_deletes_entry(ticketed_user):
    tournament, team, _ = _waiting_team(ticketed_user)

    result = tournament_team_service.delete_team(team.id)

    assert result.is_ok(), result.unwrap_err()
    assert (
        _committed(
            'SELECT count(*) FROM lan_tournament_waitlist_entries'
            ' WHERE tournament_id = CAST(:tournament_id AS uuid)',
            tournament_id=str(tournament.id),
        )
        == 0
    )


# -- engine order and skip dedupe ------------------------------------


def test_promoted_entry_closed_with_reason_promoted(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)

    _leave(tournament, first_participant)

    participant = _active(tournament, waiting)
    assert participant is not None
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, waiting.id
    )
    assert closed.id == entry.id
    # The create helper closes a stale entry `JOINED`: the engine must close
    # it first.
    assert closed.close_reason is WaitlistCloseReason.PROMOTED
    assert closed.closed_by is None
    assert closed.closed_at is not None


def test_skip_notifies_once_per_reason(
    make_user, ticketed_user, admin_user, sent_mails
):
    tournament = _open_tournament(max_players=2)
    first = _join(tournament, ticketed_user())
    second = _join(tournament, ticketed_user())
    waiting = make_user()
    entry = _queue_entry(tournament, waiting)
    no_ticket = tournament_waitlist_service.SKIP_NO_TICKET

    # Two slot-freeing events with the same reason: one mail, one audit entry.
    with _capture(signals.waitlist_promotion_skipped) as events:
        _leave(tournament, first)
        _leave(tournament, second)

    assert [e.reason for e in events['waitlist-promotion-skipped']] == [
        no_ticket
    ]
    assert [m.reason for m in _mails(sent_mails, 'skipped')] == [no_ticket]
    assert len(_audit(tournament, 'participant-promotion-skipped')) == 1

    # A changed reason is audited, but nobody is told about an inactive account.
    user_command_service.suspend_account(waiting, admin_user, 'Test')
    _promote(tournament)

    assert len(_mails(sent_mails, 'skipped')) == 1
    assert len(_audit(tournament, 'participant-promotion-skipped')) == 2
    open_entry = tournament_waitlist_repository.find_open_entry(
        tournament.id, entry.id
    )
    assert open_entry.last_skip_reason == (
        tournament_waitlist_service.SKIP_ACCOUNT_INACTIVE
    )

    # The reason changes back: the user is told again.
    user_command_service.unsuspend_account(waiting, admin_user, 'Test')
    _promote(tournament)

    assert [m.reason for m in _mails(sent_mails, 'skipped')] == [
        no_ticket,
        no_ticket,
    ]
    assert len(_audit(tournament, 'participant-promotion-skipped')) == 3

    # The same reason again stays quiet.
    _promote(tournament)

    assert len(_mails(sent_mails, 'skipped')) == 2
    assert len(_audit(tournament, 'participant-promotion-skipped')) == 3


# -- start, cancel and resume ----------------------------------------


def test_start_expires_open_entries(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    waiting = [ticketed_user(), ticketed_user()]
    for user in waiting:
        _wait(tournament, user)
    _set_status(tournament, S.REGISTRATION_CLOSED)
    assert _open_users(tournament) == [u.id for u in waiting]

    _set_status(tournament, S.ONGOING)

    assert _open_users(tournament) == []
    for user in waiting:
        assert _entry_state(tournament, user) == 'EXPIRED'
        closed = (
            tournament_waitlist_repository.find_latest_closed_entry_by_user(
                tournament.id, user.id
            )
        )
        assert closed.closed_by is None
    [logged] = _audit(tournament, 'participant-waitlist-expired')
    assert logged.data == {'count': 2}


def test_cancel_expires_open_entries(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    waiting = [ticketed_user(), ticketed_user()]
    for user in waiting:
        _wait(tournament, user)

    _set_status(tournament, S.CANCELLED)

    assert _open_users(tournament) == []
    for user in waiting:
        assert _entry_state(tournament, user) == 'EXPIRED'
    [logged] = _audit(tournament, 'participant-waitlist-expired')
    assert logged.data == {'count': 2}


def test_cancel_from_paused_expires_open_entries(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    _start(tournament)
    waiting = ticketed_user()
    _queue_entry(tournament, waiting)
    _set_status(tournament, S.PAUSED)

    _set_status(tournament, S.CANCELLED)

    assert _entry_state(tournament, waiting) == 'EXPIRED'
    [logged] = _audit(tournament, 'participant-waitlist-expired')
    assert logged.data == {'count': 1}


def test_resume_does_not_expire_open_entries(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    _start(tournament)
    waiting = ticketed_user()
    _queue_entry(tournament, waiting)

    _set_status(tournament, S.PAUSED)
    assert _entry_state(tournament, waiting) == 'open'

    _set_status(tournament, S.ONGOING)

    assert _entry_state(tournament, waiting) == 'open'
    assert _audit(tournament, 'participant-waitlist-expired') == []


@pytest.mark.parametrize(
    ('opens_at', 'reminded'),
    [(datetime(2020, 1, 1), True), (None, False)],
    ids=['open-window', 'no-start-time'],
)
def test_leave_during_the_checkin_reminds_the_promoted_player(
    ticketed_user, sent_mails, monkeypatch, opens_at, reminded
):
    reminders = []

    def remind(tournament_id, user_ids):
        committed = all(
            _committed_participant_count(tournament_id, i) == 1
            for i in user_ids
        )
        reminders.append(
            (list(user_ids), committed, len(_mails(sent_mails, 'promoted')))
        )

    monkeypatch.setattr(
        tournament_notification_service,
        'send_checkin_reminder_emails',
        remind,
    )
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Waitlist Service {uuid4().hex[:8]}',
        max_players=1,
        details=TournamentDetails(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_opens_at=opens_at,
            reminders=True,
        ),
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    first, second = ticketed_user(), ticketed_user()
    participant = _join(tournament, first)
    _wait(tournament, second)

    _leave(tournament, participant)

    assert len(_mails(sent_mails, 'promoted')) == 1
    # After the commit and after the promotion mail.
    assert reminders == ([([second.id], True, 1)] if reminded else [])
