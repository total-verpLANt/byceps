"""
tests.integration.services.lan_tournament.test_tmt2_gateway
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
import time

import httpx
import pytest
import respx
from sqlalchemy import select, text
from structlog.testing import capture_logs

from byceps.database import db
from byceps.services.lan_tournament import (
    tmt2_gateway,
    tournament_tmt2_repository as repository,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import DbTmt2Event
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2PartySettings,
)
from byceps.services.lan_tournament.tmt2_gateway import Tmt2Error
from byceps.util.uuid import generate_uuid4, generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

NOW = datetime(2026, 12, 30, 12, 0)
BASE_URL = 'http://tmt2.gateway.example'
TOKEN = 'tok-RECOGNIZABLE-91c4'
PASSWORD = 'rcon-RECOGNIZABLE-55d0'

PAYLOAD = {
    'passthrough': 'lt:one',
    'mapPool': ['de_nuke'],
    'teamA': {'name': 'Alpha'},
    'teamB': {'name': 'Bravo'},
    'webhookHeaders': {'X-LT-TMT2-Token': 'hook-RECOGNIZABLE-3b'},
}

REMOTE_MATCH = {
    'id': 'abc',
    'state': 'MATCH_MAP',
    'isStopped': False,
    'matchMaps': [],
}


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def party_id():
    return f'tmt2-gateway-{generate_uuid4().hex}'


def _settings(party_id, **overrides):
    values = {
        'party_id': party_id,
        'mode': Tmt2Mode.TMT2,
        'base_url': BASE_URL,
        'access_token': TOKEN,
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


def _gateway(party_id, **overrides):
    return tmt2_gateway.for_party(_settings(party_id, **overrides))


def _events(party_id):
    return repository.get_event_page(party_id)


def test_successful_poll_writes_no_event(party_id):
    gateway = _gateway(party_id)

    with respx.mock(base_url=BASE_URL) as mock:
        mock.get('/api/matches/abc').respond(json=REMOTE_MATCH)
        mock.get('/api/matches').respond(json=[])
        mock.get('/api/gameservers').respond(
            json=[
                {'ip': 'a', 'port': 1, 'canBeUsed': True, 'usedBy': None},
                {'ip': 'a', 'port': 2, 'canBeUsed': True, 'usedBy': 'x'},
                {'ip': 'a', 'port': 3, 'canBeUsed': False, 'usedBy': None},
            ]
        )

        assert gateway.get_match('abc').is_ok()
        assert gateway.find_match_by_passthrough('lt:one').is_ok()
        assert gateway.list_game_servers().is_ok()

    assert _events(party_id) == []
    health = repository.find_health(party_id)
    assert health.last_contact_at is not None
    assert health.last_duration_ms >= 0
    assert health.token_ok is True
    assert health.last_error is None
    assert (
        health.servers_total,
        health.servers_free,
        health.servers_disabled,
    ) == (3, 1, 1)


def test_every_order_is_one_event(party_id):
    gateway = _gateway(party_id)

    with respx.mock(base_url=BASE_URL) as mock:
        mock.delete('/api/matches/abc').respond(200)
        assert gateway.delete_match('abc').is_ok()

    (event,) = _events(party_id)
    assert (event.kind, event.is_error, event.message) == (
        'delete_match',
        False,
        'OK',
    )
    assert event.duration_ms >= 0


def test_repeated_error_is_stored_once_a_minute(party_id):
    gateway = _gateway(party_id)

    with respx.mock(base_url=BASE_URL) as mock:
        mock.get('/api/matches/abc').mock(
            side_effect=httpx.ConnectError('down')
        )
        for _ in range(3):
            assert gateway.get_match('abc').unwrap_err() == (
                Tmt2Error.UNREACHABLE
            )

        assert len(_events(party_id)) == 1

        db.session.execute(
            DbTmt2Event.__table__.update()
            .where(DbTmt2Event.party_id == party_id)
            .values(occurred_at=NOW - timedelta(days=1))
        )
        db.session.commit()
        gateway.get_match('abc')

    events = _events(party_id)
    assert [e.is_error for e in events] == [True, True]
    assert events[0].message == 'TMT2 is not reachable.'
    health = repository.find_health(party_id)
    assert health.last_error == 'TMT2 is not reachable.'
    assert health.last_contact_at is None
    assert health.token_ok is None


def test_refused_token_shows_in_the_health(party_id):
    with respx.mock(base_url=BASE_URL) as mock:
        mock.get('/api/gameservers').respond(401)
        result = _gateway(party_id).list_game_servers()

    assert result.unwrap_err() == Tmt2Error.UNAUTHORIZED
    health = repository.find_health(party_id)
    assert health.token_ok is False
    assert health.token_checked_at is not None
    assert health.servers_total is None


def test_create_does_not_prove_the_token(party_id):
    with respx.mock(base_url=BASE_URL) as mock:
        mock.post('/api/matches').respond(
            201,
            json={'id': 'abc', 'gameServer': {'ip': 'a', 'port': 1}},
        )
        assert _gateway(party_id).create_match(PAYLOAD).is_ok()

    assert repository.find_health(party_id).token_ok is None


def test_no_free_server_is_no_error(party_id):
    with respx.mock(base_url=BASE_URL) as mock:
        mock.post('/api/matches').respond(
            500, text='no free game server available'
        )
        result = _gateway(party_id).create_match(PAYLOAD)

    assert result.unwrap_err() == Tmt2Error.NO_FREE_SERVER
    (event,) = _events(party_id)
    assert (event.is_error, event.message) == (
        False,
        'TMT2 has no free game server.',
    )
    assert repository.find_health(party_id).last_error is None


def test_event_never_holds_the_token(party_id):
    gateway = _gateway(party_id)

    with capture_logs() as logs, respx.mock(base_url=BASE_URL) as mock:
        mock.post('/api/matches').mock(
            side_effect=httpx.ConnectError(f'{TOKEN} {PASSWORD}')
        )
        mock.post('/api/gameservers/a/1').respond(json=[PASSWORD])
        mock.get('/api/gameservers').respond(401, text=TOKEN)

        results = [
            gateway.create_match(PAYLOAD),
            gateway.read_server_password('a', 1),
            gateway.list_game_servers(),
        ]

    stored = db.session.execute(
        text(
            'SELECT CAST(e AS text) FROM lan_tournament_tmt2_events e'
            ' WHERE party_id = :party_id'
            ' UNION ALL'
            ' SELECT CAST(h AS text) FROM lan_tournament_tmt2_health h'
            ' WHERE party_id = :party_id'
        ),
        {'party_id': party_id},
    ).scalars()
    seen = ' '.join([*stored, repr(logs), repr(_events(party_id))])

    assert len(_events(party_id)) == 3
    assert 'RECOGNIZABLE' not in seen
    assert TOKEN not in repr(results)


def test_caller_changes_stay_pending(party_id):
    other = f'{party_id}-pending'
    repository.merge_health_flush(other, last_error='pending')

    with respx.mock(base_url=BASE_URL) as mock:
        mock.delete('/api/matches/abc').respond(200)
        assert _gateway(party_id).delete_match('abc').is_ok()

    assert repository.find_health(other).last_error == 'pending'
    db.session.rollback()
    assert repository.find_health(other) is None
    assert len(_events(party_id)) == 1


def test_a_lock_of_the_caller_does_not_stall_the_call(party_id):
    repository.merge_health_flush(party_id)
    db.session.commit()
    assert repository.lock_health(party_id) is not None

    started = time.monotonic()
    with respx.mock(base_url=BASE_URL) as mock:
        mock.delete('/api/matches/abc').respond(200)
        result = _gateway(party_id).delete_match('abc')

    assert result.is_ok()
    assert time.monotonic() - started < 10
    db.session.rollback()
    assert repository.find_health(party_id).last_contact_at is None
    assert len(_events(party_id)) == 1


def test_simulator_plays_behind_the_same_gateway(party_id):
    gateway = _gateway(party_id, mode=Tmt2Mode.SIMULATOR)

    created = gateway.create_match(PAYLOAD).unwrap()
    found = gateway.find_match_by_passthrough('lt:one').unwrap()
    polled = gateway.get_match(created.tmt_match_id).unwrap()
    password = gateway.read_server_password(
        created.server_ip, created.server_port
    ).unwrap()

    assert found == polled
    assert password == 'sv_password = demo'
    assert [e.kind for e in _events(party_id)] == [
        'read_password',
        'create_match',
    ]
    assert gateway.delete_match(created.tmt_match_id).is_ok()
    assert gateway.find_match_by_passthrough('lt:one').unwrap() is None


def test_simulator_writes_survive_a_rollback_of_the_caller(party_id):
    other = f'{party_id}-pending'
    repository.merge_health_flush(other)

    created = _gateway(party_id, mode=Tmt2Mode.SIMULATOR).create_match(PAYLOAD)
    db.session.rollback()

    assert created.is_ok()
    assert repository.find_health(other) is None
    assert len(repository.get_sim_matches(party_id)) == 1


def test_event_page_is_newest_first(party_id):
    gateway = _gateway(
        party_id,
        mode=Tmt2Mode.SIMULATOR,
        sim_answer=SimAnswer.UNREACHABLE,
    )

    gateway.delete_match('abc')
    gateway.put_back_game_server('127.0.0.1', 27015)

    ids = db.session.scalars(
        select(DbTmt2Event.kind)
        .filter_by(party_id=party_id)
        .order_by(DbTmt2Event.occurred_at.desc())
    ).all()
    assert ids == ['put_back_server', 'delete_match']
