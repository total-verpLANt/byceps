"""
byceps.services.lan_tournament.tournament_live_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Opaque state values: a new value means that a page shows old data.
"""

from datetime import datetime, UTC
from hashlib import sha256
from typing import Any

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from . import tournament_live_repository
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import TournamentMatchID


def get_match_state(tournament: Tournament, match_id: TournamentMatchID) -> str:
    """Return the state value of the match page."""
    return get_match_check(tournament, match_id)[0]


def get_match_check(
    tournament: Tournament, match_id: TournamentMatchID
) -> tuple[str, bool]:
    """Return the state value and if the match has an open server session."""
    *rows, sessions = tournament_live_repository.get_match_rows(
        tournament.id, match_id
    )
    has_session = any(is_open for _, _, is_open in sessions)
    rows.append(
        [(session_id, revision) for session_id, revision, _ in sessions]
    )

    return _digest('match', [_tournament_part(tournament), rows]), has_session


def get_tournament_state(tournament: Tournament) -> str:
    """Return the state value of the tournament's match overviews."""
    rows = tournament_live_repository.get_tournament_rows(tournament.id)

    return _digest('tournament', [_tournament_part(tournament), rows])


def get_own_state(
    party_id: PartyID,
    user_id: UserID,
    tournament_id: TournamentID | None = None,
) -> str:
    """Return the state value of what the user's own pages show."""
    rows = tournament_live_repository.get_own_rows(
        party_id, user_id, tournament_id
    )

    return _digest('own', rows)


def _tournament_part(tournament: Tournament) -> tuple:
    status = tournament.tournament_status

    return (
        status.name if status else None,
        tournament.playoff_released_at,
        tournament.leaderboard_closed_at,
        tournament.winner_team_id,
        tournament.winner_participant_id,
    )


def _digest(scope: str, parts: Any) -> str:
    text = repr((scope, _normalize(parts)))

    return sha256(text.encode()).hexdigest()[:32]


def _normalize(value: Any) -> Any:
    # The driver gives aware values in the session's time zone.
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    if isinstance(value, (list, tuple)):
        return tuple(_normalize(item) for item in value)

    return value
