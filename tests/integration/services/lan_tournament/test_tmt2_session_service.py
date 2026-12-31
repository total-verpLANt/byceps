"""
tests.integration.services.lan_tournament.test_tmt2_session_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from random import Random
from threading import Barrier
from types import SimpleNamespace

from flask import current_app
import pytest
from sqlalchemy import event, select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
    VetoKind,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_repository import details_to_json
from byceps.services.party.models import PartyID
from byceps.util.result import Ok
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

NOW = datetime(2026, 12, 30, 12, 0)
POOL = ('de_ancient', 'de_dust2', 'de_inferno', 'de_mirage', 'de_nuke')
A, B = MatchSide.A, MatchSide.B


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-session'), 'TMT2 sessions')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Session{i}') for i in range(6)]


@pytest.fixture(scope='module')
def settings(party, users):
    existing = settings_service.get_settings(party.id)
    result = settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.SIMULATOR,
        base_url=None,
        access_token=None,
        webhook_base_url=None,
        log_address=None,
        bot_user_id=users[5].id,
        expected_revision=existing.revision if existing else None,
        initiator_id=users[5].id,
    )
    return result.unwrap()


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    """Record what the service would do after a commit."""
    recorded = []
    monkeypatch.setattr(
        service,
        '_call_later_module',
        lambda module, function, *args, **kwargs: recorded.append(
            (function, args, kwargs)
        ),
    )
    return recorded


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def make_match(party, users, settings):
    def _wrapper(*, ready=(A, B), team_size=1, **details):
        values = {
            'tmt2_enabled': True,
            'map_pool': ', '.join(POOL),
            'map_veto': True,
            'best_of': 1,
        } | details
        tournament = DbTournament(
            generate_uuid7(),
            party.id,
            f'TMT2 {generate_uuid7()}',
            NOW,
            game_format='ONE_V_ONE',
            tournament_status='ONGOING',
            details=details_to_json(TournamentDetails(**values)),
        )
        db.session.add(tournament)
        db.session.flush()

        match = DbTournamentMatch(generate_uuid7(), tournament.id, NOW)
        db.session.add(match)
        db.session.flush()

        rosters = [users[:team_size], users[team_size : 2 * team_size]]
        identities = []
        for roster in rosters:
            team_id = None
            if team_size > 1:
                team = DbTournamentTeam(
                    generate_uuid7(),
                    tournament.id,
                    f'Team {generate_uuid7()}',
                    roster[0].id,
                    NOW,
                )
                db.session.add(team)
                db.session.flush()
                team_id = team.id
            participants = [
                DbTournamentParticipant(
                    generate_uuid7(),
                    user.id,
                    tournament.id,
                    NOW,
                    team_id=team_id,
                )
                for user in roster
            ]
            db.session.add_all(participants)
            db.session.flush()
            key = 'team_id' if team_id else 'participant_id'
            identity = team_id or participants[0].id
            identities.append(identity)
            db.session.add(
                DbTournamentMatchToContestant(
                    generate_uuid7(), match.id, NOW, **{key: identity}
                )
            )
        db.session.commit()
        match_id, tournament_id = match.id, tournament.id

        _refresh_pairing(match_id)
        pairing = tournament_repository.get_match_pairing(match_id)
        players = {}
        for side, identity in ((A, pairing.side_a), (B, pairing.side_b)):
            index = identities.index(identity.id)
            players[side] = rosters[index]
        setup = SimpleNamespace(
            match_id=match_id,
            tournament_id=tournament_id,
            captain={side: roster[0] for side, roster in players.items()},
            members=players,
        )
        for side in ready:
            _claim(setup, side)
        return setup

    return _wrapper


def _refresh_pairing(match_id):
    from byceps.services.lan_tournament import tournament_readiness_service

    assert tournament_readiness_service.refresh_pairing_and_invitations_flush(
        match_id, occurred_at=NOW
    ).is_ok()
    db.session.commit()


def _claim(setup, side):
    match = tournament_repository.find_match_fresh(setup.match_id)
    result = tournament_match_service.claim_ready(
        match.id,
        side,
        setup.captain[side].id,
        expected_pairing_generation=match.pairing_generation,
        expected_readiness_revision=match.readiness_revision,
    )
    assert result.is_ok(), result
    db.session.commit()


def _start(setup):
    return service.start_if_ready(setup.match_id).unwrap()


def _session(setup):
    return repository.find_open_session_for_match(setup.match_id)


def _choose(setup, *, side=None, user=None, map_name=None, expected=None):
    session = _session(setup)
    step = next(s for s in session.steps if s.map_name is None)
    side = side or step.side
    taken = {s.map_name for s in session.steps}
    return service.choose_map(
        setup.match_id,
        side,
        map_name or next(m for m in session.map_pool if m not in taken),
        sum(s.map_name is not None for s in session.steps)
        if expected is None
        else expected,
        (user or setup.captain[side]).id,
    )


def _finish_veto(setup):
    while _session(setup).state == Tmt2State.VETO:
        assert _choose(setup).is_ok()


def _ready(setup, side):
    return service.confirm_ready(setup.match_id, side, setup.captain[side].id)


def _queue(setup):
    _start(setup)
    _finish_veto(setup)
    assert _ready(setup, A).is_ok()
    assert _ready(setup, B).is_ok()
    return _session(setup)


def _force(session, **changes):
    stored = repository.update_session_flush(replace(session, **changes))
    db.session.commit()
    return stored


def _assigned(setup, state=Tmt2State.ASSIGNED, **changes):
    values = {
        'state': state,
        'tmt_match_id': 'remote-1',
        'server_ip': '127.0.0.1',
        'server_port': 27015,
        'server_password': 'pw-secret-91',
        'assigned_at': NOW,
    } | changes
    return _force(_queue(setup), **values)


def _audit(setup, prefix='tmt2-'):
    rows = db.session.scalars(
        select(DbTournamentLogEntry)
        .filter(
            DbTournamentLogEntry.tournament_id == setup.tournament_id,
            DbTournamentLogEntry.event_type.startswith(prefix),
        )
        .order_by(DbTournamentLogEntry.occurred_at, DbTournamentLogEntry.id)
    ).all()
    return [(r.event_type, r.initiator_id, r.data) for r in rows]


def _set_status(setup, status):
    db.session.execute(
        update(DbTournament)
        .filter_by(id=setup.tournament_id)
        .values(tournament_status=status.name)
    )
    db.session.commit()


def _at_once(*actions):
    """Run the actions so that all have read before any of them locks."""
    app = current_app._get_current_object()
    barrier = Barrier(len(actions), timeout=10)
    original = service._lock_match

    def lock_together(*args):
        barrier.wait()
        original(*args)

    def run(action):
        with app.app_context():
            return action()

    service._lock_match = lock_together
    try:
        with ThreadPoolExecutor(len(actions)) as pool:
            return list(pool.map(run, actions))
    finally:
        service._lock_match = original


def _locked_tables(action):
    """Return the tables of the row locks that `action` takes, in order."""
    tables = []

    def record(conn, cursor, statement, *args):
        if 'FOR UPDATE' in statement:
            tables.append(statement.split('FROM ')[1].split()[0])

    db.session.rollback()
    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        action()
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)
    return list(dict.fromkeys(tables))


LOCK_ORDER = [
    'lan_tournaments',
    'lan_tournament_matches',
    'lan_tournament_tmt2_sessions',
]


@pytest.mark.parametrize(
    'action',
    [
        lambda setup, session, user: _choose(setup),
        lambda setup, session, user: service.expire_step(
            session.id, session.step_deadline
        ),
        lambda setup, session, user: service.on_revoked(setup.match_id, A),
        lambda setup, session, user: service.on_match_gone(
            setup.match_id, 'deleted'
        ),
        lambda setup, session, user: service.on_tournament_stopped(
            setup.tournament_id, TournamentStatus.CANCELLED
        ),
        lambda setup, session, user: service.take_over(session.id, user.id),
    ],
    ids=['choose', 'expire', 'revoked', 'gone', 'stopped', 'orga'],
)
def test_tournament_is_locked_before_match_and_session(
    make_match, users, action
):
    setup = make_match()
    _start(setup)
    session = _session(setup)

    tables = _locked_tables(lambda: action(setup, session, users[4]))

    assert tables == LOCK_ORDER


# -- start --


@pytest.mark.parametrize('ready', [(), (A,), (B,)])
def test_start_needs_both_ready(make_match, ready):
    setup = make_match(ready=ready)

    assert service.start_if_ready(setup.match_id) == Ok(None)
    assert _session(setup) is None


def test_start_opens_the_veto(make_match, calls):
    setup = make_match()

    session_id = _start(setup)

    session = _session(setup)
    assert session.id == session_id
    assert session.state == Tmt2State.VETO
    assert session.mode == Tmt2Mode.SIMULATOR
    assert len(session.steps) == len(POOL)
    assert session.map_pool == POOL
    remaining = session.step_deadline - session.created_at
    assert remaining == timedelta(minutes=5)
    contestants = {
        c.id: c.participant_id
        for c in tournament_repository.get_contestants_for_match(setup.match_id)
    }
    pairing = tournament_repository.get_match_pairing(setup.match_id)
    assert contestants[session.contestant_a_id] == pairing.side_a.id
    assert contestants[session.contestant_b_id] == pairing.side_b.id
    [(event, initiator, data)] = _audit(setup)
    assert event == 'tmt2-started'
    assert initiator is None
    assert data['simulated'] is True
    assert [c[0] for c in calls] == [
        'ensure_tick',
        'request_reconcile',
        'request_reconcile',
        'send_veto_open',
    ]
    assert calls[2][2] == {'at': session.step_deadline}


def test_start_without_veto_draws_the_maps(make_match, calls):
    setup = make_match(map_veto=False, best_of=3)

    _start(setup)

    session = _session(setup)
    assert session.state == Tmt2State.READY_CHECK
    assert session.step_deadline is None
    assert session.ready_check_since is not None
    assert [s.kind for s in session.steps] == [
        VetoKind.PICK,
        VetoKind.PICK,
        VetoKind.DECIDER,
    ]
    assert all(s.drawn and s.map_name in POOL for s in session.steps)
    assert len({s.map_name for s in session.steps}) == 3
    assert 'send_confirm_ready' in [c[0] for c in calls]


@pytest.mark.parametrize(
    'details',
    [{'tmt2_enabled': False}, {'map_pool': ''}, {'best_of': 7}],
)
def test_start_is_refused_by_the_settings(make_match, details):
    setup = make_match(**details)

    result = service.start_if_ready(setup.match_id)

    assert result.is_ok() == (details == {'tmt2_enabled': False})
    assert _session(setup) is None


def test_start_skips_a_paused_or_confirmed_match(make_match):
    setup = make_match()
    _set_status(setup, TournamentStatus.PAUSED)

    assert service.start_if_ready(setup.match_id) == Ok(None)
    assert _session(setup) is None


def test_start_twice_keeps_one_session(make_match):
    setup = make_match()
    first = _start(setup)

    assert service.start_if_ready(setup.match_id) == Ok(None)
    assert _session(setup).id == first
    assert len(_audit(setup)) == 1


def test_two_starts_at_once_open_one_session(make_match):
    setup = make_match()

    results = _at_once(
        lambda: service.start_if_ready(setup.match_id),
        lambda: service.start_if_ready(setup.match_id),
    )

    assert all(r.is_ok() for r in results)
    assert sum(r.unwrap() is not None for r in results) == 1
    assert len(_audit(setup)) == 1


# -- veto --


def test_veto_runs_to_the_ready_check(make_match, calls):
    setup = make_match(best_of=3, tmt2_step_seconds=30)
    _start(setup)
    start = _session(setup).start_side

    assert _choose(setup).is_ok()
    # The other side's first step gets the long limit too.
    session = _session(setup)
    assert session.step_deadline - session.updated_at == timedelta(minutes=5)
    assert _choose(setup).is_ok()
    session = _session(setup)
    assert session.step_deadline - session.updated_at == timedelta(seconds=30)
    calls.clear()
    _finish_veto(setup)

    session = _session(setup)
    assert session.state == Tmt2State.READY_CHECK
    assert session.step_deadline is None
    assert all(s.map_name for s in session.steps)
    assert session.steps[0].side == start
    assert [c[0] for c in calls].count('send_confirm_ready') == 1


def test_a_veto_is_mailed_once_and_the_ready_check_once(make_match, calls):
    setup = make_match(best_of=3)
    session_id = _start(setup)

    drawn = False
    while _session(setup).state == Tmt2State.VETO:
        if drawn:
            deadline = _session(setup).step_deadline
            assert service.expire_step(session_id, deadline) == Ok(True)
        else:
            assert _choose(setup).is_ok()
        drawn = not drawn

    mails = [c[0] for c in calls if c[0].startswith('send_')]
    assert mails == ['send_veto_open', 'send_confirm_ready']
    assert {s.drawn for s in _session(setup).steps[:-1]} == {True, False}


def test_a_drawn_last_step_opens_the_ready_check_with_one_mail(
    make_match, calls
):
    setup = make_match()
    session_id = _start(setup)

    while _session(setup).state == Tmt2State.VETO:
        deadline = _session(setup).step_deadline
        assert service.expire_step(session_id, deadline) == Ok(True)

    mails = [c[0] for c in calls if c[0].startswith('send_')]
    assert mails == ['send_veto_open', 'send_confirm_ready']


def test_only_the_captain_may_choose(make_match, users):
    setup = make_match(team_size=2)
    _start(setup)
    side = _session(setup).steps[0].side
    other = B if side == A else A

    for user in (setup.members[side][1], setup.captain[other], users[4]):
        result = _choose(setup, user=user)
        assert result.unwrap_err() == service.NOT_ALLOWED_ERROR
    assert all(s.map_name is None for s in _session(setup).steps)

    assert _choose(setup).is_ok()


def test_orga_may_choose_for_a_side(make_match, users):
    setup = make_match()
    _start(setup)
    tournament_orga_service.assign_orga(
        setup.tournament_id, users[4].id, users[5].id
    ).unwrap()

    assert _choose(setup, user=users[4]).is_ok()
    assert _audit(setup)[-1][2]['actor_role'] == 'orga'


@pytest.mark.parametrize(
    ('change', 'error'),
    [
        ({'side': 'other'}, service.NOT_YOUR_TURN_ERROR),
        ({'expected': 1}, service.STEP_DONE_ERROR),
        ({'map_name': 'de_train'}, 'This map is no longer free.'),
    ],
)
def test_wrong_choice_is_refused(make_match, change, error):
    setup = make_match()
    _start(setup)
    before = _session(setup)
    if change.get('side') == 'other':
        change = {'side': B if before.steps[0].side == A else A}

    result = _choose(setup, **change)

    assert result.unwrap_err() == error
    assert _session(setup) == before


def test_late_click_is_refused(make_match):
    setup = make_match()
    _start(setup)
    before = _force(_session(setup), step_deadline=NOW)

    assert _choose(setup).unwrap_err() == service.TIME_UP_ERROR
    assert _session(setup) == before


def test_expired_step_is_drawn(make_match, monkeypatch):
    setup = make_match()
    session_id = _start(setup)
    monkeypatch.setattr(service, '_rng', Random(1))  # noqa: S311
    deadline = _session(setup).step_deadline

    assert service.expire_step(
        session_id, deadline - timedelta(seconds=1)
    ) == Ok(False)
    now = deadline + timedelta(seconds=2)
    assert service.expire_step(session_id, now) == Ok(True)

    session = _session(setup)
    assert session.steps[0].drawn and session.steps[0].map_name in POOL
    assert session.step_deadline == now + timedelta(minutes=5)
    assert service.expire_step(session_id, now) == Ok(False)


def test_two_clicks_at_once_count_once(make_match):
    setup = make_match()
    _start(setup)
    side = _session(setup).steps[0].side

    def click():
        return service.choose_map(
            setup.match_id, side, POOL[0], 0, setup.captain[side].id
        )

    results = _at_once(click, click)

    errors = [r.unwrap_err() for r in results if r.is_err()]
    assert errors == [service.STEP_DONE_ERROR]
    assert sum(s.map_name is not None for s in _session(setup).steps) == 1
    assert [e for e, _, _ in _audit(setup)].count('tmt2-map-chosen') == 1


# -- ready check --


def test_second_confirmation_queues(make_match, calls):
    setup = make_match()
    _start(setup)
    _finish_veto(setup)

    assert _ready(setup, A).is_ok()
    session = _session(setup)
    assert session.state == Tmt2State.READY_CHECK
    assert session.confirmed_at_a and not session.confirmed_at_b
    calls.clear()
    assert _ready(setup, B).is_ok()

    session = _session(setup)
    assert session.state == Tmt2State.WAITING
    assert session.queued_at is not None
    assert [c[0] for c in calls] == ['request_reconcile']
    assert _ready(setup, B) == Ok(None)
    events = [e for e, _, _ in _audit(setup)]
    assert events.count('tmt2-ready-confirmed') == 2


def test_two_sides_confirm_at_once(make_match):
    setup = make_match()
    _start(setup)
    _finish_veto(setup)

    results = _at_once(lambda: _ready(setup, A), lambda: _ready(setup, B))

    assert all(r.is_ok() for r in results)
    assert _session(setup).state == Tmt2State.WAITING


def test_double_confirmation_at_once_counts_once(make_match):
    setup = make_match()
    _start(setup)
    _finish_veto(setup)

    results = _at_once(lambda: _ready(setup, A), lambda: _ready(setup, A))

    assert all(r.is_ok() for r in results)
    events = [e for e, _, _ in _audit(setup)]
    assert events.count('tmt2-ready-confirmed') == 1


def test_no_ready_check_during_the_veto(make_match):
    setup = make_match()
    _start(setup)

    assert _ready(setup, A).unwrap_err() == service.NO_READY_CHECK_ERROR


@pytest.mark.parametrize('state', [Tmt2State.WAITING, Tmt2State.ASSIGNED])
def test_withdraw_keeps_the_maps(make_match, state):
    setup = make_match()
    session = _queue(setup) if state == Tmt2State.WAITING else _assigned(setup)

    result = service.withdraw_ready(setup.match_id, A, setup.captain[A].id)

    assert result.is_ok()
    after = _session(setup)
    assert after.state == Tmt2State.READY_CHECK
    assert after.steps == session.steps
    assert after.confirmed_at_a is None
    assert after.confirmed_at_b == session.confirmed_at_b
    assert after.release_pending
    assert after.queued_at is None
    assert after.tmt_match_id == session.tmt_match_id


def test_live_match_cannot_be_withdrawn(make_match):
    setup = make_match()
    session = _assigned(setup, Tmt2State.LIVE, live_at=NOW)

    result = service.withdraw_ready(setup.match_id, A, setup.captain[A].id)

    assert result.unwrap_err() == service.MATCH_RUNNING_ERROR
    assert _session(setup) == session
    assert service.is_live(setup.match_id)


# -- events --


def test_unready_in_veto_closes(make_match):
    setup = make_match()
    _start(setup)

    service.on_revoked(setup.match_id, A)

    assert _session(setup) is None
    assert _audit(setup)[-1][2]['reason'] == service.CLOSED_REVOKED
    # Ready again: a new veto.
    assert _start(setup) is not None


def test_revoke_after_a_restart_keeps_the_release(make_match, users):
    setup = make_match()
    session = _assigned(setup)
    assert service.restart_veto(session.id, users[4].id).is_ok()

    service.on_revoked(setup.match_id, A)

    after = repository.find_session(session.id)
    assert after.state == Tmt2State.CLOSED
    assert after.release_pending
    assert after.tmt_match_id == 'remote-1'


def test_revoke_in_a_first_veto_releases_nothing(make_match):
    setup = make_match()
    session_id = _start(setup)

    service.on_revoked(setup.match_id, A)

    assert not repository.find_session(session_id).release_pending


def test_revoke_after_the_veto_keeps_the_maps(make_match):
    setup = make_match()
    session = _assigned(setup)

    service.on_revoked(setup.match_id, B)

    after = _session(setup)
    assert after.id == session.id
    assert after.state == Tmt2State.READY_CHECK
    assert after.steps == session.steps
    assert after.confirmed_at_b is None
    assert after.release_pending


def test_revoke_leaves_a_live_match_alone(make_match):
    setup = make_match()
    session = _assigned(setup, Tmt2State.LIVE, live_at=NOW)

    service.on_revoked(setup.match_id, A)

    assert _session(setup) == session


def test_events_without_a_session_do_nothing(make_match, calls):
    setup = make_match()

    service.on_revoked(setup.match_id, A)
    service.on_match_gone(setup.match_id, 'deleted')
    service.on_tournament_stopped(setup.tournament_id, None)

    assert calls == []
    assert _audit(setup) == []
    assert not service.is_live(setup.match_id)


def test_handlers_never_raise(make_match, monkeypatch):
    setup = make_match()
    _start(setup)

    def fail(*args):
        raise RuntimeError('boom')

    monkeypatch.setattr(repository, 'lock_session', fail)
    service.on_revoked(setup.match_id, A)
    service.on_match_gone(setup.match_id, 'deleted')
    service.on_tournament_stopped(
        setup.tournament_id, TournamentStatus.CANCELLED
    )


@pytest.mark.parametrize('assigned', [False, True])
def test_gone_match_closes_and_releases(make_match, assigned):
    setup = make_match()
    if assigned:
        session = _assigned(setup)
    else:
        _start(setup)
        session = _session(setup)

    service.on_match_gone(setup.match_id, 'unconfirmed')

    closed = repository.find_session(session.id)
    assert closed.state == Tmt2State.CLOSED
    assert closed.closed_reason == 'unconfirmed'
    assert closed.release_pending == assigned


@pytest.mark.parametrize(
    ('state', 'changes', 'kept'),
    [
        (Tmt2State.WAITING, {}, False),
        (Tmt2State.ASSIGNED, {}, False),
        (Tmt2State.LIVE, {'live_at': NOW}, True),
        (Tmt2State.FINISHED, {}, True),
        (Tmt2State.NEEDS_ORGA, {'live_at': NOW}, True),
        (Tmt2State.NEEDS_ORGA, {}, False),
    ],
)
def test_pause_keeps_played_matches(make_match, state, changes, kept):
    setup = make_match()
    session = _assigned(setup, state, **changes)
    _set_status(setup, TournamentStatus.PAUSED)

    service.on_tournament_stopped(setup.tournament_id, TournamentStatus.PAUSED)

    after = repository.find_session(session.id)
    assert (after.state == state) == kept
    assert kept or after.release_pending


@pytest.mark.parametrize(
    ('state', 'changes', 'kept'),
    [
        (Tmt2State.VETO, {}, False),
        (Tmt2State.WAITING, {}, False),
        (Tmt2State.LIVE, {'live_at': NOW}, True),
        (Tmt2State.NEEDS_ORGA, {'live_at': NOW}, True),
    ],
)
def test_completion_keeps_played_matches(make_match, state, changes, kept):
    setup = make_match()
    session = _assigned(setup, state, **changes)
    _set_status(setup, TournamentStatus.COMPLETED)

    service.on_tournament_stopped(
        setup.tournament_id, TournamentStatus.COMPLETED
    )

    after = repository.find_session(session.id)
    assert (after.state == state) == kept
    assert kept or after.release_pending


@pytest.mark.parametrize('status', [TournamentStatus.CANCELLED, None])
def test_stopped_tournament_closes_all(make_match, status):
    setup = make_match()
    session = _assigned(setup, Tmt2State.LIVE, live_at=NOW)

    service.on_tournament_stopped(setup.tournament_id, status)

    after = repository.find_session(session.id)
    assert after.state == Tmt2State.CLOSED
    assert after.release_pending


# -- orga --


def test_retry_queues_a_failed_session(make_match, users):
    setup = make_match()
    session = _force(
        _queue(setup),
        state=Tmt2State.FAILED,
        problem=Tmt2Problem.NO_SERVER,
        attempts=5,
        last_error='down',
    )

    assert service.retry(session.id, users[4].id).is_ok()

    after = _session(setup)
    assert after.state == Tmt2State.WAITING
    assert (after.problem, after.attempts, after.last_error) == (None, 0, None)
    assert after.queued_at == session.queued_at
    event, initiator, _ = _audit(setup)[-1]
    assert (event, initiator) == ('tmt2-retry', users[4].id)
    assert (
        service.retry(session.id, users[4].id).unwrap_err()
        == service.NOTHING_TO_RETRY_ERROR
    )


def test_retry_enters_a_refused_result_again(make_match, users):
    setup = make_match()
    session = _assigned(
        setup,
        Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.LOCKED,
        live_at=NOW,
    )

    assert service.retry(session.id, users[4].id).is_ok()
    assert _session(setup).state == Tmt2State.FINISHED


def test_release_goes_back_to_the_ready_check(make_match, users):
    setup = make_match()
    session = _assigned(setup, Tmt2State.LIVE, live_at=NOW)

    assert service.release(session.id, users[4].id).is_ok()

    after = _session(setup)
    assert after.state == Tmt2State.READY_CHECK
    assert after.confirmed_at_a is None and after.confirmed_at_b is None
    assert after.release_pending
    assert after.steps == session.steps
    assert not service.is_live(setup.match_id)
    assert _audit(setup)[-1][:2] == ('tmt2-release', users[4].id)


def test_restart_veto_clears_the_maps(make_match, users, calls):
    setup = make_match()
    session = _assigned(setup)
    calls.clear()

    assert service.restart_veto(session.id, users[4].id).is_ok()

    after = _session(setup)
    assert after.id == session.id
    assert after.state == Tmt2State.VETO
    assert all(s.map_name is None for s in after.steps)
    assert after.confirmed_at_a is None
    assert after.release_pending
    assert 'send_veto_open' in [c[0] for c in calls]


@pytest.mark.parametrize(
    ('action', 'state', 'released'),
    [
        (service.take_over, Tmt2State.LIVE, False),
        (service.take_over, Tmt2State.WAITING, True),
        (service.dismiss, Tmt2State.NEEDS_ORGA, True),
    ],
)
def test_orga_may_take_the_match_away(
    make_match, users, action, state, released
):
    setup = make_match()
    session = _assigned(setup, state)

    assert action(session.id, users[4].id).is_ok()

    after = repository.find_session(session.id)
    assert after.state == Tmt2State.CLOSED
    assert after.release_pending == released
    # The connector does not come back to this pairing.
    assert service.start_if_ready(setup.match_id) == Ok(None)
    assert (
        action(session.id, users[4].id).unwrap_err() == service.NO_SESSION_ERROR
    )


def test_dismiss_clears_a_missing_confirmation(make_match, users):
    setup = make_match()
    _start(setup)
    _finish_veto(setup)
    session = _force(
        _session(setup), problem=Tmt2Problem.SIDE_NOT_READY, alerted_at=NOW
    )

    assert service.dismiss(session.id, users[4].id).is_ok()

    after = _session(setup)
    assert after.state == Tmt2State.READY_CHECK
    assert after.problem is None
    assert after.alerted_at == NOW


def _unclear(setup):
    maps = (
        SeriesMap(map_name=POOL[0], score_a=13, score_b=11, state='FINISHED'),
        SeriesMap(map_name=POOL[1], score_a=3, score_b=13, state='FINISHED'),
        SeriesMap(map_name=POOL[2], score_a=13, score_b=11, state='FINISHED'),
    )
    return _assigned(
        setup,
        Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        live_at=NOW,
        maps=maps,
    )


def test_accept_maps_score_enters_the_maps_won(make_match, users):
    setup = make_match(best_of=3)
    session = _unclear(setup)

    assert service.accept_maps_score(session.id, users[4].id).is_ok()

    match = tournament_repository.find_match_fresh(setup.match_id)
    assert match.confirmed_by == users[4].id
    scores = {
        c.id: c.score
        for c in tournament_repository.get_contestants_for_match(setup.match_id)
    }
    assert scores == {session.contestant_a_id: 2, session.contestant_b_id: 1}
    after = repository.find_session(session.id)
    assert after.state == Tmt2State.CLOSED
    assert after.release_pending
    assert _audit(setup)[-1][:2] == ('tmt2-accept-maps-score', users[4].id)
    assert (
        service.accept_maps_score(session.id, users[4].id).unwrap_err()
        == service.NO_UNCLEAR_RESULT_ERROR
    )


def test_no_secret_reaches_the_audit_log(make_match, users):
    setup = make_match()
    session = _assigned(setup, webhook_token_hash='hash-secret-42')

    service.release(session.id, users[4].id)

    text = str(_audit(setup))
    assert 'pw-secret-91' not in text
    assert 'hash-secret-42' not in text
