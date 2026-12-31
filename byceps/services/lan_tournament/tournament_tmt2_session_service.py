"""
byceps.services.lan_tournament.tournament_tmt2_session_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Server sessions: start, map veto, ready check and orga actions.

Every mutation locks the tournament row, then the match, then the session,
and decides on values read after those locks. No backend is called here.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, UTC
from functools import partial
import importlib
from random import SystemRandom
from typing import Any

import structlog

from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    tournament_dispute_service,
    tournament_match_service,
    tournament_readiness_authorization_service as authority,
    tournament_repository,
    tournament_tmt2_repository as repository,
)
from .models.bracket import Bracket
from .models.game_format import GameFormat
from .models.match_readiness import derive_match_readiness
from .models.tmt2 import (
    Tmt2Mode,
    Tmt2Problem,
    Tmt2Session,
    Tmt2SessionID,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import (
    MatchSide,
    TournamentMatch,
    TournamentMatchID,
)
from .models.tournament_status import TournamentStatus
from .tournament_domain_service import game_format_for_phase
from .tournament_log_service import create_log_entry
from .tournament_tmt2_domain_service import (
    MAP_POOL_TOO_SMALL_ERROR,
    SERIES_LENGTHS,
    VETO_FINISHED_ERROR,
    apply_step,
    best_of_for_match,
    current_step,
    draw_maps,
    free_maps,
    maps_score,
    parse_map_pool,
    plan_veto,
    release_not_before,
    step_limit,
)


log = structlog.get_logger()


NO_SESSION_ERROR = 'The server connector is not active for this match.'
NOT_ALLOWED_ERROR = 'You are not allowed to do this for that team.'
NOT_ONGOING_ERROR = 'The tournament is not running.'
MATCH_DECIDED_ERROR = 'The match already has a result.'
PAIRING_CHANGED_ERROR = 'The pairing of this match has changed.'
STALE_SESSION_ERROR = 'The match changed meanwhile. Reload and try again.'
NOT_YOUR_TURN_ERROR = 'It is not your turn.'
STEP_DONE_ERROR = 'This veto step is already done.'
TIME_UP_ERROR = 'The time for this veto step is up.'
NO_READY_CHECK_ERROR = 'There is no ready check for this match.'
MATCH_RUNNING_ERROR = 'The match is already running. Please ask an orga.'
NOTHING_TO_RETRY_ERROR = 'There is nothing to try again for this match.'
NOTHING_TO_RELEASE_ERROR = 'There is no server to release for this match.'
NO_RESTART_ERROR = 'The map veto cannot be restarted now.'
NOTHING_TO_DISMISS_ERROR = 'There is nothing to dismiss for this match.'
NO_UNCLEAR_RESULT_ERROR = 'There is no unclear result for this match.'
NO_MAP_WINNER_ERROR = 'The maps do not name a winner.'
SERIES_ERROR = 'The TMT2 connector plays a best of 1, 3 or 5.'
TOO_MANY_WITHDRAWALS_ERROR = (
    'You have taken back your ready mark too often. Please ask an orga.'
)

# Withdrawals of one side per match and pairing, once it had a server.
MAX_WITHDRAWALS = 3

CLOSED_REVOKED = 'revoked'
CLOSED_PAUSED = 'paused'
CLOSED_STOPPED = 'stopped'
CLOSED_DISABLED = 'disabled'
CLOSED_TAKEN_OVER = 'taken_over'
CLOSED_DISMISSED = 'dismissed'
CLOSED_ACCEPTED = 'accepted'

# Set on an open session: its release was caused by a player.
PLAYER_RELEASE = 'player_release'

# The connector leaves such a match alone for as long as the pairing lasts.
_HANDS_OFF = frozenset({CLOSED_TAKEN_OVER, CLOSED_DISMISSED})

_SERVER_STATES = frozenset(
    {
        Tmt2State.WAITING,
        Tmt2State.ASSIGNED,
        Tmt2State.LIVE,
        Tmt2State.FINISHED,
        Tmt2State.FAILED,
        Tmt2State.NEEDS_ORGA,
    }
)
_UNPLAYED_STATES = frozenset(
    {
        Tmt2State.VETO,
        Tmt2State.READY_CHECK,
        Tmt2State.WAITING,
        Tmt2State.ASSIGNED,
    }
)
_PLAYER_WITHDRAWABLE = frozenset(
    {Tmt2State.READY_CHECK, Tmt2State.WAITING, Tmt2State.ASSIGNED}
)
_RESTARTABLE = frozenset(Tmt2State) - {
    Tmt2State.LIVE,
    Tmt2State.FINISHED,
    Tmt2State.CLOSED,
}
# Problems with the result of a played match; a retry enters it again.
_RESULT_PROBLEMS = frozenset(
    {
        Tmt2Problem.UNCLEAR_RESULT,
        Tmt2Problem.ALREADY_DECIDED,
        Tmt2Problem.LOCKED,
        Tmt2Problem.REFUSED,
    }
)

_rng = SystemRandom()


type _Effects = list[Callable[[], None]]


# -- start --


def start_if_ready(
    match_id: TournamentMatchID,
) -> Result[Tmt2SessionID | None, str]:
    """Open a session if the connector can take over the match.

    Return `Ok(None)` if nothing was started, which includes a match that
    has a session already.
    """
    match = tournament_repository.find_match(match_id)
    if match is None:
        return Ok(None)

    tournament = tournament_repository.find_tournament(match.tournament_id)
    if (
        tournament is None
        or not tournament.details.tmt2_enabled
        or tournament.tournament_status != TournamentStatus.ONGOING
        or repository.find_open_session_for_match(match.id) is not None
    ):
        return Ok(None)

    def operation(effects: _Effects) -> Result[Tmt2SessionID | None, str]:
        return _start_locked(match.id, tournament.id, effects)

    return _transaction(operation)


def _start_locked(
    match_id: TournamentMatchID,
    tournament_id: TournamentID,
    effects: _Effects,
) -> Result[Tmt2SessionID | None, str]:
    _lock_match(match_id, tournament_id)
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    match = tournament_repository.find_match_fresh(match_id)
    if match is None:
        return Ok(None)

    settings = repository.find_settings(tournament.party_id)
    if (
        settings is None
        or not tournament.details.tmt2_enabled
        or tournament.tournament_status != TournamentStatus.ONGOING
        or game_format_for_phase(tournament, match.phase)
        != GameFormat.ONE_V_ONE
        or match.confirmed_by is not None
        or repository.find_open_session_for_match(match.id) is not None
        or _is_handed_off(match)
    ):
        return Ok(None)

    contestants = tournament_repository.get_contestants_for_match(match.id)
    pairing = tournament_repository.get_match_pairing(match.id)
    readiness = derive_match_readiness(
        match, contestants, pairing=pairing, supports_readiness=True
    )
    if pairing is None or set(readiness.ready_sides) != set(MatchSide):
        return Ok(None)

    locks = tournament_dispute_service.get_locks_for_tournament(tournament.id)
    if match.id in locks:
        return Ok(None)

    rows = {str(c.team_id or c.participant_id): c.id for c in contestants}
    now = _now()
    session = Tmt2Session(
        id=Tmt2SessionID(generate_uuid7()),
        party_id=tournament.party_id,
        tournament_id=tournament.id,
        match_id=match.id,
        pairing_generation=match.pairing_generation,
        contestant_a_id=rows[str(pairing.side_a.id)],
        contestant_b_id=rows[str(pairing.side_b.id)],
        mode=settings.mode,
        state=Tmt2State.VETO,
        problem=None,
        revision=1,
        best_of=1,
        map_pool=(),
        start_side=MatchSide.A,
        steps=(),
        step_deadline=None,
        confirmed_at_a=None,
        confirmed_at_b=None,
        ready_check_since=None,
        alerted_at=None,
        queued_at=None,
        webhook_token_hash=None,
        tmt_match_id=None,
        server_ip=None,
        server_port=None,
        server_password=None,
        assigned_at=None,
        live_at=None,
        polled_at=None,
        maps=(),
        attempts=0,
        next_attempt_at=None,
        last_error=None,
        release_pending=False,
        created_at=now,
        updated_at=now,
        closed_reason=None,
    )
    planned = _with_fresh_veto(session, tournament, match, now)
    if planned.is_err():
        return Err(planned.unwrap_err())
    session = planned.unwrap()

    if not repository.create_session_flush(session):
        return Ok(None)

    mail = session.state != Tmt2State.VETO or not any(
        data.get('state') == Tmt2State.VETO.value
        for data in audit_history('tmt2-started', session)
    )
    _audit('tmt2-started', session, None, {'state': session.state.value})
    effects.append(lambda: _ensure_tick(session.party_id))
    _announce(effects, session, mail=mail)
    return Ok(session.id)


def _is_handed_off(match: TournamentMatch) -> bool:
    """Tell if an orga took the match away from the connector."""
    revisions = repository.get_session_revisions([match.id])
    if match.id not in revisions:
        return False

    latest = repository.find_session(revisions[match.id][0])
    return (
        latest is not None
        and latest.closed_reason in _HANDS_OFF
        and latest.pairing_generation == match.pairing_generation
    )


def _with_fresh_veto(
    session: Tmt2Session,
    tournament: Tournament,
    match: TournamentMatch,
    now: datetime,
) -> Result[Tmt2Session, str]:
    """Draw the start side and open the veto, or draw the maps at once."""
    matches = tournament_repository.get_matches_for_tournament_ordered_fresh(
        tournament.id
    )
    last_round = max(
        (
            m.round
            for m in matches
            if m.phase == match.phase
            and m.bracket in (None, Bracket.WINNERS)
            and m.round is not None
        ),
        default=None,
    )
    best_of = best_of_for_match(match, tournament, last_round)
    if best_of not in SERIES_LENGTHS:
        return Err(SERIES_ERROR)

    parsed = parse_map_pool(tournament.details.map_pool)
    if parsed.is_err():
        return Err(parsed.unwrap_err())
    pool = parsed.unwrap()
    if len(pool) < best_of:
        return Err(MAP_POOL_TOO_SMALL_ERROR)

    start_side = _rng.choice((MatchSide.A, MatchSide.B))
    if tournament.details.map_veto:
        steps = plan_veto(best_of, pool, start_side)
    else:
        drawn = draw_maps(best_of, pool, _rng)
        steps = tuple(
            VetoStep(
                kind=VetoKind.DECIDER if i == best_of - 1 else VetoKind.PICK,
                side=None,
                map_name=name,
                drawn=True,
            )
            for i, name in enumerate(drawn)
        )

    session = replace(
        session,
        best_of=best_of,
        map_pool=pool,
        start_side=start_side,
        state=Tmt2State.VETO,
    )
    return Ok(_after_step(session, steps, tournament, now))


def _after_step(
    session: Tmt2Session,
    steps: tuple[VetoStep, ...],
    tournament: Tournament,
    now: datetime,
) -> Tmt2Session:
    """Set the next deadline, or open the ready check after the last step."""
    if current_step(steps) is not None:
        return replace(
            session,
            state=Tmt2State.VETO,
            steps=steps,
            step_deadline=now + step_limit(tournament.details, steps),
            ready_check_since=None,
        )

    return replace(
        session,
        state=Tmt2State.READY_CHECK,
        steps=steps,
        step_deadline=None,
        ready_check_since=now,
    )


# -- map veto --


def choose_map(
    match_id: TournamentMatchID,
    side: MatchSide,
    map_name: str,
    expected_step: int,
    initiator_id: UserID,
) -> Result[None, str]:
    """Ban or pick a map for the side whose turn it is."""

    def operation(effects: _Effects) -> Result[None, str]:
        locked = _lock_for_side(match_id, side, initiator_id)
        if locked.is_err():
            return Err(locked.unwrap_err())
        session, tournament, role = locked.unwrap()

        if session.state != Tmt2State.VETO:
            return Err(VETO_FINISHED_ERROR)

        done = sum(1 for step in session.steps if step.map_name is not None)
        if expected_step != done:
            return Err(STEP_DONE_ERROR)

        step = current_step(session.steps)
        if step is None or step.side != side:
            return Err(NOT_YOUR_TURN_ERROR)

        now = _now()
        if session.step_deadline is not None and now > session.step_deadline:
            return Err(TIME_UP_ERROR)

        applied = apply_step(
            session.steps, map_name, pool=session.map_pool, drawn=False
        )
        if applied.is_err():
            return Err(applied.unwrap_err())

        stored = _store(
            _after_step(session, applied.unwrap(), tournament, now), now
        )
        if stored.is_err():
            return Err(stored.unwrap_err())
        session = stored.unwrap()

        _audit(
            'tmt2-map-chosen',
            session,
            initiator_id,
            {'side': side.value, 'actor_role': role, 'map_name': map_name},
        )
        _announce(effects, session, mail=_opens_ready_check(session))
        return Ok(None)

    return _transaction(operation)


def expire_step(session_id: Tmt2SessionID, now: datetime) -> Result[bool, str]:
    """Draw a map for an overdue veto step.

    Return `False` if no step of the session is overdue.
    """
    now = _naive_utc(now)
    found = repository.find_session(session_id)
    if found is None or not _is_overdue(found, now):
        return Ok(False)

    def operation(effects: _Effects) -> Result[bool, str]:
        session = _lock_session(found)
        if session is None or not _is_overdue(session, now):
            return Ok(False)

        tournament = tournament_repository.get_tournament_for_update(
            session.tournament_id
        )
        if _check_match(session, tournament).is_err():
            return Ok(False)

        step = current_step(session.steps)
        map_name = _rng.choice(free_maps(session.steps, session.map_pool))
        applied = apply_step(
            session.steps, map_name, pool=session.map_pool, drawn=True
        )
        if applied.is_err() or step is None or step.side is None:
            return Ok(False)

        stored = _store(
            _after_step(session, applied.unwrap(), tournament, now), now
        )
        if stored.is_err():
            return Err(stored.unwrap_err())
        session = stored.unwrap()

        _audit(
            'tmt2-map-drawn',
            session,
            None,
            {'side': step.side.value, 'map_name': map_name},
        )
        _announce(effects, session, mail=_opens_ready_check(session))
        return Ok(True)

    return _transaction(operation)


def _opens_ready_check(session: Tmt2Session) -> bool:
    return session.state == Tmt2State.READY_CHECK


def _is_overdue(session: Tmt2Session, now: datetime) -> bool:
    return (
        session.state == Tmt2State.VETO
        and session.step_deadline is not None
        and session.step_deadline <= now
    )


# -- ready check --


def confirm_ready(
    match_id: TournamentMatchID, side: MatchSide, initiator_id: UserID
) -> Result[None, str]:
    """Confirm a side as ready; the second side queues for a server."""

    def operation(effects: _Effects) -> Result[None, str]:
        locked = _lock_for_side(match_id, side, initiator_id)
        if locked.is_err():
            return Err(locked.unwrap_err())
        session, _, role = locked.unwrap()

        confirmed = _confirmed_at(session, side) is not None
        if session.state != Tmt2State.READY_CHECK:
            if confirmed and session.state in (
                Tmt2State.WAITING,
                Tmt2State.ASSIGNED,
                Tmt2State.LIVE,
                Tmt2State.FINISHED,
            ):
                return Ok(None)
            return Err(NO_READY_CHECK_ERROR)
        if confirmed:
            return Ok(None)

        now = _now()
        session = _with_mark(session, side, now)
        if session.confirmed_at_a and session.confirmed_at_b:
            session = replace(
                session,
                state=Tmt2State.WAITING,
                queued_at=now,
                problem=None,
                alerted_at=None,
                attempts=0,
                next_attempt_at=None,
                last_error=None,
            )

        stored = _store(session, now)
        if stored.is_err():
            return Err(stored.unwrap_err())
        session = stored.unwrap()

        _audit(
            'tmt2-ready-confirmed',
            session,
            initiator_id,
            {'side': side.value, 'actor_role': role},
        )
        _announce(effects, session, mail=False)
        return Ok(None)

    return _transaction(operation)


def withdraw_ready(
    match_id: TournamentMatchID, side: MatchSide, initiator_id: UserID
) -> Result[None, str]:
    """Take back the confirmation of a side before the match runs.

    The maps stay. A queue place or a server is released.
    """

    def operation(effects: _Effects) -> Result[None, str]:
        locked = _lock_for_side(match_id, side, initiator_id)
        if locked.is_err():
            return Err(locked.unwrap_err())
        session, _, role = locked.unwrap()

        if session.state in (Tmt2State.LIVE, Tmt2State.FINISHED):
            return Err(MATCH_RUNNING_ERROR)
        if session.state not in _PLAYER_WITHDRAWABLE:
            return Err(NO_READY_CHECK_ERROR)
        if _confirmed_at(session, side) is None:
            return Ok(None)

        assigned = _had_server(session)
        if assigned and role != 'orga' and _is_at_limit(session, side):
            return Err(TOO_MANY_WITHDRAWALS_ERROR)

        now = _now()
        changed = _back_to_ready_check(session, side, now)
        if role != 'orga':
            changed = _caused_by_player(session, changed)
        stored = _store(changed, now)
        if stored.is_err():
            return Err(stored.unwrap_err())
        session = stored.unwrap()

        data: dict[str, Any] = {'side': side.value, 'actor_role': role}
        if assigned:
            data['after_assignment'] = True
        _audit('tmt2-ready-withdrawn', session, initiator_id, data)
        _announce(effects, session, mail=False)
        return Ok(None)

    return _transaction(operation)


def _confirmed_at(session: Tmt2Session, side: MatchSide) -> datetime | None:
    if side == MatchSide.A:
        return session.confirmed_at_a
    return session.confirmed_at_b


def _with_mark(
    session: Tmt2Session, side: MatchSide, at: datetime | None
) -> Tmt2Session:
    if side == MatchSide.A:
        return replace(session, confirmed_at_a=at)
    return replace(session, confirmed_at_b=at)


def _back_to_ready_check(
    session: Tmt2Session, side: MatchSide | None, now: datetime
) -> Tmt2Session:
    """Open the ready check again with the same maps.

    `side` loses its confirmation; `None` takes both. The reconciler
    releases the server while `release_pending` is set.
    """
    session = replace(
        session,
        release_pending=_needs_release(session),
        closed_reason=None,
        state=Tmt2State.READY_CHECK,
        problem=None,
        alerted_at=None,
        ready_check_since=now,
        queued_at=None,
        assigned_at=None,
        live_at=None,
        polled_at=None,
        maps=(),
        attempts=0,
        next_attempt_at=None,
        last_error=None,
    )
    if side is None:
        return replace(session, confirmed_at_a=None, confirmed_at_b=None)
    return _with_mark(session, side, None)


def awaits_player_release(session: Tmt2Session) -> bool:
    """Tell if the server must be asked before a player's release."""
    return (
        session.state != Tmt2State.CLOSED
        and session.release_pending
        and session.closed_reason == PLAYER_RELEASE
    )


