"""
byceps.services.lan_tournament.tournament_schedule_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Pure rules for sign-up times, check-in and reminders.

Each datetime argument may be naive (read as UTC) or aware.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from . import tournament_request_domain_service
from .models.scheduled_action import ScheduledActionKind
from .models.tournament import Tournament
from .models.tournament_details import CheckinMode, TournamentDetails
from .models.tournament_participant import TournamentParticipant
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeamID


START_REMINDER_LEAD = timedelta(minutes=60)
REMINDER_GRACE = timedelta(minutes=30)

NO_CHECKIN_ERROR = 'This tournament has no check-in.'
CHECKIN_STATUS_ERROR = 'Check-in is not possible in this tournament status.'
CHECKIN_NOT_STARTED_ERROR = 'Check-in has not started yet.'
CHECKIN_ENDED_ERROR = 'Check-in has already ended.'

_CHECKIN_MODES = frozenset({CheckinMode.CAPTAIN, CheckinMode.EVERYONE})
_PRE_START_STATUSES = frozenset(
    {TournamentStatus.REGISTRATION_OPEN, TournamentStatus.REGISTRATION_CLOSED}
)

_utc = tournament_request_domain_service.normalize_datetime_to_utc


def planned_actions(
    details: TournamentDetails, start_time: datetime | None, now: datetime
) -> dict[ScheduledActionKind, datetime]:
    """Return the actions due after `now`, as aware UTC.

    `details` times and `start_time` are naive UTC by convention.
    """
    has_mode = details.checkin_mode in _CHECKIN_MODES
    due_times = {
        ScheduledActionKind.OPEN_REGISTRATION: details.registration_opens_at,
        ScheduledActionKind.CLOSE_REGISTRATION: details.registration_closes_at,
    }
    if has_mode:
        due_times[ScheduledActionKind.CLOSE_CHECKIN] = details.checkin_closes_at
    if details.reminders:
        if has_mode:
            due_times[ScheduledActionKind.REMIND_CHECKIN] = (
                details.checkin_opens_at
            )
        if start_time is not None:
            due_times[ScheduledActionKind.REMIND_START] = (
                _utc(start_time) - START_REMINDER_LEAD
            )

    aware_now = _utc(now)
    return {
        kind: _utc(due_at)
        for kind, due_at in due_times.items()
        if due_at is not None and _utc(due_at) > aware_now
    }


def accepts_registration(tournament: Tournament, *, has_matches: bool) -> bool:
    """Tell if players may still sign up."""
    if tournament.tournament_status == TournamentStatus.REGISTRATION_OPEN:
        return True

    return (
        tournament.tournament_status == TournamentStatus.REGISTRATION_CLOSED
        and tournament.details.late_signup
        and not has_matches
    )


def has_checkin(tournament: Tournament) -> bool:
    """Tell if the tournament has a check-in."""
    return tournament.details.checkin_mode in _CHECKIN_MODES


def checkin_refusal(tournament: Tournament, now: datetime) -> str | None:
    """Return why a player cannot check in at `now`, or `None`.

    The window includes its start and excludes its end, the moment the
    closing action is due. An empty bound is open.
    """
    if not has_checkin(tournament):
        return NO_CHECKIN_ERROR

    if tournament.tournament_status not in _PRE_START_STATUSES:
        return CHECKIN_STATUS_ERROR

    opens_at = tournament.details.checkin_opens_at
    if opens_at is not None and _utc(now) < _utc(opens_at):
        return CHECKIN_NOT_STARTED_ERROR

    closes_at = tournament.details.checkin_closes_at
    if closes_at is not None and _utc(now) >= _utc(closes_at):
        return CHECKIN_ENDED_ERROR

    return None


def is_team_checked_in(
    tournament: Tournament, members: Sequence[TournamentParticipant]
) -> bool:
    """Tell if enough active members of a team are checked in.

    In captain mode one is enough, because the captain checks in the
    whole team and a later member must not undo that. Else enough means
    `min_players_in_team`, or all members if that is unset.
    """
    active = [member for member in members if member.removed_at is None]
    if tournament.details.checkin_mode == CheckinMode.CAPTAIN:
        return any(member.checked_in_at is not None for member in active)

    required = tournament.min_players_in_team
    if required is None:
        required = len(active)

    checked_in = sum(member.checked_in_at is not None for member in active)
    return checked_in >= max(required, 1)


def no_shows(
    tournament: Tournament,
    participants: Sequence[TournamentParticipant],
    due_at: datetime,
    promoted_at: Mapping[TournamentTeamID, datetime] | None = None,
) -> list[TournamentParticipant]:
    """Return the players who missed the check-in that ended at `due_at`.

    Only active players who joined before `due_at` count, also when a
    team is judged; a member of a team in `promoted_at` joins no earlier
    than the team moved up. Times may be naive UTC or aware.
    """
    if not has_checkin(tournament):
        return []

    cutoff = _utc(due_at)
    promoted_at = promoted_at or {}

    def joined_at(participant: TournamentParticipant) -> datetime:
        times = [participant.created_at]
        team_id = participant.team_id
        if team_id is not None and team_id in promoted_at:
            times.append(promoted_at[team_id])
        return max(map(_utc, times))

    eligible = [
        participant
        for participant in participants
        if participant.removed_at is None and joined_at(participant) < cutoff
    ]

    teams: dict[TournamentTeamID, list[TournamentParticipant]] = {}
    for participant in eligible:
        if participant.team_id is not None:
            teams.setdefault(participant.team_id, []).append(participant)
    checked_in_team_ids = {
        team_id
        for team_id, members in teams.items()
        if is_team_checked_in(tournament, members)
    }

    return [
        participant
        for participant in eligible
        if (
            participant.checked_in_at is None
            if participant.team_id is None
            else participant.team_id not in checked_in_team_ids
        )
    ]
