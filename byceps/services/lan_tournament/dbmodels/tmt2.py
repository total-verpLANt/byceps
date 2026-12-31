"""
byceps.services.lan_tournament.dbmodels.tmt2
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Mapped, mapped_column

from byceps.database import db
from byceps.services.lan_tournament.models.tmt2 import Tmt2SessionID
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestantID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.instances import ReprBuilder
from byceps.util.uuid import generate_uuid7


class DbTmt2PartySettings(db.Model):
    """The TMT2 connector settings of a party."""

    __tablename__ = 'lan_tournament_tmt2_party_settings'
    # Named as in migration 039, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            "mode IN ('TMT2', 'SIMULATOR')",
            name='ck_lan_tournament_tmt2_party_settings_mode',
        ),
        db.CheckConstraint(
            "sim_answer IN ('NORMAL', 'UNREACHABLE', 'TOKEN_REFUSED',"
            " 'SERVER_SILENT')",
            name='ck_lan_tournament_tmt2_party_settings_sim_answer',
        ),
        db.CheckConstraint(
            'sim_server_count BETWEEN 0 AND 32',
            name='ck_lan_tournament_tmt2_party_settings_sim_server_count',
        ),
        db.CheckConstraint(
            "mode <> 'TMT2'"
            ' OR (base_url IS NOT NULL AND access_token IS NOT NULL)',
            name='ck_lan_tournament_tmt2_party_settings_connection',
        ),
    )

    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText, primary_key=True)
    mode: Mapped[str] = mapped_column(db.UnicodeText)
    base_url: Mapped[str | None] = mapped_column(db.UnicodeText)
    access_token: Mapped[str | None] = mapped_column(db.UnicodeText)
    webhook_base_url: Mapped[str | None] = mapped_column(db.UnicodeText)
    log_address: Mapped[str | None] = mapped_column(db.UnicodeText)
    bot_user_id: Mapped[UserID] = mapped_column(db.Uuid)
    sim_answer: Mapped[str] = mapped_column(
        db.UnicodeText, nullable=False, server_default='NORMAL'
    )
    sim_server_count: Mapped[int] = mapped_column(
        db.Integer, nullable=False, server_default='2'
    )
    sim_auto: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, server_default=db.false()
    )
    revision: Mapped[int] = mapped_column(
        db.Integer, nullable=False, server_default='1'
    )
    updated_at: Mapped[datetime]
    updated_by: Mapped[UserID] = mapped_column(db.Uuid)

    def __init__(
        self,
        party_id: PartyID,
        mode: str,
        bot_user_id: UserID,
        updated_at: datetime,
        updated_by: UserID,
        *,
        base_url: str | None = None,
        access_token: str | None = None,
        webhook_base_url: str | None = None,
        log_address: str | None = None,
        sim_answer: str = 'NORMAL',
        sim_server_count: int = 2,
        sim_auto: bool = False,
        revision: int = 1,
    ) -> None:
        self.party_id = party_id
        self.mode = mode
        self.bot_user_id = bot_user_id
        self.updated_at = updated_at
        self.updated_by = updated_by
        self.base_url = base_url
        self.access_token = access_token
        self.webhook_base_url = webhook_base_url
        self.log_address = log_address
        self.sim_answer = sim_answer
        self.sim_server_count = sim_server_count
        self.sim_auto = sim_auto
        self.revision = revision

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('mode')
            .build()
        )


class DbTmt2Health(db.Model):
    """The last observed condition of a party's connector."""

    __tablename__ = 'lan_tournament_tmt2_health'

    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText, primary_key=True)
    last_contact_at: Mapped[datetime | None]
    last_duration_ms: Mapped[int | None] = mapped_column(db.Integer)
    last_error_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(db.UnicodeText)
    token_ok: Mapped[bool | None]
    token_checked_at: Mapped[datetime | None]
    servers_total: Mapped[int | None] = mapped_column(db.Integer)
    servers_free: Mapped[int | None] = mapped_column(db.Integer)
    servers_disabled: Mapped[int | None] = mapped_column(db.Integer)
    webhook_at: Mapped[datetime | None]
    tick_at: Mapped[datetime | None]
    tick_due_at: Mapped[datetime | None]

    def __init__(self, party_id: PartyID) -> None:
        self.party_id = party_id

    def __repr__(self) -> str:
        return ReprBuilder(self).add_with_lookup('party_id').build()


