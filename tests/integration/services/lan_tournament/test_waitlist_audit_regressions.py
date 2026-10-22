"""
tests.integration.services.lan_tournament.test_waitlist_audit_regressions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One regression test per finding of the F-07 audit, against the real
database. Every state is read back through a connection of its own, so an
uncommitted change cannot pass for a committed one.
"""

from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from uuid import uuid4

from babel import Locale
from jinja2 import StrictUndefined
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_log_service,
    tournament_participant_service as participants,
    tournament_repository as repo,
    tournament_seeding_service as seeding,
    tournament_service as lifecycle,
    tournament_waitlist_repository as waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.dbmodels.waitlist_entry import (
    DbTournamentWaitlistEntry,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import http_client, log_in_user


SITE_URL = '/lan-tournaments'
ENGLISH = {'Accept-Language': 'en'}

TOURNAMENT_FULL_ERROR = 'Tournament is full.'

SINGLE_ELIMINATION = {
    'contestant_type': ContestantType.SOLO,
    'game_format': GameFormat.ONE_V_ONE,
    'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
}


# -- fixtures and helpers --


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(party.id, f'Waitlist Audit {uuid4().hex[:8]}')


@pytest.fixture(scope='module')
def ticketed_user(make_user, ticket_category):
    def _make():
        user = make_user(locale=Locale('en'))
        ticket_creation_service.create_ticket(ticket_category, user, user=user)
        return user

    return _make


@pytest.fixture
def make_tournament(party):
    created = []

    def _make(*, max_players, **kwargs):
        result = lifecycle.create_tournament(
            party.id,
            f'Waitlist Audit {uuid4().hex[:8]}',
            max_players=max_players,
            **kwargs,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
        created.append(tournament.id)
        opened = lifecycle.change_status(
            tournament.id, TournamentStatus.REGISTRATION_OPEN
        )
        assert opened.is_ok(), opened.unwrap_err()
        return tournament

    yield _make
    db.session.rollback()
    for tournament_id in created:
        if repo.find_tournament(tournament_id) is not None:
            lifecycle.delete_tournament(tournament_id)
        db.session.execute(
            delete(DbTournamentLogEntry).where(
                DbTournamentLogEntry.tournament_id == tournament_id
            )
        )
    db.session.commit()


def _join(tournament, user):
    result = participants.join_tournament(tournament.id, user.id)
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _wait(tournament, user):
    result = waitlist.join_waitlist(tournament.id, user.id)
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _close_registration(tournament):
    closed = lifecycle.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    )
    assert closed.is_ok(), closed.unwrap_err()


def _generate_draft(tournament, admin):
    db.session.rollback()
    board = seeding.get_board(tournament.id).unwrap()
    generated = seeding.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    )
    assert generated.is_ok(), generated.unwrap_err()


def _raise_cap(tournament, max_players):
    """Save the stored tournament again with a new `max_players`."""
    current = repo.get_tournament(tournament.id)
    fields = {
        name: getattr(current, name)
        for name in (
            'name',
            'game',
            'description',
            'image_url',
            'ruleset',
            'start_time',
            'min_players',
            'min_teams',
            'max_teams',
            'min_players_in_team',
            'max_players_in_team',
            'contestant_type',
            'game_format',
            'elimination_mode',
            'score_ordering',
            'point_table',
            'advancement_count',
            'group_size_min',
            'group_size_max',
            'points_carry_to_losers',
        )
    }
    return lifecycle.update_tournament(
        tournament.id, max_players=max_players, **fields
    )


def _facts(tournament_id):
    with Session(db.engine) as session:
        row = session.get(DbTournament, tournament_id)
        status, max_players = row.tournament_status, row.max_players
        roster = set(
            session.scalars(
                select(DbTournamentParticipant.user_id).where(
                    DbTournamentParticipant.tournament_id == tournament_id,
                    DbTournamentParticipant.removed_at.is_(None),
                )
            )
        )
        entry_rows = session.scalars(
            select(DbTournamentWaitlistEntry)
            .where(DbTournamentWaitlistEntry.tournament_id == tournament_id)
            .order_by(
                DbTournamentWaitlistEntry.created_at,
                DbTournamentWaitlistEntry.id,
            )
        ).all()
        entries = [
            SimpleNamespace(
                id=e.id,
                user_id=e.user_id,
                is_open=e.closed_at is None,
                reason=e.close_reason,
            )
            for e in entry_rows
        ]
        logged = session.scalars(
            select(DbTournamentLogEntry).where(
                DbTournamentLogEntry.tournament_id == tournament_id
            )
        ).all()
        audit = [(e.event_type, e.data) for e in logged]
    return SimpleNamespace(
        status=status,
        max_players=max_players,
        roster=roster,
        entries=entries,
        audit=audit,
    )


