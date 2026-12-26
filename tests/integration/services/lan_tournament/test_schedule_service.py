"""
tests.integration.services.lan_tournament.test_schedule_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the planned actions against the real database, with a controlled
clock and a recorded queue.
"""

from datetime import datetime, timedelta, UTC
from importlib import import_module
from threading import Barrier, Thread
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_config_service,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_request_service,
    tournament_schedule_service as service,
    tournament_service,
)
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.result import Err


PARTY_ID = PartyID('lan-party-2026-schedule-service')

S = TournamentStatus
K = ScheduledActionKind


@pytest.fixture(scope='module', autouse=True)
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Schedule Service')


@pytest.fixture(scope='module')
def make_player(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Schedule Service Entry')

    def _make():
        user = make_user()
        ticket_creation_service.create_ticket(category, user, user=user)
        return user

    return _make


@pytest.fixture
def queued(monkeypatch):
    """Record the jobs instead of queueing them."""
    jobs = []
    monkeypatch.setattr(
        service.jobqueue,
        'enqueue_at',
        lambda at, func, *args: jobs.append((at, func, args)),
    )
    return jobs


@pytest.fixture
def clock(monkeypatch):
    """Set the time the schedule service sees."""

    def _set(moment):
        monkeypatch.setattr(service, '_now', lambda: moment)

    return _set


def _soon(**delta):
    """Return a whole second in the future, aware."""
    now = datetime.now(UTC).replace(microsecond=0)
    return now + timedelta(**(delta or {'hours': 1}))


def _naive(moment):
    return moment.astimezone(UTC).replace(tzinfo=None) if moment else None


def _details(*, opens=None, closes=None, **kwargs):
    return TournamentDetails(
        registration_opens_at=_naive(opens),
        registration_closes_at=_naive(closes),
        **kwargs,
    )


def _create(details=None, *, start_time=None, status=S.DRAFT, **kwargs):
    result = tournament_service.create_tournament(
        PARTY_ID,
        f'Schedule {uuid4().hex[:8]}',
        contestant_type=ContestantType.SOLO,
        tournament_status=status,
        details=details,
        start_time=_naive(start_time),
        **kwargs,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    return tournament


def _save(tournament, **changes):
    current = _get(tournament)
    result = tournament_service.update_tournament(
        current.id,
        name=current.name,
        start_time=changes.pop('start_time', current.start_time),
        contestant_type=current.contestant_type,
        **changes,
    )
    assert result.is_ok(), result.unwrap_err()


def _get(tournament):
    db.session.expire_all()
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def _status(tournament):
    return _get(tournament).tournament_status


def _set_status(tournament, status):
    result = tournament_service.change_status(tournament.id, status)
    assert result.is_ok(), result.unwrap_err()


def _rows(tournament):
    return service.get_actions(tournament.id)


def _open_rows(tournament):
    return {a.kind: a.due_at for a in service.get_open_actions(tournament.id)}


def _outcomes(tournament):
    return [(a.kind, a.outcome) for a in _rows(tournament)]


def _audit(tournament, event_type):
    return [
        entry
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if entry.event_type == event_type
    ]


def test_create_plans_and_queues(admin_app, queued):
    opens, closes = _soon(hours=1), _soon(hours=2)

    tournament = _create(_details(opens=opens, closes=closes))

    assert _open_rows(tournament) == {
        K.OPEN_REGISTRATION: opens,
        K.CLOSE_REGISTRATION: closes,
    }
    assert queued == [(opens, service.run_due, (tournament.id,))]


def test_draft_opens_at_the_set_time(admin_app, queued, clock):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens)

    service.run_due(tournament.id)

    assert _status(tournament) == S.REGISTRATION_OPEN
    assert _outcomes(tournament) == [(K.OPEN_REGISTRATION, 'done')]
    (changed,) = _audit(tournament, 'tournament-status-changed')
    assert changed.initiator_id is None
    (run,) = _audit(tournament, 'scheduled-action-run')
    assert run.initiator_id is None
    assert run.data == {
        'kind': 'OPEN_REGISTRATION',
        'due_at': opens.isoformat(),
        'outcome': 'done',
    }


def test_registration_closes_at_the_set_time(admin_app, queued, clock):
    closes = _soon()
    tournament = _create(_details(closes=closes), status=S.REGISTRATION_OPEN)
    clock(closes)

    service.run_due(tournament.id)

    assert _status(tournament) == S.REGISTRATION_CLOSED
    assert _outcomes(tournament) == [(K.CLOSE_REGISTRATION, 'done')]


def test_second_run_changes_nothing(admin_app, queued, clock):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens)
    service.run_due(tournament.id)
    rows = _rows(tournament)
    entries = tournament_log_service.get_entries_for_tournament(tournament.id)
    del queued[:]

    service.run_due(tournament.id)

    assert _rows(tournament) == rows
    assert (
        tournament_log_service.get_entries_for_tournament(tournament.id)
        == entries
    )
    assert queued == []