def _caused_by_player(before: Tmt2Session, after: Tmt2Session) -> Tmt2Session:
    # A release an orga asked for stays unconditional.
    if not after.release_pending or (
        before.release_pending and before.closed_reason != PLAYER_RELEASE
    ):
        return after
    return replace(after, closed_reason=PLAYER_RELEASE)


def audit_history(
    event_type: str, session: Tmt2Session
) -> list[dict[str, Any]]:
    """Return the audit data of the session's match and pairing."""
    return [
        data
        for data in repository.get_audit_data(
            event_type, session.tournament_id, session.match_id
        )
        if data.get('pairing_generation') == session.pairing_generation
    ]


def _had_server(session: Tmt2Session) -> bool:
    return bool(audit_history('tmt2-server-assigned', session))


def _is_at_limit(session: Tmt2Session, side: MatchSide) -> bool:
    withdrawals = sum(
        1
        for data in audit_history('tmt2-ready-withdrawn', session)
        if data.get('side') == side.value
        and data.get('after_assignment')
        and data.get('actor_role') != 'orga'
    )
    return withdrawals >= MAX_WITHDRAWALS


def _revoker_role(session: Tmt2Session, side: MatchSide) -> str | None:
    """Return who revoked the readiness of the side last, if recorded."""
    roles = [
        data.get('actor_role')
        for data in audit_history('match-ready-revoked', session)
        if data.get('side') == side.value
    ]
    return roles[-1] if roles else None