class DbTmt2Session(db.Model):
    """One server session of a match and pairing.

    The tournament, match and contestant IDs are snapshots without a
    foreign key, so the rows outlive matches that are regenerated or
    deleted.
    """

    __tablename__ = 'lan_tournament_tmt2_sessions'
    # Named as in migration 039, because code dispatches on the names.
    __table_args__ = (
        db.CheckConstraint(
            "state IN ('VETO', 'READY_CHECK', 'WAITING', 'ASSIGNED',"
            " 'LIVE', 'FINISHED', 'CLOSED', 'FAILED', 'NEEDS_ORGA')",
            name='ck_lan_tournament_tmt2_sessions_state',
        ),
        db.CheckConstraint(
            'problem IS NULL OR problem IN ('
            "'NO_SERVER', 'SIDE_NOT_READY', 'UNCLEAR_RESULT', 'STOPPED',"
            " 'ALREADY_DECIDED', 'LOCKED', 'REFUSED')",
            name='ck_lan_tournament_tmt2_sessions_problem',
        ),
        db.CheckConstraint(
            'server_port IS NULL OR server_port BETWEEN 1 AND 65535',
            name='ck_lan_tournament_tmt2_sessions_port',
        ),
        db.CheckConstraint(
            "state NOT IN ('ASSIGNED', 'LIVE')"
            ' OR (tmt_match_id IS NOT NULL'
            ' AND server_ip IS NOT NULL'
            ' AND server_port IS NOT NULL)',
            name='ck_lan_tournament_tmt2_sessions_assigned',
        ),
        db.Index(
            'uq_lan_tournament_tmt2_sessions_open',
            'match_id',
            unique=True,
            postgresql_where=text("state <> 'CLOSED'"),
        ),
        db.Index(
            'ix_lan_tournament_tmt2_sessions_party_state',
            'party_id',
            'state',
            'queued_at',
        ),
        db.Index(
            'ix_lan_tournament_tmt2_sessions_tournament',
            'tournament_id',
        ),
    )

    id: Mapped[Tmt2SessionID] = mapped_column(
        db.Uuid, default=generate_uuid7, primary_key=True
    )
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    tournament_id: Mapped[TournamentID] = mapped_column(db.Uuid)
    match_id: Mapped[TournamentMatchID] = mapped_column(db.Uuid)
    pairing_generation: Mapped[int] = mapped_column(db.Integer)
    contestant_a_id: Mapped[TournamentMatchToContestantID] = mapped_column(
        db.Uuid
    )
    contestant_b_id: Mapped[TournamentMatchToContestantID] = mapped_column(
        db.Uuid
    )
    mode: Mapped[str] = mapped_column(db.UnicodeText)
    state: Mapped[str] = mapped_column(db.UnicodeText)
    problem: Mapped[str | None] = mapped_column(db.UnicodeText)
    revision: Mapped[int] = mapped_column(
        db.Integer, nullable=False, server_default='1'
    )
    best_of: Mapped[int] = mapped_column(db.Integer)
    map_pool: Mapped[list[str]] = mapped_column(db.JSONB(none_as_null=True))
    start_side: Mapped[str] = mapped_column(db.UnicodeText)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        db.JSONB(none_as_null=True),
        nullable=False,
        server_default=db.text("'[]'::jsonb"),
    )
    step_deadline: Mapped[datetime | None]
    confirmed_at_a: Mapped[datetime | None]
    confirmed_at_b: Mapped[datetime | None]
    ready_check_since: Mapped[datetime | None]
    alerted_at: Mapped[datetime | None]
    queued_at: Mapped[datetime | None]
    webhook_token_hash: Mapped[str | None] = mapped_column(db.UnicodeText)
    tmt_match_id: Mapped[str | None] = mapped_column(db.UnicodeText)
    server_ip: Mapped[str | None] = mapped_column(db.UnicodeText)
    server_port: Mapped[int | None] = mapped_column(db.Integer)
    server_password: Mapped[str | None] = mapped_column(db.UnicodeText)
    assigned_at: Mapped[datetime | None]
    live_at: Mapped[datetime | None]
    polled_at: Mapped[datetime | None]
    maps: Mapped[list[dict[str, Any]]] = mapped_column(
        db.JSONB(none_as_null=True),
        nullable=False,
        server_default=db.text("'[]'::jsonb"),
    )
    attempts: Mapped[int] = mapped_column(
        db.Integer, nullable=False, server_default='0'
    )
    next_attempt_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(db.UnicodeText)
    release_pending: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, server_default=db.false()
    )
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    closed_reason: Mapped[str | None] = mapped_column(db.UnicodeText)

    def __init__(
        self,
        session_id: Tmt2SessionID,
        party_id: PartyID,
        tournament_id: TournamentID,
        match_id: TournamentMatchID,
        pairing_generation: int,
        contestant_a_id: TournamentMatchToContestantID,
        contestant_b_id: TournamentMatchToContestantID,
        mode: str,
        state: str,
        best_of: int,
        map_pool: list[str],
        start_side: str,
        created_at: datetime,
        *,
        problem: str | None = None,
        revision: int = 1,
        steps: list[dict[str, Any]] | None = None,
        step_deadline: datetime | None = None,
        confirmed_at_a: datetime | None = None,
        confirmed_at_b: datetime | None = None,
        ready_check_since: datetime | None = None,
        alerted_at: datetime | None = None,
        queued_at: datetime | None = None,
        webhook_token_hash: str | None = None,
        tmt_match_id: str | None = None,
        server_ip: str | None = None,
        server_port: int | None = None,
        server_password: str | None = None,
        assigned_at: datetime | None = None,
        live_at: datetime | None = None,
        polled_at: datetime | None = None,
        maps: list[dict[str, Any]] | None = None,
        attempts: int = 0,
        next_attempt_at: datetime | None = None,
        last_error: str | None = None,
        release_pending: bool = False,
        updated_at: datetime | None = None,
        closed_reason: str | None = None,
    ) -> None:
        self.id = session_id
        self.party_id = party_id
        self.tournament_id = tournament_id
        self.match_id = match_id
        self.pairing_generation = pairing_generation
        self.contestant_a_id = contestant_a_id
        self.contestant_b_id = contestant_b_id
        self.mode = mode
        self.state = state
        self.best_of = best_of
        self.map_pool = map_pool
        self.start_side = start_side
        self.created_at = created_at
        self.problem = problem
        self.revision = revision
        self.steps = [] if steps is None else steps
        self.step_deadline = step_deadline
        self.confirmed_at_a = confirmed_at_a
        self.confirmed_at_b = confirmed_at_b
        self.ready_check_since = ready_check_since
        self.alerted_at = alerted_at
        self.queued_at = queued_at
        self.webhook_token_hash = webhook_token_hash
        self.tmt_match_id = tmt_match_id
        self.server_ip = server_ip
        self.server_port = server_port
        self.server_password = server_password
        self.assigned_at = assigned_at
        self.live_at = live_at
        self.polled_at = polled_at
        self.maps = [] if maps is None else maps
        self.attempts = attempts
        self.next_attempt_at = next_attempt_at
        self.last_error = last_error
        self.release_pending = release_pending
        self.updated_at = created_at if updated_at is None else updated_at
        self.closed_reason = closed_reason

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('match_id')
            .add_with_lookup('state')
            .build()
        )


