"""
byceps.services.lan_tournament.tournament_tmt2_reconcile_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The jobs that advance server sessions: create, poll, release and enter
results. No other module creates or deletes matches on a backend.

A step reads, plans with `next_action`, calls the backend without a lock,
then locks again and applies the outcome only if the session revision is
still the one it read.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, UTC
from enum import auto, Enum
import importlib
import secrets
import time
from typing import Any

import structlog

from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.user import user_service
from byceps.util import jobqueue
from byceps.util.uuid import generate_uuid7

from . import (
    tmt2_gateway,
    tournament_dispute_service,
    tournament_match_service,
    tournament_repository,
    tournament_tmt2_domain_service as domain,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as session_service,
)
from .models.bracket import Bracket
from .models.tmt2 import (
    Tmt2GameServer,
    Tmt2Health,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2Problem,
    Tmt2RemoteMatch,
    Tmt2Session,
    Tmt2SessionID,
    Tmt2State,
)
from .models.tournament import Tournament
from .models.tournament_details import DEFAULT_READY_ALERT_MINUTES
from .models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
    TournamentMatchToContestantID,
)
from .models.tournament_participant import TournamentParticipantID
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID


log = structlog.get_logger()


MAX_STEPS = 4
BACKOFF_SECONDS = (5, 10, 20, 40, 60)
MAX_ATTEMPTS = len(BACKOFF_SECONDS)
RETRY_INTERVAL = timedelta(seconds=60)
# Keeps other jobs away while a create runs, which may take 30 seconds.
CREATE_LEASE = timedelta(seconds=90)
TICK_FAST = timedelta(seconds=5)
TICK_SLOW = timedelta(seconds=30)
TICK_OVERDUE = timedelta(seconds=60)
TICK_BUDGET_SECONDS = 60
EVENT_RETENTION = timedelta(days=14)
MAX_ORPHAN_ATTEMPTS = 1440

CLOSED_RESULT_ENTERED = 'result_entered'
CLOSED_CONFIRMED = 'confirmed'
CLOSED_MATCH_GONE = 'match_gone'
CLOSED_MODE_CHANGED = 'mode_changed'

EVENT_STATE = 'state'
EVENT_RESULT = 'result'
EVENT_PROBLEM = 'problem'

_FAST_STATES = frozenset({Tmt2State.VETO, Tmt2State.ASSIGNED, Tmt2State.LIVE})


class Action(Enum):
    NOTHING = auto()
    RELEASE = auto()
    STOP = auto()
    MATCH_GONE = auto()
    EXPIRE_STEP = auto()
    ALERT = auto()
    SWITCH_OFF = auto()
    CREATE = auto()
    READ_PASSWORD = auto()
    POLL = auto()
    ENTER_RESULT = auto()
    LET_GO = auto()


@dataclass(frozen=True, kw_only=True)
class Facts:
    """What a plan needs to know besides the session."""

    tournament_status: TournamentStatus | None  # None: the tournament is gone
    pairing_current: bool  # the match exists with the session's pairing
    match_confirmed: bool
    may_create: bool  # first in the queue
    alert_after: timedelta
    enabled: bool = True  # the connector is on for the tournament
    third_place: bool = False
    skip: frozenset[Action] = frozenset()


def next_action(session: Tmt2Session, facts: Facts, now: datetime) -> Action:
    """Return what the session needs next. No side effects."""
    for action in _candidates(session, facts, now):
        if action not in facts.skip:
            return action
    return Action.NOTHING


def _candidates(
    session: Tmt2Session, facts: Facts, now: datetime
) -> list[Action]:
    state = session.state
    due = session.next_attempt_at is None or session.next_attempt_at <= now
    release = session.release_pending and due

    if state == Tmt2State.CLOSED:
        if release:
            return [Action.RELEASE]
        return [Action.LET_GO] if _is_held(session) and _is_over(facts) else []

    actions = [Action.RELEASE] if release else []
    status = facts.tournament_status
    # A confirmed match ends the tournament; the result is compared first.
    decided = (
        state == Tmt2State.FINISHED
        and facts.pairing_current
        and facts.match_confirmed
    )
    if decided:
        return [*actions, Action.ENTER_RESULT]

    # The game of an assigned match may have started since the last poll.
    ask_first = state == Tmt2State.ASSIGNED and not release
    if not _goes_on(session, facts):
        if ask_first and status in (
            TournamentStatus.PAUSED,
            TournamentStatus.COMPLETED,
        ):
            actions.append(Action.POLL)
        return [*actions, Action.STOP]
    if not facts.pairing_current:
        return [*actions, Action.MATCH_GONE]
    if facts.match_confirmed:
        if session.problem != Tmt2Problem.ALREADY_DECIDED:
            return [*actions, Action.MATCH_GONE]
        if _needs_alert(session, facts, now):
            actions.append(Action.ALERT)
        return actions
    if not facts.enabled and session_service.is_unplayed(session):
        if ask_first:
            actions.append(Action.POLL)
        return [*actions, Action.SWITCH_OFF]

    if (
        state == Tmt2State.VETO
        and session.step_deadline is not None
        and session.step_deadline <= now
    ):
        actions.append(Action.EXPIRE_STEP)
    if _needs_alert(session, facts, now):
        actions.append(Action.ALERT)

    if session.release_pending or not due:
        return actions

    if (
        state in (Tmt2State.WAITING, Tmt2State.FAILED)
        and facts.may_create
        and facts.enabled
    ):
        actions.append(Action.CREATE)
    if state in (Tmt2State.ASSIGNED, Tmt2State.LIVE):
        if session.server_password is None and session.attempts < MAX_ATTEMPTS:
            actions.append(Action.READ_PASSWORD)
        actions.append(Action.POLL)
    if state == Tmt2State.FINISHED and status != TournamentStatus.PAUSED:
        actions.append(Action.ENTER_RESULT)

    return actions


def _is_held(session: Tmt2Session) -> bool:
    """Tell if an orga took over a match that still holds its server."""
    return (
        session.closed_reason == session_service.CLOSED_TAKEN_OVER
        and session.tmt_match_id is not None
        and not session.release_pending
    )


def _is_over(facts: Facts) -> bool:
    """Tell if nobody plays the match of a taken-over session any more."""
    status = facts.tournament_status
    return (
        not facts.pairing_current
        or facts.match_confirmed
        or status == TournamentStatus.CANCELLED
        # The match for third place may still be played after the final.
        or (status == TournamentStatus.COMPLETED and not facts.third_place)
    )


def _goes_on(session: Tmt2Session, facts: Facts) -> bool:
    """Tell if the tournament status lets the session go on."""
    status = facts.tournament_status
    if status == TournamentStatus.ONGOING:
        return True
    played = session_service.has_been_played(session)
    if status == TournamentStatus.PAUSED:
        return played
    if status == TournamentStatus.COMPLETED:
        return played or facts.third_place
    return False


def _needs_alert(session: Tmt2Session, facts: Facts, now: datetime) -> bool:
    if session.alerted_at is not None:
        return False
    if session.state in (Tmt2State.FAILED, Tmt2State.NEEDS_ORGA):
        return True
    return (
        session.state == Tmt2State.READY_CHECK
        and session.ready_check_since is not None
        and session.ready_check_since + facts.alert_after <= now
    )


# -- jobs --


def request_reconcile(
    session_id: Tmt2SessionID, *, at: datetime | None = None
) -> None:
    """Queue a reconcile of the session, at `at` if given. Never raise."""
    try:
        if at is None:
            jobqueue.enqueue(reconcile, session_id)
        else:
            jobqueue.enqueue_at(at, reconcile, session_id)
    except Exception as exc:
        log.warning(
            'tmt2_reconcile_enqueue_failed',
            session_id=str(session_id),
            error=type(exc).__name__,
        )


def reconcile(session_id: Tmt2SessionID) -> None:
    """Advance the session as far as it can go now. A job: never raise."""
    done: set[Action] = set()
    try:
        for _ in range(MAX_STEPS):
            session = repository.find_session(session_id)
            if session is None:
                break
            facts = _gather_facts(session, frozenset(done))
            action = next_action(session, facts, _now())
            # No transaction stays open over a backend call.
            tournament_repository.rollback_session()
            if action is Action.NOTHING:
                break
            done.add(action)
            answered = _HANDLERS[action](session)
            if action is Action.POLL and answered is False:
                # Without an answer a game may run: keep the session.
                done.update({Action.STOP, Action.SWITCH_OFF})
    except Exception as exc:
        tournament_repository.rollback_session()
        # A database error quotes its parameters, among them the password.
        log.error(
            'tmt2_reconcile_failed',
            session_id=str(session_id),
            error=type(exc).__name__,
        )


def release_orphan(
    party_id: PartyID, tmt_match_id: str, attempt: int = 0
) -> None:
    """Delete a backend match that no session can hold. A job: never raise."""
    try:
        settings = repository.find_settings(party_id)
        tournament_repository.rollback_session()
        if settings is None:
            return
        deleted = tmt2_gateway.for_party(settings).delete_match(tmt_match_id)
        if deleted.is_ok() or attempt >= MAX_ORPHAN_ATTEMPTS:
            return
        jobqueue.enqueue_at(
            _now() + RETRY_INTERVAL,
            release_orphan,
            party_id,
            tmt_match_id,
            attempt + 1,
        )
    except Exception as exc:
        tournament_repository.rollback_session()
        log.error(
            'tmt2_release_orphan_failed',
            party_id=str(party_id),
            error=type(exc).__name__,
        )


def _gather_facts(session: Tmt2Session, skip: frozenset[Action]) -> Facts:
    tournament = tournament_repository.find_tournament(session.tournament_id)
    match = tournament_repository.find_match_fresh(session.match_id)

    minutes = None
    enabled = True
    if tournament is not None:
        minutes = tournament.details.tmt2_ready_alert_minutes
        enabled = tournament.details.tmt2_enabled

    return Facts(
        tournament_status=(
            None if tournament is None else tournament.tournament_status
        ),
        pairing_current=(
            match is not None
            and match.pairing_generation == session.pairing_generation
        ),
        match_confirmed=match is not None and match.confirmed_by is not None,
        may_create=_may_create(session),
        alert_after=timedelta(minutes=minutes or DEFAULT_READY_ALERT_MINUTES),
        enabled=enabled,
        third_place=match is not None and match.bracket == Bracket.THIRD_PLACE,
        skip=skip,
    )


def _may_create(session: Tmt2Session) -> bool:
    """Tell if the session is next in the queue of its party."""
    if session.state not in (Tmt2State.WAITING, Tmt2State.FAILED):
        return False

    queue = [
        s
        for s in repository.get_waiting_sessions(session.party_id)
        if not s.release_pending
    ]
    if session.state == Tmt2State.WAITING:
        return bool(queue) and queue[0].id == session.id

    # A failed session keeps its place before those that came later.
    return not any(
        s.queued_at is not None
        and session.queued_at is not None
        and s.queued_at < session.queued_at
        for s in queue
    )


# -- steps without a backend --


def _stop(session: Tmt2Session) -> None:
    tournament = tournament_repository.find_tournament(session.tournament_id)
    status = None if tournament is None else tournament.tournament_status
    tournament_repository.rollback_session()
    session_service.on_tournament_stopped(
        session.tournament_id, status, polled=session.id
    )


def _match_gone(session: Tmt2Session) -> None:
    match = tournament_repository.find_match_fresh(session.match_id)
    same = (
        match is not None
        and match.pairing_generation == session.pairing_generation
    )
    tournament_repository.rollback_session()
    session_service.on_match_gone(
        session.match_id, CLOSED_CONFIRMED if same else CLOSED_MATCH_GONE
    )


def _switch_off(session: Tmt2Session) -> None:
    session_service.on_connector_disabled(session.id)


def _expire_step(session: Tmt2Session) -> None:
    session_service.expire_step(session.id, _now())


def _alert(session: Tmt2Session) -> None:
    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        problem = current.problem or Tmt2Problem.SIDE_NOT_READY
        stored = _store(replace(current, problem=problem, alerted_at=_now()))
        _audit('tmt2-problem', stored, {'problem': problem.value})
        _add_event(stored, EVENT_PROBLEM, problem.value, is_error=True)
        effects.append(lambda: _send_mail('send_orga_needed', stored))

    _transaction(operation)


def _let_go(session: Tmt2Session) -> None:
    """Release the server of a match that was taken over and is over.

    Nobody polled the match, so a played one counts as ended just now.
    """
    match = tournament_repository.find_match_fresh(session.match_id)
    played = (
        match is not None
        and match.pairing_generation == session.pairing_generation
        and match.confirmed_by is not None
    )
    tournament_repository.rollback_session()

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        _store(
            replace(
                current,
                release_pending=True,
                next_attempt_at=(
                    _now() + domain.RELEASE_DELAY if played else None
                ),
            )
        )

    _transaction(operation)


# -- release --


def _release(session: Tmt2Session) -> None:
    settings = repository.find_settings(session.party_id)
    tournament_repository.rollback_session()

    # A match of the other backend cannot be reached now: the release waits
    # until that mode is active again.
    if settings is None or settings.mode != session.mode:
        return

    tmt_match_id = session.tmt_match_id
    gateway = tmt2_gateway.for_party(settings)
    if tmt_match_id is None:
        found = gateway.find_match_by_passthrough(
            domain.passthrough_for(session.id), session=session
        )
        if found.is_err():
            _release_failed(session, found.unwrap_err())
            return
        remote = found.unwrap()
        tmt_match_id = None if remote is None else remote.tmt_match_id
    if tmt_match_id is not None and session_service.awaits_player_release(
        session
    ):
        fetched = gateway.get_match(tmt_match_id, session=session)
        if fetched.is_ok():
            if _has_game(fetched.unwrap()):
                _keep_server(session, fetched.unwrap())
                return
        elif fetched.unwrap_err() != tmt2_gateway.Tmt2Error.NOT_FOUND:
            _release_failed(session, fetched.unwrap_err())
            return
    if tmt_match_id is not None:
        deleted = gateway.delete_match(tmt_match_id, session=session)
        if deleted.is_err():
            _release_failed(session, deleted.unwrap_err())
            return

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        released = domain.without_server(current)
        if released.closed_reason == session_service.PLAYER_RELEASE:
            released = replace(released, closed_reason=None)
        stored = _store(released)
        if tmt_match_id is not None:
            _audit('tmt2-server-released', stored, {})
            _wake_queue(effects, stored)

    _transaction(operation)


def _has_game(remote: Tmt2RemoteMatch) -> bool:
    """Tell if a map has started or the match is finished."""
    return remote.state == 'FINISHED' or any(
        m.state != 'NEXT' for m in remote.maps
    )


def _keep_server(session: Tmt2Session, remote: Tmt2RemoteMatch) -> None:
    """Take a player's release back, since a game is on the server."""
    server_ip = session.server_ip or remote.server_ip
    server_port = session.server_port or remote.server_port
    if server_ip is None or server_port is None:
        _release_failed(session, tmt2_gateway.Tmt2Error.INVALID_RESPONSE)
        return

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        now = _now()
        # A finished match is entered by the next poll.
        stored = _store(
            replace(
                current,
                state=Tmt2State.LIVE,
                release_pending=False,
                closed_reason=None,
                tmt_match_id=remote.tmt_match_id,
                server_ip=server_ip,
                server_port=server_port,
                confirmed_at_a=current.confirmed_at_a or now,
                confirmed_at_b=current.confirmed_at_b or now,
                queued_at=current.queued_at or now,
                problem=None,
                alerted_at=None,
                assigned_at=now,
                live_at=now,
                polled_at=now,
                maps=remote.maps,
                attempts=0,
                next_attempt_at=None,
                last_error=None,
            )
        )
        _audit('tmt2-server-kept', stored, {})
        _add_event(stored, EVENT_STATE, stored.state.value)

    _transaction(operation)