def _needs_release(session: Tmt2Session) -> bool:
    """Tell if a server, or an unclear create, may belong to the session."""
    return (
        session.release_pending
        or session.tmt_match_id is not None
        or session.state in _SERVER_STATES
    )


# -- events of the match and the tournament --


def on_revoked(match_id: TournamentMatchID, side: MatchSide) -> None:
    """React to a revoked readiness claim. Never raise.

    The veto is cancelled. After the veto the side loses its confirmation
    and the maps stay. A running or played match is left alone.
    """

    def run() -> None:
        found = repository.find_open_session_for_match(match_id)
        if found is None:
            return

        def operation(effects: _Effects) -> Result[None, str]:
            session = _lock_session(found)
            if session is None:
                return Ok(None)

            now = _now()
            if session.state == Tmt2State.VETO:
                return _close_and_audit(effects, session, CLOSED_REVOKED, now)
            if (
                session.state not in _PLAYER_WITHDRAWABLE
                and session.state != Tmt2State.FAILED
            ):
                return Ok(None)
            if (
                session.state == Tmt2State.READY_CHECK
                and _confirmed_at(session, side) is None
            ):
                return Ok(None)

            role = _revoker_role(session, side)
            assigned = _had_server(session)
            if assigned and role != 'orga' and _is_at_limit(session, side):
                return Ok(None)

            changed = _back_to_ready_check(session, side, now)
            if role != 'orga':
                changed = _caused_by_player(session, changed)
            stored = _store(changed, now)
            if stored.is_err():
                return Err(stored.unwrap_err())
            session = stored.unwrap()

            data: dict[str, Any] = {'side': side.value}
            if role is not None:
                data['actor_role'] = role
            if assigned:
                data['after_assignment'] = True
            _audit('tmt2-ready-withdrawn', session, None, data)
            _announce(effects, session, mail=False)
            return Ok(None)

        _transaction(operation)

    _never_raise('tmt2_on_revoked_failed', match_id, run)


