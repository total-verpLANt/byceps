"""
byceps.services.lan_tournament.tmt2_client
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Blocking HTTP client for the TMT2 REST API.
"""

from collections.abc import Mapping
from enum import StrEnum
from functools import partial
from typing import TypeGuard
from urllib.parse import quote

import httpx
import structlog

from byceps.util.result import Err, Ok, Result

from .models.tmt2 import (
    SeriesMap,
    Tmt2CreatedMatch,
    Tmt2GameServer,
    Tmt2RemoteMatch,
)


log = structlog.get_logger()


DEFAULT_TIMEOUT = httpx.Timeout(5.0, connect=3.0)
# TMT2 runs its rcon setup before it answers a create.
CREATE_TIMEOUT = httpx.Timeout(30.0, connect=3.0)

NO_FREE_SERVER_ERROR = 'TMT2 has no free game server.'
UNREACHABLE_ERROR = 'TMT2 is not reachable.'
REJECTED_ERROR = 'TMT2 rejected the request.'
NOT_FOUND = 'TMT2 match not found.'
INVALID_RESPONSE_ERROR = 'TMT2 sent an unexpected response.'
UNAUTHORIZED_ERROR = 'TMT2 refused the access token.'

_NO_FREE_SERVER_MARKER = 'no free game server available'

_MAP_STATES = {
    'PENDING': 'NEXT',
    'MAP_CHANGE': 'NEXT',
    'WARMUP': 'NEXT',
    'KNIFE': 'LIVE',
    'AFTER_KNIFE': 'LIVE',
    'IN_PROGRESS': 'LIVE',
    'PAUSED': 'LIVE',
    'FINISHED': 'FINISHED',
}


class Tmt2Error(StrEnum):
    """The value is an English msgid that a view can pass to `gettext`."""

    NO_FREE_SERVER = NO_FREE_SERVER_ERROR
    UNREACHABLE = UNREACHABLE_ERROR
    REJECTED = REJECTED_ERROR
    NOT_FOUND = NOT_FOUND
    INVALID_RESPONSE = INVALID_RESPONSE_ERROR
    UNAUTHORIZED = UNAUTHORIZED_ERROR


def create_match(
    base_url: str, token: str, payload: Mapping[str, object]
) -> Result[Tmt2CreatedMatch, Tmt2Error]:
    """Create a match; TMT2 reserves a free server when none is named."""
    return _request(
        'POST',
        base_url,
        token,
        '/api/matches',
        json=payload,
        timeout=CREATE_TIMEOUT,
    ).and_then(_to_created_match)


def get_match(
    base_url: str, token: str, tmt_match_id: str
) -> Result[Tmt2RemoteMatch, Tmt2Error]:
    """Fetch one match."""
    return _request('GET', base_url, token, _match_path(tmt_match_id)).and_then(
        _to_remote_match
    )


def find_match_by_passthrough(
    base_url: str, token: str, passthrough: str
) -> Result[Tmt2RemoteMatch | None, Tmt2Error]:
    """Return the live match carrying `passthrough`, or `None`.

    TMT2 also lists stopped matches, and a failed create leaves one behind.
    """
    return _request(
        'GET',
        base_url,
        token,
        '/api/matches',
        params={'passthrough': passthrough},
    ).and_then(partial(_to_found_match, passthrough=passthrough))


def delete_match(
    base_url: str, token: str, tmt_match_id: str
) -> Result[None, Tmt2Error]:
    """Delete a match, which frees its server. A missing match is fine."""
    return _request(
        'DELETE', base_url, token, _match_path(tmt_match_id)
    ).and_then(_to_deleted)


def read_server_password(
    base_url: str, token: str, ip: str, port: int
) -> Result[str, Tmt2Error]:
    """Return the raw rcon answer to `sv_password`; never log it."""
    return _request(
        'POST',
        base_url,
        token,
        f'/api/gameservers/{quote(ip, safe="")}/{port}',
        json=['sv_password'],
    ).and_then(_to_first_string)