class DbTmt2Event(db.Model):
    """One line of the connector log."""

    __tablename__ = 'lan_tournament_tmt2_events'
    # Named as in migration 039, because code dispatches on the names.
    __table_args__ = (
        db.Index(
            'ix_lan_tournament_tmt2_events_party_time',
            'party_id',
            text('occurred_at DESC'),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        db.Uuid, default=generate_uuid7, primary_key=True
    )
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    session_id: Mapped[Tmt2SessionID | None] = mapped_column(db.Uuid)
    match_id: Mapped[TournamentMatchID | None] = mapped_column(db.Uuid)
    occurred_at: Mapped[datetime]
    kind: Mapped[str] = mapped_column(db.UnicodeText)
    is_error: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, server_default=db.false()
    )
    message: Mapped[str] = mapped_column(db.UnicodeText)
    duration_ms: Mapped[int | None] = mapped_column(db.Integer)

    def __init__(
        self,
        event_id: UUID,
        party_id: PartyID,
        occurred_at: datetime,
        kind: str,
        message: str,
        *,
        session_id: Tmt2SessionID | None = None,
        match_id: TournamentMatchID | None = None,
        is_error: bool = False,
        duration_ms: int | None = None,
    ) -> None:
        self.id = event_id
        self.party_id = party_id
        self.occurred_at = occurred_at
        self.kind = kind
        self.message = message
        self.session_id = session_id
        self.match_id = match_id
        self.is_error = is_error
        self.duration_ms = duration_ms

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('kind')
            .build()
        )