def on_match_gone(match_id: TournamentMatchID, reason: str) -> None:
    """Close the session of a confirmed, unconfirmed or deleted match.

    Never raise.
    """

    def run() -> None:
        found = repository.find_open_session_for_match(match_id)
        if found is None:
            return

        def operation(effects: _Effects) -> Result[None, str]:
            session = _lock_session(found)
            if session is None:
                return Ok(None)
            return _close_and_audit(effects, session, reason, _now())

        _transaction(operation)

    _never_raise('tmt2_on_match_gone_failed', match_id, run)


def on_tournament_stopped(
    tournament_id: TournamentID,
    status: TournamentStatus | None,
    *,
    defer_assigned: bool = False,
    polled: Tmt2SessionID | None = None,
) -> None:
    """Close the sessions of a tournament that no longer runs. Never raise.

    A pause and a completion keep running and played matches; a completion
    also keeps the match for third place. `None` stands for a deleted
    tournament. Pause and completion can leave an assigned session to the
    reconciler, which asks the server before it ends a game:
    `defer_assigned` does so for all of them, `polled` for all but the one
    the server has just answered for.
    """

    def run() -> None:
        if status == TournamentStatus.ONGOING:
            return
        if not repository.get_open_sessions_for_tournament(tournament_id):
            return

        paused = status == TournamentStatus.PAUSED
        completed = status == TournamentStatus.COMPLETED

        def operation(effects: _Effects) -> Result[None, str]:
            tournament_repository.lock_tournament_for_update(tournament_id)
            sessions = repository.get_open_sessions_for_tournament(
                tournament_id
            )
            for found in sorted(sessions, key=lambda s: str(s.match_id)):
                session = _lock_session(found)
                if session is None or (
                    (paused or completed) and has_been_played(session)
                ):
                    continue
                if completed and _is_for_third_place(session.match_id):
                    continue
                if (paused or completed) and awaits_player_release(session):
                    # The reconciler asks the server first.
                    effects.append(partial(_request_reconcile, session.id))
                    continue
                if (
                    (paused or completed)
                    and session.state == Tmt2State.ASSIGNED
                    and (
                        defer_assigned
                        or (polled is not None and session.id != polled)
                    )
                ):
                    # The game may have started since the last poll.
                    effects.append(partial(_request_reconcile, session.id))
                    continue
                closed = _close_and_audit(
                    effects,
                    session,
                    CLOSED_PAUSED if paused else CLOSED_STOPPED,
                    _now(),
                )
                if closed.is_err():
                    return closed
            return Ok(None)

        _transaction(operation)

    _never_raise('tmt2_on_tournament_stopped_failed', tournament_id, run)


