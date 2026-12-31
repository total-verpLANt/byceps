"""
tests.integration.services.lan_tournament.test_tmt2_webhook_http
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- imported fixtures

from datetime import datetime, timedelta, UTC
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_tmt2_reconcile_service as reconcile_service,
    tournament_tmt2_repository as repository,
)
from byceps.services.lan_tournament.blueprints.site import server_views
from byceps.services.lan_tournament.models.tmt2 import Tmt2State
from byceps.services.lan_tournament.tournament_tmt2_domain_service import (
    hash_webhook_token,
    WEBHOOK_AUTH_HEADER,
)
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import SiteID

from .test_tmt2_session_service import (
    _assigned,
    _session,
    calls,  # noqa: F401
    clean_session,  # noqa: F401
    make_match,  # noqa: F401
    settings,  # noqa: F401
)


TOKEN = 'webhook-token-7f3a'
SITE_ID = SiteID('tmt2-hook')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-hook'), 'TMT2 hook')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Hook{i}') for i in range(6)]


@pytest.fixture(scope='module')
def plain_app(database, make_site_app, party):
    site = site_service.create_site(
        SITE_ID,
        SITE_ID,
        'tmt2-hook.acmecon.test',
        party.brand_id,
        enabled=True,
        user_account_creation_enabled=True,
        login_enabled=True,
        party_id=party.id,
    )
    yield make_site_app(site.server_name, site.id)
    site_service.delete_site(site.id)


@pytest.fixture
def requested(monkeypatch):
    recorded = []
    monkeypatch.setattr(reconcile_service, 'request_reconcile', recorded.append)
    return recorded


@pytest.fixture(autouse=True)
def redis_keys(plain_app, monkeypatch):
    """Stand in for Redis, which the test environment does not run."""
    keys = {}

    def set_(key, value, *, nx=False, ex=None):
        if nx and key in keys:
            return None
        keys[key] = (value, ex)
        return True

    monkeypatch.setattr(plain_app.redis_client, 'set', set_)
    return keys


@pytest.fixture
def live(make_match):
    setup = make_match()
    _assigned(
        setup, Tmt2State.LIVE, webhook_token_hash=hash_webhook_token(TOKEN)
    )
    return setup


@pytest.fixture
def send(make_client, plain_app):
    client = make_client(plain_app)

    def _wrapper(session_id, *, token=TOKEN, data=None, body=None, **kwargs):
        headers = {} if token is None else {WEBHOOK_AUTH_HEADER: token}
        return client.post(
            f'/lan-tournaments/integrations/tmt2/sessions/{session_id}/webhook',
            data=body
            if body is not None
            else json.dumps(data or {'type': 'MATCH_END'}),
            content_type='application/json',
            headers=headers,
            **kwargs,
        )

    return _wrapper


def test_valid_hook_requests_one_reconcile_per_second(
    live, send, requested, redis_keys
):
    session = _session(live)

    first = send(session.id)
    second = send(session.id)

    assert first.status_code == second.status_code == 204
    assert first.data == b''
    assert requested == [session.id]
    assert [ex for key, (_, ex) in redis_keys.items() if 'tmt2' in key] == [1]
    assert repository.find_health(session.party_id).webhook_at is not None


def test_forged_result_changes_nothing(live, send, requested):
    before = _session(live)

    response = send(
        before.id,
        data={
            'type': 'MATCH_END',
            'state': 'FINISHED',
            'winnerTeam': {'name': 'x'},
            'mapResults': [{'teamA': 13, 'teamB': 0}],
        },
    )

    assert response.status_code == 204
    assert _session(live) == before
    match = tournament_match_service.get_match(live.match_id)
    assert match.confirmed_by is None


def test_unknown_and_wrong_token_look_alike(live, send, requested):
    session = _session(live)

    answers = [
        send(session.id, token='wrong'),
        send(session.id, token=None),
        send(uuid4()),
        send('not-a-uuid'),
    ]

    assert {r.status_code for r in answers} == {404}
    assert len({r.data for r in answers}) == 1
    assert requested == []


def test_session_without_a_secret_is_not_found(make_match, send, requested):
    setup = make_match()
    _assigned(setup, Tmt2State.LIVE)

    assert send(_session(setup).id).status_code == 404
    assert requested == []


def test_large_body_is_refused(live, send, requested):
    session = _session(live)
    body = json.dumps({'type': 'MATCH_END', 'pad': 'x' * (64 * 1024)})

    assert send(session.id, body=body).status_code == 413
    assert requested == []


@pytest.mark.parametrize(
    'body',
    ['{"type": "CHAT"}', '{"type": ["MATCH_END"]}', '[]', 'junk', '[' * 20000],
)
def test_other_content_is_accepted_and_ignored(live, send, requested, body):
    assert send(_session(live).id, body=body).status_code == 204
    assert requested == []


def test_hook_answers_without_redis(
    live, send, requested, plain_app, monkeypatch
):
    def fail(*args, **kwargs):
        raise ConnectionError

    session = _session(live)
    monkeypatch.setattr(plain_app.redis_client, 'set', fail)

    assert send(session.id).status_code == 204
    assert requested == [session.id]


def test_get_does_nothing(live, make_client, plain_app, requested):
    url = (
        '/lan-tournaments/integrations/tmt2/sessions/'
        f'{_session(live).id}/webhook'
    )

    assert make_client(plain_app).get(url).status_code in (404, 405)
    assert requested == []


def test_admin_app_has_no_webhook(live, make_client, admin_app):
    url = (
        '/lan-tournaments/integrations/tmt2/sessions/'
        f'{_session(live).id}/webhook'
    )

    assert make_client(admin_app).post(url).status_code == 404


def _lines(session):
    return [
        (e.kind, e.message, e.is_error, e.session_id, e.match_id, e.duration_ms)
        for e in repository.get_event_page(session.party_id, limit=500)
        if e.kind == 'webhook' and e.session_id == session.id
    ]


def _all_webhook_lines(party_id):
    return [
        e.id
        for e in repository.get_event_page(party_id, limit=500)
        if e.kind == 'webhook'
    ]


def test_accepted_hook_writes_one_line(live, send, requested):
    session = _session(live)

    send(session.id, data={'type': 'ROUND_END', 'extra': 'sent-text'})
    send(session.id, data={'type': 'MAP_END'})
    send(session.id, data={'type': 'sent-text'})

    assert _lines(session) == [
        ('webhook', 'ROUND_END', False, session.id, session.match_id, None)
    ]


def test_wrong_token_is_logged_once_a_minute(live, send, requested):
    session = _session(live)

    for token in ('wrong-7c1', None, 'wrong-7c1'):
        assert send(session.id, token=token).status_code == 404

    assert _lines(session) == [
        ('webhook', 'refused', True, session.id, session.match_id, None)
    ]
    assert requested == []


def test_refusal_is_logged_again_after_a_minute(live, send, monkeypatch):
    session = _session(live)
    send(session.id, token='wrong')
    later = datetime.now(UTC) + timedelta(seconds=61)
    monkeypatch.setattr(
        server_views,
        'datetime',
        SimpleNamespace(now=lambda tz: later),
    )

    send(session.id, token='wrong')

    assert len(_lines(session)) == 2


def test_unknown_session_writes_no_line(live, send):
    party_id = _session(live).party_id
    before = _all_webhook_lines(party_id)

    assert send(uuid4()).status_code == 404

    assert _all_webhook_lines(party_id) == before


def test_log_failure_keeps_the_answer(live, send, requested, monkeypatch):
    def fail(entry):
        raise RuntimeError

    monkeypatch.setattr(repository, 'add_event_flush', fail)
    session = _session(live)

    assert send(session.id).status_code == 204
    assert send(session.id, token='wrong').status_code == 404
    assert requested == [session.id]