def test_manual_reopen_is_not_closed_again(admin_app, queued, clock):
    closes = _soon()
    tournament = _create(_details(closes=closes), status=S.REGISTRATION_OPEN)
    clock(closes)
    service.run_due(tournament.id)
    _set_status(tournament, S.REGISTRATION_OPEN)

    _save(tournament)
    service.run_due(tournament.id)

    assert _status(tournament) == S.REGISTRATION_OPEN
    assert _open_rows(tournament) == {}


def test_save_right_after_an_early_finish_plans_nothing(
    admin_app, queued, clock
):
    closes = _soon()
    tournament = _create(_details(closes=closes), status=S.REGISTRATION_OPEN)
    # This host's clock is behind the one that ran the job.
    clock(closes + timedelta(seconds=1))
    service.run_due(tournament.id)

    _save(tournament)

    assert _open_rows(tournament) == {}
    assert len(_rows(tournament)) == 1


def test_new_time_plans_a_new_action(admin_app, queued, clock):
    closes, later = _soon(hours=1), _soon(hours=3)
    tournament = _create(_details(closes=closes), status=S.REGISTRATION_OPEN)
    clock(closes)
    service.run_due(tournament.id)
    del queued[:]

    _save(tournament, details=_details(closes=later))

    assert _open_rows(tournament) == {K.CLOSE_REGISTRATION: later}
    assert len(_rows(tournament)) == 2
    assert [job[0] for job in queued] == [later]


def test_changed_and_removed_times_move_the_rows(admin_app, queued):
    opens, closes, later = _soon(hours=1), _soon(hours=2), _soon(hours=3)
    tournament = _create(_details(opens=opens, closes=closes))
    before = {a.kind: a.id for a in _rows(tournament)}

    _save(tournament, details=_details(closes=later))

    assert _open_rows(tournament) == {K.CLOSE_REGISTRATION: later}
    assert [a.id for a in _rows(tournament)] == [before[K.CLOSE_REGISTRATION]]

    _save(tournament, details=TournamentDetails())

    assert _rows(tournament) == []


def test_past_time_plans_nothing(admin_app, queued):
    past = _soon(hours=-1)

    tournament = _create(
        _details(
            opens=past,
            closes=past,
            checkin_mode=CheckinMode.EVERYONE,
            checkin_opens_at=_naive(past),
            checkin_closes_at=_naive(past),
            reminders=True,
        ),
        start_time=past,
    )
    _save(tournament)

    assert _rows(tournament) == []
    assert queued == []


def test_job_before_the_time_does_nothing(admin_app, queued, clock):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    del queued[:]
    clock(opens - timedelta(milliseconds=300))

    service.run_due(tournament.id)

    assert _status(tournament) == S.DRAFT
    assert _open_rows(tournament) == {K.OPEN_REGISTRATION: opens}
    assert queued == [(opens, service.run_due, (tournament.id,))]


def test_queue_time_is_rounded_up(admin_app, queued):
    opens = _soon()

    _create(_details(opens=opens + timedelta(microseconds=5)))

    assert [job[0] for job in queued] == [opens + timedelta(seconds=1)]


def test_overdue_action_survives_an_unrelated_save(admin_app, queued, clock):
    opens = _soon(seconds=2)
    tournament = _create(_details(opens=opens))
    rows = _rows(tournament)
    time.sleep((opens - datetime.now(UTC)).total_seconds() + 0.2)
    del queued[:]

    _save(tournament, description='unrelated')

    assert _rows(tournament) == rows
    (job,) = queued
    assert job[0] >= opens + service.RETRY_DELAY

    service.run_due(tournament.id)

    assert _status(tournament) == S.REGISTRATION_OPEN