def on_connector_disabled(session_id: Tmt2SessionID) -> None:
    """Close an unplayed session after the connector was switched off.

    Never raise. The caller has asked the server about an assigned session.
    """

    def run() -> None:
        found = repository.find_session(session_id)
        if found is None:
            return

        def operation(effects: _Effects) -> Result[None, str]:
            session = _lock_session(found)
            if (
                session is None
                or not is_unplayed(session)
                or awaits_player_release(session)
            ):
                return Ok(None)
            tournament = tournament_repository.get_tournament_for_update(
                session.tournament_id
            )
            if tournament.details.tmt2_enabled:
                return Ok(None)
            return _close_and_audit(effects, session, CLOSED_DISABLED, _now())

        _transaction(operation)

    _never_raise('tmt2_on_connector_disabled_failed', session_id, run)


def _is_for_third_place(match_id: TournamentMatchID) -> bool:
    match = tournament_repository.find_match_fresh(match_id)
    return match is not None and match.bracket == Bracket.THIRD_PLACE


def accepts_actions(tournament: Tournament, match: TournamentMatch) -> bool:
    """Tell if the server actions of the match may still be used.

    The final can complete the tournament before the match for third place
    is played.
    """
    status = tournament.tournament_status
    return status == TournamentStatus.ONGOING or (
        status == TournamentStatus.COMPLETED
        and match.bracket == Bracket.THIRD_PLACE
    )