def _release_failed(
    session: Tmt2Session, error: tmt2_gateway.Tmt2Error
) -> None:
    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        attempts = current.attempts + 1
        _store(
            replace(
                current,
                attempts=attempts,
                next_attempt_at=_now() + _backoff(attempts),
                last_error=error.value,
            )
        )

    _transaction(operation)


# -- create --


def _create(session: Tmt2Session) -> None:
    settings = repository.find_settings(session.party_id)
    tournament_repository.rollback_session()
    if settings is None:
        return
    if settings.mode != session.mode:
        session_service.on_match_gone(session.match_id, CLOSED_MODE_CHANGED)
        return

    gateway = tmt2_gateway.for_party(settings)

    # TMT2 creates a match even with a wrong token, so check it first.
    listed = gateway.list_game_servers(session=session)
    if listed.is_err():
        _create_failed(session, listed.unwrap_err(), session.attempts + 1)
        return

    found = gateway.find_match_by_passthrough(
        domain.passthrough_for(session.id), session=session
    )
    if found.is_err():
        _create_failed(session, found.unwrap_err(), session.attempts + 1)
        return

    remote = found.unwrap()
    if remote is not None and not remote.is_stopped:
        if remote.server_ip is None or remote.server_port is None:
            gateway.delete_match(remote.tmt_match_id, session=session)
            _create_failed(
                session,
                tmt2_gateway.Tmt2Error.INVALID_RESPONSE,
                session.attempts + 1,
            )
            return
        # The hash of the running match is the one already stored.
        password = (
            _read_password_value(
                gateway, session, remote.server_ip, remote.server_port
            )
            or session.server_password
        )
        _apply_assigned(
            session,
            remote.tmt_match_id,
            remote.server_ip,
            remote.server_port,
            password,
        )
        return

    if not _has_free_server(listed.unwrap()):
        _keep_waiting(session)
        return

    _create_new(settings, gateway, session)


