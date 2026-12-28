"""
byceps.services.lan_tournament.tournament_checkin_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Check-in of participants and removal of no-shows.
"""

from collections.abc import Collection
from datetime import datetime, UTC
from functools import wraps
import logging
from uuid import UUID

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tournament_dashboard_repository,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_request_domain_service,
    tournament_schedule_domain_service as schedule_domain,
    tournament_team_service,
    tournament_waitlist_repository,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_details import CheckinMode, NoShowRule
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID


log = logging.getLogger(__name__)

NOT_REGISTERED_ERROR = (
    'You are not registered as a participant in this tournament.'
)
FOREIGN_PARTICIPANT_ERROR = 'Participant does not belong to this tournament.'
TEAM_WAITING_ERROR = 'Your team is on the waitlist.'
WAITING_TEAM_ORGA_ERROR = 'The team is on the waitlist.'
NOT_CAPTAIN_ERROR = 'Only the team captain can check in the team.'
NOT_CAPTAIN_UNDO_ERROR = (
    'Only the team captain can undo the check-in of the team.'
)
NOT_ON_SITE_ERROR = 'You have not been checked in at the party yet.'
TEAM_NOT_ON_SITE_ERROR = (
    'Not all team members have been checked in at the party yet.'
)

_PRE_START_STATUSES = frozenset(
    {TournamentStatus.REGISTRATION_OPEN, TournamentStatus.REGISTRATION_CLOSED}
)


def _rollback_on_failure(operation):
    """Release the locks and discard staged facts on `Err` or exception."""

    @wraps(operation)
    def wrapped(*args, **kwargs):
        try:
            result = operation(*args, **kwargs)
        except BaseException:
            tournament_repository.rollback_session()
            raise
        if result.is_err():
            tournament_repository.rollback_session()
        return result

    return wrapped


@_rollback_on_failure
def check_in(tournament_id: TournamentID, user_id: UserID) -> Result[int, str]:
    """Check in the user, or the whole team in captain mode.

    Return how many players were newly checked in.
    """
    tournament = _lock_tournament(tournament_id)
    selected = _select_own(tournament, user_id, NOT_CAPTAIN_ERROR)
    if selected.is_err():
        return Err(selected.unwrap_err())
    members, team_wide = selected.unwrap()
    targets = [p for p in members if p.checked_in_at is None]

    if targets and tournament.details.onsite_only:
        missing = get_missing_on_site(
            tournament.party_id, [p.user_id for p in targets]
        )
        if missing:
            return Err(
                TEAM_NOT_ON_SITE_ERROR if team_wide else NOT_ON_SITE_ERROR
            )

    return _store(tournament_id, targets, checked_in=True, user_id=user_id)


@_rollback_on_failure
def undo_check_in(
    tournament_id: TournamentID, user_id: UserID
) -> Result[int, str]:
    """Undo the check-in of the user, or of the team in captain mode.

    Return how many check-ins were cleared.
    """
    tournament = _lock_tournament(tournament_id)
    selected = _select_own(tournament, user_id, NOT_CAPTAIN_UNDO_ERROR)
    if selected.is_err():
        return Err(selected.unwrap_err())
    members, _ = selected.unwrap()
    targets = [p for p in members if p.checked_in_at is not None]

    return _store(tournament_id, targets, checked_in=False, user_id=user_id)


@_rollback_on_failure
def set_by_orga(
    tournament_id: TournamentID,
    participant_ids: Collection[TournamentParticipantID],
    checked_in: bool,
    initiator_id: UserID,
) -> Result[int, str]:
    """Set or clear the check-in of participants as an orga.

    The window and the on-site rule do not apply. Return how many rows
    changed.
    """
    tournament = _lock_tournament(tournament_id)
    if not schedule_domain.has_checkin(tournament):
        return Err(schedule_domain.NO_CHECKIN_ERROR)
    if tournament.tournament_status not in _PRE_START_STATUSES:
        return Err(schedule_domain.CHECKIN_STATUS_ERROR)

    wanted = {UUID(str(i)) for i in participant_ids}
    named = [p for p in _lock_participants(tournament_id) if p.id in wanted]
    if len(named) != len(wanted):
        return Err(FOREIGN_PARTICIPANT_ERROR)
    if checked_in:
        waiting = tournament_waitlist_repository.get_waiting_team_ids(
            tournament_id
        )
        if any(p.team_id in waiting for p in named):
            return Err(WAITING_TEAM_ORGA_ERROR)
    targets = [p for p in named if (p.checked_in_at is None) == checked_in]

    return _store(
        tournament_id, targets, checked_in=checked_in, user_id=initiator_id
    )