def _audited(facts, event_type):
    return [data for kind, data in facts.audit if kind == event_type]


def _entries_of(facts, user):
    return [e for e in facts.entries if e.user_id == user.id]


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


@contextmanager
def _capture_joined():
    """Record each `participant_joined` event with the committed row at hand."""
    seen = []

    def receiver(sender, event):
        with Session(db.engine) as session:
            committed = (
                session.scalar(
                    select(DbTournamentParticipant.id).where(
                        DbTournamentParticipant.id == event.participant_id,
                        DbTournamentParticipant.removed_at.is_(None),
                    )
                )
                is not None
            )
        seen.append((event, committed))

    signals.participant_joined.connect(receiver)
    try:
        yield seen
    finally:
        signals.participant_joined.disconnect(receiver)


def _fail_audit_write(monkeypatch, event_type, *, nth):
    real = tournament_log_service.create_log_entry
    calls = []

    def create_log_entry(event, *args, **kwargs):
        if event == event_type:
            calls.append(event)
            if len(calls) == nth:
                raise RuntimeError('audit down')
        return real(event, *args, **kwargs)

    monkeypatch.setattr(
        tournament_log_service, 'create_log_entry', create_log_entry
    )


# -- the findings --


@pytest.mark.parametrize(
    'scenario', ['free_slot', 'full', 'full_with_queue', 'left_the_queue']
)
def test_site_view_renders_for_logged_in_non_participant(
    site_app, make_tournament, ticketed_user, scenario
):
    """CRIT 1: the tournament page answered a signed-in outsider with a 500."""
    assert site_app.jinja_env.undefined is StrictUndefined
    tournament = make_tournament(
        max_players=2 if scenario == 'free_slot' else 1
    )
    _join(tournament, ticketed_user())
    viewer = ticketed_user()
    log_in_user(viewer.id)
    if scenario == 'full_with_queue':
        _wait(tournament, ticketed_user())
    if scenario == 'left_the_queue':
        _wait(tournament, viewer)
        assert waitlist.leave_waitlist(tournament.id, viewer.id).is_ok()

    with http_client(site_app, user_id=viewer.id) as client:
        response = client.get(f'{SITE_URL}/{tournament.id}', headers=ENGLISH)

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'Waitlist #' not in body
    assert 'Leave waitlist' not in body
    if scenario == 'free_slot':
        assert 'Join tournament' in body
        assert 'Join waitlist' not in body
    else:
        assert 'Join waitlist' in body
        assert f'{SITE_URL}/{tournament.id}/waitlist/join' in body
        assert 'Join tournament' not in body
    if scenario == 'full_with_queue':
        assert '1 waiting' in body


@pytest.mark.parametrize('queued', [False, True])
def test_join_still_enforces_max_players(
    make_tournament, ticketed_user, admin_user, queued
):
    """CRIT 2: a port of `validate_participant_count` lifted `max_players`."""
    tournament = make_tournament(max_players=1)
    holder = ticketed_user()
    _join(tournament, holder)
    waiting = ticketed_user()
    if queued:
        _wait(tournament, waiting)
    newcomer = ticketed_user()

    joined = participants.join_tournament(tournament.id, newcomer.id)
    added = participants.admin_add_participant(
        tournament.id, newcomer.id, initiator=admin_user
    )

    assert joined.is_err()
    assert joined.unwrap_err() == TOURNAMENT_FULL_ERROR
    assert added.is_err()
    assert added.unwrap_err() == TOURNAMENT_FULL_ERROR
    facts = _facts(tournament.id)
    assert facts.roster == {holder.id}
    if queued:
        [entry] = _entries_of(facts, waiting)
        assert entry.is_open


