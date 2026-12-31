"""
byceps.services.lan_tournament.tournament_tmt2_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The only ORM access for the five TMT2 connector tables.

Timestamps are naive UTC. An aware value is converted on its way in.
Writers flush only; the caller commits.
"""

from collections.abc import Iterable
from datetime import datetime, UTC
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.party.models import PartyID

from .dbmodels.tmt2 import (
    DbTmt2Event,
    DbTmt2Health,
    DbTmt2PartySettings,
    DbTmt2Session,
    DbTmt2SimMatch,
)
from .dbmodels.tournament_log_entry import DbTournamentLogEntry
from .models.tmt2 import (
    SeriesMap,
    SimAnswer,
    Tmt2Health,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2Problem,
    Tmt2Session,
    Tmt2SessionID,
    Tmt2SimMatch,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from .models.tournament import TournamentID
from .models.tournament_match import MatchSide, TournamentMatchID


EVENT_PAGE_SIZE = 50

_OPEN_SESSION_INDEX_NAME = 'uq_lan_tournament_tmt2_sessions_open'
_SETTINGS_PKEY_NAME = 'lan_tournament_tmt2_party_settings_pkey'

_HEALTH_COLUMNS = frozenset(
    {
        'last_contact_at',
        'last_duration_ms',
        'last_error_at',
        'last_error',
        'token_ok',
        'token_checked_at',
        'servers_total',
        'servers_free',
        'servers_disabled',
        'webhook_at',
        'tick_at',
        'tick_due_at',
    }
)


# -- party settings --


def find_settings(party_id: PartyID) -> Tmt2PartySettings | None:
    """Return the settings of the party, or `None` if not found."""
    db_settings = db.session.get(
        DbTmt2PartySettings, party_id, populate_existing=True
    )
    if db_settings is None:
        return None
    return _db_entity_to_settings(db_settings)


def lock_settings(party_id: PartyID) -> Tmt2PartySettings | None:
    """Return the settings of the party with a row lock, or `None`."""
    db_settings = _lock_db_settings(party_id)
    if db_settings is None:
        return None
    return _db_entity_to_settings(db_settings)


def upsert_settings_flush(
    settings: Tmt2PartySettings, *, expected_revision: int | None
) -> Tmt2PartySettings | None:
    """Insert or update the settings under a revision check.

    `expected_revision` is `None` while the party has no settings yet.
    The revision of `settings` is ignored. Return the stored settings, or
    `None` if the stored revision differs, which includes a row that
    appeared or vanished since the caller read it.
    """
    values: dict[str, Any] = {
        'mode': settings.mode.value,
        'base_url': settings.base_url,
        'access_token': settings.access_token,
        'webhook_base_url': settings.webhook_base_url,
        'log_address': settings.log_address,
        'bot_user_id': settings.bot_user_id,
        'sim_answer': settings.sim_answer.value,
        'sim_server_count': settings.sim_server_count,
        'sim_auto': settings.sim_auto,
        'updated_at': _naive_utc(settings.updated_at),
        'updated_by': settings.updated_by,
    }

    db_settings = _lock_db_settings(settings.party_id)
    if db_settings is None:
        if expected_revision is not None:
            return None

        db_settings = DbTmt2PartySettings(settings.party_id, **values)
        try:
            with db.session.begin_nested():
                db.session.add(db_settings)
                db.session.flush()
        except IntegrityError as exc:
            if _violated_constraint(exc) == _SETTINGS_PKEY_NAME:
                return None
            raise
    else:
        if db_settings.revision != expected_revision:
            return None

        for name, value in values.items():
            setattr(db_settings, name, value)
        db_settings.revision += 1
        db.session.flush()

    return _db_entity_to_settings(db_settings)


# -- sessions --


def create_session_flush(session: Tmt2Session) -> bool:
    """Insert the session.

    Return `False` if the match already has an open session. The insert
    runs in a savepoint, so the transaction stays usable then.
    """
    db_session = DbTmt2Session(
        session.id,
        session.party_id,
        session.tournament_id,
        session.match_id,
        session.pairing_generation,
        session.contestant_a_id,
        session.contestant_b_id,
        session.mode.value,
        session.state.value,
        session.best_of,
        list(session.map_pool),
        session.start_side.value,
        _naive_utc(session.created_at),
        revision=session.revision,
    )
    _apply_session_values(db_session, session)

    try:
        with db.session.begin_nested():
            db.session.add(db_session)
            db.session.flush()
    except IntegrityError as exc:
        if _violated_constraint(exc) == _OPEN_SESSION_INDEX_NAME:
            return False
        raise

    return True


def find_session(session_id: Tmt2SessionID) -> Tmt2Session | None:
    """Return the session, or `None` if not found."""
    db_session = db.session.get(
        DbTmt2Session, session_id, populate_existing=True
    )
    if db_session is None:
        return None
    return _db_entity_to_session(db_session)


def find_open_session_for_match(
    match_id: TournamentMatchID,
) -> Tmt2Session | None:
    """Return the session of the match that is not closed, or `None`."""
    db_session = db.session.execute(
        select(DbTmt2Session)
        .filter_by(match_id=match_id)
        .filter(_is_open())
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if db_session is None:
        return None
    return _db_entity_to_session(db_session)


def lock_session(session_id: Tmt2SessionID) -> Tmt2Session | None:
    """Return the session with a row lock, or `None` if not found.

    Take it after the tournament and match locks.
    """
    db_session = _lock_db_session(session_id)
    if db_session is None:
        return None
    return _db_entity_to_session(db_session)


def update_session_flush(session: Tmt2Session) -> Tmt2Session | None:
    """Store the changed session and raise its revision by one.

    `session.revision` is the revision the caller read. Return the stored
    session, or `None` if the revision is no longer current or the session
    is unknown; nothing is written then. The IDs of party, tournament,
    match and contestants, the pairing generation, the mode and the
    creation time never change.
    """
    db_session = _lock_db_session(session.id)
    if db_session is None or db_session.revision != session.revision:
        return None

    db_session.state = session.state.value
    db_session.best_of = session.best_of
    db_session.map_pool = list(session.map_pool)
    db_session.start_side = session.start_side.value
    _apply_session_values(db_session, session)
    db_session.revision += 1
    db.session.flush()

    return _db_entity_to_session(db_session)


def get_open_sessions_for_party(party_id: PartyID) -> list[Tmt2Session]:
    """Return the sessions of the party that are not closed, oldest first."""
    return _get_sessions(DbTmt2Session.party_id == party_id, _is_open())


def get_open_sessions_for_tournament(
    tournament_id: TournamentID,
) -> list[Tmt2Session]:
    """Return the sessions of the tournament that are not closed, oldest
    first.
    """
    return _get_sessions(
        DbTmt2Session.tournament_id == tournament_id, _is_open()
    )


def get_due_sessions(
    now: datetime, *, party_id: PartyID | None = None
) -> list[Tmt2Session]:
    """Return the sessions to reconcile at `now`, oldest first.

    These are the open sessions and the closed ones that still have to
    release a server, without those that wait for a later attempt. An
    expired veto step makes a session due in any case.
    """
    now = _naive_utc(now)
    conditions = [
        or_(_is_open(), DbTmt2Session.release_pending.is_(True)),
        or_(
            DbTmt2Session.next_attempt_at.is_(None),
            DbTmt2Session.next_attempt_at <= now,
            and_(
                DbTmt2Session.state == Tmt2State.VETO.value,
                DbTmt2Session.step_deadline <= now,
            ),
        ),
    ]
    if party_id is not None:
        conditions.append(DbTmt2Session.party_id == party_id)

    return _get_sessions(*conditions)


def get_held_sessions(
    party_id: PartyID, closed_reason: str
) -> list[Tmt2Session]:
    """Return the sessions closed for that reason that keep a server."""
    return _get_sessions(
        DbTmt2Session.party_id == party_id,
        _is_closed_with_server(),
        DbTmt2Session.closed_reason == closed_reason,
        DbTmt2Session.release_pending.is_(False),
    )


def get_closed_sessions_with_server(
    party_id: PartyID, mode: Tmt2Mode
) -> list[Tmt2Session]:
    """Return the closed sessions whose match the backend still holds,
    whether its release is pending or not yet due.
    """
    return _get_sessions(
        DbTmt2Session.party_id == party_id,
        DbTmt2Session.mode == mode.value,
        _is_closed_with_server(),
    )


def get_sessions_by_ids(
    session_ids: Iterable[Tmt2SessionID],
) -> dict[Tmt2SessionID, Tmt2Session]:
    """Return the sessions with those IDs, by ID."""
    session_ids = list(session_ids)
    if not session_ids:
        return {}

    return {s.id: s for s in _get_sessions(DbTmt2Session.id.in_(session_ids))}


def get_audit_data(
    event_type: str,
    tournament_id: TournamentID,
    match_id: TournamentMatchID,
) -> list[dict[str, Any]]:
    """Return the data of those audit entries of the match, oldest first."""
    return list(
        db.session.scalars(
            select(DbTournamentLogEntry.data)
            .filter(
                DbTournamentLogEntry.tournament_id == tournament_id,
                DbTournamentLogEntry.event_type == event_type,
                DbTournamentLogEntry.data['match_id'].astext == str(match_id),
            )
            .order_by(DbTournamentLogEntry.occurred_at, DbTournamentLogEntry.id)
        )
    )


def get_waiting_sessions(party_id: PartyID) -> list[Tmt2Session]:
    """Return the sessions of the party that wait for a server, first in
    first.
    """
    db_sessions = db.session.scalars(
        select(DbTmt2Session)
        .filter_by(party_id=party_id, state=Tmt2State.WAITING.value)
        .order_by(DbTmt2Session.queued_at, DbTmt2Session.id)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_session(s) for s in db_sessions]


def get_session_revisions(
    match_ids: Iterable[TournamentMatchID],
) -> dict[TournamentMatchID, tuple[Tmt2SessionID, int]]:
    """Return ID and revision of the open session of each match, or else
    of its latest one. Matches without a session are left out.
    """
    match_ids = list(match_ids)
    if not match_ids:
        return {}

    rows = db.session.execute(
        select(DbTmt2Session.match_id, DbTmt2Session.id, DbTmt2Session.revision)
        .filter(DbTmt2Session.match_id.in_(match_ids))
        .distinct(DbTmt2Session.match_id)
        .order_by(
            DbTmt2Session.match_id,
            _is_open().desc(),
            DbTmt2Session.created_at.desc(),
            DbTmt2Session.id.desc(),
        )
    ).all()
    return {row.match_id: (row.id, row.revision) for row in rows}


# -- events --


def add_event_flush(entry: Tmt2LogEntry) -> None:
    """Add one line to the connector log."""
    db.session.add(
        DbTmt2Event(
            entry.id,
            entry.party_id,
            _naive_utc(entry.occurred_at),
            entry.kind,
            entry.message,
            session_id=entry.session_id,
            match_id=entry.match_id,
            is_error=entry.is_error,
            duration_ms=entry.duration_ms,
        )
    )
    db.session.flush()


def get_event_page(
    party_id: PartyID,
    *,
    errors_only: bool = False,
    before: UUID | None = None,
    limit: int = EVENT_PAGE_SIZE,
) -> list[Tmt2LogEntry]:
    """Return log lines of the party, newest first.

    `before` is the ID of the last line of the previous page. An ID that
    is unknown to the party, or purged, gives an empty page.
    """
    stmt = select(DbTmt2Event).filter_by(party_id=party_id)
    if errors_only:
        stmt = stmt.filter(DbTmt2Event.is_error.is_(True))

    if before is not None:
        anchor = db.session.execute(
            select(DbTmt2Event.occurred_at, DbTmt2Event.id).filter_by(
                party_id=party_id, id=before
            )
        ).one_or_none()
        if anchor is None:
            return []
        stmt = stmt.filter(
            tuple_(DbTmt2Event.occurred_at, DbTmt2Event.id)
            < tuple_(anchor.occurred_at, anchor.id)
        )

    db_events = db.session.scalars(
        stmt.order_by(DbTmt2Event.occurred_at.desc(), DbTmt2Event.id.desc())
        .limit(limit)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_log_entry(e) for e in db_events]


def has_recent_error(
    party_id: PartyID,
    session_id: Tmt2SessionID | None,
    kind: str,
    message: str,
    since: datetime,
) -> bool:
    """Tell if the same error of the session was logged at `since` or later."""
    event_id = db.session.scalar(
        select(DbTmt2Event.id)
        .filter_by(
            party_id=party_id,
            session_id=session_id,
            kind=kind,
            message=message,
        )
        .filter(
            DbTmt2Event.is_error.is_(True),
            DbTmt2Event.occurred_at >= _naive_utc(since),
        )
        .limit(1)
    )
    return event_id is not None


def purge_events_before(
    cutoff: datetime, *, party_id: PartyID | None = None
) -> int:
    """Delete log lines older than `cutoff` and return their number."""
    stmt = delete(DbTmt2Event).filter(
        DbTmt2Event.occurred_at < _naive_utc(cutoff)
    )
    if party_id is not None:
        stmt = stmt.filter(DbTmt2Event.party_id == party_id)

    return len(db.session.execute(stmt.returning(DbTmt2Event.id)).all())


# -- health --


def find_health(party_id: PartyID) -> Tmt2Health | None:
    """Return the health values of the party, or `None` if not found."""
    db_health = db.session.get(DbTmt2Health, party_id, populate_existing=True)
    if db_health is None:
        return None
    return _db_entity_to_health(db_health)


def lock_health(party_id: PartyID) -> Tmt2Health | None:
    """Return the health values with a row lock, or `None`.

    Never hold this lock together with another one.
    """
    db_health = db.session.execute(
        select(DbTmt2Health)
        .filter_by(party_id=party_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if db_health is None:
        return None
    return _db_entity_to_health(db_health)


def merge_health_flush(party_id: PartyID, **changes: Any) -> None:
    """Set the given health values and leave the others as they are.

    The row is created if it is missing. Raise `ValueError` on an unknown
    column; nothing is written then.
    """
    unknown = changes.keys() - _HEALTH_COLUMNS
    if unknown:
        raise ValueError(
            'Unknown health columns: ' + ', '.join(sorted(unknown))
        )

    values = {
        name: _naive_utc(value) if isinstance(value, datetime) else value
        for name, value in changes.items()
    }
    stmt = insert(DbTmt2Health).values(party_id=party_id, **values)
    if values:
        stmt = stmt.on_conflict_do_update(
            index_elements=['party_id'], set_=values
        )
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=['party_id'])

    db.session.execute(stmt)
    db.session.flush()


# -- simulator matches --


def create_sim_match_flush(sim_match: Tmt2SimMatch) -> None:
    """Insert a match of the simulator."""
    db.session.add(
        DbTmt2SimMatch(
            sim_match.id,
            sim_match.party_id,
            sim_match.passthrough,
            list(sim_match.payload_maps),
            sim_match.team_a_name,
            sim_match.team_b_name,
            sim_match.port,
            sim_match.state,
            _naive_utc(sim_match.created_at),
            is_stopped=sim_match.is_stopped,
            maps=_series_maps_to_json(sim_match.maps),
            auto_next_at=_naive_utc_or_none(sim_match.auto_next_at),
        )
    )
    db.session.flush()


def find_sim_match(sim_match_id: UUID) -> Tmt2SimMatch | None:
    """Return the simulator match, or `None` if not found."""
    db_match = db.session.get(
        DbTmt2SimMatch, sim_match_id, populate_existing=True
    )
    if db_match is None:
        return None
    return _db_entity_to_sim_match(db_match)


def lock_sim_match(sim_match_id: UUID) -> Tmt2SimMatch | None:
    """Return the simulator match with a row lock, or `None`."""
    db_match = db.session.execute(
        select(DbTmt2SimMatch)
        .filter_by(id=sim_match_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if db_match is None:
        return None
    return _db_entity_to_sim_match(db_match)


def get_sim_matches(
    party_id: PartyID, *, passthrough: str | None = None
) -> list[Tmt2SimMatch]:
    """Return the simulator matches of the party, oldest first."""
    stmt = select(DbTmt2SimMatch).filter_by(party_id=party_id)
    if passthrough is not None:
        stmt = stmt.filter_by(passthrough=passthrough)

    db_matches = db.session.scalars(
        stmt.order_by(
            DbTmt2SimMatch.created_at, DbTmt2SimMatch.id
        ).execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_sim_match(m) for m in db_matches]


def update_sim_match_flush(sim_match: Tmt2SimMatch) -> None:
    """Store the changed state of a simulator match.

    Raise `ValueError` if the match is unknown.
    """
    db_match = db.session.get(
        DbTmt2SimMatch, sim_match.id, populate_existing=True
    )
    if db_match is None:
        raise ValueError(f'Unknown simulator match ID "{sim_match.id}"')

    db_match.port = sim_match.port
    db_match.state = sim_match.state
    db_match.is_stopped = sim_match.is_stopped
    db_match.maps = _series_maps_to_json(sim_match.maps)
    db_match.auto_next_at = _naive_utc_or_none(sim_match.auto_next_at)
    db.session.flush()


def delete_sim_match_flush(sim_match_id: UUID) -> None:
    """Remove a simulator match."""
    db.session.execute(delete(DbTmt2SimMatch).filter_by(id=sim_match_id))
    db.session.flush()


# -- helpers --


def _is_closed_with_server():
    return and_(
        DbTmt2Session.state == Tmt2State.CLOSED.value,
        DbTmt2Session.tmt_match_id.is_not(None),
    )


def _is_open():
    return DbTmt2Session.state != Tmt2State.CLOSED.value


def _get_sessions(*conditions) -> list[Tmt2Session]:
    db_sessions = db.session.scalars(
        select(DbTmt2Session)
        .filter(*conditions)
        .order_by(DbTmt2Session.created_at, DbTmt2Session.id)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_session(s) for s in db_sessions]


def _lock_db_settings(party_id: PartyID) -> DbTmt2PartySettings | None:
    return db.session.execute(
        select(DbTmt2PartySettings)
        .filter_by(party_id=party_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _lock_db_session(session_id: Tmt2SessionID) -> DbTmt2Session | None:
    return db.session.execute(
        select(DbTmt2Session)
        .filter_by(id=session_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _apply_session_values(
    db_session: DbTmt2Session, session: Tmt2Session
) -> None:
    """Copy the columns that both insert and update write alike."""
    db_session.problem = (
        session.problem.value if session.problem is not None else None
    )
    db_session.steps = [
        {
            'kind': step.kind.value,
            'side': step.side.value if step.side is not None else None,
            'map_name': step.map_name,
            'drawn': step.drawn,
        }
        for step in session.steps
    ]
    db_session.step_deadline = _naive_utc_or_none(session.step_deadline)
    db_session.confirmed_at_a = _naive_utc_or_none(session.confirmed_at_a)
    db_session.confirmed_at_b = _naive_utc_or_none(session.confirmed_at_b)
    db_session.ready_check_since = _naive_utc_or_none(session.ready_check_since)
    db_session.alerted_at = _naive_utc_or_none(session.alerted_at)
    db_session.queued_at = _naive_utc_or_none(session.queued_at)
    db_session.webhook_token_hash = session.webhook_token_hash
    db_session.tmt_match_id = session.tmt_match_id
    db_session.server_ip = session.server_ip
    db_session.server_port = session.server_port
    db_session.server_password = session.server_password
    db_session.assigned_at = _naive_utc_or_none(session.assigned_at)
    db_session.live_at = _naive_utc_or_none(session.live_at)
    db_session.polled_at = _naive_utc_or_none(session.polled_at)
    db_session.maps = _series_maps_to_json(session.maps)
    db_session.attempts = session.attempts
    db_session.next_attempt_at = _naive_utc_or_none(session.next_attempt_at)
    db_session.last_error = session.last_error
    db_session.release_pending = session.release_pending
    db_session.updated_at = _naive_utc(session.updated_at)
    db_session.closed_reason = session.closed_reason


def _violated_constraint(error: IntegrityError) -> str | None:
    """Return the name of the violated constraint or unique index.

    psycopg carries it on `diag`, not on the exception itself.
    """
    diag = getattr(error.orig, 'diag', None)
    return diag.constraint_name if diag is not None else None


def _naive_utc(value: datetime) -> datetime:
    """Return the moment as naive UTC.

    An aware value would otherwise be shifted by the session time zone on
    its way into a naive column.
    """
    if value.tzinfo is None:
        return value

    return value.astimezone(UTC).replace(tzinfo=None)


def _naive_utc_or_none(value: datetime | None) -> datetime | None:
    return _naive_utc(value) if value is not None else None


def _series_maps_to_json(maps: Iterable[SeriesMap]) -> list[dict[str, Any]]:
    return [
        {
            'map_name': m.map_name,
            'score_a': m.score_a,
            'score_b': m.score_b,
            'state': m.state,
        }
        for m in maps
    ]


def _json_to_series_maps(
    values: list[dict[str, Any]],
) -> tuple[SeriesMap, ...]:
    return tuple(SeriesMap(**value) for value in values)


def _db_entity_to_settings(
    db_settings: DbTmt2PartySettings,
) -> Tmt2PartySettings:
    return Tmt2PartySettings(
        party_id=db_settings.party_id,
        mode=Tmt2Mode(db_settings.mode),
        base_url=db_settings.base_url,
        access_token=db_settings.access_token,
        webhook_base_url=db_settings.webhook_base_url,
        log_address=db_settings.log_address,
        bot_user_id=db_settings.bot_user_id,
        sim_answer=SimAnswer(db_settings.sim_answer),
        sim_server_count=db_settings.sim_server_count,
        sim_auto=db_settings.sim_auto,
        revision=db_settings.revision,
        updated_at=db_settings.updated_at,
        updated_by=db_settings.updated_by,
    )


def _db_entity_to_session(db_session: DbTmt2Session) -> Tmt2Session:
    return Tmt2Session(
        id=db_session.id,
        party_id=db_session.party_id,
        tournament_id=db_session.tournament_id,
        match_id=db_session.match_id,
        pairing_generation=db_session.pairing_generation,
        contestant_a_id=db_session.contestant_a_id,
        contestant_b_id=db_session.contestant_b_id,
        mode=Tmt2Mode(db_session.mode),
        state=Tmt2State(db_session.state),
        problem=(
            Tmt2Problem(db_session.problem)
            if db_session.problem is not None
            else None
        ),
        revision=db_session.revision,
        best_of=db_session.best_of,
        map_pool=tuple(db_session.map_pool),
        start_side=MatchSide(db_session.start_side),
        steps=tuple(
            VetoStep(
                kind=VetoKind(step['kind']),
                side=(
                    MatchSide(step['side'])
                    if step['side'] is not None
                    else None
                ),
                map_name=step['map_name'],
                drawn=step['drawn'],
            )
            for step in db_session.steps
        ),
        step_deadline=db_session.step_deadline,
        confirmed_at_a=db_session.confirmed_at_a,
        confirmed_at_b=db_session.confirmed_at_b,
        ready_check_since=db_session.ready_check_since,
        alerted_at=db_session.alerted_at,
        queued_at=db_session.queued_at,
        webhook_token_hash=db_session.webhook_token_hash,
        tmt_match_id=db_session.tmt_match_id,
        server_ip=db_session.server_ip,
        server_port=db_session.server_port,
        server_password=db_session.server_password,
        assigned_at=db_session.assigned_at,
        live_at=db_session.live_at,
        polled_at=db_session.polled_at,
        maps=_json_to_series_maps(db_session.maps),
        attempts=db_session.attempts,
        next_attempt_at=db_session.next_attempt_at,
        last_error=db_session.last_error,
        release_pending=db_session.release_pending,
        created_at=db_session.created_at,
        updated_at=db_session.updated_at,
        closed_reason=db_session.closed_reason,
    )


def _db_entity_to_log_entry(db_event: DbTmt2Event) -> Tmt2LogEntry:
    return Tmt2LogEntry(
        id=db_event.id,
        party_id=db_event.party_id,
        session_id=db_event.session_id,
        match_id=db_event.match_id,
        occurred_at=db_event.occurred_at,
        kind=db_event.kind,
        is_error=db_event.is_error,
        message=db_event.message,
        duration_ms=db_event.duration_ms,
    )


def _db_entity_to_health(db_health: DbTmt2Health) -> Tmt2Health:
    return Tmt2Health(
        party_id=db_health.party_id,
        **{name: getattr(db_health, name) for name in _HEALTH_COLUMNS},
    )


def _db_entity_to_sim_match(db_match: DbTmt2SimMatch) -> Tmt2SimMatch:
    return Tmt2SimMatch(
        id=db_match.id,
        party_id=db_match.party_id,
        passthrough=db_match.passthrough,
        payload_maps=tuple(db_match.payload_maps),
        team_a_name=db_match.team_a_name,
        team_b_name=db_match.team_b_name,
        port=db_match.port,
        state=db_match.state,
        is_stopped=db_match.is_stopped,
        maps=_json_to_series_maps(db_match.maps),
        auto_next_at=db_match.auto_next_at,
        created_at=db_match.created_at,
    )
