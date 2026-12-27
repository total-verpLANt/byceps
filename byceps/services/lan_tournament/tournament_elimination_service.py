"""
byceps.services.lan_tournament.tournament_elimination_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence

from . import (
    tournament_domain_service as domain_service,
    tournament_elimination_domain_service as elimination_domain,
    tournament_match_service,
    tournament_qualification_domain_service as qualification_domain,
    tournament_repository,
    tournament_waitlist_repository,
)
from .models.bracket import Bracket
from .models.contestant_type import ContestantType
from .models.game_format import GameFormat
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from .tournament_elimination_domain_service import FfaLobbyView, OutReason


def get_out_states(tournament_id: TournamentID) -> dict[str, OutReason]:
    """Return the out state of every contestant of the tournament.

    The contestant ID is the team ID in a team tournament, else the
    participant ID. An unknown tournament has no states.
    """
    return get_out_states_for_tournaments([tournament_id]).get(
        tournament_id, {}
    )


def get_out_states_for_tournaments(
    tournament_ids: Collection[TournamentID],
) -> dict[TournamentID, dict[str, OutReason]]:
    """Return the out states of every contestant, by tournament.

    The matches and their sides come with one query each for all
    tournaments. Nothing is stored, locked or committed. An unknown
    tournament is left out.
    """
    tournaments = {}
    for tournament_id in tournament_ids:
        tournament = tournament_repository.find_tournament(tournament_id)
        if tournament is not None:
            tournaments[tournament_id] = tournament

    matches_of: dict[TournamentID, list[TournamentMatch]] = defaultdict(list)
    for match in tournament_repository.get_matches_for_tournaments(
        [t.id for t in tournaments.values()]
    ):
        matches_of[match.tournament_id].append(match)

    sides = tournament_repository.get_contestants_for_matches(
        [m.id for matches in matches_of.values() for m in matches]
    )

    return {
        tournament_id: _out_states(tournament, matches_of[tournament.id], sides)
        for tournament_id, tournament in tournaments.items()
    }


def _out_states(
    tournament: Tournament,
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
) -> dict[str, OutReason]:
    """Judge every active contestant of the tournament.

    A team on the waitlist is no contestant: it is reported as `WAITING`.
    """
    contestant_ids = _active_contestant_ids(tournament)
    states = judge_contestants(
        tournament,
        contestant_ids,
        matches,
        sides,
        active_ids=contestant_ids,
    )
    if _is_team_tournament(tournament):
        for team_id in tournament_waitlist_repository.get_waiting_team_ids(
            tournament.id
        ):
            states[str(team_id)] = OutReason.WAITING
    return states


def judge_contestants(
    tournament: Tournament,
    contestant_ids: Collection[str],
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
    *,
    active_ids: Collection[str],
    decisions: qualification_domain.DecisionOrders | None = None,
) -> dict[str, OutReason]:
    """Judge contestants from rows the caller has loaded.

    `active_ids` are the contestants that still hold a place in a lobby.
    Without `decisions`, the FFA tie decisions are read, if needed.
    """
    lobbies = _ffa_lobbies(tournament, matches, sides, active_ids, decisions)
    qualified = _playoff_contestant_ids(tournament, matches, sides)
    return {
        contestant_id: elimination_domain.contestant_out_reason(
            tournament,
            contestant_id,
            matches,
            sides,
            ffa_lobbies=lobbies,
            playoff_contestant_ids=qualified,
        )
        for contestant_id in contestant_ids
    }


def _is_team_tournament(tournament: Tournament) -> bool:
    return (
        domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )


def _active_contestant_ids(tournament: Tournament) -> frozenset[str]:
    """Return the teams of a team tournament, else the participants."""
    if _is_team_tournament(tournament):
        return frozenset(
            str(t.id)
            for t in tournament_repository.get_teams_for_tournament(
                tournament.id
            )
        )
    return frozenset(
        str(p.id)
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    )


def _playoff_contestant_ids(
    tournament: Tournament,
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
) -> frozenset[str] | None:
    """Return the contestants of the phase-2 matches of a released playoff.

    A release without a phase-2 contestant is not trusted: `None` makes
    the rule skip the qualification check instead of failing everybody.
    """
    if not tournament.has_playoffs or tournament.playoff_released_at is None:
        return None
    return (
        frozenset(
            domain_service.contestant_id(c)
            for match in matches
            if match.phase == 2
            for c in sides.get(match.id, ())
            if c.participant_id is not None or c.team_id is not None
        )
        or None
    )


def _pool(match: TournamentMatch) -> tuple[int, Bracket | None, int | None]:
    """Return the key of the pool round a lobby belongs to."""
    return (match.phase, match.bracket, match.round)


def _ffa_lobbies(
    tournament: Tournament,
    matches: Sequence[TournamentMatch],
    sides: Mapping[TournamentMatchID, Sequence[TournamentMatchToContestant]],
    active_ids: Collection[str],
    decisions: qualification_domain.DecisionOrders | None = None,
) -> list[FfaLobbyView]:
    """Rank every lobby of a free-for-all phase, as the engine does.

    A cutting lobby judges its own confirmation: its cut never waits for
    its sibling lobbies. A winners lobby never cuts and keeps the pool's.
    """
    lobbies = [
        match
        for match in matches
        if domain_service.game_format_for_phase(tournament, match.phase)
        == GameFormat.FREE_FOR_ALL
    ]
    if not lobbies:
        return []

    if decisions is None:
        decisions = tournament_match_service.ffa_decisions(tournament.id)
    cut = tournament.advancement_count or 1
    pools: dict[tuple, list[TournamentMatch]] = defaultdict(list)
    for match in lobbies:
        pools[_pool(match)].append(match)

    views = []
    for match in lobbies:
        pool = pools[_pool(match)]
        entries = list(sides.get(match.id, ()))
        lobby_cut = tournament_match_service.ffa_lobby_cut(
            match, entries, cut, active_ids, lobbies_in_round=len(pool)
        )
        ranking = tournament_match_service.rank_ffa_lobby(
            match, entries, lobby_cut, decisions, active_ids
        )
        if match.bracket in elimination_domain._CUTTING_FFA_BRACKETS:
            confirmed = match.confirmed_by is not None
        else:
            confirmed = all(m.confirmed_by is not None for m in pool)
        views.append(
            FfaLobbyView(
                match=match,
                ranking=ranking,
                cut=lobby_cut,
                round_confirmed=confirmed,
            )
        )
    return views
