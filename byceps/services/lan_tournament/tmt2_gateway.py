"""
byceps.services.lan_tournament.tmt2_gateway
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The only caller of a connector backend: TMT2 or the built-in simulator.

Every call updates the health values of the party and, unless it is a
successful poll, adds a line to the connector log. Both are written in a
transaction of their own.
"""

from collections.abc import Callable
from datetime import datetime, timedelta, UTC
import time
from typing import Any, cast, Protocol

from flask import current_app
import httpx
from sqlalchemy import text
import structlog

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.util.result import Result
from byceps.util.uuid import generate_uuid7

from . import (
    tmt2_client,
    tmt2_simulator,
    tournament_repository,
    tournament_tmt2_repository,
)
from .models.tmt2 import (
    Tmt2CreatedMatch,
    Tmt2GameServer,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2RemoteMatch,
    Tmt2Session,
)
from .tmt2_client import Tmt2Error


__all__ = [
    'Gateway',
    'Tmt2Backend',
    'Tmt2Error',
    'for_party',
]


log = structlog.get_logger()


KIND_CREATE = 'create_match'
KIND_GET = 'get_match'
KIND_FIND = 'find_match'
KIND_DELETE = 'delete_match'
KIND_PASSWORD = 'read_password'  # noqa: S105
KIND_LIST = 'list_servers'
KIND_PUT_BACK = 'put_back_server'

OK_MESSAGE = 'OK'

_QUIET_KINDS = frozenset({KIND_GET, KIND_FIND, KIND_LIST})
_REPEAT_WINDOW = timedelta(minutes=1)


class Tmt2Backend(Protocol):
    """The operations a connector backend offers."""

    def create_match(
        self, payload: dict[str, Any]
    ) -> Result[Tmt2CreatedMatch, Tmt2Error]: ...

    def get_match(
        self, tmt_match_id: str
    ) -> Result[Tmt2RemoteMatch, Tmt2Error]: ...

    def find_match_by_passthrough(
        self, passthrough: str
    ) -> Result[Tmt2RemoteMatch | None, Tmt2Error]: ...

    def delete_match(self, tmt_match_id: str) -> Result[None, Tmt2Error]: ...

    def read_server_password(
        self, ip: str, port: int
    ) -> Result[str, Tmt2Error]: ...

    def list_game_servers(
        self, *, timeout: httpx.Timeout
    ) -> Result[tuple[Tmt2GameServer, ...], Tmt2Error]: ...

    def put_back_game_server(
        self, ip: str, port: int
    ) -> Result[None, Tmt2Error]: ...


class _ClientBackend:
    """TMT2 over HTTP."""

    def __init__(self, base_url: str, token: str) -> None:
        self._base_url = base_url
        self._token = token

    def create_match(self, payload):
        return tmt2_client.create_match(self._base_url, self._token, payload)

    def get_match(self, tmt_match_id):
        return tmt2_client.get_match(self._base_url, self._token, tmt_match_id)

    def find_match_by_passthrough(self, passthrough):
        return tmt2_client.find_match_by_passthrough(
            self._base_url, self._token, passthrough
        )

    def delete_match(self, tmt_match_id):
        return tmt2_client.delete_match(
            self._base_url, self._token, tmt_match_id
        )

    def read_server_password(self, ip, port):
        return tmt2_client.read_server_password(
            self._base_url, self._token, ip, port
        )

    def list_game_servers(self, *, timeout):
        return tmt2_client.list_game_servers(
            self._base_url, self._token, timeout=timeout
        )

    def put_back_game_server(self, ip, port):
        return tmt2_client.put_back_game_server(
            self._base_url, self._token, ip, port
        )


