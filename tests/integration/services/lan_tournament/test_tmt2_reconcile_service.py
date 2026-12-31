"""
tests.integration.services.lan_tournament.test_tmt2_reconcile_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, UTC
from random import Random
from threading import Barrier, local
from uuid import UUID

from flask import current_app
import httpx
import pytest
from sqlalchemy import event, select, update
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    tmt2_simulator,
    tournament_dispute_service,
    tournament_match_service,
    tournament_repository,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import (
    DbTmt2Event,
    DbTmt2PartySettings,
    DbTmt2Session,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tmt2_client import Tmt2Error
from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)


pytestmark = pytest.mark.usefixtures('admin_app')

Backend = tmt2_simulator.SimulatorBackend

A, B = shared.A, shared.B
_audit = shared._audit
_finish_veto = shared._finish_veto
_queue = shared._queue
_ready = shared._ready
_session = shared._session
_set_status = shared._set_status
_start = shared._start
make_match = shared.make_match


@pytest.fixture
def party(make_party, brand):
    token = generate_uuid7().hex[-12:]
    return make_party(brand, PartyID(f'tmt2-rec-{token}'), f'TMT2 {token}')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Rec{i}') for i in range(6)]


@pytest.fixture
def settings(party, users):
    settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.SIMULATOR,
        base_url=None,
        access_token=None,
        webhook_base_url=None,
        log_address=None,
        bot_user_id=users[5].id,
        expected_revision=None,
        initiator_id=users[5].id,
    ).unwrap()
    _flow(party, users, 8)
    return settings_service.get_settings(party.id)


def _flow(party, users, count):
    settings_service.save_sim_flow(
        party.id, server_count=count, auto=False, initiator_id=users[5].id
    ).unwrap()


def _answer(party, users, answer):
    settings_service.save_sim_answer(
        party.id, answer, initiator_id=users[5].id
    ).unwrap()


class FakeQueue:
    def __init__(self):
        self.now = []
        self.later = []

    def enqueue(self, func, *args):
        self.now.append((func.__name__, args))

    def enqueue_at(self, at, func, *args):
        self.later.append((func.__name__, args, at))


@pytest.fixture(autouse=True)
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(reconciler, 'jobqueue', fake)
    return fake


@pytest.fixture(autouse=True)
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        reconciler,
        '_send_mail',
        lambda name, session: sent.append((name, session.id)),
    )
    monkeypatch.setattr(service, '_call_later_module', lambda *a, **kw: None)
    return sent


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


# -- helpers --


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _run(session):
    reconciler.reconcile(session.id)
    db.session.rollback()
    return repository.find_session(session.id)


def _patch_row(session, **values):
    db.session.execute(
        update(DbTmt2Session).filter_by(id=session.id).values(**values)
    )
    db.session.commit()


def _assigned(setup):
    session = _run(_queue(setup))
    assert session.state == Tmt2State.ASSIGNED, session
    return session


def _play(party, session, *actions):
    for action in actions:
        tmt2_simulator.play(
            UUID(session.tmt_match_id),
            tmt2_simulator.SimAction[action],
            Random(1),  # noqa: S311
            party_id=party.id,
        ).unwrap()
    db.session.rollback()


def _sim_matches(party):
    matches = tmt2_simulator.get_matches(party.id)
    db.session.rollback()
    return matches


def _running(party):
    return [
        m
        for m in _sim_matches(party)
        if not m.is_stopped and m.state != 'FINISHED'
    ]


def _match(setup):
    return tournament_repository.find_match_fresh(setup.match_id)


def _scores(setup):
    rows = tournament_repository.get_contestants_for_match(setup.match_id)
    return {row.id: row.score for row in rows}


def _events(party, kind):
    rows = db.session.scalars(
        select(DbTmt2Event)
        .filter_by(party_id=party.id, kind=kind)
        .order_by(DbTmt2Event.occurred_at, DbTmt2Event.id)
    ).all()
    return [r.message for r in rows]


def _types(setup):
    return [event_type for event_type, _, _ in _audit(setup)]


# -- next_action --


def _facts(**changes):
    values = {
        'tournament_status': TournamentStatus.ONGOING,
        'pairing_current': True,
        'match_confirmed': False,
        'may_create': True,
        'alert_after': timedelta(minutes=10),
    } | changes
    return reconciler.Facts(**values)


def test_release_comes_first(make_match):
    session = _queue(make_match())
    Action = reconciler.Action

    for state in (Tmt2State.WAITING, Tmt2State.CLOSED):
        pending = replace(session, state=state, release_pending=True)
        for facts in (_facts(), _facts(tournament_status=None)):
            action = reconciler.next_action(pending, facts, _now())
            assert action == Action.RELEASE

    idle = replace(session, state=Tmt2State.CLOSED)
    assert reconciler.next_action(idle, _facts(), _now()) == Action.NOTHING


def test_pause_keeps_a_played_match(make_match):
    session = _queue(make_match())
    paused = _facts(tournament_status=TournamentStatus.PAUSED)
    Action = reconciler.Action

    assert reconciler.next_action(session, paused, _now()) == Action.STOP

    assigned = replace(session, state=Tmt2State.ASSIGNED)
    assert reconciler.next_action(assigned, paused, _now()) == Action.POLL

    live = replace(session, state=Tmt2State.LIVE, server_password='x')
    assert reconciler.next_action(live, paused, _now()) == Action.POLL

    finished = replace(session, state=Tmt2State.FINISHED)
    assert reconciler.next_action(finished, paused, _now()) == Action.NOTHING


def test_attempt_time_delays_the_create(make_match):
    session = _queue(make_match())
    later = replace(session, next_attempt_at=_now() + timedelta(seconds=30))

    action = reconciler.next_action(later, _facts(), _now())

    assert action == reconciler.Action.NOTHING


# -- veto and ready check --


def test_expired_step_is_drawn(make_match):
    setup = make_match()
    _start(setup)
    session = _session(setup)
    _patch_row(session, step_deadline=_now() - timedelta(seconds=1))

    session = _run(session)

    assert session.steps[0].drawn
    assert session.state == Tmt2State.VETO
    assert session.step_deadline > _now()


def test_missing_ready_check_alerts_once(make_match, mails):
    setup = make_match()
    _start(setup)
    _finish_veto(setup)
    session = _session(setup)
    assert _run(session).problem is None

    _patch_row(session, ready_check_since=_now() - timedelta(minutes=11))
    session = _run(session)
    _run(session)

    assert session.state == Tmt2State.READY_CHECK
    assert session.problem == Tmt2Problem.SIDE_NOT_READY
    assert mails == [('send_orga_needed', session.id)]
    assert _types(setup).count('tmt2-problem') == 1


# -- create --


def test_queued_session_gets_a_server(party, make_match, mails):
    setup = make_match()

    session = _assigned(setup)

    assert session.server_ip == '127.0.0.1'
    assert len(session.server_password) == 10
    assert session.tmt_match_id == str(_running(party)[0].id)
    assert mails == [('send_server_ready', session.id)]
    assert 'tmt2-server-assigned' in _types(setup)


def _payloads(monkeypatch):
    """Collect what is sent to create matches."""
    original = Backend.create_match
    sent = []

    def create(self, payload):
        sent.append(payload)
        return original(self, payload)

    monkeypatch.setattr(Backend, 'create_match', create)
    return sent


def _set_password(command):
    name, value = command.split(' ', 1)
    assert name == 'sv_password'
    return value.strip('"')


def test_every_match_gets_its_own_password(make_match, monkeypatch):
    payloads = _payloads(monkeypatch)

    sessions = [_assigned(make_match()) for _ in range(2)]

    opened = [_set_password(p['rconCommands']['init'][1]) for p in payloads]
    closed = [_set_password(p['rconCommands']['end'][0]) for p in payloads]
    assert opened == [s.server_password for s in sessions]
    assert len({*opened, *closed}) == 4


def test_password_of_the_server_wins_over_the_sent_one(make_match, monkeypatch):
    monkeypatch.setattr(
        Backend,
        'read_server_password',
        lambda *args: Ok('sv_password = from-server-cfg'),
    )

    assert _assigned(make_match()).server_password == 'from-server-cfg'


def test_poll_takes_over_a_changed_password(make_match, monkeypatch):
    session = _assigned(make_match())
    original = Backend.get_match
    reported = ['from-server-cfg']

    def get_match(self, tmt_match_id):
        found = original(self, tmt_match_id).unwrap()
        return Ok(replace(found, server_password=reported[0]))

    monkeypatch.setattr(Backend, 'get_match', get_match)

    session = _run(session)
    assert session.state == Tmt2State.ASSIGNED
    assert session.server_password == 'from-server-cfg'

    revision = session.revision
    for value in ('from-server-cfg', 'x"; quit', None):
        reported[0] = value
        session = _run(session)
        assert session.server_password == 'from-server-cfg'
        assert session.revision == revision


def test_create_without_an_answer_keeps_its_password(
    party, make_match, monkeypatch
):
    payloads = _payloads(monkeypatch)
    sending = Backend.create_match

    def lose_answer(self, payload):
        sending(self, payload)
        return Err(Tmt2Error.UNREACHABLE)

    session = _queue(make_match())
    with monkeypatch.context() as patch:
        patch.setattr(Backend, 'create_match', lose_answer)
        assert _run(session).state == Tmt2State.WAITING

    _patch_row(session, next_attempt_at=None)
    session = _run(session)

    assert session.state == Tmt2State.ASSIGNED
    assert len(payloads) == len(_sim_matches(party)) == 1
    assert session.server_password == _set_password(
        payloads[0]['rconCommands']['init'][1]
    )


def test_no_create_with_a_refused_token(make_match, monkeypatch):
    created = []
    monkeypatch.setattr(
        Backend, 'create_match', lambda *args: created.append(args)
    )
    # TMT2 takes a create without a valid token; only the reads refuse.
    monkeypatch.setattr(
        Backend,
        'list_game_servers',
        lambda self, **kwargs: Err(Tmt2Error.UNAUTHORIZED),
    )

    session = _run(_queue(make_match()))

    assert not created
    assert session.state == Tmt2State.WAITING
    assert session.attempts == 1
    assert session.last_error == Tmt2Error.UNAUTHORIZED.value
    assert session.next_attempt_at > _now()


def test_unreachable_heals(party, users, make_match, mails):
    session = _queue(make_match())
    _answer(party, users, SimAnswer.UNREACHABLE)

    delays = []
    for _ in range(5):
        _patch_row(session, next_attempt_at=None)
        before = _now()
        session = _run(session)
        delays.append(round((session.next_attempt_at - before).total_seconds()))

    assert delays == [5, 10, 20, 40, 60]
    assert session.state == Tmt2State.FAILED
    assert session.problem == Tmt2Problem.NO_SERVER
    assert mails == [('send_orga_needed', session.id)]

    _patch_row(session, next_attempt_at=None)
    assert _run(session).state == Tmt2State.FAILED
    assert len(mails) == 1

    _answer(party, users, SimAnswer.NORMAL)
    _patch_row(session, next_attempt_at=None)
    session = _run(session)

    assert session.state == Tmt2State.ASSIGNED
    assert session.problem is None
    assert session.attempts == 0


def test_no_free_server_keeps_waiting(party, users, make_match):
    session = _queue(make_match())
    _flow(party, users, 0)

    after = _run(session)

    assert after.state == Tmt2State.WAITING
    assert after.revision == session.revision
    assert after.attempts == 0


def test_unclear_create_is_adopted(party, make_match, monkeypatch):
    original = Backend.create_match

    def time_out(self, payload):
        original(self, payload)
        return Err(Tmt2Error.UNREACHABLE)

    monkeypatch.setattr(Backend, 'create_match', time_out)
    session = _run(_queue(make_match()))
    assert session.state == Tmt2State.WAITING
    assert session.attempts == 1

    monkeypatch.setattr(Backend, 'create_match', original)
    _patch_row(session, next_attempt_at=None)
    session = _run(session)

    assert session.state == Tmt2State.ASSIGNED
    assert [str(m.id) for m in _sim_matches(party)] == [session.tmt_match_id]


def test_queue_order(party, users, make_match):
    _flow(party, users, 1)
    first_setup = make_match()
    first = _queue(first_setup)
    second = _queue(make_match())

    assert _run(second).state == Tmt2State.WAITING
    assert not _running(party)

    assert _run(first).state == Tmt2State.ASSIGNED
    assert _run(second).state == Tmt2State.WAITING

    service.withdraw_ready(
        first_setup.match_id, A, first_setup.captain[A].id
    ).unwrap()
    _run(first)

    assert _run(second).state == Tmt2State.ASSIGNED


def test_release_wakes_the_queue(party, users, make_match, queue):
    _flow(party, users, 1)
    first_setup = make_match()
    first = _assigned(first_setup)
    second = _queue(make_match())
    service.withdraw_ready(
        first_setup.match_id, A, first_setup.captain[A].id
    ).unwrap()
    queue.now.clear()

    _run(first)

    assert ('reconcile', (second.id,)) in queue.now


def test_withdraw_after_assignment_gets_a_new_server(party, make_match):
    setup = make_match()
    first = _assigned(setup)
    service.withdraw_ready(setup.match_id, A, setup.captain[A].id).unwrap()
    assert _ready(setup, A).is_ok()

    session = _run(first)

    assert session.state == Tmt2State.ASSIGNED
    assert session.tmt_match_id != first.tmt_match_id
    assert not session.release_pending
    assert [str(m.id) for m in _running(party)] == [session.tmt_match_id]
    assert 'tmt2-server-released' in _types(setup)


def _during_create(monkeypatch, session, action, *, lost=False):
    """Run `action`, and its release, before the backend has the match."""
    original = Backend.create_match
    calls = []

    def create(self, payload):
        if not calls:
            calls.append(True)
            action()
            reconciler.reconcile(session.id)
        result = original(self, payload)
        return Err(Tmt2Error.UNREACHABLE) if lost else result

    monkeypatch.setattr(Backend, 'create_match', create)


@pytest.mark.parametrize('lost', [False, True])
def test_withdraw_during_create_releases_the_match(
    party, make_match, monkeypatch, lost
):
    setup = make_match()
    session = _queue(setup)
    _during_create(
        monkeypatch,
        session,
        lambda: service.withdraw_ready(
            setup.match_id, A, setup.captain[A].id
        ).unwrap(),
        lost=lost,
    )

    session = _run(session)

    assert session.state == Tmt2State.READY_CHECK
    assert not session.release_pending
    assert session.tmt_match_id is None
    assert len(_sim_matches(party)) == 1
    assert not _running(party)


def test_close_during_create_releases_the_match(party, make_match, monkeypatch):
    setup = make_match()
    session = _queue(setup)
    _during_create(
        monkeypatch,
        session,
        lambda: service.on_match_gone(setup.match_id, 'deleted'),
    )

    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert not session.release_pending
    assert len(_sim_matches(party)) == 1
    assert not _running(party)


def test_failed_release_is_tried_again(party, users, make_match):
    setup = make_match()
    session = _assigned(setup)
    service.withdraw_ready(setup.match_id, A, setup.captain[A].id).unwrap()
    _answer(party, users, SimAnswer.UNREACHABLE)

    session = _run(session)

    assert session.release_pending
    assert session.next_attempt_at > _now()

    _answer(party, users, SimAnswer.NORMAL)
    _patch_row(session, next_attempt_at=None)
    session = _run(session)

    assert not session.release_pending
    assert session.server_password is None
    assert not _running(party)


def test_deleted_match_releases_the_server(party, make_match):
    setup = make_match()
    session = _assigned(setup)
    db.session.query(DbTournamentMatchToContestant).filter_by(
        tournament_match_id=setup.match_id
    ).delete()
    db.session.execute(
        update(DbTournamentMatch)
        .filter_by(id=setup.match_id)
        .values(pairing_generation=DbTournamentMatch.pairing_generation + 1)
    )
    db.session.commit()

    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert session.closed_reason == 'match_gone'
    assert not _running(party)


def test_cancelled_tournament_releases_the_server(party, make_match):
    setup = make_match()
    session = _assigned(setup)
    _set_status(setup, TournamentStatus.CANCELLED)

    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert not _running(party)


def test_webhook_token_is_stored_as_hash(party, users, make_match, monkeypatch):
    settings = repository.find_settings(party.id)
    payloads = []
    original = Backend.create_match
    monkeypatch.setattr(
        Backend,
        'create_match',
        lambda self, payload: (
            payloads.append(payload) or original(self, payload)
        ),
    )
    repository.upsert_settings_flush(
        replace(settings, webhook_base_url='https://lan.example'),
        expected_revision=settings.revision,
    )
    db.session.commit()

    session = _assigned(make_match())

    token = payloads[0]['webhookHeaders']['X-LT-TMT2-Token']
    assert token not in (session.webhook_token_hash or '')
    assert reconciler.domain.token_matches(token, session.webhook_token_hash)


# -- poll --


def test_poll_follows_the_match(party, make_match):
    session = _assigned(make_match())
    assert _run(session).revision == session.revision

    _play(party, session, 'JOIN', 'ROUND_A')
    session = _run(session)
    assert session.state == Tmt2State.LIVE
    assert session.live_at is not None
    assert (session.maps[0].score_a, session.maps[0].score_b) == (1, 0)

    _play(party, session, 'CRASH')
    session = _run(session)
    assert session.state == Tmt2State.LIVE
    assert (session.maps[0].score_a, session.maps[0].state) == (0, 'NEXT')


def test_pause_polls_before_it_releases(party, make_match):
    started_setup = make_match()
    started = _assigned(started_setup)
    _play(party, started, 'JOIN')
    _set_status(started_setup, TournamentStatus.PAUSED)

    idle_setup = make_match()
    idle = _assigned(idle_setup)
    _set_status(idle_setup, TournamentStatus.PAUSED)

    assert _run(started).state == Tmt2State.LIVE
    idle = _run(idle)

    assert idle.state == Tmt2State.CLOSED
    assert [str(m.id) for m in _running(party)] == [started.tmt_match_id]


def test_pause_polls_every_assigned_match_first(party, make_match, monkeypatch):
    idle_setup = make_match()
    idle = _assigned(idle_setup)
    started_setup = make_match()
    started = _assigned(started_setup)
    _play(party, started, 'JOIN')
    for setup in (idle_setup, started_setup):
        _set_status(setup, TournamentStatus.PAUSED)
    # Both matches belong to one tournament, as far as the stop goes.
    db.session.execute(
        update(DbTournamentMatch)
        .filter_by(id=started_setup.match_id)
        .values(tournament_id=idle_setup.tournament_id)
    )
    _patch_row(started, tournament_id=idle_setup.tournament_id)
    queued = []
    monkeypatch.setattr(
        service, '_request_reconcile', lambda sid, **kw: queued.append(sid)
    )

    idle = _run(idle)

    assert idle.closed_reason == 'paused'
    assert idle.tmt_match_id is None
    assert repository.find_session(started.id).state == Tmt2State.ASSIGNED
    assert queued.count(started.id) == 1
    # Once for the change of its own session, not to poll itself again.
    assert queued.count(idle.id) == 1

    assert _run(started).state == Tmt2State.LIVE
    assert [str(m.id) for m in _running(party)] == [started.tmt_match_id]


def test_cancel_closes_every_assigned_match(party, make_match):
    first_setup = make_match()
    first = _assigned(first_setup)
    second = _assigned(make_match())
    db.session.execute(
        update(DbTournamentMatch)
        .filter_by(id=second.match_id)
        .values(tournament_id=first_setup.tournament_id)
    )
    _patch_row(second, tournament_id=first_setup.tournament_id)
    _set_status(first_setup, TournamentStatus.CANCELLED)

    _run(first)

    assert repository.find_session(second.id).state == Tmt2State.CLOSED


def test_stopped_match_needs_orga(party, make_match, mails):
    session = _assigned(make_match())
    _play(party, session, 'JOIN', 'STOP')

    session = _run(session)

    assert session.state == Tmt2State.NEEDS_ORGA
    assert session.problem == Tmt2Problem.STOPPED
    assert mails[-1] == ('send_orga_needed', session.id)


# -- result --


def _finished(party, setup, *actions):
    """Play a match to its end, which the session has not seen yet."""
    session = _assigned(setup)
    _play(party, session, 'JOIN')
    session = _run(session)
    assert session.state == Tmt2State.LIVE
    _play(party, session, *(actions or ('MAP_A',)))
    return session


def test_result_is_confirmed_by_the_bot_user(party, users, make_match, queue):
    setup = make_match()
    session = _finished(party, setup)

    session = _run(session)

    match = _match(setup)
    assert match.confirmed_by == users[5].id
    assert _scores(setup) == {
        session.contestant_a_id: 13,
        session.contestant_b_id: 0,
    }
    assert session.state == Tmt2State.CLOSED
    assert session.closed_reason == 'result_entered'

    entries = _audit(setup, '')
    entered = next(e for e in entries if e[0] == 'match-result-entered')
    assert entered[1] == users[5].id
    assert entered[2]['automatic'] is True
    assert entered[2]['simulated'] is True
    assert _types(setup).count('tmt2-result-entered') == 1
    lines = [
        e.message
        for e in repository.get_event_page(party.id)
        if e.kind == 'result' and e.session_id == session.id
    ]
    assert lines == ['13:0']


def test_server_is_released_after_the_players_are_kicked(party, make_match):
    session = _run(_finished(party, make_match()))
    due = session.polled_at + timedelta(seconds=120)

    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert session.release_pending
    assert session.next_attempt_at == due
    assert session.id not in {
        s.id for s in repository.get_due_sessions(_now(), party_id=party.id)
    }
    assert session.id in {
        s.id for s in repository.get_due_sessions(due, party_id=party.id)
    }

    _patch_row(session, next_attempt_at=_now())
    session = _run(session)

    assert not session.release_pending
    assert session.tmt_match_id is None
    assert session.server_password is None


def test_stopped_match_is_released_at_once(party, users, make_match):
    session = _assigned(make_match())
    _play(party, session, 'JOIN', 'STOP')
    session = _run(session)
    assert session.problem == Tmt2Problem.STOPPED

    service.dismiss(session.id, users[5].id).unwrap()
    session = _run(session)

    assert not session.release_pending
    assert session.tmt_match_id is None


def test_orga_result_of_a_finished_match_also_waits(party, make_match):
    setup = make_match()
    session = _finished(party, setup)
    _patch_row(session, state=Tmt2State.FINISHED.value, polled_at=_now())

    service.on_match_gone(setup.match_id, reconciler.CLOSED_CONFIRMED)
    session = repository.find_session(session.id)

    assert session.release_pending
    assert session.next_attempt_at == session.polled_at + timedelta(seconds=120)


def test_swapped_contestant_order(party, make_match):
    setup = make_match()
    queued = _queue(setup)
    _patch_row(
        queued,
        contestant_a_id=queued.contestant_b_id,
        contestant_b_id=queued.contestant_a_id,
    )
    session = _run(queued)
    _play(party, session, 'JOIN', 'MAP_A')

    _run(session)

    assert _scores(setup) == {
        queued.contestant_b_id: 13,
        queued.contestant_a_id: 0,
    }


def test_series_is_scored_by_maps(party, make_match):
    setup = make_match(best_of=3)
    session = _finished(party, setup, 'MAP_B', 'MAP_A', 'MAP_B')

    _run(session)

    assert _scores(setup) == {
        session.contestant_a_id: 1,
        session.contestant_b_id: 2,
    }


def test_unclear_result_needs_orga(party, make_match):
    setup = make_match(best_of=3)
    session = _assigned(setup)
    # 13:11, 3:13, 13:11 — the maps name A, the rounds name B.
    steps = ['ROUND_A', 'ROUND_B'] * 11 + ['ROUND_A'] * 2
    lost = ['ROUND_A'] * 3 + ['ROUND_B'] * 13
    _play(party, session, 'JOIN', *steps, *lost, *steps)
    tournament = tournament_repository.find_tournament(setup.tournament_id)
    db.session.execute(
        update(reconciler.tournament_repository.DbTournament)
        .filter_by(id=setup.tournament_id)
        .values(
            details=tournament_repository.details_to_json(
                replace(
                    tournament.details,
                    tmt2_series_score=reconciler.domain.SeriesScore.ROUNDS,
                )
            )
        )
    )
    db.session.commit()

    session = _run(session)

    assert session.state == Tmt2State.NEEDS_ORGA
    assert session.problem == Tmt2Problem.UNCLEAR_RESULT
    assert _match(setup).confirmed_by is None


def test_crash_after_confirm_closes_the_session(party, make_match, monkeypatch):
    setup = make_match()
    session = _finished(party, setup)

    def die(*args):
        raise RuntimeError('killed')

    with monkeypatch.context() as patch:
        patch.setattr(reconciler, '_close_entered', die)
        session = _run(session)

    assert session.state == Tmt2State.FINISHED
    assert _match(setup).confirmed_by is not None

    # The confirmed match ended the tournament.
    _set_status(setup, TournamentStatus.COMPLETED)
    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert session.closed_reason == 'result_entered'
    assert _types(setup).count('tmt2-result-entered') == 1


def test_signal_that_closes_first_still_audits(party, make_match, monkeypatch):
    setup = make_match()
    session = _finished(party, setup)
    original = tournament_match_service.admin_set_and_confirm_match

    def confirm_and_signal(*args, **kwargs):
        result = original(*args, **kwargs)
        service.on_match_gone(setup.match_id, 'confirmed')
        return result

    monkeypatch.setattr(
        tournament_match_service,
        'admin_set_and_confirm_match',
        confirm_and_signal,
    )

    session = _run(session)

    assert session.state == Tmt2State.CLOSED
    assert _types(setup).count('tmt2-result-entered') == 1


def test_second_job_that_closes_first_audits_once(
    party, make_match, monkeypatch
):
    setup = make_match()
    session = _finished(party, setup)
    original = tournament_match_service.admin_set_and_confirm_match

    def confirm_then_other_job(*args, **kwargs):
        result = original(*args, **kwargs)
        reconciler.reconcile(session.id)
        return result

    monkeypatch.setattr(
        tournament_match_service,
        'admin_set_and_confirm_match',
        confirm_then_other_job,
    )

    session = _run(session)

    assert session.closed_reason == 'result_entered'
    assert _types(setup).count('tmt2-result-entered') == 1


@pytest.mark.parametrize(
    ('manual', 'state', 'problem'),
    [
        ((13, 0), Tmt2State.CLOSED, None),
        ((0, 13), Tmt2State.NEEDS_ORGA, Tmt2Problem.ALREADY_DECIDED),
    ],
)
def test_manual_result_is_not_overwritten(
    party, users, make_match, manual, state, problem
):
    setup = make_match()
    session = _finished(party, setup)
    # TMT2 has finished, but the result has not been entered yet.
    _set_status(setup, TournamentStatus.PAUSED)
    assert _run(session).state == Tmt2State.FINISHED
    _set_status(setup, TournamentStatus.ONGOING)
    rows = {
        r.id: r.participant_id
        for r in tournament_repository.get_contestants_for_match(setup.match_id)
    }
    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id,
        users[4].id,
        {
            rows[session.contestant_a_id]: manual[0],
            rows[session.contestant_b_id]: manual[1],
        },
    ).unwrap()

    session = _run(session)

    assert (session.state, session.problem) == (state, problem)
    assert _match(setup).confirmed_by == users[4].id
    assert _scores(setup)[session.contestant_a_id] == manual[0]
    assert 'tmt2-result-entered' not in _types(setup)


def test_disputed_lock_needs_orga(party, make_match, monkeypatch):
    setup = make_match()
    session = _finished(party, setup)
    monkeypatch.setattr(
        tournament_dispute_service,
        'get_locks_for_tournament',
        lambda tournament_id: {setup.match_id: setup.match_id},
    )

    session = _run(session)

    assert session.problem == Tmt2Problem.LOCKED
    assert _match(setup).confirmed_by is None


def test_refused_result_needs_orga(party, make_match, monkeypatch):
    setup = make_match()
    session = _finished(party, setup)
    monkeypatch.setattr(
        tournament_match_service,
        'admin_set_and_confirm_match',
        lambda *args, **kwargs: Err('no'),
    )

    session = _run(session)

    assert session.problem == Tmt2Problem.REFUSED


def test_result_waits_while_paused(party, make_match):
    setup = make_match()
    session = _finished(party, setup)
    _set_status(setup, TournamentStatus.PAUSED)

    session = _run(session)

    assert session.state == Tmt2State.FINISHED
    assert _match(setup).confirmed_by is None

    _set_status(setup, TournamentStatus.ONGOING)
    session = _run(session)

    assert session.closed_reason == 'result_entered'
    assert _match(setup).confirmed_by is not None


# -- parallel jobs --


def _twice_at_once(monkeypatch, session):
    """Run two jobs so that both plan before either acts."""
    app = current_app._get_current_object()
    barrier = Barrier(2, timeout=10)
    seen = local()
    original = reconciler._gather_facts

    def gather(*args):
        facts = original(*args)
        if not getattr(seen, 'met', False):
            seen.met = True
            barrier.wait()
        return facts

    def run(_):
        with app.app_context():
            reconciler.reconcile(session.id)

    monkeypatch.setattr(reconciler, '_gather_facts', gather)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, range(2)))
    db.session.rollback()
    return repository.find_session(session.id)


def test_two_jobs_create_one_match(party, make_match, mails, monkeypatch):
    session = _queue(make_match())

    session = _twice_at_once(monkeypatch, session)

    assert session.state == Tmt2State.ASSIGNED
    assert [str(m.id) for m in _sim_matches(party)] == [session.tmt_match_id]
    assert mails == [('send_server_ready', session.id)]


def test_two_jobs_enter_the_result_once(party, make_match, monkeypatch):
    setup = make_match()
    session = _finished(party, setup)
    _set_status(setup, TournamentStatus.PAUSED)
    session = _run(session)
    _set_status(setup, TournamentStatus.ONGOING)

    session = _twice_at_once(monkeypatch, session)

    assert session.closed_reason == 'result_entered'
    assert _types(setup).count('tmt2-result-entered') == 1
    entered = _audit(setup, 'match-result-entered')
    assert len(entered) == 1


# -- tick --


def _health(party):
    db.session.rollback()
    return repository.find_health(party.id)


def test_one_tick_chain_per_party(party, settings, queue):
    reconciler.ensure_tick(party.id)
    reconciler.ensure_tick(party.id)

    assert len(queue.later) == 1
    _, (_, due), _ = queue.later[0]

    reconciler.tick(party.id, due - timedelta(seconds=1))
    assert _health(party).tick_due_at == due
    assert len(queue.later) == 1

    # An overdue job is taken for lost.
    repository.merge_health_flush(
        party.id, tick_due_at=_now() - timedelta(seconds=61)
    )
    db.session.commit()
    reconciler.ensure_tick(party.id)
    assert len(queue.later) == 2


def test_tick_chain_ends_without_work(party, settings, queue):
    reconciler.tick(party.id)

    assert not queue.later
    assert _health(party).tick_at is not None


def test_tick_starts_and_advances(party, make_match, queue):
    setup = make_match()

    reconciler.tick(party.id)
    db.session.rollback()

    assert _session(setup).state == Tmt2State.VETO
    delay = _health(party).tick_due_at - _now()
    assert timedelta(seconds=3) < delay <= timedelta(seconds=5)

    _finish_veto(setup)
    assert _ready(setup, A).is_ok()
    assert _ready(setup, B).is_ok()
    queue.later.clear()
    repository.merge_health_flush(party.id, tick_due_at=None)
    db.session.commit()

    reconciler.tick(party.id)
    db.session.rollback()

    assert _session(setup).state == Tmt2State.ASSIGNED
    assert [job for job, _, _ in queue.later] == ['tick']


def test_tick_purges_old_events_hourly(party, settings):
    def add(age):
        repository.add_event_flush(
            Tmt2LogEntry(
                id=generate_uuid7(),
                party_id=party.id,
                session_id=None,
                match_id=None,
                occurred_at=_now() - age,
                kind='purge',
                is_error=False,
                message=str(age.days),
                duration_ms=None,
            )
        )
        db.session.commit()

    add(timedelta(days=15))
    add(timedelta(days=13))
    reconciler.tick(party.id)
    assert _events(party, 'purge') == ['13']

    add(timedelta(days=15))
    reconciler.tick(party.id)
    assert _events(party, 'purge') == ['15', '13']


def test_reconcile_never_raises(make_match, monkeypatch):
    session = _queue(make_match())

    def boom(*args):
        raise RuntimeError('secret')

    monkeypatch.setattr(reconciler, '_gather_facts', boom)

    reconciler.reconcile(session.id)


def test_pending_tick_costs_no_write(party, settings, queue):
    reconciler.ensure_tick(party.id)
    db.session.rollback()
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        for _ in range(20):
            reconciler.ensure_tick(party.id)
    finally:
        event.remove(Engine, 'before_cursor_execute', record)
    assert len(queue.later) == 1
    assert len(statements) == 20
    assert not [
        s for s in statements if not s.startswith('SELECT') or 'FOR UPDATE' in s
    ]


def test_release_waits_for_its_backend_mode(party, users, make_match, queue):
    setup = make_match()
    session = _assigned(setup)
    _set_status(setup, TournamentStatus.CANCELLED)
    service.on_tournament_stopped(
        setup.tournament_id, TournamentStatus.CANCELLED
    )
    db.session.execute(
        update(DbTmt2PartySettings)
        .filter_by(party_id=party.id)
        .values(
            mode=Tmt2Mode.TMT2.value,
            base_url='http://tmt2.invalid',
            access_token='x',
        )
    )
    db.session.commit()

    kept = _run(session)

    assert kept.release_pending
    assert kept.tmt_match_id == session.tmt_match_id
    assert kept.last_error is None
    assert kept.attempts == 0
    assert 'tmt2-server-released' not in _types(setup)
    queue.later.clear()
    repository.merge_health_flush(party.id, tick_due_at=None)
    db.session.commit()
    reconciler.tick(party.id)
    db.session.rollback()
    assert _health(party).tick_due_at - _now() > reconciler.TICK_FAST

    db.session.execute(
        update(DbTmt2PartySettings)
        .filter_by(party_id=party.id)
        .values(mode=Tmt2Mode.SIMULATOR.value)
    )
    db.session.commit()
    released = _run(session)

    assert not released.release_pending
    assert released.tmt_match_id is None
    running = [str(m.id) for m in _running(party)]
    assert session.tmt_match_id not in running
    assert _types(setup).count('tmt2-server-released') == 1


# -- the address of TMT2 while a closed session holds a server --


def _save_tmt2(party, users, base_url):
    existing = settings_service.get_settings(party.id)
    return settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.TMT2,
        base_url=base_url,
        access_token='token-1',  # noqa: S106
        webhook_base_url=None,
        log_address=None,
        bot_user_id=users[5].id,
        expected_revision=existing.revision,
        initiator_id=users[5].id,
    )


def _taken_over_from_tmt2(party, users, session):
    """Take the match over and let TMT2 be what holds its server."""
    assert service.take_over(session.id, users[5].id).is_ok()
    _save_tmt2(party, users, 'http://old.tmt2.invalid').unwrap()
    _patch_row(session, mode=Tmt2Mode.TMT2.value)


@pytest.mark.parametrize('status', [200, 404])
def test_address_is_locked_until_a_held_server_is_released(
    party, users, make_match, respx_mock, status
):
    session = _assigned(make_match())
    _taken_over_from_tmt2(party, users, session)

    refused = _save_tmt2(party, users, 'http://new.tmt2.invalid')

    assert refused.unwrap_err() == settings_service.URL_CHANGE_ERROR

    delete = respx_mock.delete(
        f'http://old.tmt2.invalid/api/matches/{session.tmt_match_id}'
    ).respond(status)
    _patch_row(session, pairing_generation=session.pairing_generation + 1)
    assert _run(session).tmt_match_id is None

    assert delete.called
    assert _save_tmt2(party, users, 'http://new.tmt2.invalid').is_ok()


def test_address_stays_locked_while_the_release_waits(
    party, users, make_match, respx_mock
):
    session = _assigned(make_match())
    _taken_over_from_tmt2(party, users, session)
    respx_mock.delete(
        f'http://old.tmt2.invalid/api/matches/{session.tmt_match_id}'
    ).respond(500)
    _patch_row(session, pairing_generation=session.pairing_generation + 1)

    assert _run(session).release_pending

    refused = _save_tmt2(party, users, 'http://new.tmt2.invalid')
    assert refused.unwrap_err() == settings_service.URL_CHANGE_ERROR


def test_taken_over_match_without_a_server_does_not_lock(
    party, users, make_match
):
    setup = make_match()
    _start(setup)
    session = _session(setup)
    _taken_over_from_tmt2(party, users, session)

    assert _save_tmt2(party, users, 'http://new.tmt2.invalid').is_ok()


@pytest.mark.parametrize(
    'status', [TournamentStatus.CANCELLED, TournamentStatus.COMPLETED]
)
def test_held_server_is_released_when_the_tournament_is_over(
    party, users, make_match, respx_mock, status
):
    setup = make_match()
    session = _assigned(setup)
    _taken_over_from_tmt2(party, users, session)
    delete = respx_mock.delete(
        f'http://old.tmt2.invalid/api/matches/{session.tmt_match_id}'
    ).respond(200)
    _set_status(setup, status)

    reconciler.tick(party.id)
    db.session.rollback()

    assert delete.called
    assert repository.find_session(session.id).tmt_match_id is None
    assert _save_tmt2(party, users, 'http://new.tmt2.invalid').is_ok()


def test_paused_tournament_keeps_a_held_server(party, users, make_match):
    setup = make_match()
    session = _assigned(setup)
    assert service.take_over(session.id, users[5].id).is_ok()
    _set_status(setup, TournamentStatus.PAUSED)

    reconciler.tick(party.id)
    db.session.rollback()

    assert repository.find_session(session.id).tmt_match_id is not None
    assert len(_running(party)) == 1


# -- the address of a TMT2 host that is gone --


def _move_to_tmt2(party, session):
    """Let the running session be one of a TMT2 host."""
    db.session.execute(
        update(DbTmt2PartySettings)
        .filter_by(party_id=party.id)
        .values(
            mode=Tmt2Mode.TMT2.value,
            base_url='http://old.tmt2.invalid',
            access_token='token-1',  # noqa: S106
        )
    )
    db.session.commit()
    _patch_row(session, mode=Tmt2Mode.TMT2.value)


def _abandoned_entries(party):
    rows = db.session.scalars(
        select(DbTournamentLogEntry).filter(
            DbTournamentLogEntry.event_type == 'tmt2-servers-abandoned',
            DbTournamentLogEntry.data['party_id'].astext == str(party.id),
        )
    ).all()
    db.session.rollback()
    return rows


def test_address_of_a_dead_host_can_be_changed_after_taking_over(
    party, users, make_match, respx_mock
):
    session = _assigned(make_match())
    _move_to_tmt2(party, session)
    old = f'http://old.tmt2.invalid/api/matches/{session.tmt_match_id}'
    respx_mock.get(old).mock(side_effect=httpx.ConnectTimeout('gone'))
    new = respx_mock.delete(url__startswith='http://new.tmt2.invalid')
    _run(session)

    refused = _save_tmt2(party, users, 'http://new.tmt2.invalid')
    assert refused.unwrap_err() == settings_service.URL_CHANGE_ERROR

    assert service.take_over(session.id, users[5].id).is_ok()
    assert _save_tmt2(party, users, 'http://new.tmt2.invalid').is_ok()

    stored = repository.find_session(session.id)
    assert (stored.tmt_match_id, stored.release_pending) == (None, False)
    assert (stored.server_password, stored.server_ip) == (None, None)
    assert stored.webhook_token_hash is None
    [entry] = _abandoned_entries(party)
    assert entry.data['match_ids'] == [str(session.match_id)]
    assert (entry.initiator_id, entry.tournament_id) == (users[5].id, None)

    reconciler.tick(party.id)
    db.session.rollback()
    assert not new.called


@pytest.mark.parametrize(
    'answers',
    [(200,), (401,), (500,), ('gone', 200)],
    ids=['ok', 'token-refused', 'server-error', 'back-again'],
)
def test_reachable_host_keeps_the_address_locked(
    party, users, make_match, respx_mock, answers
):
    session = _assigned(make_match())
    _move_to_tmt2(party, session)
    assert service.take_over(session.id, users[5].id).is_ok()
    respx_mock.get(url__startswith='http://old.tmt2.invalid').mock(
        side_effect=[
            httpx.ConnectError('gone')
            if answer == 'gone'
            else httpx.Response(answer, json=[])
            for answer in answers
        ]
    )
    for _ in answers:
        settings_service.test_connection(party.id)
    db.session.rollback()

    refused = _save_tmt2(party, users, 'http://new.tmt2.invalid')

    assert refused.unwrap_err() == settings_service.URL_CHANGE_ERROR
    assert repository.find_session(session.id).tmt_match_id is not None
    assert _abandoned_entries(party) == []