def is_unplayed(session: Tmt2Session) -> bool:
    """Tell if the session holds no game, played result or open problem."""
    return session.state in _UNPLAYED_STATES and not has_been_played(session)


def has_been_played(session: Tmt2Session) -> bool:
    return (
        session.state in (Tmt2State.LIVE, Tmt2State.FINISHED)
        or session.live_at is not None
    )


def _never_raise(
    event: str, subject_id: object, run: Callable[[], None]
) -> None:
    try:
        run()
    except Exception as exc:
        tournament_repository.rollback_session()
        # A database error quotes its parameters, among them the password.
        log.error(event, subject_id=str(subject_id), error=type(exc).__name__)


def is_live(match_id: TournamentMatchID) -> bool:
    """Tell if the match has started on a server. Takes no lock."""
    session = repository.find_open_session_for_match(match_id)
    return session is not None and has_been_played(session)


# -- orga actions; the caller checks the authority --


def retry(session_id: Tmt2SessionID, initiator_id: UserID) -> Result[None, str]:
    """Ask for a server again, or enter the result of a played match again."""

    def change(
        session: Tmt2Session, tournament: Tournament, now: datetime
    ) -> Result[Tmt2Session, str]:
        if session.state not in (Tmt2State.FAILED, Tmt2State.NEEDS_ORGA):
            return Err(NOTHING_TO_RETRY_ERROR)
        checked = _check_match(
            session,
            tournament,
            result_only=session.problem in _RESULT_PROBLEMS,
        )
        if checked.is_err():
            return Err(checked.unwrap_err())

        again = replace(
            session,
            problem=None,
            alerted_at=None,
            attempts=0,
            next_attempt_at=None,
            last_error=None,
        )
        if session.problem in _RESULT_PROBLEMS:
            return Ok(replace(again, state=Tmt2State.FINISHED))

        return Ok(
            replace(
                again,
                state=Tmt2State.WAITING,
                queued_at=session.queued_at or now,
                release_pending=_needs_release(session),
                assigned_at=None,
                live_at=None,
                polled_at=None,
                maps=(),
            )
        )

    return _orga_action(session_id, initiator_id, 'tmt2-retry', change)


def release(
    session_id: Tmt2SessionID, initiator_id: UserID
) -> Result[None, str]:
    """End the game or leave the queue and go back to the ready check."""

    def change(
        session: Tmt2Session, tournament: Tournament, now: datetime
    ) -> Result[Tmt2Session, str]:
        if session.state not in _SERVER_STATES:
            return Err(NOTHING_TO_RELEASE_ERROR)
        return Ok(_back_to_ready_check(session, None, now))

    return _orga_action(session_id, initiator_id, 'tmt2-release', change)


def restart_veto(
    session_id: Tmt2SessionID, initiator_id: UserID
) -> Result[None, str]:
    """Release what the session holds and choose the maps anew."""

    def change(
        session: Tmt2Session, tournament: Tournament, now: datetime
    ) -> Result[Tmt2Session, str]:
        if session.state not in _RESTARTABLE:
            return Err(NO_RESTART_ERROR)
        checked = _check_match(session, tournament)
        if checked.is_err():
            return Err(checked.unwrap_err())

        return _with_fresh_veto(
            _back_to_ready_check(session, None, now),
            tournament,
            checked.unwrap(),
            now,
        )

    return _orga_action(
        session_id, initiator_id, 'tmt2-restart-veto', change, mail=True
    )


def take_over(
    session_id: Tmt2SessionID, initiator_id: UserID
) -> Result[None, str]:
    """Hand the match to the orga. A running game is not touched."""

    def change(
        session: Tmt2Session, tournament: Tournament, now: datetime
    ) -> Result[Tmt2Session, str]:
        # Only a queued or failed create can have left an unused server.
        # A game may run while a player's release waits: keep that server.
        held = (
            awaits_player_release(session) and session.tmt_match_id is not None
        )
        release_server = not held and (
            session.release_pending
            or session.state in (Tmt2State.WAITING, Tmt2State.FAILED)
        )
        return Ok(_closed(session, CLOSED_TAKEN_OVER, release_server))

    return _orga_action(session_id, initiator_id, 'tmt2-take-over', change)