def _has_free_server(servers: tuple[Tmt2GameServer, ...]) -> bool:
    return any(s.usable and s.tmt_match_id is None for s in servers)


def _create_new(
    settings: Tmt2PartySettings,
    gateway: tmt2_gateway.Gateway,
    session: Tmt2Session,
) -> None:
    password = domain.generate_server_password()
    token = None
    token_hash = None
    if settings.webhook_base_url:
        token = secrets.token_urlsafe(32)
        token_hash = domain.hash_webhook_token(token)

    def claim(effects: list) -> Tmt2Session | None:
        current = _lock_unchanged(session)
        if current is None:
            return None
        return _store(
            replace(
                current,
                attempts=current.attempts + 1,
                webhook_token_hash=token_hash,
                # A create without an answer is taken up again later.
                server_password=password,
                next_attempt_at=_now() + CREATE_LEASE,
            )
        )

    claimed = _transaction(claim)
    if claimed is None:
        return

    try:
        payload = _build_payload(settings, claimed, password, token)
    except ValueError:
        _create_failed(
            claimed, tmt2_gateway.Tmt2Error.REJECTED, claimed.attempts
        )
        return
    tournament_repository.rollback_session()

    created = gateway.create_match(payload, session=claimed)
    if created.is_err():
        error = created.unwrap_err()
        if error == tmt2_gateway.Tmt2Error.NO_FREE_SERVER:
            _keep_waiting(claimed, attempts=session.attempts)
        else:
            _create_failed(claimed, error, claimed.attempts)
        return

    match = created.unwrap()
    # The server has the last word: its own configuration may set another.
    actual = _read_password_value(
        gateway, claimed, match.server_ip, match.server_port
    )
    _apply_assigned(
        claimed,
        match.tmt_match_id,
        match.server_ip,
        match.server_port,
        actual or password,
    )