def list_game_servers(
    base_url: str,
    token: str,
    *,
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
) -> Result[tuple[Tmt2GameServer, ...], Tmt2Error]:
    """Return the game server pool without the rcon passwords."""
    return _request(
        'GET', base_url, token, '/api/gameservers', timeout=timeout
    ).and_then(_to_game_servers)


def put_back_game_server(
    base_url: str, token: str, ip: str, port: int
) -> Result[None, Tmt2Error]:
    """Mark a disabled game server as usable again."""
    # TMT2 finds the server by the body, not by the path.
    return _request(
        'PATCH',
        base_url,
        token,
        f'/api/gameservers/{quote(ip, safe="")}/{port}',
        json={'ip': ip, 'port': port, 'canBeUsed': True},
    ).and_then(_to_success)


def _request(
    method: str,
    base_url: str,
    token: str,
    path: str,
    *,
    json: object = None,
    params: Mapping[str, str] | None = None,
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
) -> Result[httpx.Response, Tmt2Error]:
    """Send one request; transport and token failures are errors."""
    try:
        with httpx.Client(
            base_url=base_url,
            headers={'Authorization': f'Bearer {token}'},
            timeout=timeout,
            follow_redirects=False,
        ) as client:
            response = client.request(method, path, json=json, params=params)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        log.warning(
            'tmt2_request_failed',
            method=method,
            path=path,
            error=type(exc).__name__,
        )
        return Err(Tmt2Error.UNREACHABLE)

    if response.is_success:
        log.debug(
            'tmt2_request_done',
            method=method,
            path=path,
            status_code=response.status_code,
        )
    else:
        log.warning(
            'tmt2_request_not_successful',
            method=method,
            path=path,
            status_code=response.status_code,
        )
    if response.status_code in (401, 403):
        return Err(Tmt2Error.UNAUTHORIZED)
    return Ok(response)


def _match_path(tmt_match_id: str) -> str:
    return f'/api/matches/{quote(tmt_match_id, safe="")}'


def _to_created_match(
    response: httpx.Response,
) -> Result[Tmt2CreatedMatch, Tmt2Error]:
    if response.status_code == 500 and _NO_FREE_SERVER_MARKER in response.text:
        return Err(Tmt2Error.NO_FREE_SERVER)
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)

    data = _json_or_none(response)
    if not isinstance(data, dict):
        return Err(Tmt2Error.INVALID_RESPONSE)

    tmt_match_id = data.get('id')
    server = data.get('gameServer')
    if not _is_nonempty_str(tmt_match_id) or not isinstance(server, dict):
        return Err(Tmt2Error.INVALID_RESPONSE)

    server_ip = server.get('ip')
    server_port = server.get('port')
    if not _is_nonempty_str(server_ip) or not _is_port(server_port):
        return Err(Tmt2Error.INVALID_RESPONSE)

    return Ok(
        Tmt2CreatedMatch(
            tmt_match_id=tmt_match_id,
            server_ip=server_ip,
            server_port=server_port,
        )
    )


def _to_remote_match(
    response: httpx.Response,
) -> Result[Tmt2RemoteMatch, Tmt2Error]:
    if response.status_code == 404:
        return Err(Tmt2Error.NOT_FOUND)
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)

    match = _parse_remote_match(_json_or_none(response))
    if match is None:
        return Err(Tmt2Error.INVALID_RESPONSE)
    return Ok(match)


def _to_found_match(
    response: httpx.Response, passthrough: str
) -> Result[Tmt2RemoteMatch | None, Tmt2Error]:
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)

    data = _json_or_none(response)
    if not isinstance(data, list):
        return Err(Tmt2Error.INVALID_RESPONSE)

    for item in data:
        if _has_other_passthrough(item, passthrough):
            continue
        match = _parse_remote_match(item)
        if match is None:
            return Err(Tmt2Error.INVALID_RESPONSE)
        if match.is_stopped:
            continue
        return Ok(match)

    return Ok(None)


def _to_deleted(response: httpx.Response) -> Result[None, Tmt2Error]:
    if response.status_code == 404 or response.is_success:
        return Ok(None)
    return Err(Tmt2Error.REJECTED)


