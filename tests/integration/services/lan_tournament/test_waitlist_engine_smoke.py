"""
tests.integration.services.lan_tournament.test_waitlist_engine_smoke
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run the waitlist service and promotion engine against the real database.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
from uuid import uuid4

import pytest

from byceps.services.lan_tournament import (
    signals,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


PARTY_ID = PartyID('lan-party-2026-waitlist-smoke')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Waitlist Smoke')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, 'Waitlist Smoke Entry')


@pytest.fixture(scope='module')
def ticketed_user(make_user, ticket_category):
    def _make():
        user = make_user()
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        return user

    return _make


def _open_tournament(max_players):
    result = tournament_service.create_tournament(
        PARTY_ID, f'Waitlist Smoke {uuid4().hex[:8]}', max_players=max_players
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    opened = tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    )
    assert opened.is_ok(), opened.unwrap_err()
    return tournament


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


def _free_slot(participant):
    tournament_repository.soft_delete_participants_by_ids(
        {participant.id}, datetime.now(UTC)
    )
    tournament_repository.commit_session()


def _audit_types(tournament):
    return [
        e.event_type
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
    ]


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


def _simulate_stale_entry_guard(monkeypatch):
    """Close the user's open entry `JOINED` on create, as the hook will."""
    create = tournament_participant_service._create_or_reactivate_participant

    def create_and_close(tournament_id, user_id, **kwargs):
        participant = create(tournament_id, user_id, **kwargs)
        entry = tournament_waitlist_repository.find_open_entry_by_user(
            tournament_id, user_id
        )
        if entry is not None:
            tournament_waitlist_repository.close_entry_flush(
                entry.id,
                reason=WaitlistCloseReason.JOINED,
                closed_at=participant.created_at,
                closed_by=None,
            )
        return participant

    monkeypatch.setattr(
        tournament_participant_service,
        '_create_or_reactivate_participant',
        create_and_close,
    )


def test_join_waitlist_only_when_tournament_is_full(ticketed_user):
    tournament = _open_tournament(max_players=1)
    first = ticketed_user()
    second = ticketed_user()

    not_full = tournament_waitlist_service.join_waitlist(
        tournament.id, second.id
    )
    assert not_full.is_err()
    assert (
        not_full.unwrap_err()
        == tournament_waitlist_service.WAITLIST_NOT_FULL_ERROR
    )

    _join(tournament, first)

    with _capture(signals.participant_waitlisted) as events:
        entry = _wait(tournament, second)

    assert entry.user_id == second.id
    assert entry.closed_at is None
    assert [e.entry_id for e in events] == [entry.id]
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            tournament.id, second.id
        )
        == entry
    )
    assert 'participant-waitlisted' in _audit_types(tournament)

    again = tournament_waitlist_service.join_waitlist(tournament.id, second.id)
    assert again.is_err()
    assert (
        again.unwrap_err() == tournament_waitlist_service.WAITLIST_ALREADY_ERROR
    )


def test_promote_pending_closes_entry_promoted_and_creates_participant(
    ticketed_user, monkeypatch
):
    _simulate_stale_entry_guard(monkeypatch)
    tournament = _open_tournament(max_players=1)
    first = ticketed_user()
    second = ticketed_user()
    first_participant = _join(tournament, first)
    entry = _wait(tournament, second)
    _free_slot(first_participant)

    with (
        _capture(signals.participant_promoted) as promoted_events,
        _capture(signals.participant_joined) as joined_events,
    ):
        outcome = tournament_waitlist_service.promote_pending(
            tournament.id, initiator_id=None
        )

    assert [(e.id, p.user_id) for e, p in outcome.promoted] == [
        (entry.id, second.id)
    ]
    assert outcome.skipped == ()

    participant = tournament_repository.find_participant_by_user(
        tournament.id, second.id
    )
    assert participant is not None
    assert participant.team_id is None
    assert not participant.substitute_player

    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            tournament.id, second.id
        )
        is None
    )
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, second.id
    )
    assert closed.close_reason is WaitlistCloseReason.PROMOTED

    assert [e.entry_id for e in promoted_events] == [entry.id]
    assert [e.participant_id for e in joined_events] == [participant.id]
    assert 'participant-promoted' in _audit_types(tournament)

    # No free slot left: another pass promotes nobody.
    idle = tournament_waitlist_service.promote_pending(
        tournament.id, initiator_id=None
    )
    assert idle == tournament_waitlist_service.PromotionOutcome()


def test_entry_without_ticket_is_skipped_once_and_stays_open(
    make_user, ticketed_user, ticket_category
):
    tournament = _open_tournament(max_players=1)
    first_participant = _join(tournament, ticketed_user())
    waiting = make_user()
    # As if the ticket was taken away after the user joined the queue.
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, waiting.id, datetime.now(UTC)
    )
    tournament_repository.commit_session()
    _free_slot(first_participant)

    with _capture(signals.waitlist_promotion_skipped) as events:
        first_pass = tournament_waitlist_service.promote_pending(
            tournament.id, initiator_id=None
        )
        second_pass = tournament_waitlist_service.promote_pending(
            tournament.id, initiator_id=None
        )

    skip_reason = tournament_waitlist_service.SKIP_NO_TICKET
    assert first_pass.promoted == ()
    assert [(e.id, r) for e, r in first_pass.skipped] == [
        (entry.id, skip_reason)
    ]
    assert second_pass == tournament_waitlist_service.PromotionOutcome()
    assert [(e.entry_id, e.reason) for e in events] == [(entry.id, skip_reason)]
    assert _audit_types(tournament).count('participant-promotion-skipped') == 1

    still_open = tournament_waitlist_repository.find_open_entry(
        tournament.id, entry.id
    )
    assert still_open is not None
    assert still_open.last_skip_reason == skip_reason

    ticket_creation_service.create_ticket(
        ticket_category, waiting, user=waiting
    )
    third_pass = tournament_waitlist_service.promote_pending(
        tournament.id, initiator_id=None
    )
    assert [e.id for e, _ in third_pass.promoted] == [entry.id]