def _build_payload(
    settings: Tmt2PartySettings,
    session: Tmt2Session,
    password: str,
    token: str | None,
) -> dict[str, Any]:
    tournament = tournament_repository.get_tournament(session.tournament_id)
    party = party_service.find_party(session.party_id)
    contestants = _contestants_by_row(session)
    name_a = _contestant_name(contestants.get(session.contestant_a_id))
    name_b = _contestant_name(contestants.get(session.contestant_b_id))

    return domain.build_create_payload(
        session_id=session.id,
        hostname=domain.build_hostname(
            party.title if party else '', tournament.name, name_a, name_b
        ),
        team_a_name=name_a,
        team_a_contestant_id=session.contestant_a_id,
        team_b_name=name_b,
        team_b_contestant_id=session.contestant_b_id,
        maps=domain.series_maps(session.steps),
        server_password=password,
        closing_password=domain.generate_server_password(),
        webhook_base_url=settings.webhook_base_url,
        webhook_token=token,
        log_address=settings.log_address,
    )


def _contestant_name(contestant: TournamentMatchToContestant | None) -> str:
    """Return the team or player name, or an empty string."""
    if contestant is None:
        return ''
    if contestant.team_id is not None:
        team = tournament_repository.find_team(contestant.team_id)
        return team.name if team else ''
    if contestant.participant_id is None:
        return ''
    participant = tournament_repository.find_participant(
        contestant.participant_id
    )
    if participant is None:
        return ''
    return user_service.get_user(participant.user_id).screen_name or ''