class Gateway:
    """The backend of one party, with health values and log."""

    def __init__(self, party_id: PartyID, backend: Tmt2Backend) -> None:
        self.party_id = party_id
        self._backend = backend

    def create_match(
        self, payload: dict[str, Any], *, session: Tmt2Session | None = None
    ) -> Result[Tmt2CreatedMatch, Tmt2Error]:
        return self._call(
            KIND_CREATE, session, lambda: self._backend.create_match(payload)
        )

    def get_match(
        self, tmt_match_id: str, *, session: Tmt2Session | None = None
    ) -> Result[Tmt2RemoteMatch, Tmt2Error]:
        return self._call(
            KIND_GET, session, lambda: self._backend.get_match(tmt_match_id)
        )

    def find_match_by_passthrough(
        self, passthrough: str, *, session: Tmt2Session | None = None
    ) -> Result[Tmt2RemoteMatch | None, Tmt2Error]:
        return self._call(
            KIND_FIND,
            session,
            lambda: self._backend.find_match_by_passthrough(passthrough),
        )

    def delete_match(
        self, tmt_match_id: str, *, session: Tmt2Session | None = None
    ) -> Result[None, Tmt2Error]:
        return self._call(
            KIND_DELETE,
            session,
            lambda: self._backend.delete_match(tmt_match_id),
        )

    def read_server_password(
        self, ip: str, port: int, *, session: Tmt2Session | None = None
    ) -> Result[str, Tmt2Error]:
        return self._call(
            KIND_PASSWORD,
            session,
            lambda: self._backend.read_server_password(ip, port),
        )

    def list_game_servers(
        self,
        *,
        session: Tmt2Session | None = None,
        timeout: httpx.Timeout = tmt2_client.DEFAULT_TIMEOUT,
    ) -> Result[tuple[Tmt2GameServer, ...], Tmt2Error]:
        return self._call(
            KIND_LIST,
            session,
            lambda: self._backend.list_game_servers(timeout=timeout),
        )

    def put_back_game_server(
        self, ip: str, port: int, *, session: Tmt2Session | None = None
    ) -> Result[None, Tmt2Error]:
        return self._call(
            KIND_PUT_BACK,
            session,
            lambda: self._backend.put_back_game_server(ip, port),
        )

    def _call[T](
        self,
        kind: str,
        session: Tmt2Session | None,
        operation: Callable[[], Result[T, Tmt2Error]],
    ) -> Result[T, Tmt2Error]:
        started = time.perf_counter()
        result = operation()
        duration_ms = round((time.perf_counter() - started) * 1000)

        error = result.unwrap_err() if result.is_err() else None
        servers = None
        if kind == KIND_LIST and result.is_ok():
            servers = cast(tuple[Tmt2GameServer, ...], result.unwrap())
        _record(self.party_id, kind, session, error, duration_ms, servers)

        return result


def for_party(settings: Tmt2PartySettings) -> Gateway:
    """Return the gateway to the backend the party's settings select."""
    backend: Tmt2Backend
    if settings.mode == Tmt2Mode.SIMULATOR:
        backend = tmt2_simulator.SimulatorBackend(settings)
    else:
        # The settings service and a CHECK keep both set in this mode.
        backend = _ClientBackend(
            settings.base_url or '', settings.access_token or ''
        )

    return Gateway(settings.party_id, backend)


def _record(
    party_id: PartyID,
    kind: str,
    session: Tmt2Session | None,
    error: Tmt2Error | None,
    duration_ms: int,
    servers: tuple[Tmt2GameServer, ...] | None,
) -> None:
    """Write health and log; a failure here never reaches the caller."""
    now = datetime.now(UTC)
    # No free server is a normal answer, not a fault.
    is_error = error not in (None, Tmt2Error.NO_FREE_SERVER)

    health: dict[str, Any] = {}
    if error != Tmt2Error.UNREACHABLE:
        health['last_contact_at'] = now
        health['last_duration_ms'] = duration_ms
    if error == Tmt2Error.UNAUTHORIZED:
        health['token_ok'] = False
        health['token_checked_at'] = now
    # TMT2 accepts a create without a valid token, so it proves nothing.
    elif error != Tmt2Error.UNREACHABLE and kind != KIND_CREATE:
        health['token_ok'] = True
        health['token_checked_at'] = now
    if error is not None and is_error:
        health['last_error_at'] = now
        health['last_error'] = error.value
    if servers is not None:
        health['servers_total'] = len(servers)
        health['servers_free'] = sum(
            1 for s in servers if s.usable and s.tmt_match_id is None
        )
        health['servers_disabled'] = sum(1 for s in servers if not s.usable)

    entry = None
    if error is not None or kind not in _QUIET_KINDS:
        entry = Tmt2LogEntry(
            id=generate_uuid7(),
            party_id=party_id,
            session_id=session.id if session else None,
            match_id=session.match_id if session else None,
            occurred_at=now,
            kind=kind,
            is_error=is_error,
            message=error.value if error is not None else OK_MESSAGE,
            duration_ms=duration_ms,
        )

    if entry is not None:
        _write(lambda: _add_entry(entry))
    if health:
        _write(
            lambda: tournament_tmt2_repository.merge_health_flush(
                party_id, **health
            )
        )


def _add_entry(entry: Tmt2LogEntry) -> None:
    if entry.is_error and tournament_tmt2_repository.has_recent_error(
        entry.party_id,
        entry.session_id,
        entry.kind,
        entry.message,
        entry.occurred_at - _REPEAT_WINDOW,
    ):
        return

    tournament_tmt2_repository.add_event_flush(entry)


def _write(write: Callable[[], None]) -> None:
    """Run `write` and commit it apart from the caller's session."""
    try:
        # A new application context gets its own database session.
        app = current_app._get_current_object()  # type: ignore[attr-defined]
        with app.app_context():
            try:
                # Give up rather than wait for a lock the caller holds.
                db.session.execute(text("SET LOCAL lock_timeout = '1s'"))
                write()
                tournament_repository.commit_session()
            except Exception:
                tournament_repository.rollback_session()
                raise
    except Exception as exc:
        log.warning('tmt2_record_failed', error=type(exc).__name__)
