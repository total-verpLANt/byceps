"""
byceps.services.lan_tournament.tournament_tmt2_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
import hashlib
import hmac
from random import Random
import re
from typing import Any
import unicodedata

from byceps.util.result import Err, Ok, Result

from . import tournament_domain_service
from .models.bracket import Bracket
from .models.elimination_mode import EliminationMode
from .models.tmt2 import (
    SeriesMap,
    Tmt2Problem,
    Tmt2SessionID,
    VetoKind,
    VetoStep,
)
from .models.tournament import Tournament
from .models.tournament_details import (
    DEFAULT_FIRST_STEP_MINUTES,
    DEFAULT_STEP_SECONDS,
    SeriesScore,
    TournamentDetails,
)
from .models.tournament_match import MatchSide, TournamentMatch
from .models.tournament_match_to_contestant import (
    TournamentMatchToContestantID,
)


MAP_NAME_PATTERN = re.compile(
    r'^(?:[a-z0-9_]{1,48}(?:/[a-z0-9_]{1,24})?|[0-9]{1,20})\Z'
)
MAX_MAP_POOL = 16
SERIES_LENGTHS = (1, 3, 5)
HOSTNAME_MAX = 96
PARTY_NAME_MAX = 20
TOURNAMENT_NAME_MAX = 24
TEAM_NAME_MAX = 20
PASSTHROUGH_PREFIX = 'lt:'
WEBHOOK_AUTH_HEADER = 'X-LT-TMT2-Token'
MAP_POOL_INVALID_ERROR = 'The TMT2 map pool contains an invalid map name.'
MAP_POOL_TOO_SMALL_ERROR = (
    'The TMT2 map pool has fewer maps than the series needs.'
)
MAP_POOL_TOO_LARGE_ERROR = 'The TMT2 map pool may hold at most 16 maps.'
MAP_POOL_DUPLICATE_ERROR = 'The TMT2 map pool lists a map twice.'
MAP_NOT_FREE_ERROR = 'This map is no longer free.'
VETO_FINISHED_ERROR = 'The map veto is already finished.'

_UNSAFE_RCON_CHARS = frozenset('";\\')
_STRIPPED_CATEGORIES = frozenset({'Cc', 'Cf'})
_MAP_POOL_SPLIT = re.compile(r'[,\r\n]+')
_SERVER_PASSWORD = re.compile(r'^sv_password = ([^\r\n]*)', re.MULTILINE)

_TEAM_A_FALLBACK = 'Team A'
_TEAM_B_FALLBACK = 'Team B'
_CONSOLE_PASSWORD_MAX = 128


def sanitize_rcon_text(value: str, max_length: int) -> str:
    """Strip rcon-significant and control characters, collapse blanks, cut."""
    kept: list[str] = []
    for char in value:
        if char.isspace():
            kept.append(' ')
        elif (
            char in _UNSAFE_RCON_CHARS
            or unicodedata.category(char) in _STRIPPED_CATEGORIES
        ):
            continue
        else:
            kept.append(char)

    collapsed = ' '.join(''.join(kept).split())
    return collapsed[: max(max_length, 0)].rstrip()


def parse_map_pool(raw: str | None) -> Result[tuple[str, ...], str]:
    """Split a comma or newline separated map list into valid map names."""
    if raw is None:
        return Ok(())

    names = tuple(
        name
        for name in (
            part.strip().lower() for part in _MAP_POOL_SPLIT.split(raw)
        )
        if name
    )

    if not all(MAP_NAME_PATTERN.match(name) for name in names):
        return Err(MAP_POOL_INVALID_ERROR)

    # A friendly suffix after `/` names the same map.
    bases = [name.split('/', 1)[0] for name in names]
    if len(set(bases)) != len(bases):
        return Err(MAP_POOL_DUPLICATE_ERROR)

    if len(names) > MAX_MAP_POOL:
        return Err(MAP_POOL_TOO_LARGE_ERROR)

    return Ok(names)


def _check_series(best_of: int, pool: Sequence[str]) -> None:
    if best_of not in SERIES_LENGTHS:
        raise ValueError('The series must be a best of 1, 3 or 5.')
    if len(pool) < best_of:
        raise ValueError('The map pool is smaller than the series.')


def _other_side(side: MatchSide) -> MatchSide:
    return MatchSide.B if side == MatchSide.A else MatchSide.A


def plan_veto(
    best_of: int, pool: Sequence[str], start: MatchSide
) -> tuple[VetoStep, ...]:
    """Plan one veto step per map of the pool, ending on the decider.

    A pool of a single map needs no choice: its decider is already filled.
    """
    _check_series(best_of, pool)

    pick_count = best_of - 1
    ban_count = len(pool) - best_of
    # A best of 1 has no picks, so every ban comes first.
    early_bans = min(2, ban_count) if pick_count else ban_count
    kinds = (
        [VetoKind.BAN] * early_bans
        + [VetoKind.PICK] * pick_count
        + [VetoKind.BAN] * (ban_count - early_bans)
    )
    sides = (start, _other_side(start))
    steps = [
        VetoStep(kind=kind, side=sides[index % 2])
        for index, kind in enumerate(kinds)
    ]
    decider = VetoStep(
        kind=VetoKind.DECIDER,
        side=None,
        map_name=pool[0] if len(pool) == 1 else None,
    )

    return (*steps, decider)


def draw_maps(
    best_of: int, pool: Sequence[str], rng: Random
) -> tuple[str, ...]:
    """Draw the maps of a series for a tournament without a veto."""
    _check_series(best_of, pool)

    return tuple(rng.sample(list(pool), best_of))


def current_step(steps: Sequence[VetoStep]) -> VetoStep | None:
    """Return the first step without a map, or `None` if the veto is done."""
    return next((step for step in steps if step.map_name is None), None)


def free_maps(
    steps: Sequence[VetoStep], pool: Sequence[str]
) -> tuple[str, ...]:
    """Return the maps of the pool that no step has taken."""
    taken = {step.map_name for step in steps}
    return tuple(name for name in pool if name not in taken)


def apply_step(
    session_steps: Sequence[VetoStep],
    map_name: str,
    *,
    pool: Sequence[str],
    drawn: bool,
) -> Result[tuple[VetoStep, ...], str]:
    """Put the map into the current step; fill the decider when it is left."""
    steps = list(session_steps)
    index = next(
        (i for i, step in enumerate(steps) if step.map_name is None), None
    )
    if index is None:
        return Err(VETO_FINISHED_ERROR)

    if map_name not in free_maps(steps, pool):
        return Err(MAP_NOT_FREE_ERROR)

    steps[index] = replace(steps[index], map_name=map_name, drawn=drawn)

    remaining = free_maps(steps, pool)
    last = steps[-1]
    if (
        len(remaining) == 1
        and last.kind == VetoKind.DECIDER
        and last.map_name is None
    ):
        steps[-1] = replace(last, map_name=remaining[0])

    return Ok(tuple(steps))


def series_maps(steps: Sequence[VetoStep]) -> tuple[str, ...]:
    """Return the maps to play: the picks in order, then the decider."""
    return tuple(
        step.map_name
        for kind in (VetoKind.PICK, VetoKind.DECIDER)
        for step in steps
        if step.kind == kind and step.map_name is not None
    )


def step_limit(
    details: TournamentDetails, steps: Sequence[VetoStep]
) -> timedelta:
    """Return the time limit of the current step.

    The first step of each side gets the long limit.
    """
    step = current_step(steps)
    if step is None:
        raise ValueError('The veto has no open step.')

    taken = steps[: steps.index(step)]
    if any(earlier.side == step.side for earlier in taken):
        seconds = details.tmt2_step_seconds
        return timedelta(seconds=seconds or DEFAULT_STEP_SECONDS)

    minutes = details.tmt2_first_step_minutes
    return timedelta(minutes=minutes or DEFAULT_FIRST_STEP_MINUTES)


def best_of_for_match(
    match: TournamentMatch,
    tournament: Tournament,
    last_round: int | None,
) -> int:
    """Return the series length of a match, as the schedule estimates it.

    `last_round` is the last winners bracket round of the match's phase.
    """
    details = tournament.details
    mode = tournament_domain_service.elimination_mode_for_phase(
        tournament, match.phase
    )

    chosen: int | None = None
    if mode != EliminationMode.ROUND_ROBIN:
        if match.bracket == Bracket.GRAND_FINAL:
            chosen = details.best_of_final
        elif match.bracket == Bracket.THIRD_PLACE:
            chosen = details.best_of_third_place
        # Single elimination matches carry no bracket.
        elif match.bracket in (None, Bracket.WINNERS):
            if match.round is not None and last_round is not None:
                if match.round == last_round:
                    chosen = details.best_of_final
                elif match.round == last_round - 1:
                    chosen = details.best_of_semifinal

    return chosen or details.best_of or 1


def maps_score(maps: Sequence[SeriesMap]) -> tuple[int, int]:
    """Count the finished maps each side has won."""
    finished = [m for m in maps if m.state == 'FINISHED']
    return (
        sum(1 for m in finished if m.score_a > m.score_b),
        sum(1 for m in finished if m.score_b > m.score_a),
    )


def _rounds_score(maps: Sequence[SeriesMap]) -> tuple[int, int]:
    finished = [m for m in maps if m.state == 'FINISHED']
    return (
        sum(m.score_a for m in finished),
        sum(m.score_b for m in finished),
    )


def _winner(score: tuple[int, int]) -> int:
    return (score[0] > score[1]) - (score[0] < score[1])


def final_score(
    maps: Sequence[SeriesMap],
    best_of: int,
    series_score: SeriesScore | None,
) -> Result[tuple[int, int], Tmt2Problem]:
    """Return the score to store for a finished match.

    A best of 1 counts rounds. A series counts maps unless the setting
    asks for rounds. A tie, or a score that names another winner than the
    maps do, is unclear.
    """
    by_maps = maps_score(maps)
    if best_of == 1 or series_score == SeriesScore.ROUNDS:
        score = _rounds_score(maps)
    else:
        score = by_maps

    if _winner(score) == 0 or _winner(score) != _winner(by_maps):
        return Err(Tmt2Problem.UNCLEAR_RESULT)

    return Ok(score)


def _team_label(name: str, fallback: str) -> str:
    return sanitize_rcon_text(name, TEAM_NAME_MAX) or fallback


def build_hostname(
    party_title: str, tournament_name: str, team_a: str, team_b: str
) -> str:
    """Build the server hostname `<party> - <tournament> | <A> vs <B>`."""
    scope = ' - '.join(
        part
        for part in (
            sanitize_rcon_text(party_title, PARTY_NAME_MAX),
            sanitize_rcon_text(tournament_name, TOURNAMENT_NAME_MAX),
        )
        if part
    )
    matchup = (
        f'{_team_label(team_a, _TEAM_A_FALLBACK)} vs '
        f'{_team_label(team_b, _TEAM_B_FALLBACK)}'
    )
    hostname = f'{scope} | {matchup}' if scope else matchup
    return hostname[:HOSTNAME_MAX].rstrip()


def passthrough_for(session_id: Tmt2SessionID) -> str:
    """Return the TMT2 match passthrough that identifies a session."""
    return f'{PASSTHROUGH_PREFIX}{session_id}'


def build_create_payload(
    *,
    session_id: Tmt2SessionID,
    hostname: str,
    team_a_name: str,
    team_a_contestant_id: TournamentMatchToContestantID,
    team_b_name: str,
    team_b_contestant_id: TournamentMatchToContestantID,
    maps: Sequence[str],
    webhook_base_url: str | None,
    webhook_token: str | None,
    log_address: str | None,
) -> dict[str, Any]:
    """Build the body of `POST /api/matches`.

    `maps` are the maps to play, in order. A name that does not match
    `MAP_NAME_PATTERN` raises `ValueError`: TMT2 puts map names into rcon
    commands.
    """
    if not maps or not all(MAP_NAME_PATTERN.match(name) for name in maps):
        raise ValueError('The maps hold an invalid map name.')

    payload: dict[str, Any] = {
        'passthrough': passthrough_for(session_id),
        'mapPool': list(maps),
        'teamA': {
            'name': _team_label(team_a_name, _TEAM_A_FALLBACK),
            'passthrough': str(team_a_contestant_id),
        },
        'teamB': {
            'name': _team_label(team_b_name, _TEAM_B_FALLBACK),
            'passthrough': str(team_b_contestant_id),
        },
        'electionSteps': [
            {
                'map': {'mode': 'FIXED', 'fixed': name},
                'side': {'mode': 'KNIFE'},
            }
            for name in maps
        ],
        'gameServer': None,
        'rconCommands': {
            'init': [f'hostname "{sanitize_rcon_text(hostname, HOSTNAME_MAX)}"']
        },
        'mode': 'SINGLE',
        'matchEndAction': 'KICK_ALL',
        'canClinch': True,
    }
    if webhook_base_url:
        if not webhook_token:
            raise ValueError('A webhook needs a token.')
        payload['webhookUrl'] = (
            f'{webhook_base_url.rstrip("/")}/lan-tournaments/integrations/'
            f'tmt2/sessions/{session_id}/webhook'
        )
        payload['webhookHeaders'] = {WEBHOOK_AUTH_HEADER: webhook_token}
    if log_address:
        payload['tmtLogAddress'] = log_address

    return payload


def hash_webhook_token(token: str) -> str:
    """Return the SHA-256 hex digest the token is stored as."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def token_matches(token: str | None, token_hash: str) -> bool:
    """Check a presented webhook token against the stored digest."""
    if not token:
        return False

    return hmac.compare_digest(
        hash_webhook_token(token).encode('ascii'),
        token_hash.encode('utf-8'),
    )


def parse_server_password(rcon_response: str) -> str | None:
    """Extract the value of `sv_password` from an rcon response."""
    match = _SERVER_PASSWORD.search(rcon_response)
    if match is None or not match.group(1):
        return None

    return match.group(1)


def _is_console_safe(text: str) -> bool:
    """Tell whether `text` survives `sanitize_rcon_text` unchanged."""
    return (
        0 < len(text) <= _CONSOLE_PASSWORD_MAX
        and sanitize_rcon_text(text, len(text)) == text
    )
