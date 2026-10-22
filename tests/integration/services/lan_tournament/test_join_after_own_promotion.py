"""
tests.integration.services.lan_tournament.test_join_after_own_promotion
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A waiting user whose own join click makes the pre-promotion take them in
gets the registration back, not an error. The promotion already sent the
signals and the mail, so the join sends nothing again.
"""

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tournament_coin_service as coins,
    tournament_log_service,
    tournament_notification_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


ALREADY_REGISTERED = 'User is already registered for this tournament.'
FULL = 'Tournament is full.'
COST = 5
ELSEWHERE_COST = 8


@pytest.fixture(autouse=True)
def sent_mails(monkeypatch):
    """Record the waitlist mails instead of sending them."""
    mails = []

    monkeypatch.setattr(
        tournament_notification_service,
        'send_waitlist_promoted_email',
        lambda tournament_id, user_id: mails.append(('promoted', user_id)),
    )
    monkeypatch.setattr(
        tournament_notification_service,
        'send_waitlist_skipped_email',
        lambda tournament_id, user_id, reason: mails.append(
            ('skipped', user_id)
        ),
    )
    # Idempotent: the app has usually connected the handlers already.
    notification_handlers.enable_match_notifications()
    return mails


@pytest.fixture
def world(make_user, make_brand, make_party, make_ticket_category):
    """Make a party of its own: coins are settings and accounts per party."""
    suffix = uuid4().hex[:8]
    brand = make_brand(f'joinpromo{suffix}', f'Join Promotion Brand {suffix}')
    party = make_party(
        brand,
        PartyID(f'lan-party-join-promotion-{suffix}'),
        f'LAN Party Join Promotion {suffix}',
    )
    category = make_ticket_category(party.id, f'Join Promotion {suffix}')

    def ticketed(role):
        user = make_user(f'JoinPromo{role}{suffix}')
        ticket_creation_service.create_ticket(category, user, user=user)
        return user

    created = []
    yield SimpleNamespace(
        party=party,
        a=ticketed('A'),
        b=ticketed('B'),
        w=ticketed('W'),
        admin=make_user(f'JoinPromoAdmin{suffix}'),
        created=created,
    )
    db.session.rollback()
    for tournament_id in created:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


# -------------------------------------------------------------------- #
# helpers


def _enable_coins(world):
    enabled = coins.set_party_coin_settings(
        world.party.id,
        enabled=True,
        default_coins=10,
        expected_revision=0,
        confirm_overbook=False,
        initiator=world.admin,
    )
    assert enabled.is_ok(), enabled.unwrap_err()


def _tournament(world, label, *, cost=0, max_players=None):
    result = tournament_service.create_tournament(
        world.party.id,
        f'{label} {uuid4().hex[:8]}',
        contestant_type=ContestantType.SOLO,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        max_players=max_players,
        coin_cost=cost,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    world.created.append(tournament.id)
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


def _stale_queue(world):
    """Leave W waiting with a free slot that W could not afford.

    W holds T2 (8 of 10 coins). A held the only slot of T1 (cost 5) and
    left: W was skipped for coins and stays queued, the slot stays free.
    """
    _enable_coins(world)
    t2 = _tournament(world, 'Elsewhere', cost=ELSEWHERE_COST)
    t1 = _tournament(world, 'Queue', cost=COST, max_players=1)
    w_in_t2 = _join(t2, world.w)
    a_in_t1 = _join(t1, world.a)
    _wait(t1, world.w)
    _leave(t1, a_in_t1)
    assert _entry_state(t1, world.w) == 'open'
    assert tournament_repository.get_participant_count(t1.id) == 0
    return SimpleNamespace(t1=t1, t2=t2, w_in_t2=w_in_t2)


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


def _audit_types(tournament):
    entries = tournament_log_service.get_entries_for_tournament(tournament.id)
    return Counter(e.event_type for e in entries)


def _committed_participant_rows(tournament, user):
    """Count the rows of the user, read through a connection of its own."""
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_participants'
                ' WHERE tournament_id = CAST(:tournament_id AS uuid)'
                ' AND user_id = CAST(:user_id AS uuid)'
            ),
            {'tournament_id': str(tournament.id), 'user_id': str(user.id)},
        ).scalar_one()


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


# -------------------------------------------------------------------- #
# the caller is promoted by their own join


def test_own_join_after_promotion_answers_with_the_registration(
    world, sent_mails
):
    queue = _stale_queue(world)
    t1, t2 = queue.t1, queue.t2
    _leave(t2, queue.w_in_t2)
    # The freed budget did not touch the queue of T1.
    assert _entry_state(t1, world.w) == 'open'
    assert _active(t1, world.w) is None
    sent_mails.clear()

    with _capture(
        signals.participant_joined, signals.participant_promoted
    ) as events:
        result = tournament_participant_service.join_tournament(
            t1.id, world.w.id
        )

    assert result.is_ok(), result.unwrap_err()
    participant, event = result.unwrap()
    active = _active(t1, world.w)
    assert active is not None
    assert participant.id == active.id
    assert participant.user_id == world.w.id
    assert participant.tournament_id == t1.id
    assert participant.coin_cost_bound == COST
    assert event.tournament_id == t1.id
    assert event.participant_id == participant.id
    assert event.initiator is None
    assert event.occurred_at == participant.created_at

    assert _entry_state(t1, world.w) == 'PROMOTED'
    assert tournament_repository.get_participant_count(t1.id) == 1
    assert _committed_participant_rows(t1, world.w) == 1

    # The promotion sent its signals and its mail; the join added none.
    joined = events['participant-joined']
    assert [e.participant_id for e in joined] == [participant.id]
    promoted = events['participant-promoted']
    assert [e.participant_id for e in promoted] == [participant.id]
    assert sent_mails == [('promoted', world.w.id)]

    audit = _audit_types(t1)
    assert audit['participant-promoted'] == 1
    assert audit['participant-waitlisted'] == 1
    assert audit['participant-promotion-skipped'] == 1
    assert not [t for t in audit if 'join' in t]