def dismiss(
    session_id: Tmt2SessionID, initiator_id: UserID
) -> Result[None, str]:
    """Put away a problem.

    A missing confirmation is only cleared. A failed or unclear session is
    closed and its server released.
    """

    def change(
        session: Tmt2Session, tournament: Tournament, now: datetime
    ) -> Result[Tmt2Session, str]:
        if session.state in (Tmt2State.FAILED, Tmt2State.NEEDS_ORGA):
            return Ok(
                _closed(session, CLOSED_DISMISSED, _needs_release(session))
            )
        if session.problem is not None:
            # `alerted_at` stays, so that the orgas are not mailed again.
            return Ok(replace(session, problem=None))
        return Err(NOTHING_TO_DISMISS_ERROR)

    return _orga_action(session_id, initiator_id, 'tmt2-dismiss', change)


def accept_maps_score(
    session_id: Tmt2SessionID, initiator_id: UserID
) -> Result[None, str]:
    """Enter an unclear result by the maps won, as the orga."""
    session = repository.find_session(session_id)
    if session is None or not _is_unclear(session):
        return Err(NO_UNCLEAR_RESULT_ERROR)

    score_a, score_b = maps_score(session.maps)
    if score_a == score_b:
        return Err(NO_MAP_WINNER_ERROR)

    match = tournament_repository.find_match_fresh(session.match_id)
    if match is None or match.pairing_generation != session.pairing_generation:
        return Err(PAIRING_CHANGED_ERROR)
    ids = {
        c.id: c.team_id or c.participant_id
        for c in tournament_repository.get_contestants_for_match(match.id)
    }
    id_a = ids.get(session.contestant_a_id)
    id_b = ids.get(session.contestant_b_id)
    if id_a is None or id_b is None:
        return Err(PAIRING_CHANGED_ERROR)

    # The match service takes its own locks and commits.
    entered = tournament_match_service.admin_set_and_confirm_match(
        match.id, initiator_id, {id_a: score_a, id_b: score_b}
    )
    if entered.is_err():
        return Err(entered.unwrap_err())

    def operation(effects: _Effects) -> Result[None, str]:
        current = _lock_session(session)
        if current is not None:
            stored = _store(_closed(current, CLOSED_ACCEPTED, True), _now())
            if stored.is_err():
                return Err(stored.unwrap_err())
            _announce(effects, stored.unwrap(), mail=False)
        _audit('tmt2-accept-maps-score', session, initiator_id, {})
        return Ok(None)

    return _transaction(operation)


def _is_unclear(session: Tmt2Session) -> bool:
    return (
        session.state == Tmt2State.NEEDS_ORGA
        and session.problem == Tmt2Problem.UNCLEAR_RESULT
    )


def _orga_action(
    session_id: Tmt2SessionID,
    initiator_id: UserID,
    event_type: str,
    change: Callable[
        [Tmt2Session, Tournament, datetime], Result[Tmt2Session, str]
    ],
    *,
    mail: bool = False,
) -> Result[None, str]:
    found = repository.find_session(session_id)
    if found is None:
        return Err(NO_SESSION_ERROR)

    return _transaction(
        lambda effects: _apply_orga_action(
            effects, found, initiator_id, event_type, change, mail
        )
    )


def _apply_orga_action(
    effects: _Effects,
    found: Tmt2Session,
    initiator_id: UserID,
    event_type: str,
    change: Callable[
        [Tmt2Session, Tournament, datetime], Result[Tmt2Session, str]
    ],
    mail: bool,
) -> Result[None, str]:
    session = _lock_session(found)
    if session is None:
        return Err(NO_SESSION_ERROR)
    tournament = tournament_repository.get_tournament_for_update(
        session.tournament_id
    )

    now = _now()
    changed = change(session, tournament, now)
    if changed.is_err():
        return Err(changed.unwrap_err())
    stored = _store(changed.unwrap(), now)
    if stored.is_err():
        return Err(stored.unwrap_err())

    _audit(
        event_type,
        stored.unwrap(),
        initiator_id,
        {'state': session.state.value},
    )
    _announce(effects, stored.unwrap(), mail=mail)
    return Ok(None)


# -- shared steps --


def _transaction[T](
    operation: Callable[[_Effects], Result[T, str]],
) -> Result[T, str]:
    """Commit a successful operation, then run its effects."""
    effects: _Effects = []
    try:
        result = operation(effects)
        if result.is_err():
            tournament_repository.rollback_session()
            return result
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    for effect in effects:
        effect()
    return result


def _lock_match(
    match_id: TournamentMatchID, tournament_id: TournamentID
) -> None:
    """Lock the tournament row, then the matches, in the module's order."""
    if tournament_match_service._lock_reachable_matches(match_id) is None:
        # The match is gone; its tournament may still be there.
        tournament_repository.lock_tournament_for_update(tournament_id)


def _lock_session(found: Tmt2Session) -> Tmt2Session | None:
    """Lock all three rows. Return `None` if the session is closed now."""
    _lock_match(found.match_id, found.tournament_id)
    session = repository.lock_session(found.id)
    if session is None or session.state == Tmt2State.CLOSED:
        return None
    return session


