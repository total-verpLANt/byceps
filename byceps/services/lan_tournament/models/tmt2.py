"""
byceps.services.lan_tournament.models.tmt2
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import NewType
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .tournament import TournamentID
from .tournament_match import MatchSide, TournamentMatchID
from .tournament_match_to_contestant import TournamentMatchToContestantID


Tmt2SessionID = NewType('Tmt2SessionID', UUID)


class Tmt2Mode(StrEnum):
    TMT2 = 'TMT2'
    SIMULATOR = 'SIMULATOR'


class Tmt2State(StrEnum):
    VETO = 'VETO'
    READY_CHECK = 'READY_CHECK'
    WAITING = 'WAITING'
    ASSIGNED = 'ASSIGNED'
    LIVE = 'LIVE'
    FINISHED = 'FINISHED'
    CLOSED = 'CLOSED'
    FAILED = 'FAILED'
    NEEDS_ORGA = 'NEEDS_ORGA'


OPEN_STATES: frozenset[Tmt2State] = frozenset(Tmt2State) - {Tmt2State.CLOSED}


class Tmt2Problem(StrEnum):
    """Why an orga is needed."""

    NO_SERVER = 'NO_SERVER'
    SIDE_NOT_READY = 'SIDE_NOT_READY'
    UNCLEAR_RESULT = 'UNCLEAR_RESULT'
    STOPPED = 'STOPPED'
    ALREADY_DECIDED = 'ALREADY_DECIDED'
    LOCKED = 'LOCKED'
    REFUSED = 'REFUSED'


class VetoKind(StrEnum):
    BAN = 'BAN'
    PICK = 'PICK'
    DECIDER = 'DECIDER'


class SimAnswer(StrEnum):
    """How the simulator answers requests."""

    NORMAL = 'NORMAL'
    UNREACHABLE = 'UNREACHABLE'
    TOKEN_REFUSED = 'TOKEN_REFUSED'  # noqa: S105
    SERVER_SILENT = 'SERVER_SILENT'


@dataclass(frozen=True, kw_only=True)
class VetoStep:
    kind: VetoKind
    side: MatchSide | None
    map_name: str | None = None
    drawn: bool = False


@dataclass(frozen=True, kw_only=True)
class SeriesMap:
    map_name: str
    score_a: int
    score_b: int
    state: str  # NEXT, LIVE, FINISHED


@dataclass(frozen=True, kw_only=True)
class Tmt2PartySettings:
    party_id: PartyID
    mode: Tmt2Mode
    base_url: str | None
    access_token: str | None = field(repr=False)
    webhook_base_url: str | None
    log_address: str | None
    bot_user_id: UserID
    sim_answer: SimAnswer
    sim_server_count: int
    sim_auto: bool
    revision: int
    updated_at: datetime
    updated_by: UserID


@dataclass(frozen=True, kw_only=True)
class Tmt2Session:
    id: Tmt2SessionID
    party_id: PartyID
    tournament_id: TournamentID
    match_id: TournamentMatchID
    pairing_generation: int
    contestant_a_id: TournamentMatchToContestantID
    contestant_b_id: TournamentMatchToContestantID
    mode: Tmt2Mode
    state: Tmt2State
    problem: Tmt2Problem | None
    revision: int
    best_of: int
    map_pool: tuple[str, ...]
    start_side: MatchSide
    steps: tuple[VetoStep, ...]
    step_deadline: datetime | None
    confirmed_at_a: datetime | None
    confirmed_at_b: datetime | None
    ready_check_since: datetime | None
    alerted_at: datetime | None
    queued_at: datetime | None
    webhook_token_hash: str | None = field(repr=False)
    tmt_match_id: str | None
    server_ip: str | None
    server_port: int | None
    server_password: str | None = field(repr=False)
    assigned_at: datetime | None
    live_at: datetime | None
    polled_at: datetime | None
    maps: tuple[SeriesMap, ...]
    attempts: int
    next_attempt_at: datetime | None
    last_error: str | None
    release_pending: bool
    created_at: datetime
    updated_at: datetime
    closed_reason: str | None


@dataclass(frozen=True, kw_only=True)
class Tmt2Health:
    """The last observed condition of a party's connector."""

    party_id: PartyID
    last_contact_at: datetime | None
    last_duration_ms: int | None
    last_error_at: datetime | None
    last_error: str | None
    token_ok: bool | None
    token_checked_at: datetime | None
    servers_total: int | None
    servers_free: int | None
    servers_disabled: int | None
    webhook_at: datetime | None
    tick_at: datetime | None
    tick_due_at: datetime | None


@dataclass(frozen=True, kw_only=True)
class Tmt2LogEntry:
    id: UUID
    party_id: PartyID
    session_id: Tmt2SessionID | None
    match_id: TournamentMatchID | None
    occurred_at: datetime
    kind: str
    is_error: bool
    message: str
    duration_ms: int | None


@dataclass(frozen=True, kw_only=True)
class Tmt2RemoteMatch:
    tmt_match_id: str
    state: str
    is_stopped: bool
    is_live: bool
    server_ip: str | None
    server_port: int | None
    maps: tuple[SeriesMap, ...]
    current_map: int | None
    server_password: str | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class Tmt2CreatedMatch:
    tmt_match_id: str
    server_ip: str
    server_port: int


@dataclass(frozen=True, kw_only=True)
class Tmt2GameServer:
    ip: str
    port: int
    usable: bool
    tmt_match_id: str | None


@dataclass(frozen=True, kw_only=True)
class Tmt2SimMatch:
    """A match held by the simulator."""

    id: UUID
    party_id: PartyID
    passthrough: str
    payload_maps: tuple[str, ...]
    team_a_name: str
    team_b_name: str
    port: int
    state: str
    is_stopped: bool
    maps: tuple[SeriesMap, ...]
    auto_next_at: datetime | None
    created_at: datetime