def test_entry_of_another_tournament_is_not_found(make_user, ticketed_user):
    own = _open_tournament(max_players=1)
    foreign = _open_tournament(max_players=1)
    admin = make_user()
    _join(own, ticketed_user())
    entry = _wait(own, ticketed_user())

    for result in (
        tournament_waitlist_service.admin_remove_entry(
            foreign.id, entry.id, reason='Not theirs', initiator=admin
        ),
        tournament_waitlist_service.admin_prioritize_entry(
            foreign.id, entry.id, reason='Not theirs', initiator=admin
        ),
    ):
        assert result.is_err()
        assert (
            result.unwrap_err()
            == tournament_waitlist_service.WAITLIST_NO_ENTRY_ERROR
        )

    untouched = tournament_waitlist_repository.find_open_entry(own.id, entry.id)
    assert untouched is not None
    assert untouched.prioritized_at is None

    removed = tournament_waitlist_service.admin_remove_entry(
        own.id, entry.id, reason='Duplicate', initiator=admin
    )
    assert removed.is_ok(), removed.unwrap_err()
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        own.id, entry.user_id
    )
    assert closed.close_reason is WaitlistCloseReason.REMOVED
    assert closed.closed_by == admin.id


def test_prioritized_entry_takes_the_next_free_slot(make_user, ticketed_user):
    tournament = _open_tournament(max_players=1)
    admin = make_user()
    first_participant = _join(tournament, ticketed_user())
    early = ticketed_user()
    late = ticketed_user()
    _wait(tournament, early)
    late_entry = _wait(tournament, late)

    blank = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, late_entry.id, reason='  ', initiator=admin
    )
    assert blank.is_err()
    assert (
        blank.unwrap_err()
        == tournament_waitlist_service.WAITLIST_REASON_REQUIRED_ERROR
    )

    prioritized = tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, late_entry.id, reason='Was here first', initiator=admin
    )
    assert prioritized.is_ok(), prioritized.unwrap_err()
    assert prioritized.unwrap().prioritized_by == admin.id
    assert tournament_waitlist_repository.count_open_entries(tournament.id) == 2
    assert 'participant-waitlist-prioritized' in _audit_types(tournament)

    _free_slot(first_participant)
    outcome = tournament_waitlist_service.promote_pending(
        tournament.id, initiator_id=None
    )

    assert [e.user_id for e, _ in outcome.promoted] == [late.id]
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            tournament.id, early.id
        )
        is not None
    )


def test_expire_open_entries_closes_them_expired(ticketed_user):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    waiting = ticketed_user()
    _wait(tournament, waiting)

    locked = tournament_repository.get_tournament_for_update(tournament.id)
    expired = tournament_waitlist_service.expire_open_entries_flush(
        locked, now=datetime.now(UTC), initiator_id=None
    )
    tournament_repository.commit_session()

    assert expired == 1
    assert tournament_waitlist_repository.count_open_entries(tournament.id) == 0
    closed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, waiting.id
    )
    assert closed.close_reason is WaitlistCloseReason.EXPIRED
    assert closed.closed_by is None
    expiry_logs = [
        e
        for e in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if e.event_type == 'participant-waitlist-expired'
    ]
    assert [e.data for e in expiry_logs] == [{'count': 1}]

    locked = tournament_repository.get_tournament_for_update(tournament.id)
    again = tournament_waitlist_service.expire_open_entries_flush(
        locked, now=datetime.now(UTC), initiator_id=None
    )
    tournament_repository.commit_session()

    assert again == 0
    assert _audit_types(tournament).count('participant-waitlist-expired') == 1


def test_removing_the_cap_promotes_every_eligible_entry(
    make_user, ticketed_user
):
    tournament = _open_tournament(max_players=1)
    _join(tournament, ticketed_user())
    early = ticketed_user()
    late = ticketed_user()
    ticketless = make_user()
    _wait(tournament, early)
    # As if the ticket was taken away after the user joined the queue.
    skipped_entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, ticketless.id, datetime.now(UTC)
    )
    tournament_repository.commit_session()
    _wait(tournament, late)

    with (
        _capture(signals.participant_promoted) as promoted_events,
        _capture(signals.waitlist_promotion_skipped) as skipped_events,
    ):
        result = tournament_service.update_tournament(
            tournament.id, name=tournament.name, max_players=None
        )
    assert result.is_ok(), result.unwrap_err()

    # Discard anything that was not committed with the update.
    tournament_repository.rollback_session()
    assert (
        tournament_repository.get_tournament(tournament.id).max_players is None
    )
    assert [e.user_id for e in promoted_events] == [early.id, late.id]
    for user in (early, late):
        assert (
            tournament_repository.find_participant_by_user(
                tournament.id, user.id
            )
            is not None
        )
    assert [(e.entry_id, e.reason) for e in skipped_events] == [
        (skipped_entry.id, tournament_waitlist_service.SKIP_NO_TICKET)
    ]
    still_open = tournament_waitlist_repository.get_open_entries(tournament.id)
    assert [e.id for e in still_open] == [skipped_entry.id]