def _lock_for_side(
    match_id: TournamentMatchID, side: MatchSide, initiator_id: UserID
) -> Result[tuple[Tmt2Session, Tournament, str], str]:
    """Lock the open session of a match for an action of one side."""
    found = repository.find_open_session_for_match(match_id)
    if found is None:
        return Err(NO_SESSION_ERROR)

    _lock_match(found.match_id, found.tournament_id)
    current = repository.find_open_session_for_match(match_id)
    session = None if current is None else repository.lock_session(current.id)
    if session is None:
        return Err(NO_SESSION_ERROR)

    tournament = tournament_repository.get_tournament_for_update(
        session.tournament_id
    )
    checked = _check_match(session, tournament)
    if checked.is_err():
        return Err(checked.unwrap_err())

    pairing = tournament_repository.get_match_pairing(session.match_id)
    if pairing is None:
        return Err(PAIRING_CHANGED_ERROR)
    authorized = authority.authorize_readiness_side(
        tournament.id, pairing, side, initiator_id
    )
    if authorized.is_err():
        return Err(NOT_ALLOWED_ERROR)

    return Ok((session, tournament, authorized.unwrap()))


def _check_match(
    session: Tmt2Session,
    tournament: Tournament,
    *,
    result_only: bool = False,
) -> Result[TournamentMatch, str]:
    """Check that the session still fits the locked tournament and match.

    `result_only` is for entering the result of a played match, which needs
    neither the connector nor a running tournament.
    """
    match = tournament_repository.find_match_fresh(session.match_id)
    if result_only:
        running = tournament_match_service.allows_result_changes(tournament)
    elif match is not None:
        running = accepts_actions(tournament, match)
    else:
        running = tournament.tournament_status == TournamentStatus.ONGOING
    if not running:
        return Err(NOT_ONGOING_ERROR)
    if not result_only and not tournament.details.tmt2_enabled:
        return Err(NO_SESSION_ERROR)

    if match is None or match.pairing_generation != session.pairing_generation:
        return Err(PAIRING_CHANGED_ERROR)
    if match.confirmed_by is not None:
        return Err(MATCH_DECIDED_ERROR)

    return Ok(match)


def _store(session: Tmt2Session, now: datetime) -> Result[Tmt2Session, str]:
    stored = repository.update_session_flush(replace(session, updated_at=now))
    if stored is None:
        return Err(STALE_SESSION_ERROR)
    return Ok(stored)


def _closed(
    session: Tmt2Session, reason: str, release_server: bool
) -> Tmt2Session:
    return replace(
        session,
        state=Tmt2State.CLOSED,
        closed_reason=reason,
        release_pending=release_server,
        problem=None,
        step_deadline=None,
        next_attempt_at=(
            release_not_before(session, _now()) if release_server else None
        ),
    )


def _close_and_audit(
    effects: _Effects,
    session: Tmt2Session,
    reason: str,
    now: datetime,
) -> Result[None, str]:
    stored = _store(_closed(session, reason, _needs_release(session)), now)
    if stored.is_err():
        return Err(stored.unwrap_err())

    _audit(
        'tmt2-session-closed',
        stored.unwrap(),
        None,
        {'state': session.state.value, 'reason': reason},
    )
    _announce(effects, stored.unwrap(), mail=False)
    return Ok(None)


def _audit(
    event_type: str,
    session: Tmt2Session,
    initiator_id: UserID | None,
    extra: dict[str, Any],
) -> None:
    data = {
        'match_id': str(session.match_id),
        'session_id': str(session.id),
        'pairing_generation': session.pairing_generation,
        **extra,
    }
    if session.mode == Tmt2Mode.SIMULATOR:
        data['simulated'] = True
    create_log_entry(
        event_type,
        session.tournament_id,
        initiator_id,
        data=data,
        commit=False,
    )


def _announce(
    effects: _Effects, session: Tmt2Session, *, mail: bool = True
) -> None:
    """Queue what follows the commit of a changed session."""
    effects.append(lambda: _request_reconcile(session.id))
    deadline = session.step_deadline
    if deadline is not None:
        effects.append(lambda: _request_reconcile(session.id, at=deadline))

    if not mail:
        return
    if session.state == Tmt2State.VETO:
        effects.append(lambda: _send_mail('send_veto_open', session))
    elif session.state == Tmt2State.READY_CHECK:
        effects.append(lambda: _send_mail('send_confirm_ready', session))


def _request_reconcile(
    session_id: Tmt2SessionID, *, at: datetime | None = None
) -> None:
    _call_later_module(
        'tournament_tmt2_reconcile_service',
        'request_reconcile',
        session_id,
        at=at,
    )


def _ensure_tick(party_id: object) -> None:
    _call_later_module(
        'tournament_tmt2_reconcile_service', 'ensure_tick', party_id
    )


def _send_mail(function_name: str, session: Tmt2Session) -> None:
    _call_later_module('tournament_tmt2_mail_service', function_name, session)


def _call_later_module(
    module_name: str, function_name: str, *args: object, **kwargs: object
) -> None:
    """Call into a module that imports this one. Never raise."""
    try:
        module = importlib.import_module(f'{__package__}.{module_name}')
        getattr(module, function_name)(*args, **kwargs)
    except Exception as exc:
        log.warning(
            'tmt2_after_commit_failed',
            function=function_name,
            error=type(exc).__name__,
        )


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
