"""
byceps.services.lan_tournament.blueprints.site.server_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Actions of the server panel, the orga block of a match and the webhook
that TMT2 calls.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
import json
from urllib.parse import quote
import uuid

from flask import abort, g, request
from flask_babel import gettext
import structlog

from byceps.byceps_app import get_current_byceps_app
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_repository,
    tournament_tmt2_reconcile_service,
    tournament_tmt2_repository,
    tournament_tmt2_session_service as session_service,
)
from byceps.services.lan_tournament.blueprints.readiness_csrf import (
    get_readiness_csrf_token,
    validate_readiness_csrf_token,
)
from byceps.services.lan_tournament.models.tmt2 import (
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2Session,
    Tmt2SessionID,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_match import (
    MatchSide,
    TournamentMatch,
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_tmt2_domain_service import (
    current_step,
    final_score,
    maps_score,
    series_maps,
    token_matches,
    WEBHOOK_AUTH_HEADER,
)
from byceps.services.lan_tournament.tournament_tmt2_mail_service import (
    _map_label,
)
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.uuid import generate_uuid7
from byceps.util.views import login_required

from .authz import scoped_orga_required
from .views import _get_tournament_or_404, _redirect_to_match, blueprint


log = structlog.get_logger()


WEBHOOK_MAX_BYTES = 64 * 1024
_LOG_KIND = 'webhook'
_LOG_REFUSED = 'refused'
_REFUSED_LOG_INTERVAL = timedelta(minutes=1)
# The events after which the state of a match can differ.
_WEBHOOK_EVENTS = frozenset(
    {
        'KNIFE_END',
        'MAP_ELECTION_END',
        'MAP_END',
        'MAP_START',
        'MATCH_END',
        'MATCH_STOP',
        'ROUND_END',
    }
)

_ORGA_ACTIONS = {
    'retry': session_service.retry,
    'release': session_service.release,
    'restart_veto': session_service.restart_veto,
    'take_over': session_service.take_over,
    'accept_maps_score': session_service.accept_maps_score,
    'dismiss': session_service.dismiss,
}
_CONFIRM_ACTION = 'confirm'

# Problems of a played match whose result a retry enters again.
_REENTERABLE = frozenset({Tmt2Problem.LOCKED, Tmt2Problem.REFUSED})


@dataclass(frozen=True, kw_only=True)
class UnclearResult:
    """A finished series whose result was not entered."""

    reason: str  # tie, rounds_tie, rounds_reversed
    maps: tuple[int, int]  # side a, side b
    rounds: tuple[int, int]
    maps_winner: str | None  # side


@dataclass(frozen=True, kw_only=True)
class ServerOrga:
    """What the orga block of a match shows of its open session.

    It holds no password and no connect line.
    """

    state: str
    problem: str | None
    mark: str  # sent back, so that an outdated button is refused
    csrf_token: str
    names: dict[str, str]
    buttons: frozenset[str]
    confirm_sides: tuple[str, ...]
    step_side: str | None
    step_kind: str | None
    map_number: int | None
    map_total: int
    map_name: str | None
    map_score: tuple[int, int] | None
    server: str | None
    assigned_at: datetime | None
    live_at: datetime | None
    tmt_url: str | None
    since: datetime | None
    attempts: int
    last_error: str | None
    unclear: UnclearResult | None
    stored_score: tuple[int, int] | None


@blueprint.post('/matches/<match_id>/server/veto')
@login_required
def choose_server_map(match_id):
    """Ban or pick a map for the side whose turn it is."""
    match = _get_side_match_or_404(match_id)
    side = _submitted_side()
    step = request.form.get('step', type=int)
    map_name = request.form.get('map')
    if side is None or step is None or not map_name:
        flash_error(gettext('Invalid form data.'))
        return _redirect_to_match(match_id)

    result = session_service.choose_map(
        match.id, side, map_name, step, g.user.id
    )
    return _answer(match_id, result, gettext('Your choice is saved.'))


@blueprint.post('/matches/<match_id>/server/ready')
@login_required
def confirm_server_ready(match_id):
    """Confirm a side as ready for a server."""
    match = _get_side_match_or_404(match_id)
    side = _submitted_side()
    if side is None:
        flash_error(gettext('Invalid form data.'))
        return _redirect_to_match(match_id)

    result = session_service.confirm_ready(match.id, side, g.user.id)
    return _answer(match_id, result, gettext('Readiness claimed.'))


@blueprint.post('/matches/<match_id>/server/unready')
@login_required
def withdraw_server_ready(match_id):
    """Take back the confirmation of a side before the match runs."""
    match = _get_side_match_or_404(match_id)
    side = _submitted_side()
    if side is None:
        flash_error(gettext('Invalid form data.'))
        return _redirect_to_match(match_id)

    result = session_service.withdraw_ready(match.id, side, g.user.id)
    return _answer(match_id, result, gettext('Readiness revoked.'))


@blueprint.post('/matches/<match_id>/orga/server/<action>')
@login_required
@scoped_orga_required
def orga_server_action(match_id, action):
    """Act on the server session of a match as its orga."""
    if action != _CONFIRM_ACTION and action not in _ORGA_ACTIONS:
        abort(404)

    _check_csrf()
    match = _get_match_or_404(match_id)
    side = None
    if action == _CONFIRM_ACTION:
        side = _submitted_side()
        if side is None:
            flash_error(gettext('Invalid form data.'))
            return _redirect_to_match(match_id)

    session = tournament_tmt2_repository.find_open_session_for_match(match.id)
    if session is None:
        flash_error(gettext(session_service.NO_SESSION_ERROR))
        return _redirect_to_match(match_id)
    # A second click or an old page must not act a second time.
    if request.form.getlist('mark') != [_mark(session)]:
        flash_error(gettext(session_service.STALE_SESSION_ERROR))
        return _redirect_to_match(match_id)

    if side is not None:
        result = session_service.confirm_ready(match.id, side, g.user.id)
    else:
        result = _ORGA_ACTIONS[action](session.id, g.user.id)

    return _answer(match_id, result, _success_message(action))


def _success_message(action: str) -> str:
    if action == 'take_over':
        return gettext(
            'The match is yours now. No result is entered automatically'
            ' and a running game is not ended.'
        )
    if action == 'release':
        return gettext(
            'The server is released. Both teams have to confirm again.'
        )
    return gettext('The server action was done.')


def _mark(session: Tmt2Session) -> str:
    """Name the situation a button was shown for.

    Polls change the revision of a running match all the time, so only the
    values that an action or a side changes are part of it.
    """
    values = (
        session.id,
        session.state,
        session.problem,
        session.step_deadline,
        session.ready_check_since,
        session.queued_at,
        session.confirmed_at_a,
        session.confirmed_at_b,
    )
    return '|'.join('' if v is None else str(v) for v in values)


def _server_orga(
    match: TournamentMatch,
    tournament: Tournament,
    contestants,
    teams_by_id,
    participants_by_id,
) -> ServerOrga | None:
    """Return the orga block of a match.

    The caller shows it to orgas of the tournament only.
    """
    session = tournament_tmt2_repository.find_open_session_for_match(match.id)
    if (
        session is None
        or session.pairing_generation != match.pairing_generation
    ):
        return None

    by_row = {c.id: c for c in contestants}
    names = {}
    for side, row_id in (
        ('a', session.contestant_a_id),
        ('b', session.contestant_b_id),
    ):
        contestant = by_row.get(row_id)
        if contestant is None:
            return None
        if contestant.team_id:
            team = teams_by_id.get(contestant.team_id)
            names[side] = team.name if team else '?'
        else:
            user = participants_by_id.get(contestant.participant_id)
            names[side] = (user.screen_name if user else None) or '?'

    open_match = (
        session_service.accepts_actions(tournament, match)
        and match.confirmed_by is None
    )
    # A played match takes its result after the completion, too.
    result_open = (
        tournament_match_service.allows_result_changes(tournament)
        and match.confirmed_by is None
    )
    enabled = tournament.details.tmt2_enabled
    unclear = None
    if session.problem == Tmt2Problem.UNCLEAR_RESULT:
        unclear = _unclear_result(session)
    stored_score = None
    if session.problem == Tmt2Problem.ALREADY_DECIDED:
        entered = final_score(
            session.maps,
            session.best_of,
            tournament.details.tmt2_series_score,
        )
        stored_score = entered.unwrap() if entered.is_ok() else None

    step = current_step(session.steps)
    number, map_name, map_score = _current_map(session)
    has_server = session.state in (Tmt2State.ASSIGNED, Tmt2State.LIVE)

    return ServerOrga(
        state=session.state.value,
        problem=session.problem.value if session.problem else None,
        mark=_mark(session),
        csrf_token=get_readiness_csrf_token(g.user.id),
        names=names,
        buttons=_buttons(
            session,
            unclear,
            can_start=open_match and enabled,
            result_open=result_open,
        ),
        confirm_sides=tuple(
            side
            for side, confirmed_at in (
                ('a', session.confirmed_at_a),
                ('b', session.confirmed_at_b),
            )
            if open_match
            and enabled
            and session.state == Tmt2State.READY_CHECK
            and confirmed_at is None
        ),
        step_side=step.side.value if step and step.side else None,
        step_kind=step.kind.value if step and step.kind else None,
        map_number=number,
        map_total=session.best_of,
        map_name=map_name,
        map_score=map_score,
        server=f'{session.server_ip}:{session.server_port}'
        if has_server and session.server_ip and session.server_port
        else None,
        assigned_at=session.assigned_at if has_server else None,
        live_at=session.live_at if has_server else None,
        tmt_url=_tmt_url(session),
        since=session.ready_check_since
        if session.state == Tmt2State.READY_CHECK
        else session.alerted_at or session.updated_at,
        attempts=session.attempts,
        last_error=session.last_error,
        unclear=unclear,
        stored_score=stored_score,
    )


blueprint.add_app_template_global(_server_orga, 'lt_server_orga')


def _buttons(
    session: Tmt2Session,
    unclear: UnclearResult | None,
    *,
    can_start: bool,
    result_open: bool,
) -> frozenset[str]:
    """Return the actions to offer; the session service still decides."""
    state = session.state
    if state == Tmt2State.VETO:
        buttons = {'take_over', 'restart_veto'}
    elif state == Tmt2State.READY_CHECK:
        buttons = {'take_over', 'restart_veto'}
        if session.problem is not None:
            buttons.add('dismiss')
    elif state == Tmt2State.WAITING:
        buttons = {'take_over', 'restart_veto'}
    elif state == Tmt2State.ASSIGNED:
        buttons = {'take_over', 'release', 'restart_veto'}
    elif state == Tmt2State.LIVE:
        buttons = {'take_over', 'release'}
    elif state == Tmt2State.FINISHED:
        buttons = {'take_over'}
    elif state == Tmt2State.FAILED:
        buttons = {'retry', 'take_over', 'restart_veto'}
    elif session.problem == Tmt2Problem.STOPPED:
        buttons = {'retry', 'take_over', 'restart_veto'}
    elif session.problem == Tmt2Problem.ALREADY_DECIDED:
        buttons = {'dismiss'}
    elif session.problem in _REENTERABLE:
        buttons = {'retry', 'take_over'}
    elif unclear is not None and unclear.maps_winner is not None:
        buttons = {'accept_maps_score'} if result_open else {'take_over'}
    else:
        buttons = {'take_over'}

    if not can_start:
        buttons.discard('restart_veto')
        # A retry of a result problem only enters the result again.
        if not (result_open and session.problem in _REENTERABLE):
            buttons.discard('retry')
    return frozenset(buttons)


def _unclear_result(session: Tmt2Session) -> UnclearResult:
    by_maps = maps_score(session.maps)
    finished = [m for m in session.maps if m.state == 'FINISHED']
    rounds = (
        sum(m.score_a for m in finished),
        sum(m.score_b for m in finished),
    )
    if by_maps[0] == by_maps[1]:
        reason, winner = 'tie', None
    else:
        reason = 'rounds_tie' if rounds[0] == rounds[1] else 'rounds_reversed'
        winner = 'a' if by_maps[0] > by_maps[1] else 'b'
    return UnclearResult(
        reason=reason, maps=by_maps, rounds=rounds, maps_winner=winner
    )


def _current_map(
    session: Tmt2Session,
) -> tuple[int | None, str | None, tuple[int, int] | None]:
    """Return number, name and score of the running or next map."""
    for number, played in enumerate(session.maps, start=1):
        if played.state != 'FINISHED':
            score = (played.score_a, played.score_b)
            return number, _map_label(played.map_name), score

    names = series_maps(session.steps)
    if not session.maps and names:
        return 1, _map_label(names[0]), None
    return None, None, None


def _tmt_url(session: Tmt2Session) -> str | None:
    """Return the page of the match in the TMT2 web interface."""
    if session.mode != Tmt2Mode.TMT2 or not session.tmt_match_id:
        return None
    settings = tournament_tmt2_repository.find_settings(session.party_id)
    if settings is None or not settings.base_url:
        return None
    match_path = quote(session.tmt_match_id, safe='')
    return f'{settings.base_url.rstrip("/")}/matches/{match_path}'


@blueprint.post('/integrations/tmt2/sessions/<session_id>/webhook')
def tmt2_webhook(session_id):
    """Take a hint from TMT2 that a match has changed.

    The body is never trusted; the match is read from TMT2 by the job.
    An unknown session and a wrong token get the same answer.
    """
    if (request.content_length or 0) > WEBHOOK_MAX_BYTES:
        abort(413)
    body = request.stream.read(WEBHOOK_MAX_BYTES + 1)
    if len(body) > WEBHOOK_MAX_BYTES:
        abort(413)

    session = None
    try:
        session = tournament_tmt2_repository.find_session(
            Tmt2SessionID(uuid.UUID(session_id))
        )
    except ValueError:
        pass
    token_hash = session.webhook_token_hash if session else None
    # Compare in any case, so that both failures take as long.
    token_ok = token_matches(
        request.headers.get(WEBHOOK_AUTH_HEADER), token_hash or '0' * 64
    )
    if session is None:
        abort(404)
    if token_hash is None or not token_ok:
        _record_webhook(session, _LOG_REFUSED)
        abort(404)

    event_type = _event_type(body)
    if event_type in _WEBHOOK_EVENTS and _is_first_this_second(session.id):
        _record_webhook(session, event_type)
        tournament_tmt2_reconcile_service.request_reconcile(session.id)

    return '', 204


def _event_type(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    event_type = data.get('type') if isinstance(data, dict) else None
    return event_type if isinstance(event_type, str) else None


def _is_first_this_second(session_id: Tmt2SessionID) -> bool:
    try:
        return bool(
            get_current_byceps_app().redis_client.set(
                f'lan_tournament:tmt2:webhook:{session_id}',
                '1',
                nx=True,
                ex=1,
            )
        )
    except Exception as exc:
        log.warning('tmt2_webhook_limit_failed', error=type(exc).__name__)
        return True


def _record_webhook(session: Tmt2Session, message: str) -> None:
    """Write the log line of a call. Never raise.

    `message` is an allowed event type or the refusal, never sent text.
    """
    refused = message == _LOG_REFUSED
    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        if not refused:
            tournament_tmt2_repository.merge_health_flush(
                session.party_id, webhook_at=now
            )
        elif tournament_tmt2_repository.has_recent_error(
            session.party_id,
            session.id,
            _LOG_KIND,
            message,
            now - _REFUSED_LOG_INTERVAL,
        ):
            return

        tournament_tmt2_repository.add_event_flush(
            Tmt2LogEntry(
                id=generate_uuid7(),
                party_id=session.party_id,
                session_id=session.id,
                match_id=session.match_id,
                occurred_at=now,
                kind=_LOG_KIND,
                is_error=refused,
                message=message,
                duration_ms=None,
            )
        )
        tournament_repository.commit_session()
    except Exception as exc:
        tournament_repository.rollback_session()
        log.warning('tmt2_webhook_log_failed', error=type(exc).__name__)


def _check_csrf() -> None:
    token = validate_readiness_csrf_token(
        request.form.get('csrf_token'), g.user.id
    )
    if token.is_err() or len(request.form.getlist('csrf_token')) != 1:
        abort(403)


def _get_match_or_404(match_id):
    try:
        match = tournament_match_service.get_match(
            TournamentMatchID(uuid.UUID(match_id))
        )
    except ValueError:
        abort(404)

    tournament = _get_tournament_or_404(match.tournament_id)
    if tournament.tournament_status == TournamentStatus.DRAFT:
        abort(404)

    return match


def _get_side_match_or_404(match_id):
    """Check the token before anything is looked up."""
    _check_csrf()
    return _get_match_or_404(match_id)


def _submitted_side() -> MatchSide | None:
    sides = request.form.getlist('side')
    if len(sides) != 1 or sides[0] not in {side.value for side in MatchSide}:
        return None
    return MatchSide(sides[0])


def _answer(match_id, result, success_message: str):
    # A refusal rolls back: use only `match_id` from here on.
    if result.is_err():
        error = result.unwrap_err()
        if error == session_service.NOT_ALLOWED_ERROR:
            abort(403)
        flash_error(gettext(error))
    else:
        flash_success(success_message)

    return _redirect_to_match(match_id)
