import json
import logging

import httpx
import pytest
from structlog.testing import capture_logs

from byceps.services.lan_tournament import tmt2_client
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2CreatedMatch,
    Tmt2GameServer,
    Tmt2RemoteMatch,
)
from byceps.services.lan_tournament.tmt2_client import Tmt2Error
from byceps.util.result import Ok


BASE_URL = 'https://tmt2.example.test'
TOKEN = 'tok-9f3c1d7e-secret'
RCON_SECRET = 'rcon-5d2a-secret'


def _created_body(**overrides):
    body = {
        'id': 'm-1',
        'gameServer': {
            'ip': '10.0.0.5',
            'port': 27015,
            'hideRconPassword': True,
        },
    }
    return {**body, **overrides}


def _remote_body(**overrides):
    body = {
        'id': 'm-1',
        'state': 'MATCH_MAP',
        'isStopped': False,
        'isLive': True,
        'passthrough': 'lt:a1',
        'gameServer': {'ip': '10.0.0.5', 'port': 27015},
        'currentMap': 1,
        'matchMaps': [
            _map('de_dust2', 13, 7, 'FINISHED'),
            _map('de_mirage', 4, 13, 'IN_PROGRESS'),
        ],
    }
    return {**body, **overrides}


def test_create_match_returns_server_on_201(respx_mock):
    route = respx_mock.post(f'{BASE_URL}/api/matches').respond(
        201, json=_created_body()
    )

    result = tmt2_client.create_match(BASE_URL, TOKEN, {'mapPool': ['de_x']})

    assert result == Ok(
        Tmt2CreatedMatch(
            tmt_match_id='m-1', server_ip='10.0.0.5', server_port=27015
        )
    )
    assert route.calls.last.request.read() == b'{"mapPool":["de_x"]}'


def test_create_match_maps_no_free_server_500(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        500, text='no free game server available'
    )

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.NO_FREE_SERVER
    assert result.unwrap_err() == tmt2_client.NO_FREE_SERVER_ERROR


def test_create_match_maps_other_500_to_rejected(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        500, text='something else broke'
    )

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.REJECTED


@pytest.mark.parametrize(
    'status',
    [400, 404, 503],
)
def test_create_match_maps_client_and_other_server_errors_to_rejected(
    respx_mock, status
):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        status, text='no free game server available'
    )

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.REJECTED


@pytest.mark.parametrize(
    'error',
    [
        httpx.ConnectTimeout('slow'),
        httpx.ReadTimeout('slow'),
        httpx.ConnectError('refused'),
    ],
)
def test_create_match_maps_timeout_to_unreachable(respx_mock, error):
    respx_mock.post(f'{BASE_URL}/api/matches').mock(side_effect=error)

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.UNREACHABLE


def test_create_match_reads_longer_than_other_calls(respx_mock):
    create_route = respx_mock.post(f'{BASE_URL}/api/matches').respond(
        201, json=_created_body()
    )
    get_route = respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body()
    )

    tmt2_client.create_match(BASE_URL, TOKEN, {})
    tmt2_client.get_match(BASE_URL, TOKEN, 'm-1')

    create_timeout = create_route.calls.last.request.extensions['timeout']
    get_timeout = get_route.calls.last.request.extensions['timeout']
    assert create_timeout['read'] == 30.0
    assert create_timeout['connect'] == 3.0
    assert get_timeout['read'] == 5.0
    assert get_timeout['connect'] == 3.0


@pytest.mark.parametrize(
    'base_url',
    ['', 'tmt2.example.test', 'ftp://x.test', 'http://[::1', 'http://host:abc'],
)
def test_unusable_base_url_is_unreachable_and_never_raises(base_url):
    result = tmt2_client.get_match(base_url, TOKEN, 'm-1')

    assert result.unwrap_err() is Tmt2Error.UNREACHABLE