def remove_no_shows(
    tournament_id: TournamentID,
    due_at: datetime,
    failed: list[TournamentParticipantID] | None = None,
) -> int:
    """Remove the players who missed the check-in that ended at `due_at`.

    Only players who are no-shows at the first pass can be removed, so
    a player who moves up from the waitlist meanwhile stays, as does a
    team that moved up after the check-in ended. Each removal commits on
    its own; rule, end of the check-in, status and matches are checked
    again before each one. A team that the removals empty is deleted.
    Return how many players were removed; add those whose removal failed
    to `failed`.
    """
    at_start: dict[TournamentParticipantID, TournamentParticipant] = {}
    target_ids: set[TournamentParticipantID] | None = None
    tried: set[TournamentParticipantID] = set()
    removed_count = 0
    left_team_ids: set[TournamentTeamID] = set()

    try:
        while True:
            tournament = _lock_tournament(tournament_id)
            if not _may_remove(tournament, due_at):
                break

            current = {p.id: p for p in _lock_participants(tournament_id)}
            promoted_at = (
                tournament_waitlist_repository.get_team_promotion_times(
                    tournament_id
                )
            )
            if target_ids is None:
                at_start = current
                waiting_team_ids = (
                    tournament_waitlist_repository.get_waiting_team_ids(
                        tournament_id
                    )
                )
                target_ids = {
                    p.id
                    for p in schedule_domain.no_shows(
                        tournament,
                        list(current.values()),
                        due_at,
                        promoted_at,
                    )
                    if p.team_id not in waiting_team_ids
                }

            # Keep the removed ones, or a team would shrink to its
            # checked-in members and count as checked in.
            roster = {i: at_start[i] for i in tried} | current
            candidates = [
                p
                for p in schedule_domain.no_shows(
                    tournament, list(roster.values()), due_at, promoted_at
                )
                if p.id in target_ids
                and p.id not in tried
                and not (
                    p.checked_in_at is not None
                    and at_start[p.id].checked_in_at is None
                )
            ]
            if not candidates:
                break

            participant = _captains_last(tournament_id, candidates)[0]
            tried.add(participant.id)
            if _remove_no_show(tournament_id, participant):
                removed_count += 1
                if participant.team_id is not None:
                    left_team_ids.add(participant.team_id)
            elif failed is not None:
                failed.append(participant.id)
    finally:
        # Release the lock of the last pass.
        tournament_repository.rollback_session()

    for team_id in sorted(left_team_ids):
        _delete_emptied_team(tournament_id, team_id, due_at)

    return removed_count


def get_missing_on_site(
    party_id: PartyID, user_ids: Collection[UserID]
) -> set[UserID]:
    """Return the users who are not checked in at the party."""
    wanted = set(user_ids)
    return (
        wanted
        - tournament_dashboard_repository.get_user_ids_checked_in_at_party(
            party_id, wanted
        )
    )


def _lock_tournament(tournament_id: TournamentID) -> Tournament:
    tournament_repository.lock_tournament_for_update(tournament_id)
    return tournament_repository.get_tournament(tournament_id, fresh=True)


def _lock_participants(
    tournament_id: TournamentID,
) -> list[TournamentParticipant]:
    """Lock and re-read the active participants; tournament lock first."""
    ids = [
        p.id
        for p in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
    ]
    return [
        p
        for p in tournament_repository.get_participants_for_update(ids)
        if p.removed_at is None
    ]