@pytest.mark.parametrize('via', ['admin_add', 'stale_row'])
def test_stale_entry_after_manual_add_does_not_wedge_leave(
    make_tournament, ticketed_user, make_user, admin_user, via
):
    """HIGH 4: an open entry of a registered user wedged every later leave."""
    tournament = make_tournament(max_players=3)
    keeper, leaver, registered = (ticketed_user() for _ in range(3))
    keeper_participant = _join(tournament, keeper)
    leaver_participant = _join(tournament, leaver)
    _join(tournament, registered)
    long_ago = datetime.now(UTC) - timedelta(hours=1)

    if via == 'admin_add':
        # Queued while it still had a ticket: the engine skips the entry,
        # keeps it open, and the slot of the leaver stays free.
        stale_user = make_user()
        waitlist_repository.create_entry_flush(
            tournament.id, stale_user.id, long_ago
        )
        repo.commit_session()
        left = participants.leave_tournament(
            tournament.id, leaver_participant.id
        )
        assert left.is_ok(), left.unwrap_err()
        [skipped] = _entries_of(_facts(tournament.id), stale_user)
        assert skipped.is_open

        added = participants.admin_add_participant(
            tournament.id, stale_user.id, initiator=admin_user
        )
        assert added.is_ok(), added.unwrap_err()
        # The create helper closes the entry of the user it registers.
        [entry] = _entries_of(_facts(tournament.id), stale_user)
        assert (entry.is_open, entry.reason) == (False, 'joined')
    else:
        # An entry that outlived the registration of an eligible user.
        stale_user = registered
        waitlist_repository.create_entry_flush(
            tournament.id, stale_user.id, long_ago
        )
        repo.commit_session()
    waiting = ticketed_user()
    queued = _wait(tournament, waiting)

    result = participants.leave_tournament(tournament.id, keeper_participant.id)

    assert result.is_ok(), result.unwrap_err()
    facts = _facts(tournament.id)
    assert waiting.id in facts.roster
    assert keeper.id not in facts.roster
    assert not [e for e in facts.entries if e.is_open]
    assert {e.reason for e in _entries_of(facts, stale_user)} == {'joined'}
    [promoted] = _entries_of(facts, waiting)
    assert promoted.id == queued.id and promoted.reason == 'promoted'


def test_promotion_in_closed_makes_draft_stale(
    make_tournament, ticketed_user, admin_user
):
    """HIGH 6: a promotion after closing changed the bracket without notice."""
    tournament = make_tournament(max_players=4, **SINGLE_ELIMINATION)
    for _ in range(4):
        _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)
    _close_registration(tournament)
    _generate_draft(tournament, admin_user)
    assert seeding.start_violations(tournament.id) == []

    raised = _raise_cap(tournament, 5)

    assert raised.is_ok(), raised.unwrap_err()
    facts = _facts(tournament.id)
    assert waiting.id in facts.roster
    [promoted] = _entries_of(facts, waiting)
    assert promoted.id == entry.id and promoted.reason == 'promoted'
    assert facts.status == TournamentStatus.REGISTRATION_CLOSED.name
    assert seeding.ERR_ROSTER_CHANGED in seeding.start_violations(tournament.id)
    started = lifecycle.start_tournament(tournament.id, admin_user.id)
    assert started.is_err()
    assert started.unwrap_err() == seeding.ERR_ROSTER_CHANGED
    assert _facts(tournament.id).status == (
        TournamentStatus.REGISTRATION_CLOSED.name
    )


@pytest.mark.parametrize('trigger', ['cap_raise', 'leave'])
def test_audit_failure_rolls_back_promotion(
    monkeypatch, make_tournament, ticketed_user, trigger
):
    """MED 7: a failed audit write left the promotion half committed."""
    tournament = make_tournament(max_players=1)
    holder = ticketed_user()
    holder_participant = _join(tournament, holder)
    _wait(tournament, ticketed_user())
    _wait(tournament, ticketed_user())
    before = _facts(tournament.id)
    # A cap raise promotes both entries; the second audit write fails.
    _fail_audit_write(
        monkeypatch,
        'participant-promoted',
        nth=2 if trigger == 'cap_raise' else 1,
    )

    with (
        _capture(signals.participant_promoted) as promoted_events,
        _capture(signals.participant_joined) as joined_events,
    ):
        with pytest.raises(RuntimeError, match='audit down'):
            if trigger == 'cap_raise':
                _raise_cap(tournament, 3)
            else:
                participants.leave_tournament(
                    tournament.id, holder_participant.id
                )

    after = _facts(tournament.id)
    assert after.roster == {holder.id}
    assert after.max_players == 1
    assert [e.is_open for e in after.entries] == [True, True]
    assert Counter(kind for kind, _ in after.audit) == Counter(
        kind for kind, _ in before.audit
    )
    assert promoted_events == []
    assert joined_events == []