def test_unknown_tournament_is_ignored(admin_app, queued):
    service.run_due(uuid4())

    assert queued == []


def test_queue_failure_does_not_fail_the_save(admin_app, monkeypatch):
    def _fail(*args):
        raise ConnectionError('no queue')

    monkeypatch.setattr(service.jobqueue, 'enqueue_at', _fail)

    tournament = _create(_details(opens=_soon()))

    assert len(_rows(tournament)) == 1


@pytest.mark.parametrize('same_moment', [False, True])
def test_opening_and_closing_both_overdue_end_closed(
    admin_app, queued, clock, same_moment
):
    opens = _soon(hours=1)
    closes = opens if same_moment else _soon(hours=2)
    tournament = _create(_details(opens=opens, closes=closes))
    clock(_soon(hours=5))

    service.run_due(tournament.id)

    assert _status(tournament) == S.REGISTRATION_CLOSED
    assert _outcomes(tournament) == [
        (K.OPEN_REGISTRATION, 'done'),
        (K.CLOSE_REGISTRATION, 'done'),
    ]


def test_late_opening_after_the_closing_time_stays_shut(
    admin_app, queued, clock, monkeypatch
):
    opens, closes = _soon(hours=1), _soon(hours=2)
    tournament = _create(_details(opens=opens, closes=closes))
    clock(closes + timedelta(hours=1))
    change_status = tournament_service.change_status

    def _fail(*args, **kwargs):
        raise RuntimeError('database gone')

    monkeypatch.setattr(tournament_service, 'change_status', _fail)
    service.run_due(tournament.id)
    monkeypatch.setattr(tournament_service, 'change_status', change_status)

    # The closing ran meanwhile and found a draft.
    assert _outcomes(tournament) == [
        (K.OPEN_REGISTRATION, None),
        (K.CLOSE_REGISTRATION, 'skipped_status'),
    ]

    service.run_due(tournament.id)

    assert _status(tournament) == S.DRAFT
    assert _outcomes(tournament)[0] == (K.OPEN_REGISTRATION, 'skipped_late')


def test_failed_action_stays_open_and_blocks_nothing(
    admin_app, queued, clock, monkeypatch
):
    due = _soon()
    tournament = _create(
        _details(
            closes=due,
            checkin_mode=CheckinMode.EVERYONE,
            checkin_closes_at=_naive(due),
        ),
        status=S.REGISTRATION_OPEN,
    )
    del queued[:]
    clock(due)

    def _fail(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr(tournament_service, 'change_status', _fail)

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [
        (K.CLOSE_REGISTRATION, None),
        (K.CLOSE_CHECKIN, 'orga_decides'),
    ]
    assert queued == [
        (due + service.RETRY_DELAY, service.run_due, (tournament.id,))
    ]


def test_crash_after_the_change_is_harmless(
    admin_app, queued, clock, monkeypatch
):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens)
    close = service._close

    def _crash(*args):
        raise RuntimeError('worker died')

    monkeypatch.setattr(service, '_close', _crash)
    service.run_due(tournament.id)
    monkeypatch.setattr(service, '_close', close)
    assert _status(tournament) == S.REGISTRATION_OPEN
    assert _outcomes(tournament) == [(K.OPEN_REGISTRATION, None)]

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [(K.OPEN_REGISTRATION, 'done')]
    assert len(_audit(tournament, 'tournament-status-changed')) == 1


def test_time_changed_during_the_action_keeps_the_new_row_open(
    admin_app, queued, clock, monkeypatch
):
    opens, later = _soon(hours=1), _soon(hours=3)
    tournament = _create(_details(opens=opens))
    clock(opens)
    change_status = tournament_service.change_status

    def _change_then_save(*args, **kwargs):
        result = change_status(*args, **kwargs)
        _save(tournament, details=_details(opens=later))
        return result

    monkeypatch.setattr(tournament_service, 'change_status', _change_then_save)

    service.run_due(tournament.id)

    assert _open_rows(tournament) == {K.OPEN_REGISTRATION: later}


