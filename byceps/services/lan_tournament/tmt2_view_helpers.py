"""
byceps.services.lan_tournament.tmt2_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

View models of the server panel and of the score hero of a match page.

The models hold facts; the templates hold the words.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, UTC
import math

from byceps.services.user.models import UserID

from . import (
    tournament_repository,
    tournament_tmt2_repository as repository,
)
from .models.tmt2 import (
    SeriesMap,
    Tmt2Session,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from .models.tournament import Tournament
from .models.tournament_details import DEFAULT_READY_ALERT_MINUTES
from .models.tournament_match import TournamentMatch
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .tournament_tmt2_domain_service import (
    _is_console_safe,
    current_step,
    maps_score,
    series_maps,
)
from .tournament_tmt2_mail_service import _map_label
from .tournament_tmt2_reconcile_service import CLOSED_RESULT_ENTERED
from .tournament_tmt2_session_service import accepts_actions


ORGA = 'orga'
GUEST = 'guest'

_KINDS = {
    Tmt2State.VETO: 'veto',
    Tmt2State.READY_CHECK: 'ready',
    Tmt2State.WAITING: 'queue',
    Tmt2State.ASSIGNED: 'assigned',
    Tmt2State.LIVE: 'live',
    Tmt2State.FINISHED: 'result',
    Tmt2State.FAILED: 'failed',
    Tmt2State.NEEDS_ORGA: 'orga',
}
# The states in which the sides and orgas wait for the next change.
_FAST_KINDS = frozenset({'veto', 'ready', 'queue'})
# Closed sessions whose map results still belong on the page.
_SHOWN_CLOSED_REASONS = frozenset({CLOSED_RESULT_ENTERED, 'confirmed'})


@dataclass(frozen=True, kw_only=True)
class MapTile:
    """A map of the pool on the veto board."""

    map_name: str
    label: str
    state: str  # ban, pick, decider, free
    team: str | None = None
    number: int | None = None  # position in the series
    drawn: bool = False


@dataclass(frozen=True, kw_only=True)
class StepItem:
    number: int
    kind: str  # BAN, PICK, DECIDER
    team: str | None
    status: str  # done, on, open


@dataclass(frozen=True, kw_only=True)
class SeriesTile:
    """A map of the series with its score."""

    number: int
    label: str
    state: str  # NEXT, LIVE, FINISHED
    score: tuple[int, int] | None  # left, right
    winner: str | None
    origin: str  # pick, decider, drawn
    pick_team: str | None
    needed_at: int | None  # played only at this many maps each


@dataclass(frozen=True, kw_only=True)
class ServerPanel:
    """What one viewer sees of a session.

    The connect line is only set for viewers who may join the server.
    """

    kind: str
    viewer: str
    side: str | None  # the side of the viewer
    can_act: bool  # captain or single player of a side, tournament running
    turn: bool
    fast: bool
    played: bool
    team_names: Mapping[str, str]
    best_of: int
    pool_size: int
    since: datetime
    # map veto
    tiles: tuple[MapTile, ...] = ()
    steps: tuple[StepItem, ...] = ()
    current_side: str | None = None
    current_kind: str | None = None
    expected_step: int = 0
    remaining: int | None = None
    hint: str | None = None  # your_turn, decider
    # ready check
    veto_done: bool = True  # `False`: the maps were drawn, without a veto
    confirmed: Mapping[str, bool] = field(default_factory=dict)
    alert_minutes: int = DEFAULT_READY_ALERT_MINUTES
    # queue
    queue_position: int | None = None
    servers_busy: bool = False
    # server
    first_map: str | None = None
    connect_line: str | None = field(default=None, repr=False)
    password_missing: bool = False
    series: tuple[SeriesTile, ...] = ()

    @property
    def clock(self) -> str | None:
        if self.remaining is None:
            return None
        minutes, seconds = divmod(self.remaining, 60)
        return f'{minutes}:{seconds:02d}'


@dataclass(frozen=True, kw_only=True)
class ServerHero:
    """What the score hero shows of a session."""

    kind: str | None  # `None`: the session is closed
    score: tuple[int, int] | None  # left, right
    series: tuple[SeriesTile, ...]
    automatic: bool  # the result came from the server


def determine_viewer(
    user_id: UserID | None,
    sides: Mapping[str, tuple[UserID | None, Collection[UserID]]],
    *,
    is_orga: bool,
) -> str:
    """Return the role of the user; `sides` maps `a`/`b` to captain and
    members.
    """
    if user_id is not None:
        for side, (captain_id, member_ids) in sides.items():
            if user_id in member_ids:
                role = 'captain' if user_id == captain_id else 'member'
                return f'{role}_{side}'

    return ORGA if is_orga else GUEST


def build_panel(
    session: Tmt2Session,
    viewer: str,
    *,
    team_names: Mapping[str, str],
    now: datetime,
    ongoing: bool = True,
    queue_position: int | None = None,
    servers_busy: bool = False,
    alert_minutes: int = DEFAULT_READY_ALERT_MINUTES,
) -> ServerPanel | None:
    """Return the panel of an open session as `viewer` sees it."""
    if session.state == Tmt2State.CLOSED:
        return None

    kind = _KINDS[session.state]
    side = viewer[-1] if viewer.startswith(('captain_', 'member_')) else None
    can_act = ongoing and viewer.startswith('captain_')
    confirmed = {
        'a': session.confirmed_at_a is not None,
        'b': session.confirmed_at_b is not None,
    }
    values: dict = {}

    if kind == 'veto':
        values = _veto_values(session, side, team_names, now)
    elif kind == 'queue':
        values = {
            'queue_position': queue_position,
            'servers_busy': servers_busy or (queue_position or 1) > 1,
        }
    elif kind in ('assigned', 'live') and viewer != GUEST:
        values = _connect_values(session)

    turn = can_act and (
        (kind == 'veto' and values.get('current_side') == side)
        or (kind == 'ready' and not confirmed.get(side or ''))
    )
    maps = series_maps(session.steps)

    return ServerPanel(
        kind=kind,
        viewer=viewer,
        side=side,
        can_act=can_act,
        turn=turn or (kind == 'assigned' and side is not None),
        fast=kind in _FAST_KINDS and viewer != GUEST,
        played=kind in ('live', 'result') or session.live_at is not None,
        team_names=team_names,
        best_of=session.best_of,
        pool_size=len(session.map_pool),
        since=_naive_utc(session.alerted_at or session.updated_at),
        confirmed=confirmed,
        veto_done=any(step.side is not None for step in session.steps),
        alert_minutes=alert_minutes,
        first_map=_map_label(maps[0]) if maps else None,
        series=build_series(session, team_names),
        **values,
    )


def _veto_values(
    session: Tmt2Session,
    side: str | None,
    team_names: Mapping[str, str],
    now: datetime,
) -> dict:
    steps = session.steps
    step = current_step(steps)
    index = sum(1 for s in steps if s.map_name is not None)
    following = steps[index + 1] if index + 1 < len(steps) else None
    current_side = (
        None if step is None or step.side is None else step.side.value
    )

    hint = None
    if following is not None and current_side != side:
        if side is not None and _side_value(following) == side:
            hint = 'your_turn'
        elif following.kind == VetoKind.DECIDER:
            hint = 'decider'

    remaining = None
    if session.step_deadline is not None:
        left = _naive_utc(session.step_deadline) - _naive_utc(now)
        remaining = max(0, math.ceil(left.total_seconds()))

    return {
        'tiles': tuple(
            _map_tile(session, name, team_names) for name in session.map_pool
        ),
        'steps': tuple(
            StepItem(
                number=number,
                kind=item.kind.value,
                team=_team_of(item, team_names),
                status='done'
                if item.map_name is not None
                else 'on'
                if number == index + 1
                else 'open',
            )
            for number, item in enumerate(steps, start=1)
        ),
        'current_side': current_side,
        'current_kind': None if step is None else step.kind.value,
        'expected_step': index,
        'remaining': remaining,
        'hint': hint,
    }


def _map_tile(
    session: Tmt2Session, name: str, team_names: Mapping[str, str]
) -> MapTile:
    step = next((s for s in session.steps if s.map_name == name), None)
    if step is None:
        return MapTile(map_name=name, label=_map_label(name), state='free')

    maps = series_maps(session.steps)
    return MapTile(
        map_name=name,
        label=_map_label(name),
        state=step.kind.value.lower(),
        team=_team_of(step, team_names),
        number=maps.index(name) + 1 if name in maps else None,
        drawn=step.drawn,
    )


def _connect_values(session: Tmt2Session) -> dict:
    ip, port = session.server_ip, session.server_port
    if not ip or not port or not _is_console_safe(ip):
        return {'password_missing': True}

    password = session.server_password
    if not password or not _is_console_safe(password):
        return {
            'connect_line': f'connect {ip}:{port}',
            'password_missing': True,
        }

    return {'connect_line': f'password "{password}"; connect {ip}:{port}'}


def build_series(
    session: Tmt2Session,
    team_names: Mapping[str, str],
    *,
    left_is_a: bool = True,
) -> tuple[SeriesTile, ...]:
    """Return the maps of the series once all of them are known."""
    if current_step(session.steps) is not None:
        return ()

    entries: list[tuple[str, SeriesMap | None]] = [
        (m.map_name, m) for m in session.maps
    ] or [(name, None) for name in series_maps(session.steps)]
    started = any(
        m is not None and m.state in ('LIVE', 'FINISHED') for _, m in entries
    )
    tiles = []
    for number, (name, played) in enumerate(entries, start=1):
        state = 'NEXT' if played is None else played.state
        score = winner = None
        if played is not None and state in ('LIVE', 'FINISHED'):
            score = (played.score_a, played.score_b)
            if state == 'FINISHED' and played.score_a != played.score_b:
                winner = team_names[
                    'a' if played.score_a > played.score_b else 'b'
                ]
            if not left_is_a:
                score = score[::-1]

        step = next((s for s in session.steps if s.map_name == name), None)
        origin = 'drawn'
        if step is not None and step.kind == VetoKind.DECIDER:
            origin = 'decider'
        elif step is not None and step.side is not None:
            origin = 'pick'

        is_last_of_series = number == len(entries) and session.best_of > 1
        tiles.append(
            SeriesTile(
                number=number,
                label=_map_label(name),
                state=state,
                score=score,
                winner=winner,
                origin=origin,
                pick_team=None if step is None else _team_of(step, team_names),
                needed_at=(session.best_of - 1) // 2
                if state == 'NEXT' and started and is_last_of_series
                else None,
            )
        )

    return tuple(tiles)


def build_hero(
    session: Tmt2Session,
    team_names: Mapping[str, str],
    *,
    confirmed: bool,
    left_is_a: bool,
) -> ServerHero | None:
    """Return what the score hero shows, or `None` for nothing."""
    closed = session.state == Tmt2State.CLOSED
    if closed and not (
        confirmed and session.closed_reason in _SHOWN_CLOSED_REASONS
    ):
        return None

    series = build_series(session, team_names, left_is_a=left_is_a)
    if closed and not any(tile.score for tile in series):
        series = ()

    score = None
    if not confirmed and any(tile.score for tile in series):
        if session.best_of == 1:
            score = series[0].score
        else:
            score = maps_score(session.maps)
            if not left_is_a:
                score = score[::-1]

    return ServerHero(
        kind=None if closed else _KINDS[session.state],
        score=score,
        series=series,
        automatic=session.closed_reason == CLOSED_RESULT_ENTERED,
    )


def load_match_server(
    match: TournamentMatch,
    tournament: Tournament,
    contestants: list[TournamentMatchToContestant],
    teams_by_id: Mapping,
    participants_by_id: Mapping,
    *,
    user_id: UserID | None,
    is_orga: bool,
) -> tuple[ServerPanel | None, ServerHero | None]:
    """Return panel and hero of a match with a server session.

    With the connector switched off, only an open session is shown.
    """
    session = repository.find_open_session_for_match(match.id)
    if session is None and tournament.details.tmt2_enabled:
        latest = repository.get_session_revisions([match.id]).get(match.id)
        session = repository.find_session(latest[0]) if latest else None
    if (
        session is None
        or session.pairing_generation != match.pairing_generation
    ):
        return None, None

    by_row = {c.id: c for c in contestants}
    side_a = by_row.get(session.contestant_a_id)
    side_b = by_row.get(session.contestant_b_id)
    if side_a is None or side_b is None:
        return None, None
    pair = {'a': side_a, 'b': side_b}

    team_names = {
        side: _contestant_name(c, teams_by_id, participants_by_id)
        for side, c in pair.items()
    }
    hero = build_hero(
        session,
        team_names,
        confirmed=match.confirmed_by is not None,
        left_is_a=contestants[0].id == session.contestant_a_id,
    )
    if session.state == Tmt2State.CLOSED or match.confirmed_by is not None:
        return None, hero

    viewer = determine_viewer(
        user_id,
        {
            side: _side_users(c, teams_by_id, participants_by_id)
            for side, c in pair.items()
        }
        if user_id is not None
        else {},
        is_orga=is_orga,
    )
    queue_position = None
    servers_busy = False
    if session.state == Tmt2State.WAITING:
        waiting = [
            s.id for s in repository.get_waiting_sessions(session.party_id)
        ]
        if session.id in waiting:
            queue_position = waiting.index(session.id) + 1
        health = repository.find_health(session.party_id)
        servers_busy = health is not None and health.servers_free == 0

    panel = build_panel(
        session,
        viewer,
        team_names=team_names,
        now=datetime.now(UTC).replace(tzinfo=None),
        ongoing=accepts_actions(tournament, match),
        queue_position=queue_position,
        servers_busy=servers_busy,
        alert_minutes=tournament.details.tmt2_ready_alert_minutes
        or DEFAULT_READY_ALERT_MINUTES,
    )
    return panel, hero


def _contestant_name(
    contestant: TournamentMatchToContestant,
    teams_by_id: Mapping,
    participants_by_id: Mapping,
) -> str:
    if contestant.team_id:
        team = teams_by_id.get(contestant.team_id)
        return team.name if team else '?'

    user = participants_by_id.get(contestant.participant_id)
    return (user.screen_name if user else None) or '?'


def _side_users(
    contestant: TournamentMatchToContestant,
    teams_by_id: Mapping,
    participants_by_id: Mapping,
) -> tuple[UserID | None, frozenset[UserID]]:
    """Return captain and current members of a side."""
    if contestant.team_id:
        team = teams_by_id.get(contestant.team_id)
        members = tournament_repository.get_participants_for_team(
            contestant.team_id
        )
        return (
            team.captain_user_id if team else None,
            frozenset(m.user_id for m in members),
        )

    user = participants_by_id.get(contestant.participant_id)
    if user is None:
        return None, frozenset()
    return user.id, frozenset({user.id})


def _side_value(step: VetoStep) -> str | None:
    return None if step.side is None else step.side.value


def _team_of(step: VetoStep, team_names: Mapping[str, str]) -> str | None:
    side = _side_value(step)
    return None if side is None else team_names[side]


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)