def test_second_own_join_after_the_promotion_is_the_plain_error(world):
    queue = _stale_queue(world)
    _leave(queue.t2, queue.w_in_t2)
    first = tournament_participant_service.join_tournament(
        queue.t1.id, world.w.id
    )
    assert first.is_ok(), first.unwrap_err()

    again = tournament_participant_service.join_tournament(
        queue.t1.id, world.w.id
    )

    assert again.unwrap_err() == ALREADY_REGISTERED
    assert _committed_participant_rows(queue.t1, world.w) == 1


# -------------------------------------------------------------------- #
# unchanged: the caller is not promoted by their own join


def test_registered_user_still_gets_the_error_in_a_full_tournament(
    world, sent_mails
):
    tournament = _tournament(world, 'Full', max_players=1)
    _join(tournament, world.a)
    _wait(tournament, world.w)
    sent_mails.clear()

    with _capture(
        signals.participant_joined, signals.participant_promoted
    ) as events:
        result = tournament_participant_service.join_tournament(
            tournament.id, world.a.id
        )

    assert result.unwrap_err() == ALREADY_REGISTERED
    assert events == {'participant-joined': [], 'participant-promoted': []}
    assert sent_mails == []
    assert _entry_state(tournament, world.w) == 'open'
    assert _committed_participant_rows(tournament, world.a) == 1


def test_registered_user_still_gets_the_error_when_another_user_is_promoted(
    world, sent_mails
):
    tournament = _tournament(world, 'Free slot', max_players=2)
    _join(tournament, world.a)
    b_in = _join(tournament, world.b)
    _wait(tournament, world.w)
    _free_slot(b_in)
    sent_mails.clear()

    with _capture(signals.participant_joined) as events:
        result = tournament_participant_service.join_tournament(
            tournament.id, world.a.id
        )

    # The pre-promotion took W in, but the caller was registered already.
    assert result.unwrap_err() == ALREADY_REGISTERED
    assert _entry_state(tournament, world.w) == 'PROMOTED'
    assert _active(tournament, world.w) is not None
    w_in = _active(tournament, world.w)
    assert [e.participant_id for e in events['participant-joined']] == [w_in.id]
    assert sent_mails == [('promoted', world.w.id)]
    assert _committed_participant_rows(tournament, world.a) == 1


def test_waiting_user_without_coins_keeps_the_coin_error(world, sent_mails):
    queue = _stale_queue(world)
    t1 = queue.t1
    # W still holds T2: 2 coins are free, T1 costs 5.
    sent_mails.clear()

    with _capture(
        signals.participant_joined, signals.participant_promoted
    ) as events:
        result = tournament_participant_service.join_tournament(
            t1.id, world.w.id
        )

    assert result.unwrap_err() == coins.COIN_INSUFFICIENT_ERROR
    assert events == {'participant-joined': [], 'participant-promoted': []}
    assert sent_mails == []
    assert _entry_state(t1, world.w) == 'open'
    assert _active(t1, world.w) is None
    assert _committed_participant_rows(t1, world.w) == 0
    assert _audit_types(t1)['participant-promoted'] == 0


def test_waiting_user_in_a_full_tournament_keeps_the_full_error(world):
    tournament = _tournament(world, 'Still full', max_players=1)
    _join(tournament, world.a)
    _wait(tournament, world.w)

    result = tournament_participant_service.join_tournament(
        tournament.id, world.w.id
    )

    assert result.unwrap_err() == FULL
    assert _entry_state(tournament, world.w) == 'open'
    assert _committed_participant_rows(tournament, world.w) == 0


# -------------------------------------------------------------------- #
# control: no waitlist entry


def test_join_without_a_waitlist_entry_registers_normally(world, sent_mails):
    _enable_coins(world)
    tournament = _tournament(world, 'Plain', cost=COST, max_players=2)

    with _capture(
        signals.participant_joined, signals.participant_promoted
    ) as events:
        result = tournament_participant_service.join_tournament(
            tournament.id, world.w.id
        )

    assert result.is_ok(), result.unwrap_err()
    participant, event = result.unwrap()
    assert participant.id == _active(tournament, world.w).id
    assert participant.coin_cost_bound == COST
    assert event.participant_id == participant.id
    assert event.initiator is None
    assert event.occurred_at == participant.created_at
    assert [e.participant_id for e in events['participant-joined']] == [
        participant.id
    ]
    assert events['participant-promoted'] == []
    assert sent_mails == []
    assert _entry_state(tournament, world.w) is None
    assert _audit_types(tournament)['participant-promoted'] == 0