@pytest.mark.parametrize(
    ('status', 'kind'),
    [
        (S.CANCELLED, K.OPEN_REGISTRATION),
        (S.DRAFT, K.CLOSE_REGISTRATION),
    ],
)
def test_action_in_the_wrong_status_is_skipped(
    admin_app, queued, clock, status, kind
):
    due = _soon()
    field = 'opens' if kind == K.OPEN_REGISTRATION else 'closes'
    tournament = _create(_details(**{field: due}))
    if status != S.DRAFT:
        _set_status(tournament, status)
    clock(due)

    service.run_due(tournament.id)

    assert _status(tournament) == status
    assert _outcomes(tournament) == [(kind, 'skipped_status')]


def test_closed_again_by_hand_counts_as_done(admin_app, queued, clock):
    closes = _soon()
    tournament = _create(_details(closes=closes), status=S.REGISTRATION_OPEN)
    _set_status(tournament, S.REGISTRATION_CLOSED)
    clock(closes)

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [(K.CLOSE_REGISTRATION, 'done')]


def test_open_refused_by_coins_is_recorded(
    admin_app, queued, clock, monkeypatch
):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens)
    monkeypatch.setattr(
        tournament_service,
        'change_status',
        lambda *args, **kwargs: Err('Overbooked.'),
    )

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [(K.OPEN_REGISTRATION, 'refused')]
    assert _status(tournament) == S.DRAFT


@pytest.mark.parametrize(
    ('rule', 'status', 'outcome'),
    [
        (NoShowRule.ORGA_DECIDES, S.REGISTRATION_OPEN, 'orga_decides'),
        (None, S.REGISTRATION_OPEN, 'orga_decides'),
        (NoShowRule.REMOVE, S.DRAFT, 'skipped_status'),
        (NoShowRule.REMOVE, S.REGISTRATION_OPEN, 'done'),
    ],
)
def test_close_checkin(
    admin_app, queued, clock, make_player, rule, status, outcome
):
    closes = _soon()
    tournament = _create(
        _details(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_closes_at=_naive(closes),
            no_show_rule=rule,
        ),
        status=status,
    )
    if status == S.REGISTRATION_OPEN:
        result = tournament_participant_service.join_tournament(
            tournament.id, make_player().id
        )
        assert result.is_ok(), result.unwrap_err()
    clock(closes)

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, outcome)]
    remaining = tournament_repository.get_participants_for_tournament(
        tournament.id
    )
    assert len(remaining) == (1 if outcome == 'orga_decides' else 0)


def test_close_checkin_keeps_players_once_matches_exist(
    admin_app, queued, clock, monkeypatch
):
    closes = _soon()
    tournament = _create(
        _details(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_closes_at=_naive(closes),
            no_show_rule=NoShowRule.REMOVE,
        ),
        status=S.REGISTRATION_OPEN,
    )
    clock(closes)
    monkeypatch.setattr(
        tournament_repository,
        'get_matches_for_tournament',
        lambda tournament_id: [object()],
    )
    removed = []
    monkeypatch.setattr(
        service.tournament_checkin_service,
        'remove_no_shows',
        lambda *args: removed.append(args),
    )

    service.run_due(tournament.id)

    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, 'skipped_matches')]
    assert removed == []


