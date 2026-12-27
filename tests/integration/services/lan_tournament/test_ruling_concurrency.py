"""
tests.integration.services.lan_tournament.test_ruling_concurrency
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Two real transactions decide the same match, or dispute a match and
enter the next result. The first is parked right before its commit, the
second is shown waiting for it in `pg_locks`.

Every racer is a thread with an application context and a session of
its own.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
import threading
import time

import pytest
from sqlalchemy import select, text

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_dispute_service,
    tournament_log_service,
    tournament_match_service,
    tournament_repository,
    tournament_ruling_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match_ruling import DbMatchRuling
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.match_ruling import RulingKind
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


PARTY_ID = PartyID('lan-party-2024-ruling-race')
ALREADY_CONFIRMED = 'Match is already confirmed.'
WAIT_SECONDS = 15


@pytest.fixture(scope='module', autouse=True)
def _database_identity(admin_app, database_config):
    """Fail closed unless the races run on a database made for tests."""
    assert database_config.database.startswith('byceps_test')
    with db.engine.connect() as connection:
        assert (
            connection.scalar(text('SELECT current_database()'))
            == database_config.database
        )


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('rulingracebrand', 'Ruling Race')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Ruling Race')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'RulingRacer{i}') for i in range(4)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('RulingRaceAdmin')


@pytest.fixture
def semifinal(party, users, admin):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Ruling race {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
    ).unwrap()
    for user in users:
        tournament_repository.create_participant(
            TournamentParticipant(
                id=TournamentParticipantID(generate_uuid7()),
                user_id=user.id,
                tournament_id=tournament.id,
                substitute_player=False,
                team_id=None,
                created_at=datetime.now(UTC),
            )
        )
    db.session.commit()
    tournament_match_service.generate_single_elimination_bracket(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    ).unwrap()
    match = next(
        m
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
        if m.round == 0
    )
    sides = sorted(
        (
            c.participant_id
            for c in tournament_repository.get_contestants_for_match(match.id)
        ),
        key=str,
    )
    db.session.commit()

    yield tournament.id, match.id, sides

    db.session.rollback()
    tournament_service.delete_tournament(tournament.id)


def _wait_until_blocked(waiter_pid, holder_pid, future):
    """Tell if the waiter is seen waiting for the holder's lock."""
    with db.engine.connect().execution_options(
        isolation_level='AUTOCOMMIT'
    ) as connection:
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            blockers = connection.scalar(
                text('SELECT pg_blocking_pids(:pid)'), {'pid': waiter_pid}
            )
            if holder_pid in blockers:
                return True
            if future.done():
                return False
            time.sleep(0.02)
    return False


