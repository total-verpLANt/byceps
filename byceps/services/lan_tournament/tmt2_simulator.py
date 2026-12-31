"""
byceps.services.lan_tournament.tmt2_simulator
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A connector backend without a network: TMT2 and its CS2 servers live in
the simulator table.

Every write commits in a session of its own, as a request to TMT2 would.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, UTC
from enum import StrEnum
from random import Random
from typing import Any
from uuid import UUID

from flask import current_app
import httpx
from sqlalchemy import text

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import tournament_repository, tournament_tmt2_repository
from .models.tmt2 import (
    SeriesMap,
    SimAnswer,
    Tmt2CreatedMatch,
    Tmt2GameServer,
    Tmt2PartySettings,
    Tmt2RemoteMatch,
    Tmt2SimMatch,
)
from .tmt2_client import Tmt2Error


SERVER_IP = '127.0.0.1'
FIRST_PORT = 27015
ROUNDS_TO_WIN = 13
AUTO_ROUND_INTERVAL = timedelta(seconds=5)

MATCH_NOT_FOUND_ERROR = 'Simulator match not found.'
MATCH_OVER_ERROR = 'This simulator match is already over.'
NOT_JOINED_ERROR = 'The players have not joined yet.'
ALREADY_JOINED_ERROR = 'The players have already joined.'

_STATE_RUNNING = 'MATCH_MAP'
_STATE_FINISHED = 'FINISHED'
# A row that stands for a server TMT2 has disabled.
_STATE_DISABLED = 'DISABLED'


class SimAction(StrEnum):
    JOIN = 'JOIN'
    ROUND_A = 'ROUND_A'
    ROUND_B = 'ROUND_B'
    MAP_A = 'MAP_A'
    MAP_B = 'MAP_B'
    CRASH = 'CRASH'
    STOP = 'STOP'


class SimulatorBackend:
    """The client operations, answered as the party's settings say."""

    def __init__(self, settings: Tmt2PartySettings) -> None:
        self._party_id = settings.party_id
        self._answer = settings.sim_answer
        self._server_count = settings.sim_server_count
        self._auto = settings.sim_auto

    def create_match(
        self, payload: dict[str, Any]
    ) -> Result[Tmt2CreatedMatch, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        now = _utcnow()
        with _own_transaction():
            # Two creates must not pick the same port.
            tournament_tmt2_repository.lock_settings(self._party_id)
            port = next(
                (
                    s.port
                    for s in self._servers()
                    if s.usable and s.tmt_match_id is None
                ),
                None,
            )
            if port is None:
                return Err(Tmt2Error.NO_FREE_SERVER)

            if self._answer == SimAnswer.SERVER_SILENT:
                tournament_tmt2_repository.create_sim_match_flush(
                    _disabled_marker(self._party_id, port, now)
                )
                # TMT2 answers this with a server error.
                return Err(Tmt2Error.REJECTED)

            maps = tuple(payload['mapPool'])
            match = Tmt2SimMatch(
                id=generate_uuid7(),
                party_id=self._party_id,
                passthrough=payload['passthrough'],
                payload_maps=maps,
                team_a_name=payload['teamA']['name'],
                team_b_name=payload['teamB']['name'],
                port=port,
                state=_STATE_RUNNING,
                is_stopped=False,
                maps=tuple(_fresh_map(name) for name in maps),
                auto_next_at=(
                    now + AUTO_ROUND_INTERVAL if self._auto else None
                ),
                created_at=now,
            )
            tournament_tmt2_repository.create_sim_match_flush(match)

        return Ok(
            Tmt2CreatedMatch(
                tmt_match_id=str(match.id),
                server_ip=SERVER_IP,
                server_port=port,
            )
        )

    def get_match(
        self, tmt_match_id: str
    ) -> Result[Tmt2RemoteMatch, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        with _own_transaction():
            match = self._lock_match(tmt_match_id)
            if match is None:
                return Err(Tmt2Error.NOT_FOUND)

            advanced = advance_auto(match, _utcnow(), Random())  # noqa: S311
            if advanced != match:
                tournament_tmt2_repository.update_sim_match_flush(advanced)

        return Ok(_to_remote_match(advanced))

    def find_match_by_passthrough(
        self, passthrough: str
    ) -> Result[Tmt2RemoteMatch | None, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        with _own_transaction():
            matches = tournament_tmt2_repository.get_sim_matches(
                self._party_id, passthrough=passthrough
            )
        found = next(
            (m for m in matches if not (_is_marker(m) or m.is_stopped)), None
        )
        return Ok(None if found is None else _to_remote_match(found))

    def delete_match(self, tmt_match_id: str) -> Result[None, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        # TMT2 stops a deleted match and keeps it readable.
        with _own_transaction():
            match = self._lock_match(tmt_match_id)
            if match is not None:
                tournament_tmt2_repository.update_sim_match_flush(
                    _stopped(match)
                )

        return Ok(None)

    def read_server_password(
        self, ip: str, port: int
    ) -> Result[str, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        if ip != SERVER_IP or port not in self._ports():
            return Err(Tmt2Error.REJECTED)

        # The simulator keeps no password; the caller knows what it sent.
        return Ok('sv_password = ')

    def list_game_servers(
        self, *, timeout: httpx.Timeout | None = None
    ) -> Result[tuple[Tmt2GameServer, ...], Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        with _own_transaction():
            servers = self._servers()

        return Ok(servers)

    def put_back_game_server(
        self, ip: str, port: int
    ) -> Result[None, Tmt2Error]:
        if error := self._refusal():
            return Err(error)

        if ip != SERVER_IP or port not in self._ports():
            return Err(Tmt2Error.REJECTED)

        with _own_transaction():
            for match in tournament_tmt2_repository.get_sim_matches(
                self._party_id
            ):
                if _is_marker(match) and match.port == port:
                    tournament_tmt2_repository.delete_sim_match_flush(match.id)

        return Ok(None)

    def _refusal(self) -> Tmt2Error | None:
        if self._answer == SimAnswer.UNREACHABLE:
            return Tmt2Error.UNREACHABLE
        if self._answer == SimAnswer.TOKEN_REFUSED:
            return Tmt2Error.UNAUTHORIZED
        return None

    def _ports(self) -> range:
        return range(FIRST_PORT, FIRST_PORT + self._server_count)

    def _servers(self) -> tuple[Tmt2GameServer, ...]:
        matches = tournament_tmt2_repository.get_sim_matches(self._party_id)
        disabled = {m.port for m in matches if _is_marker(m)}
        used = {
            m.port: str(m.id)
            for m in matches
            if not (_is_marker(m) or _is_over(m))
        }
        return tuple(
            Tmt2GameServer(
                ip=SERVER_IP,
                port=port,
                usable=port not in disabled,
                tmt_match_id=used.get(port),
            )
            for port in self._ports()
        )

    def _lock_match(self, tmt_match_id: str) -> Tmt2SimMatch | None:
        try:
            sim_match_id = UUID(tmt_match_id)
        except ValueError:
            return None

        return _lock_party_match(self._party_id, sim_match_id)


def get_matches(party_id: PartyID) -> list[Tmt2SimMatch]:
    """Return the simulated matches of the party, oldest first."""
    return [
        m
        for m in tournament_tmt2_repository.get_sim_matches(party_id)
        if not _is_marker(m)
    ]


def play(
    match_id: UUID, action: SimAction, rng: Random, *, party_id: PartyID
) -> Result[Tmt2SimMatch, str]:
    """Do to a simulated match what players and servers would do.

    `match_id` is the ID of the simulator's match, not of the tournament
    match.
    """
    with _own_transaction():
        match = _lock_party_match(party_id, match_id)
        if match is None:
            return Err(MATCH_NOT_FOUND_ERROR)

        result = _apply(match, action, rng, _utcnow())
        if result.is_ok():
            tournament_tmt2_repository.update_sim_match_flush(result.unwrap())

    return result


def advance_auto(
    match: Tmt2SimMatch, now: datetime, rng: Random
) -> Tmt2SimMatch:
    """Play one round for each interval that has passed by `now`.

    A match without `auto_next_at` is played by hand and stays as it is.
    """
    while (
        match.auto_next_at is not None
        and match.auto_next_at <= now
        and not _is_over(match)
    ):
        side_a = rng.random() < 0.5
        match = replace(
            _play_round(match, side_a),
            auto_next_at=match.auto_next_at + AUTO_ROUND_INTERVAL,
        )

    return match


def _apply(
    match: Tmt2SimMatch, action: SimAction, rng: Random, now: datetime
) -> Result[Tmt2SimMatch, str]:
    if _is_over(match):
        return Err(MATCH_OVER_ERROR)

    if action == SimAction.STOP:
        return Ok(_stopped(match))

    joined = any(m.state != 'NEXT' for m in match.maps)

    if action == SimAction.JOIN:
        if joined:
            return Err(ALREADY_JOINED_ERROR)
        index = _current_index(match.maps)
        started = replace(match.maps[index], state='LIVE')
        return Ok(_with_map(match, index, started))

    if not joined:
        return Err(NOT_JOINED_ERROR)

    if action == SimAction.CRASH:
        # TMT2 reloads the map, so its rounds are lost.
        index = _current_index(match.maps)
        reloaded = _fresh_map(match.maps[index].map_name)
        crashed = _with_map(match, index, reloaded)
        if match.auto_next_at is not None:
            crashed = replace(crashed, auto_next_at=now + AUTO_ROUND_INTERVAL)
        return Ok(crashed)

    side_a = action in (SimAction.ROUND_A, SimAction.MAP_A)
    if action in (SimAction.ROUND_A, SimAction.ROUND_B):
        return Ok(_play_round(match, side_a))

    return Ok(_play_map(match, side_a))


def _play_round(match: Tmt2SimMatch, side_a: bool) -> Tmt2SimMatch:
    index = _current_index(match.maps)
    current = match.maps[index]
    score_a = current.score_a + int(side_a)
    score_b = current.score_b + int(not side_a)
    finished = (
        max(score_a, score_b) >= ROUNDS_TO_WIN and abs(score_a - score_b) >= 2
    )
    played = replace(
        current,
        score_a=score_a,
        score_b=score_b,
        state='FINISHED' if finished else 'LIVE',
    )
    return _with_map(match, index, played)


def _play_map(match: Tmt2SimMatch, side_a: bool) -> Tmt2SimMatch:
    index = _current_index(match.maps)
    current = match.maps[index]
    winner, loser = (
        (current.score_a, current.score_b)
        if side_a
        else (current.score_b, current.score_a)
    )
    winner = max(ROUNDS_TO_WIN, loser + 2, winner)
    score_a, score_b = (winner, loser) if side_a else (loser, winner)
    played = replace(
        current, score_a=score_a, score_b=score_b, state='FINISHED'
    )
    return _with_map(match, index, played)


def _with_map(
    match: Tmt2SimMatch, index: int, series_map: SeriesMap
) -> Tmt2SimMatch:
    """Return the match with the map replaced, finished if decided."""
    maps = (*match.maps[:index], series_map, *match.maps[index + 1 :])
    return replace(
        match,
        maps=maps,
        state=_STATE_FINISHED if _is_decided(maps) else match.state,
    )


def _is_decided(maps: tuple[SeriesMap, ...]) -> bool:
    finished = [m for m in maps if m.state == 'FINISHED']
    wins_a = sum(1 for m in finished if m.score_a > m.score_b)
    wins_b = len(finished) - wins_a
    return max(wins_a, wins_b) > len(maps) / 2 or len(finished) == len(maps)


def _current_index(maps: tuple[SeriesMap, ...]) -> int:
    """Return the first unfinished map, or the last one."""
    return next(
        (i for i, m in enumerate(maps) if m.state != 'FINISHED'),
        len(maps) - 1,
    )


def _fresh_map(name: str) -> SeriesMap:
    return SeriesMap(map_name=name, score_a=0, score_b=0, state='NEXT')


def _stopped(match: Tmt2SimMatch) -> Tmt2SimMatch:
    return replace(match, is_stopped=True, auto_next_at=None)


def _is_over(match: Tmt2SimMatch) -> bool:
    """Tell if the match no longer occupies its server."""
    return match.is_stopped or match.state == _STATE_FINISHED


def _is_marker(match: Tmt2SimMatch) -> bool:
    return match.state == _STATE_DISABLED


def _disabled_marker(
    party_id: PartyID, port: int, now: datetime
) -> Tmt2SimMatch:
    return Tmt2SimMatch(
        id=generate_uuid7(),
        party_id=party_id,
        passthrough='',
        payload_maps=(),
        team_a_name='',
        team_b_name='',
        port=port,
        state=_STATE_DISABLED,
        is_stopped=True,
        maps=(),
        auto_next_at=None,
        created_at=now,
    )


def _lock_party_match(
    party_id: PartyID, sim_match_id: UUID
) -> Tmt2SimMatch | None:
    match = tournament_tmt2_repository.lock_sim_match(sim_match_id)
    if match is None or match.party_id != party_id or _is_marker(match):
        return None
    return match


def _to_remote_match(match: Tmt2SimMatch) -> Tmt2RemoteMatch:
    return Tmt2RemoteMatch(
        tmt_match_id=str(match.id),
        state=match.state,
        is_stopped=match.is_stopped,
        is_live=not match.is_stopped,
        server_ip=SERVER_IP,
        server_port=match.port,
        maps=match.maps,
        current_map=_current_index(match.maps) if match.maps else None,
    )


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@contextmanager
def _own_transaction() -> Iterator[None]:
    """Commit apart from the caller's session."""
    # A new application context gets its own database session.
    app = current_app._get_current_object()  # type: ignore[attr-defined]
    with app.app_context():
        try:
            db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
            yield
            tournament_repository.commit_session()
        except Exception:
            tournament_repository.rollback_session()
            raise
