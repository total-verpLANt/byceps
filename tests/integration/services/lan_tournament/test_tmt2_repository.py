"""
tests.integration.services.lan_tournament.test_tmt2_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_tmt2_repository as repository,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    SimAnswer,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2Problem,
    Tmt2Session,
    Tmt2SimMatch,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.util.uuid import generate_uuid4, generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

NOW = datetime(2026, 12, 30, 12, 0)
MINUTE = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _rolled_back(admin_app):
    """Undo everything a test wrote; the repository only flushes."""
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def party_id():
    return f'tmt2-repo-{generate_uuid4().hex}'


def _session(party_id, **overrides):
    values = {
        'id': generate_uuid7(),
        'party_id': party_id,
        'tournament_id': generate_uuid7(),
        'match_id': generate_uuid7(),
        'pairing_generation': 1,
        'contestant_a_id': generate_uuid7(),
        'contestant_b_id': generate_uuid7(),
        'mode': Tmt2Mode.TMT2,
        'state': Tmt2State.VETO,
        'problem': None,
        'revision': 1,
        'best_of': 3,
        'map_pool': ('de_nuke', 'de_inferno', 'de_mirage'),
        'start_side': MatchSide.B,
        'steps': (),
        'step_deadline': None,
        'confirmed_at_a': None,
        'confirmed_at_b': None,
        'ready_check_since': None,
        'alerted_at': None,
        'queued_at': None,
        'webhook_token_hash': None,
        'tmt_match_id': None,
        'server_ip': None,
        'server_port': None,
        'server_password': None,
        'assigned_at': None,
        'live_at': None,
        'polled_at': None,
        'maps': (),
        'attempts': 0,
        'next_attempt_at': None,
        'last_error': None,
        'release_pending': False,
        'created_at': NOW,
        'updated_at': NOW,
        'closed_reason': None,
    }
    return Tmt2Session(**(values | overrides))


def _create(party_id, **overrides):
    session = _session(party_id, **overrides)
    assert repository.create_session_flush(session)
    return session


def _settings(party_id, **overrides):
    values = {
        'party_id': party_id,
        'mode': Tmt2Mode.TMT2,
        'base_url': 'http://tmt2.example',
        'access_token': 'secret-token',
        'webhook_base_url': None,
        'log_address': None,
        'bot_user_id': generate_uuid7(),
        'sim_answer': SimAnswer.NORMAL,
        'sim_server_count': 2,
        'sim_auto': False,
        'revision': 1,
        'updated_at': NOW,
        'updated_by': generate_uuid7(),
    }
    return Tmt2PartySettings(**(values | overrides))


def _event(party_id, occurred_at=NOW, **overrides):
    values = {
        'id': generate_uuid7(),
        'party_id': party_id,
        'session_id': None,
        'match_id': None,
        'occurred_at': occurred_at,
        'kind': 'create_match',
        'is_error': False,
        'message': 'Match created.',
        'duration_ms': 12,
    }
    entry = Tmt2LogEntry(**(values | overrides))
    repository.add_event_flush(entry)
    return entry


def _sim_match(party_id, **overrides):
    values = {
        'id': generate_uuid7(),
        'party_id': party_id,
        'passthrough': 'lt:one',
        'payload_maps': ('de_nuke',),
        'team_a_name': 'A',
        'team_b_name': 'B',
        'port': 27015,
        'state': 'WARMUP',
        'is_stopped': False,
        'maps': (),
        'auto_next_at': None,
        'created_at': NOW,
    }
    sim_match = Tmt2SimMatch(**(values | overrides))
    repository.create_sim_match_flush(sim_match)
    return sim_match


def _ids(items):
    return [item.id for item in items]


# -- party settings --


def test_settings_round_trip(party_id):
    settings = _settings(party_id, log_address='10.0.0.1:27500')

    assert repository.find_settings(party_id) is None
    stored = repository.upsert_settings_flush(settings, expected_revision=None)

    assert stored == settings
    assert repository.find_settings(party_id) == settings
    assert repository.lock_settings(party_id) == settings


def test_settings_update_checks_the_revision(party_id):
    settings = _settings(party_id)
    repository.upsert_settings_flush(settings, expected_revision=None)
    changed = replace(
        settings,
        mode=Tmt2Mode.SIMULATOR,
        sim_answer=SimAnswer.UNREACHABLE,
        sim_server_count=5,
        sim_auto=True,
    )

    assert (
        repository.upsert_settings_flush(changed, expected_revision=None)
        is None
    )
    assert (
        repository.upsert_settings_flush(changed, expected_revision=2) is None
    )
    assert repository.find_settings(party_id) == settings

    stored = repository.upsert_settings_flush(changed, expected_revision=1)

    assert stored == replace(changed, revision=2)
    assert repository.find_settings(party_id) == stored


def test_settings_that_vanished_are_not_recreated(party_id):
    assert (
        repository.upsert_settings_flush(
            _settings(party_id), expected_revision=1
        )
        is None
    )
    assert repository.find_settings(party_id) is None


# -- sessions --


def test_session_round_trip(party_id):
    session = _session(
        party_id,
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.STOPPED,
        steps=(
            VetoStep(
                kind=VetoKind.BAN,
                side=MatchSide.A,
                map_name='de_nuke',
                drawn=True,
            ),
            VetoStep(kind=VetoKind.DECIDER, side=None),
        ),
        maps=(
            SeriesMap(map_name='de_nuke', score_a=13, score_b=7, state='LIVE'),
        ),
        step_deadline=NOW + MINUTE,
        confirmed_at_a=NOW + 2 * MINUTE,
        confirmed_at_b=NOW + 3 * MINUTE,
        ready_check_since=NOW + 4 * MINUTE,
        alerted_at=NOW + 5 * MINUTE,
        queued_at=NOW + 6 * MINUTE,
        assigned_at=NOW + 7 * MINUTE,
        live_at=NOW + 8 * MINUTE,
        polled_at=NOW + 9 * MINUTE,
        next_attempt_at=NOW + 10 * MINUTE,
        updated_at=NOW + 11 * MINUTE,
        webhook_token_hash='digest',
        tmt_match_id='tmt-1',
        server_ip='10.0.0.2',
        server_port=27015,
        server_password='secret',
        attempts=3,
        last_error='No server.',
        release_pending=True,
        closed_reason='released',
    )

    assert repository.create_session_flush(session)

    assert repository.find_session(session.id) == session
    assert repository.lock_session(session.id) == session
    assert repository.find_open_session_for_match(session.match_id) == session


def test_second_open_session_of_a_match_is_refused(party_id):
    first = _create(party_id)
    second = _session(party_id, match_id=first.match_id)

    assert not repository.create_session_flush(second)

    # The transaction stays usable.
    assert repository.find_session(second.id) is None
    assert repository.find_session(first.id) == first


def test_closed_session_does_not_block_a_new_one(party_id):
    closed = _create(party_id, state=Tmt2State.CLOSED)

    assert repository.find_open_session_for_match(closed.match_id) is None
    opened = _create(party_id, match_id=closed.match_id)

    assert repository.find_open_session_for_match(closed.match_id) == opened


def test_other_constraint_violations_are_raised(party_id):
    with pytest.raises(IntegrityError):
        repository.create_session_flush(
            _session(party_id, state=Tmt2State.LIVE)
        )


def test_update_raises_the_revision(party_id):
    session = _create(party_id)
    changed = replace(
        session,
        state=Tmt2State.WAITING,
        queued_at=NOW + MINUTE,
        best_of=1,
        map_pool=('de_nuke',),
        start_side=MatchSide.A,
        updated_at=NOW + MINUTE,
    )

    stored = repository.update_session_flush(changed)

    assert stored == replace(changed, revision=2)
    assert repository.find_session(session.id) == stored


def test_update_refuses_a_stale_revision(party_id):
    session = _create(party_id)
    repository.update_session_flush(
        replace(session, state=Tmt2State.READY_CHECK)
    )

    stale = replace(session, state=Tmt2State.CLOSED)

    assert repository.update_session_flush(stale) is None
    current = repository.find_session(session.id)
    assert current.state is Tmt2State.READY_CHECK
    assert current.revision == 2


def test_update_refuses_an_unknown_session(party_id):
    assert repository.update_session_flush(_session(party_id)) is None


def test_update_keeps_the_snapshot_columns(party_id):
    session = _create(party_id)

    repository.update_session_flush(
        replace(
            session,
            party_id='other',
            tournament_id=generate_uuid7(),
            match_id=generate_uuid7(),
            pairing_generation=9,
            contestant_a_id=generate_uuid7(),
            contestant_b_id=generate_uuid7(),
            mode=Tmt2Mode.SIMULATOR,
            created_at=NOW + MINUTE,
        )
    )

    assert repository.find_session(session.id) == replace(session, revision=2)


def test_aware_times_are_stored_as_naive_utc(party_id):
    db.session.execute(text("SET LOCAL TIME ZONE 'Europe/Berlin'"))
    aware = datetime(2026, 12, 30, 15, 0, tzinfo=timezone(timedelta(hours=3)))

    session = _create(party_id, queued_at=aware, created_at=aware)
    repository.merge_health_flush(party_id, tick_at=aware)

    stored = repository.find_session(session.id)
    assert stored.queued_at == NOW
    assert stored.created_at == NOW
    assert repository.find_health(party_id).tick_at == NOW


def test_open_sessions_by_party_and_tournament(party_id):
    tournament_id = generate_uuid7()
    newer = _create(
        party_id, tournament_id=tournament_id, created_at=NOW + MINUTE
    )
    older = _create(party_id, tournament_id=tournament_id)
    elsewhere = _create(party_id, created_at=NOW + 2 * MINUTE)
    _create(party_id, tournament_id=tournament_id, state=Tmt2State.CLOSED)
    _create(f'{party_id}-other')

    assert _ids(repository.get_open_sessions_for_party(party_id)) == [
        older.id,
        newer.id,
        elsewhere.id,
    ]
    assert _ids(repository.get_open_sessions_for_tournament(tournament_id)) == [
        older.id,
        newer.id,
    ]


def test_waiting_is_first_in_first_out(party_id):
    waiting = Tmt2State.WAITING
    last = _create(party_id, state=waiting, queued_at=NOW + 2 * MINUTE)
    first = _create(
        party_id, state=waiting, queued_at=NOW, created_at=NOW + 3 * MINUTE
    )
    middle = _create(party_id, state=waiting, queued_at=NOW + MINUTE)
    _create(party_id, state=Tmt2State.READY_CHECK, queued_at=NOW - MINUTE)
    _create(f'{party_id}-other', state=waiting, queued_at=NOW - MINUTE)

    assert _ids(repository.get_waiting_sessions(party_id)) == [
        first.id,
        middle.id,
        last.id,
    ]


def test_due_sessions(party_id):
    fresh = _create(party_id)
    retry_now = _create(party_id, next_attempt_at=NOW)
    expired_step = _create(
        party_id, next_attempt_at=NOW + MINUTE, step_deadline=NOW
    )
    release = _create(party_id, state=Tmt2State.CLOSED, release_pending=True)
    _create(party_id, next_attempt_at=NOW + MINUTE)
    _create(party_id, state=Tmt2State.CLOSED)
    _create(
        party_id,
        state=Tmt2State.WAITING,
        next_attempt_at=NOW + MINUTE,
        step_deadline=NOW,
    )
    other = _create(f'{party_id}-other')

    due = repository.get_due_sessions(NOW, party_id=party_id)

    assert set(_ids(due)) == {
        fresh.id,
        retry_now.id,
        expired_step.id,
        release.id,
    }
    assert other.id in _ids(repository.get_due_sessions(NOW))


def test_revisions_prefer_the_open_session(party_id):
    match_id = generate_uuid7()
    opened = _create(party_id, match_id=match_id, revision=4)
    _create(
        party_id,
        match_id=match_id,
        state=Tmt2State.CLOSED,
        created_at=NOW + MINUTE,
    )
    closed_match_id = generate_uuid7()
    _create(party_id, match_id=closed_match_id, state=Tmt2State.CLOSED)
    latest = _create(
        party_id,
        match_id=closed_match_id,
        state=Tmt2State.CLOSED,
        created_at=NOW + MINUTE,
        revision=7,
    )

    revisions = repository.get_session_revisions(
        [match_id, closed_match_id, generate_uuid7()]
    )

    assert revisions == {
        match_id: (opened.id, 4),
        closed_match_id: (latest.id, 7),
    }
    assert repository.get_session_revisions([]) == {}


# -- events --


def test_event_pages_are_newest_first(party_id):
    oldest = _event(party_id, NOW - MINUTE, is_error=True)
    tie_a = _event(party_id)
    tie_b = _event(party_id, is_error=True)
    newest = _event(party_id, NOW + MINUTE)
    _event(f'{party_id}-other')
    tied = sorted([tie_a, tie_b], key=lambda e: e.id, reverse=True)

    first_page = repository.get_event_page(party_id, limit=2)
    second_page = repository.get_event_page(
        party_id, limit=2, before=first_page[-1].id
    )

    assert first_page == [newest, tied[0]]
    assert second_page == [tied[1], oldest]
    assert repository.get_event_page(party_id, errors_only=True) == [
        tie_b,
        oldest,
    ]


def test_event_page_before_an_unknown_line_is_empty(party_id):
    _event(party_id)
    foreign = _event(f'{party_id}-other', NOW + MINUTE)

    assert repository.get_event_page(party_id, before=foreign.id) == []
    assert repository.get_event_page(party_id, before=generate_uuid7()) == []


@pytest.mark.parametrize(
    ('changes', 'expected'),
    # fmt: off
    [
        ({}, True),
        ({'since': NOW + MINUTE}, False),
        ({'session_id': None}, False),
        ({'session_id': generate_uuid7()}, False),
        ({'kind': 'delete_match'}, False),
        ({'message': 'Another error.'}, False),
    ],
    # fmt: on
)
def test_recent_error(party_id, changes, expected):
    session_id = generate_uuid7()
    _event(party_id, session_id=session_id, is_error=True)
    query = {
        'party_id': party_id,
        'session_id': session_id,
        'kind': 'create_match',
        'message': 'Match created.',
        'since': NOW,
    } | changes

    assert repository.has_recent_error(**query) is expected


def test_recent_error_ignores_successes(party_id):
    _event(party_id)

    assert not repository.has_recent_error(
        party_id, None, 'create_match', 'Match created.', NOW
    )


def test_purge_removes_only_older_events(party_id):
    other_party_id = f'{party_id}-other'
    _event(party_id, NOW - MINUTE)
    kept = _event(party_id)
    foreign = _event(other_party_id, NOW - MINUTE)

    assert repository.purge_events_before(NOW, party_id=party_id) == 1

    assert repository.get_event_page(party_id) == [kept]
    assert repository.get_event_page(other_party_id) == [foreign]


# -- health --


def test_health_values_are_merged(party_id):
    assert repository.find_health(party_id) is None

    repository.merge_health_flush(party_id)
    assert repository.find_health(party_id).token_ok is None

    repository.merge_health_flush(party_id, token_ok=True, servers_free=2)
    repository.merge_health_flush(party_id, servers_free=1, tick_due_at=NOW)
    repository.merge_health_flush(party_id)

    health = repository.find_health(party_id)
    assert (health.token_ok, health.servers_free, health.tick_due_at) == (
        True,
        1,
        NOW,
    )
    assert repository.lock_health(party_id) == health


def test_unknown_health_column_is_refused(party_id):
    with pytest.raises(ValueError, match='Unknown health columns: nonsense'):
        repository.merge_health_flush(party_id, token_ok=True, nonsense=1)

    assert repository.find_health(party_id) is None


# -- simulator matches --


def test_sim_match_life_cycle(party_id):
    first = _sim_match(party_id)
    second = _sim_match(party_id, passthrough='lt:two', created_at=NOW + MINUTE)
    _sim_match(f'{party_id}-other')

    assert repository.get_sim_matches(party_id) == [first, second]
    assert repository.get_sim_matches(party_id, passthrough='lt:two') == [
        second
    ]

    changed = replace(
        first,
        port=27016,
        state='FINISHED',
        is_stopped=True,
        maps=(
            SeriesMap(
                map_name='de_nuke', score_a=13, score_b=2, state='FINISHED'
            ),
        ),
        auto_next_at=NOW + MINUTE,
    )
    repository.update_sim_match_flush(changed)

    assert repository.find_sim_match(first.id) == changed
    assert repository.lock_sim_match(first.id) == changed

    repository.delete_sim_match_flush(first.id)

    assert repository.find_sim_match(first.id) is None
    assert repository.lock_sim_match(first.id) is None
    with pytest.raises(ValueError, match='Unknown simulator match'):
        repository.update_sim_match_flush(changed)


# -- locks --


def _lock_case_settings(party_id):
    repository.upsert_settings_flush(
        _settings(party_id), expected_revision=None
    )
    return (
        lambda: repository.lock_settings(party_id),
        'lan_tournament_tmt2_party_settings',
        'party_id',
        party_id,
    )


def _lock_case_session(party_id):
    session = _create(party_id)
    return (
        lambda: repository.lock_session(session.id),
        'lan_tournament_tmt2_sessions',
        'id',
        session.id,
    )


def _lock_case_health(party_id):
    repository.merge_health_flush(party_id)
    return (
        lambda: repository.lock_health(party_id),
        'lan_tournament_tmt2_health',
        'party_id',
        party_id,
    )


def _lock_case_sim_match(party_id):
    sim_match = _sim_match(party_id)
    return (
        lambda: repository.lock_sim_match(sim_match.id),
        'lan_tournament_tmt2_sim_matches',
        'id',
        sim_match.id,
    )


@pytest.mark.parametrize(
    'arrange',
    [
        _lock_case_settings,
        _lock_case_session,
        _lock_case_health,
        _lock_case_sim_match,
    ],
)
def test_lock_holds_the_row(party_id, arrange):
    lock, table, column, value = arrange(party_id)
    db.session.commit()
    probe = text(
        f'SELECT 1 FROM {table} WHERE {column} = :value FOR UPDATE NOWAIT'  # noqa: S608
    )
    try:
        lock()
        with db.engine.connect() as other:
            with pytest.raises(OperationalError):
                other.execute(probe, {'value': value})
    finally:
        db.session.rollback()
        db.session.execute(
            text(f'DELETE FROM {table} WHERE {column} = :value'),  # noqa: S608
            {'value': value},
        )
        db.session.commit()
