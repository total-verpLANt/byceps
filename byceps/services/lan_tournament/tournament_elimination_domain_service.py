"""
byceps.services.lan_tournament.tournament_elimination_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from . import (
    tournament_domain_service as domain_service,
    tournament_qualification_domain_service as qualification_domain,
)
from .models.bracket import Bracket
from .models.contestant_type import ContestantType
from .models.elimination_mode import EliminationMode
from .models.game_format import GameFormat
from .models.tournament import Tournament
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from .models.tournament_participant import TournamentParticipant
from .models.tournament_status import TournamentStatus


class OutReason(Enum):
    NOT_OUT = 'not_out'
    BRACKET_LOSS = 'bracket_loss'
    FFA_CUT = 'ffa_cut'
    NOT_QUALIFIED = 'not_qualified'
    NOT_ON_ROSTER = 'not_on_roster'
    WAITING = 'waiting'


_STARTED_STATUSES = frozenset(
    {
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
    }
)

_BRACKET_MODES = frozenset(
    {
        EliminationMode.SINGLE_ELIMINATION,
        EliminationMode.DOUBLE_ELIMINATION,
    }
)

# Only these FFA lobbies eliminate. A winners lobby drops its bottom into
# the losers pool, and a grand final ends the tournament.
_CUTTING_FFA_BRACKETS = (None, Bracket.LOSERS)

_BRACKET_ORDER = {
    None: 0,
    Bracket.WINNERS: 0,
    Bracket.LOSERS: 1,
    Bracket.GRAND_FINAL: 2,
    Bracket.THIRD_PLACE: 3,
}


@dataclass(frozen=True, kw_only=True)
class FfaLobbyView:
    match: TournamentMatch
    ranking: qualification_domain.Ranking
    cut: int
    round_confirmed: bool


def participant_out_reason(
    tournament: Tournament,
    participant: TournamentParticipant,
    contestant_out: OutReason,
) -> OutReason:
    """Lift a contestant verdict to a participant row.

    In a team tournament, a participant without a team is not on the
    roster once the tournament is `ONGOING`, `PAUSED` or `COMPLETED`.
    Before that, and in solo tournaments, the contestant verdict applies.
    """
    team_tournament = (
        domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )
    if (
        team_tournament
        and participant.team_id is None
        and tournament.tournament_status in _STARTED_STATUSES
    ):
        return OutReason.NOT_ON_ROSTER
    return contestant_out


def contestant_out_reason(
    tournament: Tournament,
    contestant_id: str,
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
    *,
    ffa_lobbies: Sequence[FfaLobbyView] = (),
    playoff_contestant_ids: frozenset[str] | None = None,
) -> OutReason:
    """Return why a contestant is out of the tournament, if they are.

    Only the phase that runs the elimination is judged: phase 1 without
    playoffs, phase 2 once the playoffs are released. A contestant the
    release left out of phase 2 is not qualified. Round robin and
    highscore phases eliminate nobody.
    """
    phase = 1
    if tournament.has_playoffs:
        if tournament.playoff_released_at is None:
            return OutReason.NOT_OUT
        if (
            playoff_contestant_ids is not None
            and contestant_id not in playoff_contestant_ids
        ):
            return OutReason.NOT_QUALIFIED
        phase = 2

    game_format = domain_service.game_format_for_phase(tournament, phase)
    mode = domain_service.elimination_mode_for_phase(tournament, phase)
    if game_format == GameFormat.ONE_V_ONE and mode in _BRACKET_MODES:
        return _bracket_out_reason(contestant_id, phase, matches, sides)
    if game_format == GameFormat.FREE_FOR_ALL:
        return _ffa_out_reason(contestant_id, phase, ffa_lobbies)
    return OutReason.NOT_OUT


def _owned_sides(
    contestants: Sequence[TournamentMatchToContestant],
) -> list[TournamentMatchToContestant]:
    """Return the sides that hold a contestant, without empty slots."""
    return [
        c
        for c in contestants
        if c.participant_id is not None or c.team_id is not None
    ]


def _bracket_out_reason(
    contestant_id: str,
    phase: int,
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
) -> OutReason:
    """Return `BRACKET_LOSS` after a confirmed loss that leads nowhere."""
    for match in matches:
        if match.phase != phase or match.confirmed_by is None:
            continue
        owned = _owned_sides(sides.get(match.id, ()))
        ids = {domain_service.contestant_id(c) for c in owned}
        if contestant_id not in ids:
            continue
        # A bye, a draw or a missing score has no loser.
        result = domain_service.determine_match_winner(owned)
        winner = result.unwrap() if result.is_ok() else None
        if winner is None:
            continue
        if domain_service.contestant_id(winner) == contestant_id:
            continue

        target = match.loser_next_match_id
        # Both grand final contestants enter a wired reset, even its loser.
        if (
            match.bracket == Bracket.GRAND_FINAL
            and match.next_match_id is not None
        ):
            target = match.next_match_id
        if target is None:
            return OutReason.BRACKET_LOSS
    return OutReason.NOT_OUT


def _lobby_order(lobby: FfaLobbyView) -> tuple:
    """Order lobbies by creation, then by their place in the bracket."""
    match = lobby.match
    return (
        match.created_at,
        _BRACKET_ORDER[match.bracket],
        match.round or 0,
        match.group_order or 0,
        match.match_order or 0,
        str(match.id),
    )


def _ffa_out_reason(
    contestant_id: str, phase: int, ffa_lobbies: Sequence[FfaLobbyView]
) -> OutReason:
    """Return `FFA_CUT` when the latest lobby or a later round cut them."""
    own = [
        lobby
        for lobby in ffa_lobbies
        if lobby.match.phase == phase
        and any(e.contestant_id == contestant_id for e in lobby.ranking.entries)
    ]
    if not own:
        return OutReason.NOT_OUT

    latest = max(own, key=_lobby_order)
    if latest.match.bracket not in _CUTTING_FFA_BRACKETS:
        return OutReason.NOT_OUT
    if _later_round_exists(contestant_id, latest, phase, ffa_lobbies):
        return OutReason.FFA_CUT
    if not latest.round_confirmed:
        return OutReason.NOT_OUT

    entry = next(
        e for e in latest.ranking.entries if e.contestant_id == contestant_id
    )
    if entry.rank <= latest.cut:
        return OutReason.NOT_OUT
    if _in_open_cut_tie(latest.ranking, latest.cut, contestant_id):
        return OutReason.NOT_OUT
    return OutReason.FFA_CUT


def _later_round_exists(
    contestant_id: str,
    latest: FfaLobbyView,
    phase: int,
    ffa_lobbies: Sequence[FfaLobbyView],
) -> bool:
    """Tell if the pool of `latest` has a later round without them."""
    return any(
        lobby.match.phase == phase
        and lobby.match.bracket == latest.match.bracket
        and (lobby.match.round or 0) > (latest.match.round or 0)
        and all(e.contestant_id != contestant_id for e in lobby.ranking.entries)
        for lobby in ffa_lobbies
    )


def _in_open_cut_tie(
    ranking: qualification_domain.Ranking, cut: int, contestant_id: str
) -> bool:
    """Tell if an undecided tie across the cut holds the contestant."""
    return any(
        not tie.decided
        and tie.rank_from <= cut < tie.rank_to
        and contestant_id in tie.contestant_ids
        for tie in ranking.ties
    )
