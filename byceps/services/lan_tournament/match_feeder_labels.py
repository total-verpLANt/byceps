"""
byceps.services.lan_tournament.match_feeder_labels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Name the matches that still have to deliver entrants to other matches.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence

from flask_babel import gettext

from .models.tournament_match import TournamentMatch, TournamentMatchID
from .models.tournament_match_to_contestant import TournamentMatchToContestant


ContestantsByMatch = Mapping[
    TournamentMatchID, Sequence[TournamentMatchToContestant]
]


class _Feeds:
    """The match graph and who can still arrive over it."""

    def __init__(
        self,
        matches: Iterable[TournamentMatch],
        contestants_by_match: ContestantsByMatch,
    ) -> None:
        self.matches = list(matches)
        self._contestants_by_match = contestants_by_match
        self._incoming: dict[
            TournamentMatchID, list[tuple[str, TournamentMatch]]
        ] = {}
        for match in self.matches:
            for outcome, target_id in (
                ('winner', match.next_match_id),
                ('loser', match.loser_next_match_id),
            ):
                if target_id is not None:
                    self._incoming.setdefault(target_id, []).append(
                        (outcome, match)
                    )
        self._open: dict[
            TournamentMatchID, list[tuple[str, TournamentMatch]]
        ] = {}

    def entrant_count(self, match_id: TournamentMatchID) -> int:
        return sum(
            1
            for c in self._contestants_by_match.get(match_id, ())
            if c.team_id or c.participant_id
        )

    def open_feeders(
        self, match_id: TournamentMatchID
    ) -> list[tuple[str, TournamentMatch]]:
        """Return the feeders that can still deliver an entrant."""
        if match_id not in self._open:
            self._open[match_id] = [
                (outcome, feeder)
                for outcome, feeder in self._incoming.get(match_id, [])
                if self._can_deliver(feeder, outcome)
            ]
        return self._open[match_id]

    def _can_deliver(self, feeder: TournamentMatch, outcome: str) -> bool:
        if feeder.confirmed_by is not None:
            return False

        entrants = self.entrant_count(feeder.id)
        arriving = len(self.open_feeders(feeder.id))
        # A bye has no loser, and its winner has moved on already.
        if outcome == 'loser':
            return entrants + arriving >= 2
        return entrants >= 2 or arriving > 0


def open_slot_labels(
    matches: Iterable[TournamentMatch],
    contestants_by_match: ContestantsByMatch,
    name_of: Callable[[TournamentMatch], str],
) -> dict[str, list[str]]:
    """Return labels for the empty slots that have an open feeder.

    Contestants fill slots in arrival order, so a label belongs to an open
    feeder, not to a slot position.
    """
    feeds = _Feeds(matches, contestants_by_match)
    labels = {}
    for match in feeds.matches:
        free = 2 - feeds.entrant_count(match.id)
        if match.confirmed_by is not None or free <= 0:
            continue

        found = [
            f'{gettext("Loser") if outcome == "loser" else gettext("Winner")}'
            f' {name_of(feeder)}'
            for outcome, feeder in feeds.open_feeders(match.id)[:free]
        ]
        if found:
            labels[str(match.id)] = found
    return labels


def unplayed_match_ids(
    matches: Iterable[TournamentMatch],
    contestants_by_match: ContestantsByMatch,
) -> set[TournamentMatchID]:
    """Return the unconfirmed matches that are no byes.

    Whether they will never be played depends on the tournament status.
    """
    feeds = _Feeds(matches, contestants_by_match)
    return {
        match.id
        for match in feeds.matches
        if match.confirmed_by is None
        and feeds.entrant_count(match.id) + len(feeds.open_feeders(match.id))
        >= 2
    }