def _keep_waiting(session: Tmt2Session, *, attempts: int = 0) -> None:
    """Stay in the queue while no server is free."""
    unchanged = (
        session.state == Tmt2State.WAITING
        and session.attempts == attempts
        and session.next_attempt_at is None
        and session.last_error is None
    )
    if unchanged:
        return

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        recovered = current.state == Tmt2State.FAILED
        _store(
            replace(
                current,
                state=Tmt2State.WAITING,
                problem=None,
                alerted_at=None if recovered else current.alerted_at,
                attempts=attempts,
                next_attempt_at=None,
                last_error=None,
            )
        )

    _transaction(operation)


def _create_failed(
    basis: Tmt2Session, error: tmt2_gateway.Tmt2Error, attempts: int
) -> None:
    """Note a failed attempt and when to try again."""

    def operation(effects: list) -> None:
        current = _lock(basis)
        if current is None:
            return
        if current.revision != basis.revision:
            # The outcome may be unclear: let a release look the match up.
            if current.tmt_match_id is None:
                _store(
                    replace(current, release_pending=True, next_attempt_at=None)
                )
                _wake(effects, current)
            return

        now = _now()
        failed = current.state == Tmt2State.FAILED or attempts >= MAX_ATTEMPTS
        changed = replace(
            current,
            attempts=attempts,
            last_error=error.value,
            next_attempt_at=now
            + (RETRY_INTERVAL if failed else _backoff(attempts)),
        )
        newly_failed = failed and current.state != Tmt2State.FAILED
        if newly_failed:
            changed = replace(
                changed,
                state=Tmt2State.FAILED,
                problem=Tmt2Problem.NO_SERVER,
                alerted_at=None,
            )
        stored = _store(changed)
        if newly_failed:
            _add_event(stored, EVENT_STATE, stored.state.value)
            _wake(effects, stored)

    _transaction(operation)


def _apply_assigned(
    basis: Tmt2Session,
    tmt_match_id: str,
    server_ip: str,
    server_port: int,
    password: str | None,
) -> None:
    """Store the server, or mark the match for release if it came too late."""

    def operation(effects: list) -> None:
        current = _lock(basis)
        if current is None:
            effects.append(lambda: _orphaned(basis.party_id, tmt_match_id))
            return

        if current.revision != basis.revision:
            if current.tmt_match_id == tmt_match_id:
                return
            if current.tmt_match_id is None:
                _store(
                    replace(
                        current,
                        release_pending=True,
                        tmt_match_id=tmt_match_id,
                        server_ip=server_ip,
                        server_port=server_port,
                        webhook_token_hash=basis.webhook_token_hash,
                        next_attempt_at=None,
                    )
                )
                _wake(effects, current)
            else:
                effects.append(
                    lambda: _orphaned(current.party_id, tmt_match_id)
                )
            return

        now = _now()
        stored = _store(
            replace(
                current,
                state=Tmt2State.ASSIGNED,
                tmt_match_id=tmt_match_id,
                server_ip=server_ip,
                server_port=server_port,
                server_password=password,
                assigned_at=now,
                live_at=None,
                polled_at=None,
                maps=(),
                problem=None,
                alerted_at=None,
                attempts=0,
                next_attempt_at=None,
                last_error=None,
            )
        )
        mailed = session_service.audit_history('tmt2-server-assigned', stored)
        _audit('tmt2-server-assigned', stored, {})
        _add_event(stored, EVENT_STATE, stored.state.value)
        if not mailed:
            effects.append(lambda: _send_mail('send_server_ready', stored))
        _wake_queue(effects, stored)

    _transaction(operation)


def _orphaned(party_id: PartyID, tmt_match_id: str) -> None:
    try:
        jobqueue.enqueue(release_orphan, party_id, tmt_match_id)
    except Exception as exc:
        log.error(
            'tmt2_orphan_enqueue_failed',
            party_id=str(party_id),
            error=type(exc).__name__,
        )


# -- password --


def _read_password_value(
    gateway: tmt2_gateway.Gateway, session: Tmt2Session, ip: str, port: int
) -> str | None:
    """Return the server password if it can be typed into a console."""
    answer = gateway.read_server_password(ip, port, session=session)
    if answer.is_err():
        return None

    password = domain.parse_server_password(answer.unwrap())
    if password is None or not domain._is_console_safe(password):
        return None

    return password


def _read_password(session: Tmt2Session) -> None:
    settings = repository.find_settings(session.party_id)
    tournament_repository.rollback_session()
    if settings is None or session.server_ip is None:
        return

    password = _read_password_value(
        tmt2_gateway.for_party(settings),
        session,
        session.server_ip,
        session.server_port or 0,
    )

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        _store(
            replace(
                current,
                server_password=password,
                attempts=0 if password else current.attempts + 1,
            )
        )

    _transaction(operation)