class DbTmt2SimMatch(db.Model):
    """A match held by the built-in simulator."""

    __tablename__ = 'lan_tournament_tmt2_sim_matches'

    id: Mapped[UUID] = mapped_column(
        db.Uuid, default=generate_uuid7, primary_key=True
    )
    party_id: Mapped[PartyID] = mapped_column(db.UnicodeText)
    passthrough: Mapped[str] = mapped_column(db.UnicodeText)
    payload_maps: Mapped[list[str]] = mapped_column(db.JSONB(none_as_null=True))
    team_a_name: Mapped[str] = mapped_column(db.UnicodeText)
    team_b_name: Mapped[str] = mapped_column(db.UnicodeText)
    port: Mapped[int] = mapped_column(db.Integer)
    state: Mapped[str] = mapped_column(db.UnicodeText)
    is_stopped: Mapped[bool] = mapped_column(
        db.Boolean, nullable=False, server_default=db.false()
    )
    maps: Mapped[list[dict[str, Any]]] = mapped_column(
        db.JSONB(none_as_null=True),
        nullable=False,
        server_default=db.text("'[]'::jsonb"),
    )
    auto_next_at: Mapped[datetime | None]
    created_at: Mapped[datetime]

    def __init__(
        self,
        sim_match_id: UUID,
        party_id: PartyID,
        passthrough: str,
        payload_maps: list[str],
        team_a_name: str,
        team_b_name: str,
        port: int,
        state: str,
        created_at: datetime,
        *,
        is_stopped: bool = False,
        maps: list[dict[str, Any]] | None = None,
        auto_next_at: datetime | None = None,
    ) -> None:
        self.id = sim_match_id
        self.party_id = party_id
        self.passthrough = passthrough
        self.payload_maps = payload_maps
        self.team_a_name = team_a_name
        self.team_b_name = team_b_name
        self.port = port
        self.state = state
        self.created_at = created_at
        self.is_stopped = is_stopped
        self.maps = [] if maps is None else maps
        self.auto_next_at = auto_next_at

    def __repr__(self) -> str:
        return (
            ReprBuilder(self)
            .add_with_lookup('party_id')
            .add_with_lookup('state')
            .build()
        )