# fmt: off
@pytest.mark.parametrize(
    'body',
    [
        None,
        [],
        'text',
        {},
        {'id': 'm-1'},
        {'id': '', 'gameServer': {'ip': '10.0.0.5', 'port': 27015}},
        {'id': 7, 'gameServer': {'ip': '10.0.0.5', 'port': 27015}},
        {'id': 'm-1', 'gameServer': None},
        {'id': 'm-1', 'gameServer': {'port': 27015}},
        {'id': 'm-1', 'gameServer': {'ip': '', 'port': 27015}},
        {'id': 'm-1', 'gameServer': {'ip': '10.0.0.5'}},
        {'id': 'm-1', 'gameServer': {'ip': '10.0.0.5', 'port': '27015'}},
        {'id': 'm-1', 'gameServer': {'ip': '10.0.0.5', 'port': True}},
        {'id': 'm-1', 'gameServer': {'ip': '10.0.0.5', 'port': 0}},
        {'id': 'm-1', 'gameServer': {'ip': '10.0.0.5', 'port': 70000}},
    ],
)
# fmt: on
def test_create_match_rejects_invalid_body(respx_mock, body):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(201, json=body)

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


def test_create_match_rejects_body_that_is_not_json(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(201, text='<html>')

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


def test_create_match_does_not_follow_redirects(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        307, headers={'Location': 'https://evil.example.test/api/matches'}
    )
    other = respx_mock.post('https://evil.example.test/api/matches').respond(
        201, json=_created_body()
    )

    result = tmt2_client.create_match(BASE_URL, TOKEN, {})

    assert result.unwrap_err() is Tmt2Error.REJECTED
    assert not other.called


def test_delete_match_treats_404_as_ok(respx_mock):
    route = respx_mock.delete(f'{BASE_URL}/api/matches/m-1').respond(404)

    result = tmt2_client.delete_match(BASE_URL, TOKEN, 'm-1')

    assert result == Ok(None)
    assert route.called


def test_delete_match_returns_ok_on_success(respx_mock):
    respx_mock.delete(f'{BASE_URL}/api/matches/m-1').respond(200)

    result = tmt2_client.delete_match(BASE_URL, TOKEN, 'm-1')

    assert result == Ok(None)


def test_delete_match_maps_other_errors(respx_mock):
    respx_mock.delete(f'{BASE_URL}/api/matches/m-1').respond(500)

    result = tmt2_client.delete_match(BASE_URL, TOKEN, 'm-1')

    assert result.unwrap_err() is Tmt2Error.REJECTED


def test_match_id_is_quoted_into_a_single_path_segment(respx_mock):
    route = respx_mock.delete(
        f'{BASE_URL}/api/matches/..%2Fgameservers'
    ).respond(200)

    result = tmt2_client.delete_match(BASE_URL, TOKEN, '../gameservers')

    assert result.is_ok()
    assert route.called


def test_find_match_by_passthrough_sends_query_and_returns_first(respx_mock):
    route = respx_mock.get(
        f'{BASE_URL}/api/matches', params={'passthrough': 'lt:a1'}
    ).respond(
        200,
        json=[_remote_body(id='m-1'), _remote_body(id='m-2')],
    )

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    found = result.unwrap()
    assert found.tmt_match_id == 'm-1'
    assert route.calls.last.request.url.params['passthrough'] == 'lt:a1'


def test_find_match_by_passthrough_returns_none_for_empty_list(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(200, json=[])

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result == Ok(None)


def test_find_match_by_passthrough_skips_substring_matches(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(
        200,
        json=[
            _remote_body(id='m-other', passthrough='lt:a10'),
            _remote_body(id='m-own', passthrough='lt:a1'),
        ],
    )

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result.unwrap().tmt_match_id == 'm-own'


def test_find_match_by_passthrough_skips_a_hit_without_passthrough(respx_mock):
    body = _remote_body()
    del body['passthrough']
    respx_mock.get(f'{BASE_URL}/api/matches').respond(200, json=[body])

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result == Ok(None)


def test_find_match_by_passthrough_returns_none_when_only_others_match(
    respx_mock,
):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(
        200, json=[_remote_body(passthrough='lt:a10')]
    )

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result == Ok(None)


def test_find_match_by_passthrough_skips_stopped_matches(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(
        200,
        json=[
            _remote_body(id='m-stopped', isStopped=True),
            _remote_body(id='m-live', isStopped=False),
        ],
    )

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result.unwrap().tmt_match_id == 'm-live'


def test_find_match_by_passthrough_returns_none_when_only_stopped(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(
        200, json=[_remote_body(isStopped=True)]
    )

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result == Ok(None)


def test_find_match_by_passthrough_rejects_non_list_body(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches').respond(200, json={})

    result = tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1')

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


@pytest.mark.parametrize(
    ('reported', 'expected'),
    [('k7mwp3xqd2', 'k7mwp3xqd2'), ('', None), (None, None), (7, None)],
)
def test_get_match_returns_the_server_password(respx_mock, reported, expected):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(serverPassword=reported)
    )

    match = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1').unwrap()

    assert match.server_password == expected
    assert 'k7mwp3xqd2' not in repr(match)


def test_get_match_maps_scores_and_state(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(state='FINISHED', isStopped=True, isLive=False)
    )

    result = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1')

    assert result == Ok(
        Tmt2RemoteMatch(
            tmt_match_id='m-1',
            state='FINISHED',
            is_stopped=True,
            is_live=False,
            server_ip='10.0.0.5',
            server_port=27015,
            maps=(
                SeriesMap(
                    map_name='de_dust2',
                    score_a=13,
                    score_b=7,
                    state='FINISHED',
                ),
                SeriesMap(
                    map_name='de_mirage', score_a=4, score_b=13, state='LIVE'
                ),
            ),
            current_map=1,
        )
    )


def test_get_match_tolerates_missing_server_and_maps(respx_mock):
    body = _remote_body(state='ELECTION')
    del body['gameServer'], body['matchMaps'], body['isLive']
    del body['currentMap']
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(200, json=body)

    match = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1').unwrap()

    assert match.state == 'ELECTION'
    assert match.server_ip is None
    assert match.server_port is None
    assert match.is_live is False
    assert match.maps == ()
    assert match.current_map is None


# fmt: off
@pytest.mark.parametrize(
    ('tmt_state', 'expected'),
    [
        ('PENDING',     'NEXT'),
        ('MAP_CHANGE',  'NEXT'),
        ('WARMUP',      'NEXT'),
        ('KNIFE',       'LIVE'),
        ('AFTER_KNIFE', 'LIVE'),
        ('IN_PROGRESS', 'LIVE'),
        ('PAUSED',      'LIVE'),
        ('FINISHED',    'FINISHED'),
    ],
)
# fmt: on
def test_get_match_maps_the_map_state(respx_mock, tmt_state, expected):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(matchMaps=[_map('de_x', 0, 0, tmt_state)])
    )

    match = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1').unwrap()

    assert match.maps[0].state == expected


def test_get_match_drops_a_current_map_without_a_map(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(matchMaps=[], currentMap=0)
    )

    match = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1').unwrap()

    assert match.current_map is None


def test_get_match_maps_404_to_not_found(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(404)

    result = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1')

    assert result.unwrap_err() is Tmt2Error.NOT_FOUND
    assert result.unwrap_err() == tmt2_client.NOT_FOUND


# fmt: off
@pytest.mark.parametrize(
    'overrides',
    [
        {'state': 7},
        {'isStopped': 'no'},
        {'isLive': None},
        {'matchMaps': {}},
        {'matchMaps': [{'name': 'de_x', 'state': 'PENDING', 'score': {'teamA': 1}}]},
        {'matchMaps': [{'name': 'de_x', 'state': 'PENDING', 'score': {'teamA': True, 'teamB': 1}}]},
        {'matchMaps': [{'name': '', 'state': 'PENDING', 'score': {'teamA': 1, 'teamB': 1}}]},
        {'matchMaps': ['de_x']},
        {'matchMaps': [{'name': 'de_x', 'score': {'teamA': 1, 'teamB': 1}}]},
        {'matchMaps': [{'name': 'de_x', 'state': 'NEW', 'score': {'teamA': 1, 'teamB': 1}}]},
        {'matchMaps': [{'name': 'de_x', 'state': [], 'score': {'teamA': 1, 'teamB': 1}}]},
        {'currentMap': -1},
        {'currentMap': '0'},
        {'currentMap': True},
    ],
)
# fmt: on
def test_get_match_rejects_invalid_body(respx_mock, overrides):
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(**overrides)
    )

    result = tmt2_client.get_match(BASE_URL, TOKEN, 'm-1')

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


def test_read_server_password_posts_command_list(respx_mock):
    route = respx_mock.post(f'{BASE_URL}/api/gameservers/10.0.0.5/27015').respond(
        200, json=['sv_password = hunter2']
    )

    result = tmt2_client.read_server_password(BASE_URL, TOKEN, '10.0.0.5', 27015)

    assert result == Ok('sv_password = hunter2')
    assert route.calls.last.request.read() == b'["sv_password"]'


@pytest.mark.parametrize('body', [[], [7], {}, 'x'])
def test_read_server_password_rejects_invalid_body(respx_mock, body):
    respx_mock.post(f'{BASE_URL}/api/gameservers/10.0.0.5/27015').respond(
        200, json=body
    )

    result = tmt2_client.read_server_password(BASE_URL, TOKEN, '10.0.0.5', 27015)

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


def test_read_server_password_maps_unknown_server_to_rejected(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/gameservers/10.0.0.5/27015').respond(404)

    result = tmt2_client.read_server_password(BASE_URL, TOKEN, '10.0.0.5', 27015)

    assert result.unwrap_err() is Tmt2Error.REJECTED


def test_read_server_password_quotes_the_ip_into_one_path_segment(respx_mock):
    route = respx_mock.post(
        f'{BASE_URL}/api/gameservers/..%2Fmatches/27015'
    ).respond(200, json=['x'])

    result = tmt2_client.read_server_password(BASE_URL, TOKEN, '../matches', 27015)

    assert result.is_ok()
    assert route.called


def test_list_marks_disabled_servers(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/gameservers').respond(
        200,
        json=[
            _server('10.0.0.1', used_by=None, can_be_used=True),
            _server('10.0.0.2', used_by='m-9', can_be_used=True),
            _server('10.0.0.3', used_by=None, can_be_used=False),
        ],
    )

    result = tmt2_client.list_game_servers(BASE_URL, TOKEN)

    assert result == Ok(
        (
            Tmt2GameServer(
                ip='10.0.0.1', port=27015, usable=True, tmt_match_id=None
            ),
            Tmt2GameServer(
                ip='10.0.0.2', port=27015, usable=True, tmt_match_id='m-9'
            ),
            Tmt2GameServer(
                ip='10.0.0.3', port=27015, usable=False, tmt_match_id=None
            ),
        )
    )


def test_list_handles_an_empty_pool(respx_mock):
    respx_mock.get(f'{BASE_URL}/api/gameservers').respond(200, json=[])

    result = tmt2_client.list_game_servers(BASE_URL, TOKEN)

    assert result == Ok(())


def test_list_takes_a_shorter_timeout(respx_mock):
    route = respx_mock.get(f'{BASE_URL}/api/gameservers').respond(200, json=[])

    tmt2_client.list_game_servers(BASE_URL, TOKEN, timeout=httpx.Timeout(3.0))

    assert route.calls.last.request.extensions['timeout']['read'] == 3.0


@pytest.mark.parametrize(
    'body',
    [
        {},
        ['x'],
        [{'ip': 'h', 'port': 1, 'canBeUsed': 'yes', 'usedBy': None}],
        [{'ip': 'h', 'port': 1, 'canBeUsed': True, 'usedBy': 5}],
        [{'ip': 'h', 'port': 1, 'usedBy': None}],
        [{'ip': '', 'port': 1, 'canBeUsed': True}],
        [{'ip': 'h', 'port': '1', 'canBeUsed': True}],
    ],
)
def test_list_rejects_invalid_body(respx_mock, body):
    respx_mock.get(f'{BASE_URL}/api/gameservers').respond(200, json=body)

    result = tmt2_client.list_game_servers(BASE_URL, TOKEN)

    assert result.unwrap_err() is Tmt2Error.INVALID_RESPONSE


def test_rcon_password_is_dropped(respx_mock, caplog):
    server = _server('10.0.0.1', used_by=None, can_be_used=True)
    with_secret = {**server, 'rconPassword': RCON_SECRET}
    pool_route = respx_mock.get(f'{BASE_URL}/api/gameservers').respond(
        200, json=[server]
    )
    respx_mock.get(f'{BASE_URL}/api/matches/m-1').respond(
        200, json=_remote_body(gameServer=with_secret)
    )
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        201, json=_created_body(gameServer=with_secret)
    )
    caplog.set_level(logging.DEBUG)

    with capture_logs() as logs:
        results = [
            tmt2_client.list_game_servers(BASE_URL, TOKEN),
            tmt2_client.get_match(BASE_URL, TOKEN, 'm-1'),
            tmt2_client.create_match(BASE_URL, TOKEN, {}),
        ]

    assert all(result.is_ok() for result in results)
    parsed = tmt2_client._json_or_none(pool_route.calls.last.response)
    assert parsed[0]['ip'] == '10.0.0.1'
    assert RCON_SECRET not in repr(parsed)
    assert RCON_SECRET not in repr(results)
    assert RCON_SECRET not in repr(logs)
    assert RCON_SECRET not in caplog.text


@pytest.mark.parametrize('status', [401, 403])
def test_unauthorized_is_its_own_error(respx_mock, status):
    respx_mock.route().respond(status, text='no free game server available')

    results = [
        tmt2_client.create_match(BASE_URL, TOKEN, {}),
        tmt2_client.get_match(BASE_URL, TOKEN, 'm-1'),
        tmt2_client.find_match_by_passthrough(BASE_URL, TOKEN, 'lt:a1'),
        tmt2_client.delete_match(BASE_URL, TOKEN, 'm-1'),
        tmt2_client.read_server_password(BASE_URL, TOKEN, '10.0.0.5', 27015),
        tmt2_client.list_game_servers(BASE_URL, TOKEN),
        tmt2_client.put_back_game_server(BASE_URL, TOKEN, '10.0.0.5', 27015),
    ]

    assert [result.unwrap_err() for result in results] == [
        Tmt2Error.UNAUTHORIZED
    ] * 7


def test_put_back_patches_the_server(respx_mock):
    route = respx_mock.patch(
        f'{BASE_URL}/api/gameservers/10.0.0.5/27015'
    ).respond(200, json=_server('10.0.0.5', used_by=None, can_be_used=True))

    result = tmt2_client.put_back_game_server(
        BASE_URL, TOKEN, '10.0.0.5', 27015
    )

    assert result == Ok(None)
    assert json.loads(route.calls.last.request.read()) == {
        'ip': '10.0.0.5',
        'port': 27015,
        'canBeUsed': True,
    }


@pytest.mark.parametrize('status', [404, 500])
def test_put_back_maps_errors_to_rejected(respx_mock, status):
    respx_mock.patch(f'{BASE_URL}/api/gameservers/10.0.0.5/27015').respond(
        status
    )

    result = tmt2_client.put_back_game_server(
        BASE_URL, TOKEN, '10.0.0.5', 27015
    )

    assert result.unwrap_err() is Tmt2Error.REJECTED


def test_bearer_header_sent_and_token_not_logged(respx_mock, caplog):
    ok_route = respx_mock.get(f'{BASE_URL}/api/gameservers').respond(
        200, json=[]
    )
    failing_route = respx_mock.post(f'{BASE_URL}/api/matches').respond(
        500, text=f'rconPassword={RCON_SECRET}'
    )
    unreachable_route = respx_mock.delete(f'{BASE_URL}/api/matches/m-1').mock(
        side_effect=httpx.ConnectError('refused')
    )

    caplog.set_level(logging.DEBUG)
    with capture_logs() as logs:
        tmt2_client.list_game_servers(BASE_URL, TOKEN)
        tmt2_client.create_match(BASE_URL, TOKEN, {})
        tmt2_client.delete_match(BASE_URL, TOKEN, 'm-1')

    for route in (ok_route, failing_route, unreachable_route):
        assert route.calls.last.request.headers['Authorization'] == (
            f'Bearer {TOKEN}'
        )

    events = {log['event'] for log in logs}
    assert {'tmt2_request_not_successful', 'tmt2_request_failed'} <= events
    assert TOKEN not in repr(logs)
    assert TOKEN not in caplog.text
    assert RCON_SECRET not in repr(logs)
    assert RCON_SECRET not in caplog.text


def test_logs_carry_only_method_path_and_status(respx_mock):
    respx_mock.post(f'{BASE_URL}/api/matches').respond(
        500, text=f'rconPassword={RCON_SECRET}'
    )

    with capture_logs() as logs:
        tmt2_client.create_match(BASE_URL, TOKEN, {'secret': RCON_SECRET})

    assert logs == [
        {
            'event': 'tmt2_request_not_successful',
            'log_level': 'warning',
            'method': 'POST',
            'path': '/api/matches',
            'status_code': 500,
        }
    ]


def _map(name, score_a, score_b, state):
    return {
        'name': name,
        'state': state,
        'score': {'teamA': score_a, 'teamB': score_b},
    }


def _server(ip, *, used_by, can_be_used):
    return {
        'ip': ip,
        'port': 27015,
        'rconPassword': RCON_SECRET,
        'canBeUsed': can_be_used,
        'usedBy': used_by,
    }