# -- poll --


def _poll(session: Tmt2Session) -> bool:
    """Store what the server says. Return `False` without an answer."""
    settings = repository.find_settings(session.party_id)
    tournament_repository.rollback_session()
    if settings is None or session.tmt_match_id is None:
        return False

    fetched = tmt2_gateway.for_party(settings).get_match(
        session.tmt_match_id, session=session
    )
    password = session.server_password
    if fetched.is_err():
        if fetched.unwrap_err() != tmt2_gateway.Tmt2Error.NOT_FOUND:
            return False
        state = Tmt2State.NEEDS_ORGA
        maps = session.maps
    else:
        remote = fetched.unwrap()
        maps = remote.maps
        reported = remote.server_password
        if reported is not None and domain._is_console_safe(reported):
            password = reported
        started = any(m.state != 'NEXT' for m in maps)
        # Only a finished match counts; a deleted one is merely stopped.
        if remote.state == 'FINISHED':
            state = Tmt2State.FINISHED
        elif remote.is_stopped:
            state = Tmt2State.NEEDS_ORGA
        elif started or session.state == Tmt2State.LIVE:
            state = Tmt2State.LIVE
        else:
            state = Tmt2State.ASSIGNED

    unchanged = state == session.state and maps == session.maps
    if unchanged and password == session.server_password:
        # A write would change the live state of every open page.
        return True
    if password != session.server_password:
        log.warning(
            'tmt2_server_password_overridden', session_id=str(session.id)
        )

    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        now = _now()
        started = any(m.state != 'NEXT' for m in maps)
        changed = replace(
            current,
            state=state,
            maps=maps,
            server_password=password,
            polled_at=now,
            live_at=current.live_at or (now if started else None),
        )
        if state == Tmt2State.NEEDS_ORGA:
            changed = replace(
                changed, problem=Tmt2Problem.STOPPED, alerted_at=None
            )
        stored = _store(changed)
        if state != current.state:
            _add_event(stored, EVENT_STATE, stored.state.value)

    _transaction(operation)
    return True


# -- result --


def _enter_result(session: Tmt2Session) -> None:
    settings = repository.find_settings(session.party_id)
    tournament = tournament_repository.find_tournament(session.tournament_id)
    match = tournament_repository.find_match_fresh(session.match_id)
    if settings is None or tournament is None or match is None:
        tournament_repository.rollback_session()
        return

    rows = _contestants_by_row(session)
    side_a = rows.get(session.contestant_a_id)
    side_b = rows.get(session.contestant_b_id)
    if side_a is None or side_b is None:
        tournament_repository.rollback_session()
        session_service.on_match_gone(session.match_id, CLOSED_MATCH_GONE)
        return

    score = domain.final_score(
        session.maps, session.best_of, tournament.details.tmt2_series_score
    )
    if match.confirmed_by is not None:
        same = score.is_ok() and score.unwrap() == (side_a.score, side_b.score)
        by_bot = match.confirmed_by == settings.bot_user_id
        tournament_repository.rollback_session()
        if not same:
            _needs_orga(session, Tmt2Problem.ALREADY_DECIDED)
        elif by_bot:
            _close_entered(session, score.unwrap())
        else:
            session_service.on_match_gone(session.match_id, CLOSED_CONFIRMED)
        return

    if score.is_err():
        tournament_repository.rollback_session()
        _needs_orga(session, score.unwrap_err())
        return

    locks = tournament_dispute_service.get_locks_for_tournament(tournament.id)
    tournament_repository.rollback_session()
    if session.match_id in locks:
        _needs_orga(session, Tmt2Problem.LOCKED)
        return

    score_a, score_b = score.unwrap()
    simulated = session.mode == Tmt2Mode.SIMULATOR
    entered = tournament_match_service.admin_set_and_confirm_match(
        session.match_id,
        settings.bot_user_id,
        {
            _identity(side_a): score_a,
            _identity(side_b): score_b,
        },
        automatic=True,
        audit_extra={'simulated': True} if simulated else None,
    )
    if entered.is_ok():
        _close_entered(session, (score_a, score_b))
        return

    tournament_repository.rollback_session()
    current = tournament_repository.find_match_fresh(session.match_id)
    tournament = tournament_repository.find_tournament(session.tournament_id)
    # A parallel entry or a pause is not a refusal; the next run handles it.
    retry_later = (
        current is None
        or current.confirmed_by is not None
        or tournament is None
        or not tournament_match_service.allows_result_changes(tournament)
    )
    tournament_repository.rollback_session()
    if not retry_later:
        _needs_orga(session, Tmt2Problem.REFUSED)


def _identity(
    contestant: TournamentMatchToContestant,
) -> TournamentTeamID | TournamentParticipantID:
    if contestant.team_id is not None:
        return contestant.team_id
    return TournamentParticipantID(contestant.participant_id)  # type: ignore[arg-type]


def _needs_orga(session: Tmt2Session, problem: Tmt2Problem) -> None:
    def operation(effects: list) -> None:
        current = _lock_unchanged(session)
        if current is None:
            return
        stored = _store(
            replace(
                current,
                state=Tmt2State.NEEDS_ORGA,
                problem=problem,
                alerted_at=None,
            )
        )
        _add_event(stored, EVENT_STATE, stored.state.value)
        _wake(effects, stored)

    _transaction(operation)