def _to_first_string(response: httpx.Response) -> Result[str, Tmt2Error]:
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)

    data = _json_or_none(response)
    if not isinstance(data, list) or not data or not isinstance(data[0], str):
        return Err(Tmt2Error.INVALID_RESPONSE)
    return Ok(data[0])


def _to_success(response: httpx.Response) -> Result[None, Tmt2Error]:
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)
    return Ok(None)


def _to_game_servers(
    response: httpx.Response,
) -> Result[tuple[Tmt2GameServer, ...], Tmt2Error]:
    if not response.is_success:
        return Err(Tmt2Error.REJECTED)

    data = _json_or_none(response)
    if not isinstance(data, list):
        return Err(Tmt2Error.INVALID_RESPONSE)

    servers = []
    for item in data:
        if not isinstance(item, dict):
            return Err(Tmt2Error.INVALID_RESPONSE)
        ip = item.get('ip')
        port = item.get('port')
        can_be_used = item.get('canBeUsed')
        used_by = item.get('usedBy')
        if (
            not _is_nonempty_str(ip)
            or not _is_port(port)
            or not isinstance(can_be_used, bool)
            or not (used_by is None or isinstance(used_by, str))
        ):
            return Err(Tmt2Error.INVALID_RESPONSE)
        servers.append(
            Tmt2GameServer(
                ip=ip, port=port, usable=can_be_used, tmt_match_id=used_by
            )
        )

    return Ok(tuple(servers))


def _parse_remote_match(data: object) -> Tmt2RemoteMatch | None:
    if not isinstance(data, dict):
        return None

    tmt_match_id = data.get('id')
    state = data.get('state')
    is_stopped = data.get('isStopped')
    is_live = data.get('isLive', False)
    if (
        not _is_nonempty_str(tmt_match_id)
        or not _is_nonempty_str(state)
        or not isinstance(is_stopped, bool)
        or not isinstance(is_live, bool)
    ):
        return None

    maps = _parse_maps(data.get('matchMaps', []))
    current_map = data.get('currentMap')
    if maps is None or not (current_map is None or _is_score(current_map)):
        return None
    if current_map is not None and current_map >= len(maps):
        current_map = None

    server_ip: str | None = None
    server_port: int | None = None
    server = data.get('gameServer')
    if isinstance(server, dict):
        ip = server.get('ip')
        port = server.get('port')
        if _is_nonempty_str(ip) and _is_port(port):
            server_ip, server_port = ip, port

    # TMT2 reads it every 30 seconds; it is empty before the first time.
    password = data.get('serverPassword')

    return Tmt2RemoteMatch(
        tmt_match_id=tmt_match_id,
        state=state,
        is_stopped=is_stopped,
        is_live=is_live,
        server_ip=server_ip,
        server_port=server_port,
        maps=maps,
        current_map=current_map,
        server_password=password if _is_nonempty_str(password) else None,
    )


def _parse_maps(data: object) -> tuple[SeriesMap, ...] | None:
    if not isinstance(data, list):
        return None

    results = []
    for item in data:
        if not isinstance(item, dict):
            return None
        name = item.get('name')
        state = item.get('state')
        score = item.get('score')
        if (
            not _is_nonempty_str(name)
            or not isinstance(state, str)
            or state not in _MAP_STATES
            or not isinstance(score, dict)
        ):
            return None
        score_a = score.get('teamA')
        score_b = score.get('teamB')
        if not _is_score(score_a) or not _is_score(score_b):
            return None
        results.append(
            SeriesMap(
                map_name=name,
                score_a=score_a,
                score_b=score_b,
                state=_MAP_STATES[state],
            )
        )
    return tuple(results)


def _json_or_none(response: httpx.Response) -> object:
    try:
        return response.json(object_hook=_without_rcon_password)
    except ValueError:
        return None


def _without_rcon_password(obj: dict) -> dict:
    obj.pop('rconPassword', None)
    return obj


def _has_other_passthrough(item: object, passthrough: str) -> bool:
    """Tell if TMT2 returned a match that only matched by substring."""
    return isinstance(item, dict) and item.get('passthrough') != passthrough


def _is_nonempty_str(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value)


def _is_score(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_port(value: object) -> TypeGuard[int]:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value < 65536
    )
