"""
tests.integration.services.lan_tournament.test_tmt2_signals_and_live
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from random import Random
from uuid import UUID

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tmt2_simulator,
    tournament_live_service,
    tournament_match_service,
    tournament_readiness_service,
    tournament_repository,
    tournament_service,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import DbTmt2Session
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)


pytestmark = pytest.mark.usefixtures('admin_app')

A, B = shared.A, shared.B
_audit = shared._audit
_finish_veto = shared._finish_veto
_force = shared._force
_queue = shared._queue
_ready = shared._ready
_session = shared._session
_set_status = shared._set_status
_start = shared._start
make_match = shared.make_match


@pytest.fixture(scope='module', autouse=True)
def connected(admin_app):
    notification_handlers.enable_match_notifications()


@pytest.fixture
def party(make_party, brand):
    token = generate_uuid7().hex[-12:]
    return make_party(brand, PartyID(f'tmt2-sig-{token}'), f'TMT2 {token}')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Sig{i}') for i in range(6)]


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
    settings_service.save_sim_flow(
        party.id, server_count=8, auto=False, initiator_id=users[5].id
    ).unwrap()
    return settings_service.get_settings(party.id)


class FakeQueue:
    def __init__(self):
        self.now = []
        self.later = []
        self.run_inline = False

    def enqueue(self, func, *args):
        self.now.append((func.__name__, args))
        if self.run_inline:
            func(*args)

    def enqueue_at(self, at, func, *args):
        self.later.append((func.__name__, args, at))


@pytest.fixture(autouse=True)
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(reconciler, 'jobqueue', fake)
    return fake


@pytest.fixture(autouse=True)
def mails(monkeypatch):
    monkeypatch.setattr(reconciler, '_send_mail', lambda *args: None)
    monkeypatch.setattr(service, '_send_mail', lambda *args: None)


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


# -- helpers --


def _reconcile(session):
    reconciler.reconcile(session.id)
    db.session.rollback()
    return repository.find_session(session.id)


def _reload(session):
    db.session.rollback()
    return repository.find_session(session.id)


def _assigned(setup):
    session = _reconcile(_queue(setup))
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


def _finished(party, setup):
    """Return a session that has seen the end, but not entered the result."""
    session = _assigned(setup)
    _play(party, session, 'JOIN')
    session = _reconcile(session)
    _play(party, session, 'MAP_A')
    reconciler._poll(session)
    session = _reload(session)
    assert session.state == Tmt2State.FINISHED, session
    return session


def _running(party):
    matches = tmt2_simulator.get_matches(party.id)
    db.session.rollback()
    return {str(m.id) for m in matches if not m.is_stopped}


def _match(setup):
    return tournament_repository.find_match_fresh(setup.match_id)


def _types(setup):
    return [event_type for event_type, _, _ in _audit(setup)]


def _scores(setup, a, b):
    pairing = tournament_repository.get_match_pairing(setup.match_id)
    return {pairing.side_a.id: a, pairing.side_b.id: b}


def _claim_and_dispatch(setup, side):
    match = _match(setup)
    change = tournament_readiness_service.claim_ready_flush(
        match.id,
        side,
        setup.captain[side].id,
        expected_pairing_generation=match.pairing_generation,
        expected_readiness_revision=match.readiness_revision,
    ).unwrap()
    db.session.commit()
    tournament_readiness_service.dispatch_readiness_effects(change)
    return change


def _revoke(setup, side, user):
    match = _match(setup)
    result = tournament_readiness_service.revoke_ready_flush(
        match.id,
        side,
        user.id,
        expected_pairing_generation=match.pairing_generation,
        expected_readiness_revision=match.readiness_revision,
    )
    if result.is_err():
        db.session.rollback()
        return result
    db.session.commit()
    tournament_readiness_service.dispatch_readiness_effects(result.unwrap())
    return result


# -- readiness --


def test_both_ready_starts_a_session(make_match):
    setup = make_match(ready=())

    _claim_and_dispatch(setup, A)
    assert _session(setup) is None

    change = _claim_and_dispatch(setup, B)
    session = _session(setup)
    assert session.state == Tmt2State.VETO

    tournament_readiness_service.dispatch_readiness_effects(change)
    assert _session(setup).id == session.id
    assert _types(setup).count('tmt2-started') == 1


def test_no_session_without_the_connector(make_match):
    setup = make_match(ready=(), tmt2_enabled=False)

    _claim_and_dispatch(setup, A)
    _claim_and_dispatch(setup, B)

    assert _session(setup) is None
    assert _types(setup) == []


def test_revoke_closes_the_veto(make_match):
    setup = make_match(ready=())
    _claim_and_dispatch(setup, A)
    _claim_and_dispatch(setup, B)
    session = _session(setup)

    assert _revoke(setup, A, setup.captain[A]).is_ok()

    assert _reload(session).closed_reason == 'revoked'


@pytest.mark.parametrize('state', [Tmt2State.LIVE, Tmt2State.FINISHED])
def test_live_match_refuses_player_revoke(make_match, state):
    setup = make_match()
    session = shared._assigned(setup, state)

    result = _revoke(setup, A, setup.captain[A])

    assert result.unwrap_err() == 'match_is_live'
    assert _match(setup).ready_at_a is not None
    assert _reload(session).revision == session.revision


def test_player_may_revoke_before_the_first_map(make_match):
    setup = make_match()
    _queue(setup)

    assert _revoke(setup, A, setup.captain[A]).is_ok()


def test_orga_may_still_revoke(make_match, users, monkeypatch):
    setup = make_match()
    session = shared._assigned(setup, Tmt2State.LIVE)
    orga = users[4]
    monkeypatch.setattr(
        tournament_readiness_service.authority.tournament_orga_service,
        'is_orga_for_tournament',
        lambda user_id, tournament_id: user_id == orga.id,
    )

    assert _revoke(setup, A, orga).is_ok()

    assert _match(setup).ready_at_a is None
    assert _reload(session).state == Tmt2State.LIVE


# -- live state --


def _states(setup):
    db.session.rollback()
    tournament = tournament_repository.find_tournament(setup.tournament_id)
    return (
        tournament_live_service.get_match_state(tournament, setup.match_id),
        tournament_live_service.get_tournament_state(tournament),
    )


def test_state_value_changes_with_the_revision(make_match):
    setup = make_match()
    without = _states(setup)

    _start(setup)
    opened = _states(setup)
    assert opened[0] != without[0]
    assert opened[1] != without[1]
    assert _states(setup) == opened

    _force(_session(setup), attempts=1)
    changed = _states(setup)
    assert changed[0] != opened[0]
    assert changed[1] != opened[1]


def test_state_value_follows_the_open_session(make_match):
    setup = make_match()
    _start(setup)
    old = _session(setup)
    service.on_match_gone(setup.match_id, 'unconfirmed')
    _start(setup)
    new = _session(setup)
    before = _states(setup)

    _force(_reload(old), attempts=1)
    assert _states(setup) == before

    _force(new, attempts=1)
    assert _states(setup) != before


def test_live_rows_hold_no_connect_data(make_match):
    setup = make_match()
    _force(
        _queue(setup),
        state=Tmt2State.ASSIGNED,
        tmt_match_id='remote-1',
        server_ip='192.0.2.7',
        server_port=27015,
        server_password='pw-secret-91',
    )
    live = tournament_live_service.tournament_live_repository

    for rows in (
        live.get_match_rows(setup.tournament_id, setup.match_id),
        live.get_tournament_rows(setup.tournament_id),
    ):
        assert 'pw-secret-91' not in repr(rows)
        assert '192.0.2.7' not in repr(rows)


# -- results --


def test_confirmed_by_hand_closes_the_session(make_match, users):
    setup = make_match()
    session = _assigned(setup)

    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id, users[4].id, _scores(setup, 13, 4)
    ).unwrap()

    after = _reload(session)
    assert after.closed_reason == 'confirmed'
    assert after.release_pending


@pytest.mark.parametrize('job_runs_first', [False, True])
def test_own_entry_is_closed_and_audited_once(
    party, make_match, queue, job_runs_first
):
    setup = make_match()
    session = _finished(party, setup)
    # Inline, the job of the signal handler runs before the entering job
    # goes on.
    queue.run_inline = job_runs_first
    queue.now.clear()

    after = _reconcile(session)
    queued = list(queue.now)
    queue.run_inline = False
    for _ in queued:
        after = _reconcile(session)

    # TMT2 kicks the players first.
    assert after.release_pending
    assert after.next_attempt_at > after.polled_at
    db.session.execute(
        update(DbTmt2Session)
        .filter_by(id=session.id)
        .values(next_attempt_at=None)
    )
    db.session.commit()
    for _ in range(2):
        after = _reconcile(session)

    assert after.state == Tmt2State.CLOSED
    assert after.closed_reason == 'result_entered'
    assert not after.release_pending
    types = _types(setup)
    assert types.count('tmt2-result-entered') == 1
    assert types.count('tmt2-server-released') == 1
    assert types.count('tmt2-session-closed') == 0


@pytest.mark.parametrize(
    ('score', 'closed_reason', 'problem'),
    [
        ((13, 0), 'confirmed', None),
        ((0, 13), None, Tmt2Problem.ALREADY_DECIDED),
    ],
)
def test_hand_entry_of_a_finished_match_is_compared(
    party, users, make_match, queue, score, closed_reason, problem
):
    setup = make_match()
    session = _finished(party, setup)
    a, b = session.maps[0].score_a, session.maps[0].score_b
    assert (a, b) == (13, 0)
    pairing = tournament_repository.get_match_pairing(setup.match_id)
    rows = {
        c.id: c.participant_id
        for c in tournament_repository.get_contestants_for_match(setup.match_id)
    }
    assert rows[session.contestant_a_id] == pairing.side_a.id
    queue.now.clear()

    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id, users[4].id, _scores(setup, *score)
    ).unwrap()

    assert ('reconcile', (session.id,)) in queue.now
    after = _reconcile(session)
    assert after.closed_reason == closed_reason
    assert after.problem == problem
    assert 'tmt2-result-entered' not in _types(setup)


def test_unconfirm_closes_and_the_old_result_stays_out(
    party, users, make_match
):
    setup = make_match()
    session = _assigned(setup)
    tournament_match_service.admin_set_and_confirm_match(
        setup.match_id, users[4].id, _scores(setup, 13, 4)
    ).unwrap()
    _force(_reload(session), state=Tmt2State.FINISHED, closed_reason=None)

    tournament_match_service.unconfirm_match(
        setup.match_id, users[4].id
    ).unwrap()

    after = _reconcile(session)
    assert after.state == Tmt2State.CLOSED
    assert after.closed_reason == 'unconfirmed'
    assert _match(setup).confirmed_by is None
    assert service.start_if_ready(setup.match_id).is_ok()


def test_deleted_match_signal_releases_the_server(make_match):
    setup = make_match()
    session = _assigned(setup)

    signals.match_deleted.send(None, event=_Event(match_id=setup.match_id))

    after = _reload(session)
    assert after.closed_reason == 'match_gone'
    assert after.release_pending


def test_bulk_deleted_match_releases_the_server(party, make_match):
    setup = make_match()
    session = _assigned(setup)
    assert session.tmt_match_id in _running(party)
    for delete in (
        tournament_repository.delete_contestants_for_tournament,
        tournament_repository.delete_matches_for_tournament,
    ):
        delete(setup.tournament_id, commit=False)
    db.session.commit()
    assert _reload(session).state == Tmt2State.ASSIGNED

    reconciler.tick(party.id)

    after = _reload(session)
    assert after.state == Tmt2State.CLOSED
    assert after.closed_reason == 'match_gone'
    assert not after.release_pending
    assert session.tmt_match_id not in _running(party)


# -- tournament --


def _change_status(setup, status):
    old = tournament_repository.find_tournament(
        setup.tournament_id
    ).tournament_status
    _set_status(setup, status)
    signals.tournament_status_changed.send(
        None,
        event=_Event(
            tournament_id=setup.tournament_id,
            old_status=old,
            new_status=status,
        ),
    )


def test_pause_keeps_a_game_that_started_since_the_last_poll(
    party, make_match, queue
):
    setup = make_match()
    session = _assigned(setup)
    _play(party, session, 'JOIN')
    queue.now.clear()

    tournament_service.pause_tournament(setup.tournament_id).unwrap()

    assert _reload(session).state == Tmt2State.ASSIGNED
    assert ('reconcile', (session.id,)) in queue.now
    after = _reconcile(session)
    assert after.state == Tmt2State.LIVE
    assert session.tmt_match_id in _running(party)


def test_pause_ends_an_idle_server_after_a_poll(party, make_match):
    setup = make_match()
    session = _assigned(setup)

    _change_status(setup, TournamentStatus.PAUSED)
    assert _reload(session).state == Tmt2State.ASSIGNED
    after = _reconcile(session)

    assert after.closed_reason == 'paused'
    assert session.tmt_match_id not in _running(party)


def test_pause_with_an_unreachable_backend(party, users, make_match):
    setup = make_match()
    session = _assigned(setup)
    settings_service.save_sim_answer(
        party.id, SimAnswer.UNREACHABLE, initiator_id=users[5].id
    ).unwrap()

    _change_status(setup, TournamentStatus.PAUSED)
    assert _reload(session).state == Tmt2State.ASSIGNED

    # Without an answer a game may run, so the job keeps the session.
    after = _reconcile(session)
    assert after.state == Tmt2State.ASSIGNED
    assert not after.release_pending

    settings_service.save_sim_answer(
        party.id, SimAnswer.NORMAL, initiator_id=users[5].id
    ).unwrap()
    after = _reconcile(session)
    assert after.closed_reason == 'paused'
    assert session.tmt_match_id not in _running(party)


def test_pause_closes_the_queue_at_once(make_match):
    setup = make_match()
    session = _queue(setup)

    _change_status(setup, TournamentStatus.PAUSED)

    assert _reload(session).closed_reason == 'paused'


def test_stop_without_deferral_closes_an_assigned_session(make_match):
    setup = make_match()
    session = _assigned(setup)
    _set_status(setup, TournamentStatus.PAUSED)

    service.on_tournament_stopped(setup.tournament_id, TournamentStatus.PAUSED)

    assert _reload(session).closed_reason == 'paused'


def test_cancel_closes_an_assigned_session(make_match):
    setup = make_match()
    session = _assigned(setup)

    _change_status(setup, TournamentStatus.CANCELLED)

    after = _reload(session)
    assert after.closed_reason == 'stopped'
    assert after.release_pending


def test_resume_restarts_the_tick(make_match, queue):
    setup = make_match()
    _set_status(setup, TournamentStatus.PAUSED)
    queue.later.clear()

    _change_status(setup, TournamentStatus.ONGOING)

    assert [name for name, _, _ in queue.later] == ['tick']


def test_deleted_tournament_closes_the_session(make_match):
    setup = make_match()
    session = _assigned(setup)
    _set_status(setup, TournamentStatus.CANCELLED)

    tournament_service.delete_tournament(setup.tournament_id)

    after = _reload(session)
    assert after.closed_reason == 'stopped'
    assert after.release_pending


@pytest.mark.parametrize(
    'signal',
    [
        signals.match_both_ready,
        signals.match_confirmed,
        signals.match_ready_revoked,
    ],
)
def test_handlers_never_raise(make_match, monkeypatch, signal):
    setup = make_match()
    _start(setup)

    def fail(*args):
        raise RuntimeError('boom')

    monkeypatch.setattr(repository, 'find_open_session_for_match', fail)

    signal.send(None, event=_Event(match_id=setup.match_id, side=A))


class _Event:
    def __init__(self, **values):
        self.__dict__.update(values)