def test_import_and_request_plan_actions(
    admin_app, queued, make_user, make_admin
):
    opens = _soon()
    orga = make_admin({'lan_tournament.create'})
    source = _create(
        _details(opens=opens),
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    document = tournament_config_service.export_tournament_config(
        _get(source), orga.id
    )
    check = tournament_config_service.check_import(document)
    assert check.is_ok(), check.unwrap_err()

    imported = tournament_config_service.import_tournament_config(
        PARTY_ID, check.unwrap(), orga.id
    )

    assert imported.is_ok(), imported.unwrap_err()
    # The import cuts seconds.
    assert _open_rows(imported.unwrap()[0]) == {
        K.OPEN_REGISTRATION: opens.replace(second=0)
    }

    request = tournament_request_service.submit_request(
        PARTY_ID,
        make_user().id,
        party_capacity=None,
        name=f'Request {uuid4().hex[:8]}',
        game='Quake',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        team_size=1,
        participant_limit=8,
        preferred_start_time=_naive(_soon(days=2)),
        preferred_end_time=_naive(_soon(days=2, hours=2)),
        description='A cup.',
    )
    assert request.is_ok(), request.unwrap_err()
    request_id = request.unwrap()[0].id
    accepted = tournament_request_service.accept_request(request_id, orga.id)
    assert accepted.is_ok(), accepted.unwrap_err()

    created = _create(
        _details(opens=opens),
        created_from_request_id=request_id,
        initiator_id=orga.id,
    )

    assert _open_rows(created) == {K.OPEN_REGISTRATION: opens}


def _run_together(app, *calls):
    """Run each call in its own thread and database session."""
    barrier = Barrier(len(calls))
    errors = []

    def run(call):
        with app.app_context():
            try:
                barrier.wait(timeout=10)
                call()
            except Exception as error:
                errors.append(error)
            finally:
                db.session.remove()

    # Release what the test thread holds before the others start.
    db.session.commit()
    threads = [Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert errors == []


def test_parallel_runs_act_once(admin_app, queued, clock, monkeypatch):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens)
    change_status = tournament_service.change_status
    calls = []

    def _slow(*args, **kwargs):
        calls.append(args)
        result = change_status(*args, **kwargs)
        time.sleep(0.5)
        return result

    monkeypatch.setattr(tournament_service, 'change_status', _slow)

    _run_together(
        admin_app,
        lambda: service.run_due(tournament.id),
        lambda: service.run_due(tournament.id),
    )

    assert len(calls) == 1
    assert len(_audit(tournament, 'scheduled-action-run')) == 1


def test_parallel_runs_remove_no_shows_once(
    admin_app, queued, clock, monkeypatch
):
    closes = _soon()
    tournament = _create(
        _details(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_closes_at=_naive(closes),
            no_show_rule=NoShowRule.REMOVE,
        ),
        status=S.REGISTRATION_OPEN,
    )
    clock(closes)
    calls = []

    def _remove(*args):
        calls.append(args)
        # The real removal commits per player, which frees the row locks.
        tournament_repository.commit_session()
        time.sleep(0.5)

    monkeypatch.setattr(
        service.tournament_checkin_service, 'remove_no_shows', _remove
    )

    _run_together(
        admin_app,
        lambda: service.run_due(tournament.id),
        lambda: service.run_due(tournament.id),
    )

    assert len(calls) == 1
    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, 'done')]


def test_run_waits_for_the_tournament_lock(admin_app, queued, clock):
    # An action that changes nothing else, so only its own lock waits.
    due = _soon()
    tournament = _create(
        _details(
            checkin_mode=CheckinMode.EVERYONE, checkin_closes_at=_naive(due)
        )
    )
    clock(due)

    def run():
        with admin_app.app_context():
            try:
                service.run_due(tournament.id)
            finally:
                db.session.remove()

    db.session.commit()
    thread = Thread(target=run)
    with db.engine.connect() as connection:
        connection.execute(
            text('SELECT id FROM lan_tournaments WHERE id = :id FOR UPDATE'),
            {'id': str(tournament.id)},
        )
        thread.start()
        thread.join(timeout=1)
        waited = thread.is_alive()
        connection.rollback()
    thread.join(timeout=60)

    assert waited
    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, 'orga_decides')]


def _closing_check_in(make_player, closes):
    """Return a tournament with three no-shows at `closes`."""
    tournament = _create(
        _details(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_closes_at=_naive(closes),
            no_show_rule=NoShowRule.REMOVE,
        ),
        status=S.REGISTRATION_OPEN,
    )
    for _ in range(3):
        joined = tournament_participant_service.join_tournament(
            tournament.id, make_player().id
        )
        assert joined.is_ok(), joined.unwrap_err()
    return tournament


def _left(tournament):
    db.session.expire_all()
    return len(
        tournament_repository.get_participants_for_tournament(tournament.id)
    )


def test_extension_during_the_removal_keeps_the_rest(
    admin_app, queued, clock, monkeypatch, make_player
):
    closes = _soon()
    later = closes + timedelta(hours=1)
    tournament = _closing_check_in(make_player, closes)
    real = tournament_participant_service.admin_remove_participant
    calls = []

    def _extend_after_first(*args, **kwargs):
        result = real(*args, **kwargs)
        calls.append(args)
        if len(calls) == 1:
            _save(
                tournament,
                details=_details(
                    checkin_mode=CheckinMode.EVERYONE,
                    checkin_closes_at=_naive(later),
                    no_show_rule=NoShowRule.REMOVE,
                ),
            )
        return result

    monkeypatch.setattr(
        tournament_participant_service,
        'admin_remove_participant',
        _extend_after_first,
    )
    clock(closes)

    service.run_due(tournament.id)

    assert len(calls) == 1
    assert _left(tournament) == 2
    assert _open_rows(tournament) == {K.CLOSE_CHECKIN: later}
    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, None)]


