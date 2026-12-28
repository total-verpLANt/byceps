"""
byceps.services.lan_tournament.tournament_start_check_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Find the players who are not at the event before a tournament starts,
and remove them.
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
import logging
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_checkin_service,
    tournament_participant_service,
    tournament_repository,
    tournament_waitlist_repository,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_participant import TournamentParticipant
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID


log = logging.getLogger(__name__)

REMOVAL_STATUS_ERROR = 'Missing players can be removed only before the start.'
REMOVAL_FAILED_ERROR = 'Could not remove the player.'
START_MISSING_ACK_REQUIRED_ERROR = (
    'Not everybody is at the event. Confirm the start with the names shown.'
)
START_MISSING_CHANGED_ERROR = (
    'The list of missing players has changed. Check it and confirm again.'
)

_PRE_START_STATUSES = frozenset(
    {TournamentStatus.REGISTRATION_OPEN, TournamentStatus.REGISTRATION_CLOSED}
)


class MissingReason(StrEnum):
    NO_TICKET = 'no_ticket'
    NOT_CHECKED_IN = 'not_checked_in'


@dataclass(frozen=True)
class MissingPlayer:
    user: User
    team_name: str | None
    reason: MissingReason


@dataclass(frozen=True)
class MissingConfirmation:
    """What the organizer confirmed about the missing players."""

    acknowledged: bool
    fingerprint: str | None


@dataclass(frozen=True)
class RemovalOutcome:
    """What became of the submitted players.

    `still_present_count` are the ones who play and are no longer
    missing. `failed` pairs each player whose removal failed with a msgid.
    """

    removed_count: int
    still_present_count: int
    failed: tuple[tuple[UserID, str], ...]


def get_missing_at_event(tournament: Tournament) -> list[MissingPlayer]:
    """Return the players who are not checked in at the party.

    The order is by team name, then by screen name.
    """
    players = _get_active_players(tournament.id)
    reasons = _get_missing_reasons(
        tournament.party_id, {p.user_id for p in players}
    )
    if not reasons:
        return []

    users = user_service.get_users_indexed_by_id(set(reasons))
    team_names = {
        team.id: team.name
        for team in tournament_repository.get_teams_for_tournament(
            tournament.id
        )
    }
    missing = [
        MissingPlayer(
            user=users[p.user_id],
            team_name=team_names.get(p.team_id) if p.team_id else None,
            reason=reasons[p.user_id],
        )
        for p in players
        if p.user_id in reasons
    ]

    return sorted(
        missing,
        key=lambda m: (
            (m.team_name or '').casefold(),
            (m.user.screen_name or '').casefold(),
            str(m.user.id),
        ),
    )


def count_players(tournament_id: TournamentID) -> int:
    """Return how many players take part, waiting teams left out."""
    return len(_get_active_players(tournament_id))


def removal_empties_team(
    tournament_id: TournamentID, missing: Collection[MissingPlayer]
) -> bool:
    """Tell if removing the missing players leaves a team without any."""
    missing_ids = {m.user.id for m in missing}
    staying: set[TournamentTeamID] = set()
    leaving: set[TournamentTeamID] = set()
    for player in _get_active_players(tournament_id):
        if player.team_id is None:
            continue
        side = leaving if player.user_id in missing_ids else staying
        side.add(player.team_id)
    return bool(leaving - staying)


def fingerprint(missing: Collection[MissingPlayer]) -> str:
    """Return a short digest of who is missing and why, in any order."""
    lines = sorted(f'{m.user.id}:{m.reason}' for m in missing)
    return sha256('\n'.join(lines).encode()).hexdigest()[:16]


def check_confirmation(
    tournament: Tournament, confirmation: MissingConfirmation
) -> Result[tuple[UserID, ...], str]:
    """Return who is missing at a start, or refuse an unconfirmed one."""
    missing = get_missing_at_event(tournament)
    if not missing:
        return Ok(())
    if not confirmation.acknowledged:
        return Err(START_MISSING_ACK_REQUIRED_ERROR)
    if confirmation.fingerprint != fingerprint(missing):
        return Err(START_MISSING_CHANGED_ERROR)

    return Ok(tuple(m.user.id for m in missing))


def remove_missing(
    tournament_id: TournamentID,
    user_ids: Collection[UserID],
    initiator: User,
) -> Result[RemovalOutcome, str]:
    """Remove those of the submitted players who are still missing.

    Each removal commits on its own. Status and presence are checked
    again before each one, so a player who checked in meanwhile stays.
    """
    wanted = {UserID(UUID(str(i))) for i in user_ids}
    tried: set[UserID] = set()
    failed: list[tuple[UserID, str]] = []
    removed_count = 0

    try:
        while True:
            tournament = tournament_checkin_service._lock_tournament(
                tournament_id
            )
            players = [
                p
                for p in _get_active_players(tournament_id)
                if p.user_id in wanted
            ]
            reasons = _get_missing_reasons(
                tournament.party_id, {p.user_id for p in players}
            )
            candidates = [
                p
                for p in players
                if p.user_id in reasons and p.user_id not in tried
            ]

            if tournament.tournament_status not in _PRE_START_STATUSES:
                if not tried:
                    return Err(REMOVAL_STATUS_ERROR)
                failed.extend(
                    (p.user_id, REMOVAL_STATUS_ERROR) for p in candidates
                )
                break
            if not candidates:
                break

            participant = tournament_checkin_service._captains_last(
                tournament_id, candidates
            )[0]
            tried.add(participant.user_id)
            error = _remove(tournament_id, participant, initiator)
            if error is None:
                removed_count += 1
            else:
                failed.append((participant.user_id, error))
    finally:
        # Release the lock of the last pass.
        tournament_repository.rollback_session()

    present = (
        {p.user_id for p in players}
        - set(reasons)
        - {user_id for user_id, _ in failed}
    )

    return Ok(RemovalOutcome(removed_count, len(present), tuple(failed)))


def _get_active_players(
    tournament_id: TournamentID,
) -> list[TournamentParticipant]:
    """Return the participants, without the members of waiting teams.

    Removed and substituted-out rows are soft-deleted and not returned.
    """
    waiting_team_ids = tournament_waitlist_repository.get_waiting_team_ids(
        tournament_id
    )
    return [
        p
        for p in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
        if p.team_id not in waiting_team_ids
    ]


def _get_missing_reasons(
    party_id: PartyID, user_ids: set[UserID]
) -> dict[UserID, MissingReason]:
    """Return why each user who is not at the party is missing."""
    absent = tournament_checkin_service.get_missing_on_site(party_id, user_ids)
    with_ticket = ticket_service.select_ticket_users_for_party(absent, party_id)
    return {
        user_id: (
            MissingReason.NOT_CHECKED_IN
            if user_id in with_ticket
            else MissingReason.NO_TICKET
        )
        for user_id in absent
    }


def _remove(
    tournament_id: TournamentID,
    participant: TournamentParticipant,
    initiator: User,
) -> str | None:
    """Remove one player under the held lock; return why it failed."""
    try:
        result = tournament_participant_service.admin_remove_participant(
            tournament_id, participant.id, initiator=initiator
        )
    except Exception:
        tournament_repository.rollback_session()
        log.exception('Could not remove missing player %s', participant.id)
        return REMOVAL_FAILED_ERROR

    if result.is_err():
        return result.unwrap_err()

    return None
