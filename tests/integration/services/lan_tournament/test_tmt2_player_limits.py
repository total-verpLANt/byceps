"""
tests.integration.services.lan_tournament.test_tmt2_player_limits
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import timedelta

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
)
from byceps.services.lan_tournament.models.tmt2 import SimAnswer, Tmt2State
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from tests.integration.services.lan_tournament import (
    test_tmt2_reconcile_service as rec,
    test_tmt2_session_service as shared,
)


pytestmark = pytest.mark.usefixtures('admin_app')

A, B = shared.A, shared.B

make_match = shared.make_match
party = rec.party
settings = rec.settings
queue = rec.queue
clean_session = rec.clean_session


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Limit{i}') for i in range(6)]


@pytest.fixture(autouse=True)
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(
        reconciler,
        '_send_mail',
        lambda name, session: sent.append(name),
    )
    monkeypatch.setattr(service, '_call_later_module', lambda *a, **kw: None)
    monkeypatch.setattr(
        service, '_send_mail', lambda name, session: sent.append(name)
    )
    return sent


def _withdraw(setup, side=A, user=None):
    return service.withdraw_ready(
        setup.match_id, side, (user or setup.captain[side]).id
    )


def _sim_running(party):
    return rec._running(party)


def _live_but_unpolled(party, setup):
    """A game runs on the server, but BYCEPS has not polled it yet."""
    session = rec._assigned(setup)
    rec._play(party, session, 'JOIN', 'ROUND_A')
    assert shared._session(setup).state == Tmt2State.ASSIGNED
    return session


def _revoke(setup, side=A):
    service.on_revoked(setup.match_id, side)


# -- a release a player caused --


@pytest.mark.parametrize('action', [_withdraw, _revoke])
def test_player_release_keeps_a_started_game(party, make_match, action):
    setup = make_match()
    session = _live_but_unpolled(party, setup)
    action(setup)

    session = rec._run(session)

    assert session.state == Tmt2State.LIVE
    assert not session.release_pending
    assert session.confirmed_at_a and session.confirmed_at_b
    assert [str(m.id) for m in _sim_running(party)] == [session.tmt_match_id]
    assert 'tmt2-server-kept' in rec._types(setup)


def test_player_release_deletes_an_unstarted_match(party, make_match):
    setup = make_match()
    session = rec._assigned(setup)
    assert _withdraw(setup).is_ok()

    session = rec._run(session)

    assert session.state == Tmt2State.READY_CHECK
    assert session.tmt_match_id is None
    assert _sim_running(party) == []


def test_player_release_waits_without_an_answer(party, users, make_match):
    setup = make_match()
    session = _live_but_unpolled(party, setup)
    assert _withdraw(setup).is_ok()
    rec._answer(party, users, SimAnswer.UNREACHABLE)

    session = rec._run(session)

    assert session.release_pending
    assert session.tmt_match_id is not None
    rec._answer(party, users, SimAnswer.NORMAL)
    assert len(_sim_running(party)) == 1


def test_pause_does_not_drop_the_question(party, make_match):
    setup = make_match()
    session = _live_but_unpolled(party, setup)
    assert _withdraw(setup).is_ok()
    shared._set_status(setup, TournamentStatus.PAUSED)
    service.on_tournament_stopped(setup.tournament_id, TournamentStatus.PAUSED)

    session = rec._run(session)

    assert session.state == Tmt2State.LIVE
    assert len(_sim_running(party)) == 1


def test_orga_release_stays_unconditional(party, users, make_match):
    setup = make_match()
    session = _live_but_unpolled(party, setup)
    assert service.release(session.id, users[5].id).is_ok()

    session = rec._run(session)

    assert session.tmt_match_id is None
    assert _sim_running(party) == []


# -- withdrawal limit and mails --


def test_withdrawals_after_an_assignment_are_limited(make_match, mails):
    setup = make_match()
    session = rec._assigned(setup)

    results = []
    for _ in range(10):
        results.append(_withdraw(setup))
        rec._run(session)
        shared._ready(setup, A)
        session = rec._run(session)

    assert [r.is_ok() for r in results] == [True] * 3 + [False] * 7
    assert results[-1].unwrap_err() == service.TOO_MANY_WITHDRAWALS_ERROR
    assert session.state == Tmt2State.ASSIGNED
    assert mails.count('send_server_ready') == 1


def test_withdrawals_count_across_sessions(party, users, make_match):
    setup = make_match()
    session = rec._assigned(setup)
    for _ in range(3):
        assert _withdraw(setup).is_ok()
        rec._run(session)
        shared._ready(setup, A)
        session = rec._run(session)
    service.on_match_gone(setup.match_id, 'unconfirmed')
    rec._run(session)
    session = rec._assigned(setup)

    assert _withdraw(setup).is_err()
    # The other side has its own count, and an orga has none.
    assert _withdraw(setup, B).is_ok()


def test_claim_revoke_loop_is_bounded(party, make_match, mails):
    setup = make_match()
    session = rec._assigned(setup)

    for _ in range(10):
        _revoke(setup)
        rec._run(session)
        shared._ready(setup, A)
        session = rec._run(session)

    assert mails.count('send_server_ready') == 1
    assert rec._types(setup).count('tmt2-server-assigned') <= 4
    assert session.state == Tmt2State.ASSIGNED


def test_veto_open_is_mailed_once_per_pairing(make_match, mails):
    setup = make_match()
    for _ in range(10):
        shared._start(setup)
        _revoke(setup)

    assert mails.count('send_veto_open') == 1


# -- taken over --


def _taken_over(users, setup, mails):
    session = rec._assigned(setup)
    assert service.take_over(session.id, users[5].id).is_ok()
    return rec._run(session)


def _enter_result(users, setup):
    contestants = tournament_repository.get_contestants_for_match(
        setup.match_id
    )
    scores = {c.participant_id: i for i, c in enumerate(contestants)}
    assert tournament_match_service.admin_set_and_confirm_match(
        setup.match_id, users[5].id, scores
    ).is_ok()
    db.session.rollback()


def test_taken_over_server_is_kept_until_the_result(
    party, users, make_match, mails
):
    setup = make_match()
    session = _taken_over(users, setup, mails)
    reconciler.tick(party.id)
    db.session.rollback()
    assert len(_sim_running(party)) == 1

    _enter_result(users, setup)
    before = rec._now()
    reconciler.tick(party.id)
    db.session.rollback()
    stored = repository.find_session(session.id)

    # TMT2 kicks the players first.
    assert len(_sim_running(party)) == 1
    assert stored.release_pending
    assert stored.next_attempt_at >= before + timedelta(seconds=120)

    rec._patch_row(stored, next_attempt_at=None)
    stored = rec._run(stored)

    assert _sim_running(party) == []
    assert stored.tmt_match_id is None
    assert stored.server_password is None
    assert stored.webhook_token_hash is None
    assert stored.state == Tmt2State.CLOSED


def test_taken_over_server_is_released_at_once_for_a_cancelled_tournament(
    party, users, make_match, mails
):
    setup = make_match()
    session = _taken_over(users, setup, mails)
    shared._set_status(setup, TournamentStatus.CANCELLED)

    session = rec._run(session)

    assert session.tmt_match_id is None
    assert _sim_running(party) == []


def test_taken_over_server_is_released_for_a_changed_pairing(
    party, users, make_match, mails
):
    setup = make_match()
    session = _taken_over(users, setup, mails)
    rec._patch_row(session, pairing_generation=session.pairing_generation + 1)

    session = rec._run(session)

    assert session.tmt_match_id is None
    assert _sim_running(party) == []


def test_taking_over_a_pending_player_release_ends_no_game(
    party, users, make_match
):
    setup = make_match()
    session = _live_but_unpolled(party, setup)
    assert _withdraw(setup).is_ok()
    assert service.take_over(session.id, users[5].id).is_ok()

    rec._run(session)

    assert len(_sim_running(party)) == 1


def test_orga_withdrawals_are_not_limited_and_ask_nothing(
    party, users, make_match
):
    setup = make_match()
    session = rec._assigned(setup)
    tournament_orga_service.assign_orga(
        setup.tournament_id, users[4].id, users[5].id
    ).unwrap()

    for _ in range(5):
        assert _withdraw(setup, user=users[4]).is_ok()
        assert shared._session(setup).closed_reason is None
        rec._run(session)
        shared._ready(setup, A)
        session = rec._run(session)

    assert _withdraw(setup).is_ok()