def test_failed_removal_is_recorded_as_partly_failed(
    admin_app, queued, clock, monkeypatch, make_player
):
    closes = _soon()
    tournament = _closing_check_in(make_player, closes)
    monkeypatch.setattr(
        tournament_participant_service,
        'admin_remove_participant',
        lambda *args, **kwargs: Err('boom'),
    )
    clock(closes)

    service.run_due(tournament.id)

    assert _left(tournament) == 3
    assert _outcomes(tournament) == [(K.CLOSE_CHECKIN, 'partly_failed')]
    entry = _audit(tournament, 'scheduled-action-run')[0]
    assert entry.data['outcome'] == 'partly_failed'


class _Redis:
    """The part of Redis that the repair uses."""

    def __init__(self):
        self.data = {}

    def set(self, key, value, *, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True


@pytest.fixture
def redis(monkeypatch):
    """Redis with intact data; `data.clear()` empties it."""
    client = _Redis()
    client.data[service.QUEUED_FLAG_KEY] = '1'
    monkeypatch.setattr(
        service,
        'get_current_byceps_app',
        lambda: SimpleNamespace(redis_client=client),
    )
    return client


@pytest.fixture
def repairs(monkeypatch):
    """Record the immediate jobs."""
    jobs = []
    monkeypatch.setattr(
        service.jobqueue,
        'enqueue',
        lambda func, *args: jobs.append((func, args)),
    )
    return jobs


def _jobs_of(tournament, jobs):
    return [job for job in jobs if job[-1] == (tournament.id,)]


def test_repair_queues_future_actions_after_redis_was_emptied(
    admin_app, queued, repairs, redis
):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    queued.clear()

    service.repair_queue()
    assert _jobs_of(tournament, queued) == []

    redis.data.clear()
    service.repair_queue()
    service.repair_queue()

    assert _jobs_of(tournament, queued) == [
        (opens, service.run_due, (tournament.id,))
    ]


def test_repair_queues_an_overdue_action_once_a_minute(
    admin_app, queued, repairs, redis, clock
):
    opens = _soon()
    tournament = _create(_details(opens=opens))

    # The job may still be about to run.
    clock(opens + timedelta(minutes=1))
    service.repair_queue()
    assert _jobs_of(tournament, repairs) == []

    clock(opens + timedelta(minutes=3))
    del redis.data[service.OVERDUE_CHECK_KEY]
    service.repair_queue()
    service.repair_queue()

    assert _jobs_of(tournament, repairs) == [
        (service.run_overdue, (tournament.id,))
    ]


def test_run_overdue_runs_and_queues_the_next_action(admin_app, queued, clock):
    opens = _soon()
    closes = opens + timedelta(hours=1)
    tournament = _create(_details(opens=opens, closes=closes))
    clock(opens + timedelta(minutes=3))
    queued.clear()

    service.run_overdue(tournament.id)
    service.run_overdue(tournament.id)

    assert _get(tournament).tournament_status == S.REGISTRATION_OPEN
    assert queued == [(closes, service.run_due, (tournament.id,))]


def test_run_overdue_does_not_queue_a_failing_action(
    admin_app, queued, clock, monkeypatch
):
    opens = _soon()
    tournament = _create(_details(opens=opens))
    clock(opens + timedelta(minutes=3))
    queued.clear()

    def _fail(*args):
        raise RuntimeError('boom')

    monkeypatch.setattr(service, '_run_action', _fail)

    service.run_overdue(tournament.id)

    assert queued == []
    assert _open_rows(tournament) == {K.OPEN_REGISTRATION: opens}


def test_repair_never_raises(admin_app, monkeypatch):
    def _fail():
        raise ConnectionError('no Redis')

    monkeypatch.setattr(service, 'get_current_byceps_app', _fail)

    service.repair_queue()


@pytest.mark.parametrize('module', ['admin', 'site'])
def test_page_views_trigger_the_repair(module):
    views = import_module(
        f'byceps.services.lan_tournament.blueprints.{module}.views'
    )

    hooks = views.blueprint.before_request_funcs[None]

    assert views.repair_schedule_queue in hooks