@pytest.mark.parametrize('trigger', ['leave', 'admin_remove', 'cap_raise'])
def test_promotion_sends_participant_joined(
    make_tournament, ticketed_user, admin_user, trigger
):
    """MED 9: promoted users were never announced as joined participants."""
    tournament = make_tournament(max_players=1)
    holder_participant = _join(tournament, ticketed_user())
    waiting = ticketed_user()
    entry = _wait(tournament, waiting)

    with (
        _capture_joined() as joined,
        _capture(signals.participant_promoted) as promoted,
    ):
        if trigger == 'leave':
            result = participants.leave_tournament(
                tournament.id, holder_participant.id
            )
        elif trigger == 'admin_remove':
            result = participants.admin_remove_participant(
                tournament.id, holder_participant.id, initiator=admin_user
            )
        else:
            result = _raise_cap(tournament, 2)
        assert result.is_ok(), result.unwrap_err()

    participant = repo.find_participant_by_user(tournament.id, waiting.id)
    assert participant is not None
    [(event, committed)] = joined
    assert event.participant_id == participant.id
    assert event.tournament_id == tournament.id
    # Sent after the commit, like the signal of a plain join.
    assert committed
    assert [e.entry_id for e in promoted] == [entry.id]


def test_unchecked_in_removal_in_closed_promotes_and_stales_draft(
    monkeypatch, party, make_tournament, make_user, ticketed_user, admin_user
):
    """PRD 28.5: removing a participant without a ticket after closing."""
    # Eight contestants fill the bracket: no bye is confirmed on generation.
    tournament = make_tournament(max_players=8, **SINGLE_ELIMINATION)
    keepers = [ticketed_user() for _ in range(6)]
    for user in keepers:
        _join(tournament, user)
    ticketless = [make_user(), make_user()]
    for user in ticketless:
        added = participants.admin_add_participant(
            tournament.id, user.id, initiator=admin_user
        )
        assert added.is_ok(), added.unwrap_err()
    waiting = [ticketed_user(), ticketed_user()]
    entries = [_wait(tournament, user) for user in waiting]
    _close_registration(tournament)
    _generate_draft(tournament, admin_user)
    assert seeding.start_violations(tournament.id) == []

    engine_calls = []
    real = waitlist.promote_after_free_slot_flush

    def spy(*args, **kwargs):
        engine_calls.append(kwargs.get('initiator_id'))
        return real(*args, **kwargs)

    monkeypatch.setattr(waitlist, 'promote_after_free_slot_flush', spy)

    removed = participants.remove_participants_without_tickets(
        tournament.id, party.id, initiator_id=admin_user.id
    )

    assert removed.is_ok(), removed.unwrap_err()
    assert removed.unwrap() == 2
    # One pass for the whole removal, every waiting user promoted once.
    assert engine_calls == [admin_user.id]
    facts = _facts(tournament.id)
    assert facts.roster == {u.id for u in keepers + waiting}
    assert [(e.id, e.is_open, e.reason) for e in facts.entries] == [
        (entry.id, False, 'promoted') for entry in entries
    ]
    assert Counter(
        data['entry_id'] for data in _audited(facts, 'participant-promoted')
    ) == {str(entry.id): 1 for entry in entries}
    assert seeding.ERR_ROSTER_CHANGED in seeding.start_violations(tournament.id)
    started = lifecycle.start_tournament(tournament.id, admin_user.id)
    assert started.is_err()
    assert started.unwrap_err() == seeding.ERR_ROSTER_CHANGED
    assert _facts(tournament.id).status == (
        TournamentStatus.REGISTRATION_CLOSED.name
    )