def _race(app, monkeypatch, first, second):
    """Run `second` while `first` holds its locks, right before its commit."""
    parked = threading.Event()
    release = threading.Event()
    local = threading.local()
    commit_session = tournament_repository.commit_session

    def commit():
        if getattr(local, 'park', False):
            local.park = False
            parked.set()
            assert release.wait(WAIT_SECONDS)
        commit_session()

    monkeypatch.setattr(tournament_repository, 'commit_session', commit)

    def run(call, park, state):
        local.park = park
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '10s'"))
                state['pid'] = db.session.scalar(
                    text('SELECT pg_backend_pid()')
                )
                state['ready'].set()
                return call()
            finally:
                state['ready'].set()
                db.session.rollback()
                db.session.remove()

    states = [{'ready': threading.Event()} for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            holder = executor.submit(run, first, True, states[0])
            assert parked.wait(WAIT_SECONDS), 'the first never got to commit'
            waiter = executor.submit(run, second, False, states[1])
            assert states[1]['ready'].wait(WAIT_SECONDS)
            blocked = _wait_until_blocked(
                states[1]['pid'], states[0]['pid'], waiter
            )
        finally:
            release.set()
        return blocked, holder.result(WAIT_SECONDS), waiter.result(WAIT_SECONDS)


@pytest.mark.parametrize('second_kind', ['defwin', 'draw'])
def test_two_parallel_decisions_create_one_ruling(
    admin_app, semifinal, admin, monkeypatch, second_kind
):
    tournament_id, match_id, sides = semifinal
    draws = []
    monkeypatch.setattr(
        tournament_ruling_service.secrets,
        'choice',
        lambda sequence: draws.append(sequence) or sequence[-1],
    )

    def decide(side):
        return tournament_ruling_service.decide_match(
            match_id, admin.id, kind=RulingKind.DEFWIN, subject_id=side
        )

    def draw():
        return tournament_ruling_service.draw_random_winner(match_id, admin.id)

    second = {'defwin': lambda: decide(sides[1]), 'draw': draw}[second_kind]

    blocked, first_result, second_result = _race(
        admin_app, monkeypatch, lambda: decide(sides[0]), second
    )

    assert blocked
    assert first_result.is_ok(), first_result.unwrap_err()
    assert second_result.is_err()
    assert second_result.unwrap_err() == ALREADY_CONFIRMED
    assert draws == []
    db.session.rollback()
    (row,) = db.session.scalars(
        select(DbMatchRuling)
        .filter_by(match_id=match_id)
        .execution_options(populate_existing=True)
    ).all()
    assert (row.subject_participant_id, row.closed_at) == (sides[0], None)
    assert {
        c.participant_id: c.score
        for c in tournament_repository.get_contestants_for_match(match_id)
    } == {sides[0]: 1, sides[1]: 0}
    entries = tournament_log_service.get_entries_for_tournament(tournament_id)
    assert [e.event_type for e in entries].count('match-ruling-created') == 1


def _sides_of(match_id):
    return sorted(
        (
            c.participant_id
            for c in tournament_repository.get_contestants_for_match(match_id)
        ),
        key=str,
    )


@pytest.mark.parametrize('winner_of_race', ['dispute', 'result'])
def test_dispute_against_parallel_next_result(
    admin_app, semifinal, users, admin, monkeypatch, winner_of_race
):
    tournament_id, match_id, sides = semifinal
    user_ids = {
        p.id: p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
    }
    winner, loser = sides
    tournament_match_service.set_match_scores(
        match_id, user_ids[loser], {winner: 3, loser: 1}
    ).unwrap()
    (other_semi,) = [
        m
        for m in tournament_repository.get_matches_for_tournament(tournament_id)
        if m.round == 0 and m.id != match_id
    ]
    first_id, second_id = _sides_of(other_semi.id)
    tournament_match_service.admin_set_and_confirm_match(
        other_semi.id, admin.id, {first_id: 3, second_id: 1}
    ).unwrap()
    next_id = tournament_repository.find_match_fresh(match_id).next_match_id
    finalists = _sides_of(next_id)
    db.session.commit()

    def send():
        return tournament_dispute_service.send_dispute(
            match_id, user_ids[winner], 'The score is wrong.'
        )

    def enter_next_result():
        return tournament_match_service.admin_set_and_confirm_match(
            next_id, admin.id, dict(zip(finalists, [3, 1], strict=True))
        )

    calls = [send, enter_next_result]
    if winner_of_race == 'result':
        calls.reverse()

    blocked, first_result, second_result = _race(admin_app, monkeypatch, *calls)

    assert blocked
    assert first_result.is_ok(), first_result.unwrap_err()
    assert (
        second_result.unwrap_err()
        == {
            'dispute': tournament_match_service.DISPUTE_LOCK_ERROR,
            'result': tournament_dispute_service.TOO_LATE_ERROR,
        }[winner_of_race]
    )
    db.session.rollback()
    next_confirmer = tournament_repository.find_match_fresh(
        next_id
    ).confirmed_by
    open_disputes = db.session.scalars(
        select(DbMatchRuling)
        .filter_by(match_id=match_id, kind='dispute')
        .execution_options(populate_existing=True)
    ).all()
    assert (next_confirmer is None, len(open_disputes)) == {
        'dispute': (True, 1),
        'result': (False, 0),
    }[winner_of_race]