def _close_entered(session: Tmt2Session, score: tuple[int, int]) -> None:
    """Close the session and audit the entry, once."""

    def operation(effects: list) -> None:
        current = _lock(session)
        if current is None or current.closed_reason == CLOSED_RESULT_ENTERED:
            return
        # A `match_confirmed` handler may have closed it in between.
        stored = current
        if current.state != Tmt2State.CLOSED:
            stored = _store(
                replace(
                    current,
                    state=Tmt2State.CLOSED,
                    closed_reason=CLOSED_RESULT_ENTERED,
                    release_pending=True,
                    problem=None,
                    step_deadline=None,
                    next_attempt_at=domain.release_not_before(current, _now()),
                )
            )
        _audit(
            'tmt2-result-entered', stored, {'score': f'{score[0]}:{score[1]}'}
        )
        _add_event(stored, EVENT_RESULT, f'{score[0]}:{score[1]}')
        _wake(effects, stored)

    _transaction(operation)


_HANDLERS: dict[Action, Callable[[Tmt2Session], bool | None]] = {
    Action.RELEASE: _release,
    Action.STOP: _stop,
    Action.MATCH_GONE: _match_gone,
    Action.EXPIRE_STEP: _expire_step,
    Action.ALERT: _alert,
    Action.SWITCH_OFF: _switch_off,
    Action.CREATE: _create,
    Action.READ_PASSWORD: _read_password,
    Action.POLL: _poll,
    Action.ENTER_RESULT: _enter_result,
    Action.LET_GO: _let_go,
}


# -- tick --


def ensure_tick(party_id: PartyID) -> None:
    """Start the tick chain of the party unless one is pending. Never raise."""
    _arm_tick(party_id, TICK_FAST)


def tick(party_id: PartyID, due: datetime | None = None) -> None:
    """Start missing sessions and reconcile the due ones. A job: never raise.

    `due` is the time the job was armed for. A job that no longer owns the
    slot does nothing, so there is one chain per party.
    """
    try:
        owned, previous = _disarm_tick(party_id, due)
    except Exception as exc:
        tournament_repository.rollback_session()
        log.error(
            'tmt2_tick_failed',
            party_id=str(party_id),
            error=type(exc).__name__,
        )
        return
    if not owned:
        return

    delay: timedelta | None = TICK_SLOW
    try:
        _purge_events(party_id, previous)
        _start_missing(party_id)
        _reconcile_due(party_id)
        delay = _next_delay(party_id)
    except Exception as exc:
        tournament_repository.rollback_session()
        log.error(
            'tmt2_tick_failed',
            party_id=str(party_id),
            error=type(exc).__name__,
        )

    if delay is not None:
        _arm_tick(party_id, delay)


def _arm_tick(party_id: PartyID, delay: timedelta) -> None:
    def pending(health: Tmt2Health | None) -> bool:
        return (
            health is not None
            and health.tick_due_at is not None
            and health.tick_due_at >= _now() - TICK_OVERDUE
        )

    def claim(effects: list) -> datetime | None:
        repository.merge_health_flush(party_id)
        if pending(repository.lock_health(party_id)):
            return None
        due = _now() + delay
        repository.merge_health_flush(party_id, tick_due_at=due)
        return due

    try:
        # Pages ask often: write and lock only if a tick has to be armed.
        health = repository.find_health(party_id)
        tournament_repository.rollback_session()
        if pending(health):
            return
        due = _transaction(claim)
        if due is None:
            return
        try:
            jobqueue.enqueue_at(due, tick, party_id, due)
        except Exception:
            _transaction(
                lambda effects: repository.merge_health_flush(
                    party_id, tick_due_at=None
                )
            )
            raise
    except Exception as exc:
        log.error(
            'tmt2_tick_schedule_failed',
            party_id=str(party_id),
            error=type(exc).__name__,
        )


def _disarm_tick(
    party_id: PartyID, due: datetime | None
) -> tuple[bool, datetime | None]:
    """Free the slot. Return whether the job owns it, and the last tick."""

    def operation(effects: list) -> tuple[bool, datetime | None]:
        repository.merge_health_flush(party_id)
        health = repository.lock_health(party_id)
        previous = None if health is None else health.tick_at
        armed = None if health is None else health.tick_due_at
        if due is not None and armed != due:
            return False, previous
        repository.merge_health_flush(
            party_id, tick_at=_now(), tick_due_at=None
        )
        return True, previous

    return _transaction(operation)


def _purge_events(party_id: PartyID, previous: datetime | None) -> None:
    """Delete old log lines, at the first tick of an hour."""
    now = _now()
    hour = '%Y%m%d%H'
    if previous is not None and previous.strftime(hour) == now.strftime(hour):
        return

    _transaction(
        lambda effects: repository.purge_events_before(
            now - EVENT_RETENTION, party_id=party_id
        )
    )


def _connector_tournaments(party_id: PartyID) -> list[Tournament]:
    return [
        t
        for t in tournament_repository.get_tournaments_for_party(party_id)
        if t.details.tmt2_enabled
        and t.tournament_status == TournamentStatus.ONGOING
    ]