def _select_own(
    tournament: Tournament, user_id: UserID, captain_error: str
) -> Result[tuple[list[TournamentParticipant], bool], str]:
    """Return the rows the user may set, and whether they are a team."""
    participants = _lock_participants(tournament.id)
    own = next((p for p in participants if p.user_id == user_id), None)
    if own is None:
        return Err(NOT_REGISTERED_ERROR)
    if own.team_id in tournament_waitlist_repository.get_waiting_team_ids(
        tournament.id
    ):
        return Err(TEAM_WAITING_ERROR)

    refusal = schedule_domain.checkin_refusal(tournament, datetime.now(UTC))
    if refusal is not None:
        return Err(refusal)

    if (
        tournament.details.checkin_mode != CheckinMode.CAPTAIN
        or own.team_id is None
    ):
        return Ok(([own], False))

    team = tournament_repository.get_team_for_update(own.team_id)
    if team.captain_user_id != user_id:
        return Err(captain_error)

    return Ok(([p for p in participants if p.team_id == own.team_id], True))


def _store(
    tournament_id: TournamentID,
    targets: list[TournamentParticipant],
    *,
    checked_in: bool,
    user_id: UserID,
) -> Result[int, str]:
    """Write the check-in with its audit entry and commit."""
    if not targets:
        tournament_repository.rollback_session()
        return Ok(0)

    tournament_repository.set_checked_in_flush(
        [p.id for p in targets],
        at=datetime.now(UTC) if checked_in else None,
        by=user_id if checked_in else None,
    )
    tournament_log_service.create_log_entry(
        'participant-checked-in'
        if checked_in
        else 'participant-check-in-undone',
        tournament_id,
        user_id,
        data={
            'participant_ids': [str(p.id) for p in targets],
            'user_ids': [str(p.user_id) for p in targets],
        },
        commit=False,
    )
    tournament_repository.commit_session()

    return Ok(len(targets))


def _may_remove(tournament: Tournament, due_at: datetime) -> bool:
    """Tell if the check-in that ended at `due_at` still removes."""
    closes_at = tournament.details.checkin_closes_at
    utc = tournament_request_domain_service.normalize_datetime_to_utc
    return (
        closes_at is not None
        and utc(closes_at) <= utc(due_at)
        and tournament.details.no_show_rule == NoShowRule.REMOVE
        and tournament.tournament_status in _PRE_START_STATUSES
        and not tournament_repository.get_matches_for_tournament(tournament.id)
    )


def _captains_last(
    tournament_id: TournamentID, participants: list[TournamentParticipant]
) -> list[TournamentParticipant]:
    """Order captains last, so a team that goes hands over no captaincy."""
    captains = {
        (team.id, team.captain_user_id)
        for team in tournament_repository.get_teams_for_tournament(
            tournament_id
        )
    }
    return sorted(
        participants, key=lambda p: (p.team_id, p.user_id) in captains
    )


def _remove_no_show(
    tournament_id: TournamentID, participant: TournamentParticipant
) -> bool:
    """Remove one no-show under the held lock; log a failure."""
    try:
        # Staged only: the removal commits it or rolls it back.
        tournament_log_service.create_log_entry(
            'participant-no-show-removed',
            tournament_id,
            None,
            data={
                'participant_id': str(participant.id),
                'user_id': str(participant.user_id),
            },
            commit=False,
        )
        # `_delete_emptied_team` has its own guards for an emptied team.
        result = tournament_participant_service.admin_remove_participant(
            tournament_id,
            participant.id,
            initiator=None,
            delete_emptied_team=False,
        )
    except Exception:
        tournament_repository.rollback_session()
        log.exception('Could not remove no-show %s', participant.id)
        return False

    if result.is_err():
        log.warning(
            'Could not remove no-show %s: %s',
            participant.id,
            result.unwrap_err(),
        )
        return False

    return True


def _delete_emptied_team(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    due_at: datetime,
) -> None:
    """Delete the team if it has no member left; log a failure."""
    try:
        tournament = _lock_tournament(tournament_id)
        teams = tournament_repository.get_teams_for_tournament(tournament_id)
        if (
            not _may_remove(tournament, due_at)
            or team_id not in {team.id for team in teams}
            or tournament_repository.get_participants_for_team(team_id)
        ):
            tournament_repository.rollback_session()
            return

        result = tournament_team_service.delete_team(team_id)
    except Exception:
        tournament_repository.rollback_session()
        log.exception('Could not delete emptied team %s', team_id)
        return

    if result.is_err():
        log.warning(
            'Could not delete emptied team %s: %s',
            team_id,
            result.unwrap_err(),
        )