def _start_missing(party_id: PartyID) -> None:
    """Start sessions for matches that became ready without a signal."""
    if repository.find_settings(party_id) is None:
        tournament_repository.rollback_session()
        return

    taken = {
        s.match_id for s in repository.get_open_sessions_for_party(party_id)
    }
    ready = [
        match.id
        for tournament in _connector_tournaments(party_id)
        for match in tournament_repository.get_matches_for_tournament_ordered_fresh(
            tournament.id
        )
        if match.id not in taken
        and match.confirmed_by is None
        and match.ready_at_a is not None
        and match.ready_at_b is not None
    ]
    tournament_repository.rollback_session()

    for match_id in ready:
        try:
            session_service.start_if_ready(match_id)
        except Exception as exc:
            tournament_repository.rollback_session()
            log.error(
                'tmt2_tick_start_failed',
                match_id=str(match_id),
                error=type(exc).__name__,
            )


def _all_due_or_open(party_id: PartyID, now: datetime) -> list[Tmt2Session]:
    """Return open sessions and releases, whatever their next attempt."""
    return repository.get_due_sessions(
        now + timedelta(days=365), party_id=party_id
    )


def _reconcile_due(party_id: PartyID) -> None:
    due = repository.get_due_sessions(_now(), party_id=party_id)
    due += repository.get_held_sessions(
        party_id, session_service.CLOSED_TAKEN_OVER
    )
    tournament_repository.rollback_session()
    # Releases free servers, then the queue is served in its order.
    due.sort(key=lambda s: (not s.release_pending, s.queued_at or s.created_at))

    started = time.monotonic()
    for session in due:
        if time.monotonic() - started > TICK_BUDGET_SECONDS:
            request_reconcile(session.id)
        else:
            reconcile(session.id)


def _next_delay(party_id: PartyID) -> timedelta | None:
    """Return the time to the next tick, or `None` to end the chain."""
    if repository.find_settings(party_id) is None:
        tournament_repository.rollback_session()
        return None

    sessions = _all_due_or_open(party_id, _now())
    active = bool(_connector_tournaments(party_id))
    held = repository.get_held_sessions(
        party_id, session_service.CLOSED_TAKEN_OVER
    )
    tournament_repository.rollback_session()

    if any(s.state in _FAST_STATES for s in sessions):
        return TICK_FAST
    if active or sessions or held:
        return TICK_SLOW
    return None


# -- shared steps --


def _transaction[T](operation: Callable[[list], T]) -> T:
    """Commit the operation, then run the effects it queued."""
    effects: list[Callable[[], None]] = []
    try:
        result = operation(effects)
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    for effect in effects:
        effect()
    return result


def _lock(session: Tmt2Session) -> Tmt2Session | None:
    """Lock tournament, matches and session, closed or not."""
    session_service._lock_match(session.match_id, session.tournament_id)
    return repository.lock_session(session.id)


def _lock_unchanged(session: Tmt2Session) -> Tmt2Session | None:
    current = _lock(session)
    if current is None or current.revision != session.revision:
        return None
    return current


def _store(session: Tmt2Session) -> Tmt2Session:
    """Store a session whose row the caller has locked."""
    stored = repository.update_session_flush(
        replace(session, updated_at=_now())
    )
    if stored is None:
        raise RuntimeError('The session changed under its lock.')
    return stored


def _contestants_by_row(
    session: Tmt2Session,
) -> dict[TournamentMatchToContestantID, TournamentMatchToContestant]:
    return {
        c.id: c
        for c in tournament_repository.get_contestants_for_match(
            session.match_id
        )
    }


def _audit(
    event_type: str, session: Tmt2Session, extra: dict[str, Any]
) -> None:
    session_service._audit(event_type, session, None, extra)


def _add_event(
    session: Tmt2Session, kind: str, message: str, *, is_error: bool = False
) -> None:
    repository.add_event_flush(
        Tmt2LogEntry(
            id=generate_uuid7(),
            party_id=session.party_id,
            session_id=session.id,
            match_id=session.match_id,
            occurred_at=_now(),
            kind=kind,
            is_error=is_error,
            message=message,
            duration_ms=None,
        )
    )


def _wake(effects: list, session: Tmt2Session) -> None:
    effects.append(lambda: request_reconcile(session.id))


def _wake_queue(effects: list, session: Tmt2Session) -> None:
    """Wake the longest waiting other session of the party."""
    head = next(
        (
            s
            for s in repository.get_waiting_sessions(session.party_id)
            if s.id != session.id and not s.release_pending
        ),
        None,
    )
    if head is not None:
        _wake(effects, head)


def _send_mail(function_name: str, session: Tmt2Session) -> None:
    """Send through the mail service. Never raise."""
    try:
        module = importlib.import_module(
            f'{__package__}.tournament_tmt2_mail_service'
        )
        getattr(module, function_name)(session)
    except Exception as exc:
        log.warning(
            'tmt2_mail_failed',
            function=function_name,
            error=type(exc).__name__,
        )


def _backoff(attempts: int) -> timedelta:
    return timedelta(
        seconds=BACKOFF_SECONDS[min(max(attempts, 1), MAX_ATTEMPTS) - 1]
    )


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
