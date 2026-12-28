"""
byceps.services.lan_tournament.tournament_waitlist_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
import dataclasses
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Any

from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result

from . import (
    signals,
    tournament_coin_service,
    tournament_domain_service,
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_waitlist_repository,
)
from .events import (
    ParticipantJoinedEvent,
    ParticipantPromotedEvent,
    ParticipantWaitlistedEvent,
    TeamPromotedEvent,
    TeamPromotionSkippedEvent,
    WaitlistPromotionSkippedEvent,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_participant import TournamentParticipant
from .models.tournament_team import TournamentTeam
from .models.waitlist_entry import (
    WaitlistCloseReason,
    WaitlistEntry,
    WaitlistEntryID,
)


WAITLIST_NOT_FULL_ERROR = 'The tournament has free places. Join it directly.'
WAITLIST_ALREADY_ERROR = 'You are already on the waitlist.'
WAITLIST_NOT_OPEN_ERROR = 'The waitlist is not open.'
WAITLIST_NO_ENTRY_ERROR = 'Waitlist entry not found.'
WAITLIST_REASON_REQUIRED_ERROR = 'A reason is required.'
# Same texts as `join_tournament`, so the German catalogue already has them.
WAITLIST_TICKET_REQUIRED_ERROR = (
    'You must have a valid ticket for this party to join.'
)
WAITLIST_ALREADY_REGISTERED_ERROR = (
    'User is already registered for this tournament.'
)
WAITLIST_TEAM_REQUIRED_ERROR = 'Sign up with a team: create one or join one.'

SKIP_NO_TICKET = 'No valid ticket for this party.'
# Mailed in the recipient's language: the German msgid is the coin service's.
SKIP_NO_COINS = tournament_coin_service.COIN_INSUFFICIENT_ERROR
SKIP_ACCOUNT_INACTIVE = 'account_inactive'
SKIP_HELD_ORIGINAL = 'held_original'
SKIP_DISQUALIFIED = tournament_participant_service.DISQUALIFIED_ERROR
SKIP_NOT_ON_SITE = 'Not checked in at the party.'
# A team reason never says which member it is about.
TEAM_SKIP_NO_TICKET = 'A member of the team has no valid ticket for this party.'
TEAM_SKIP_NO_COINS = 'A member of the team has too few free coins.'
TEAM_SKIP_INCOMPLETE = 'The team has too few players.'
TEAM_SKIP_NOT_ON_SITE = 'A member of the team is not checked in at the party.'

WAITLIST_DISABLED_ERROR = 'The tournament has no waitlist.'
WAITLIST_NO_PLACE_ERROR = 'No place is free.'
WAITLIST_CANNOT_PROMOTE_ERROR = 'This entry cannot move up at the moment.'

# Skip reasons that are audited but never shown or mailed to the user.
_INTERNAL_SKIP_REASONS = frozenset(
    {SKIP_ACCOUNT_INACTIVE, SKIP_HELD_ORIGINAL, SKIP_DISQUALIFIED}
)


@dataclass(frozen=True, kw_only=True)
class PromotionOutcome:
    promoted: tuple[tuple[WaitlistEntry, TournamentParticipant], ...] = ()
    skipped: tuple[tuple[WaitlistEntry, str], ...] = ()
    promoted_teams: tuple[
        tuple[WaitlistEntry, tuple[TournamentParticipant, ...]], ...
    ] = ()
    skipped_teams: tuple[tuple[WaitlistEntry, str], ...] = ()


@tournament_participant_service._rollback_roster_on_failure
def join_waitlist(
    tournament_id: TournamentID, user_id: UserID
) -> Result[tuple[WaitlistEntry, ParticipantWaitlistedEvent], str]:
    """Put a user on the waitlist of a full tournament."""
    tournament_participant_service.run_due_actions(tournament_id)

    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    allowed = tournament_participant_service.refuse_disqualified_flush(
        tournament_id, user_id
    )
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    if not tournament_participant_service.is_registration_open(tournament):
        return Err(WAITLIST_NOT_OPEN_ERROR)

    # A single player promoted from the queue would have no team.
    if tournament_participant_service.needs_team_to_sign_up(tournament):
        return Err(WAITLIST_TEAM_REQUIRED_ERROR)

    if not tournament.details.waitlist_enabled:
        return Err(WAITLIST_DISABLED_ERROR)

    if not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return Err(WAITLIST_TICKET_REQUIRED_ERROR)

    on_site = tournament_participant_service.check_onsite_signup(
        tournament, user_id
    )
    if on_site.is_err():
        return Err(on_site.unwrap_err())

    existing = tournament_repository.find_participant_by_user(
        tournament_id, user_id
    )
    if existing is not None:
        return Err(WAITLIST_ALREADY_REGISTERED_ERROR)

    held = tournament_participant_service._refuse_if_substituted_out(
        tournament_id, user_id
    )
    if held.is_err():
        return Err(held.unwrap_err())

    open_entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament_id, user_id
    )
    if open_entry is not None:
        return Err(WAITLIST_ALREADY_ERROR)

    active_count = tournament_repository.get_participant_count(tournament_id)
    open_players = sum(
        entry.team_id is None
        for entry in tournament_waitlist_repository.get_open_entries(
            tournament_id
        )
    )
    if not tournament_domain_service.is_closed_for_newcomers(
        tournament,
        free=tournament_domain_service.free_slots(tournament, active_count),
        open_entries=open_players,
    ):
        return Err(WAITLIST_NOT_FULL_ERROR)

    now = datetime.now(UTC)
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament_id, user_id, now
    )
    _stage_log_entry('participant-waitlisted', tournament_id, user_id, entry)
    tournament_repository.commit_session()

    event = ParticipantWaitlistedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=tournament_id,
        entry_id=entry.id,
        user_id=user_id,
    )
    signals.participant_waitlisted.send(None, event=event)

    return Ok((entry, event))


def queue_team_flush(
    tournament: Tournament,
    team: TournamentTeam,
    now: datetime,
    initiator_id: UserID | None,
) -> WaitlistEntry:
    """Put a team on the waitlist.

    Flush only: the caller holds the tournament lock, commits and then
    sends `team_waitlisted`.
    """
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, team.captain_user_id, now, team_id=team.id
    )
    _stage_team_log_entry(
        'team-waitlisted', tournament.id, initiator_id, entry, team
    )

    return entry


@tournament_participant_service._rollback_roster_on_failure
def leave_waitlist(
    tournament_id: TournamentID, user_id: UserID
) -> Result[None, str]:
    """Take a user off the waitlist."""
    tournament_repository.lock_tournament_for_update(tournament_id)

    entry = tournament_waitlist_repository.find_open_entry_by_user(
        tournament_id, user_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    closed = tournament_waitlist_repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.LEFT,
        closed_at=datetime.now(UTC),
        closed_by=user_id,
    )
    if not closed:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    _stage_log_entry('participant-waitlist-left', tournament_id, user_id, entry)
    tournament_repository.commit_session()

    return Ok(None)


@tournament_participant_service._rollback_roster_on_failure
def admin_prioritize_entry(
    tournament_id: TournamentID,
    entry_id: WaitlistEntryID,
    *,
    reason: str,
    initiator: User,
) -> Result[WaitlistEntry, str]:
    """Move an open entry to the head of the queue.

    The entry still passes the engine, so no check is skipped and the
    capacity is never exceeded. With the automatic off nothing moves up.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if tournament.tournament_status not in (
        tournament_domain_service.WAITLIST_PROMOTION_STATES
    ):
        return Err(WAITLIST_NOT_OPEN_ERROR)

    reason = reason.strip()
    if not reason:
        return Err(WAITLIST_REASON_REQUIRED_ERROR)

    entry = tournament_waitlist_repository.find_open_entry(
        tournament_id, entry_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    now = datetime.now(UTC)
    prioritized = tournament_waitlist_repository.prioritize_entry_flush(
        entry.id, at=now, by=initiator.id
    )
    if not prioritized:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    if entry.team_id is None:
        _stage_log_entry(
            'participant-waitlist-prioritized',
            tournament_id,
            initiator.id,
            entry,
            reason=reason,
        )
    else:
        _stage_team_log_entry(
            'team-waitlist-prioritized',
            tournament_id,
            initiator.id,
            entry,
            tournament_repository.get_team(entry.team_id),
            reason=reason,
        )
    outcome = promote_after_free_slot_flush(
        tournament, now=now, initiator_id=initiator.id
    )
    tournament_repository.commit_session()

    dispatch_promotion_signals(tournament_id, outcome, initiator=initiator)

    updated = dataclasses.replace(
        entry, prioritized_at=now, prioritized_by=initiator.id
    )
    if _is_promoted(outcome, entry):
        updated = dataclasses.replace(
            updated,
            closed_at=now,
            close_reason=WaitlistCloseReason.PROMOTED,
        )

    return Ok(updated)


@tournament_participant_service._rollback_roster_on_failure
def admin_remove_entry(
    tournament_id: TournamentID,
    entry_id: WaitlistEntryID,
    *,
    reason: str,
    initiator: User,
) -> Result[None, str]:
    """Take an entry off the waitlist (admin action).

    A waiting team is dissolved and its players are signed off.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    reason = reason.strip()
    if not reason:
        return Err(WAITLIST_REASON_REQUIRED_ERROR)

    entry = tournament_waitlist_repository.find_open_entry(
        tournament_id, entry_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    if entry.team_id is not None:
        team = tournament_repository.get_team_for_update(entry.team_id)
        _stage_dissolved_log_entry(
            'team-waitlist-removed',
            tournament,
            initiator.id,
            entry,
            team,
            dissolve_waiting_team_flush(tournament, team),
            reason=reason,
        )
        tournament_repository.commit_session()
        return Ok(None)

    closed = tournament_waitlist_repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.REMOVED,
        closed_at=datetime.now(UTC),
        closed_by=initiator.id,
    )
    if not closed:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    _stage_log_entry(
        'participant-waitlist-removed',
        tournament_id,
        initiator.id,
        entry,
        reason=reason,
    )
    tournament_repository.commit_session()

    return Ok(None)


@tournament_participant_service._rollback_roster_on_failure
def admin_promote_entry(
    tournament_id: TournamentID,
    entry_id: WaitlistEntryID,
    *,
    reason: str | None,
    initiator: User,
) -> Result[WaitlistEntry, str]:
    """Move exactly this entry up into a free place, also with the
    automatic off.
    """
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if tournament.tournament_status not in (
        tournament_domain_service.WAITLIST_PROMOTION_STATES
    ):
        return Err(WAITLIST_NOT_OPEN_ERROR)

    entry = tournament_waitlist_repository.find_open_entry(
        tournament_id, entry_id
    )
    if entry is None:
        return Err(WAITLIST_NO_ENTRY_ERROR)

    free = (
        _free_player_places(tournament)
        if entry.team_id is None
        else _free_team_places(tournament)
    )
    if free == 0:
        return Err(WAITLIST_NO_PLACE_ERROR)

    now = datetime.now(UTC)
    outcome = promote_after_free_slot_flush(
        tournament,
        now=now,
        initiator_id=initiator.id,
        automatic=False,
        only=entry.id,
        log_details={'reason': (reason or '').strip() or None},
    )

    for _, refusal in outcome.skipped + outcome.skipped_teams:
        # The orga may see why; only the waiting user is not told.
        if refusal in _INTERNAL_SKIP_REASONS and refusal != SKIP_DISQUALIFIED:
            return Err(WAITLIST_CANNOT_PROMOTE_ERROR)
        return Err(refusal)

    if not _is_promoted(outcome, entry):
        return Err(WAITLIST_NO_ENTRY_ERROR)

    tournament_repository.commit_session()

    dispatch_promotion_signals(tournament_id, outcome, initiator=initiator)

    return Ok(
        dataclasses.replace(
            entry, closed_at=now, close_reason=WaitlistCloseReason.PROMOTED
        )
    )


def promote_pending(
    tournament_id: TournamentID, *, initiator_id: UserID | None
) -> PromotionOutcome:
    """Promote waiting users into free slots, in a transaction of its own."""
    try:
        tournament = tournament_repository.get_tournament_for_update(
            tournament_id
        )
        outcome = promote_after_free_slot_flush(
            tournament, now=datetime.now(UTC), initiator_id=initiator_id
        )
        tournament_repository.commit_session()
    except BaseException:
        tournament_repository.rollback_session()
        raise

    dispatch_promotion_signals(tournament_id, outcome, initiator=None)

    return outcome


def promote_after_free_slot_flush(
    tournament: Tournament,
    *,
    now: datetime,
    initiator_id: UserID | None,
    automatic: bool = True,
    only: WaitlistEntryID | None = None,
    log_details: Mapping[str, Any] | None = None,
) -> PromotionOutcome:
    """Fill the free places from the queue, skipping ineligible entries.

    Without a cap (`max_players`, `max_teams`) every eligible entry is
    promoted. An `automatic` pass does nothing if the tournament has the
    automatic off. A reason is reported as skipped only once per entry.
    `only` restricts the pass to one entry, and then its refusal is
    returned even if it was announced before; do not dispatch it.

    Flush only: the caller holds the tournament lock and commits.
    """
    if (
        tournament.tournament_status
        not in tournament_domain_service.WAITLIST_PROMOTION_STATES
    ):
        return PromotionOutcome()

    if automatic and not tournament.details.waitlist_auto_promote:
        return PromotionOutcome()

    open_entries = tournament_waitlist_repository.get_open_entries(
        tournament.id, for_update=True
    )
    if only is not None:
        open_entries = [entry for entry in open_entries if entry.id == only]

    # Entries of the other contestant type never move up.
    needs_team = tournament_participant_service.needs_team_to_sign_up(
        tournament
    )

    player_entries = [
        e for e in open_entries if e.team_id is None and not needs_team
    ]
    slots = _free_player_places(tournament) if player_entries else 0
    if slots == 0:
        player_entries = []

    team_entries = [
        e for e in open_entries if e.team_id is not None and needs_team
    ]
    team_slots = _free_team_places(tournament) if team_entries else 0
    if team_slots == 0:
        team_entries = []

    if not player_entries and not team_entries:
        return PromotionOutcome()

    rosters = _lock_waiting_rosters(team_entries)
    waiting_user_ids = {entry.user_id for entry in player_entries}
    waiting_user_ids.update(
        member.user_id
        for _, members in rosters.values()
        for member in members
    )
    # A move up by hand may pick a player who is not on site.
    off_site = (
        _find_off_site(tournament, waiting_user_ids) if only is None else set()
    )

    # Lock every waiting user's account once, in ascending order, before the
    # loops: a lock per entry would follow the queue order instead.
    free: dict[UserID, int] | None = None
    if tournament.coin_cost > 0 and tournament_coin_service.is_enabled(
        tournament.party_id
    ):
        free = tournament_coin_service.snapshot_free_flush(
            tournament.party_id, waiting_user_ids
        )

    promoted: list[tuple[WaitlistEntry, TournamentParticipant]] = []
    skipped: list[tuple[WaitlistEntry, str]] = []

    for entry in player_entries:
        if slots == 0:
            break

        existing = tournament_repository.find_participant_by_user(
            tournament.id, entry.user_id
        )
        if existing is not None:
            tournament_waitlist_repository.close_entry_flush(
                entry.id,
                reason=WaitlistCloseReason.JOINED,
                closed_at=now,
                closed_by=None,
            )
            continue

        refusal = _promotion_refusal(
            tournament, entry.user_id, free, off_site
        )
        if refusal is not None:
            changed = entry.last_skip_reason != refusal
            announce = changed and not tournament_log_service.has_skip_entry(
                tournament.id,
                'participant-promotion-skipped',
                entry.id,
                refusal,
            )
            if changed:
                _stage_log_entry(
                    'participant-promotion-skipped',
                    tournament.id,
                    initiator_id,
                    entry,
                    reason=refusal,
                )
                tournament_waitlist_repository.set_entry_skip_flush(
                    entry.id, reason=refusal, at=now
                )
            if announce or only is not None:
                skipped.append((entry, refusal))
            continue

        # Close `PROMOTED` first: the create helper would close it `JOINED`.
        closed = tournament_waitlist_repository.close_entry_flush(
            entry.id,
            reason=WaitlistCloseReason.PROMOTED,
            closed_at=now,
            closed_by=None,
        )
        if not closed:
            continue

        participant = (
            tournament_participant_service._create_or_reactivate_participant(
                tournament.id,
                entry.user_id,
                substitute_player=False,
                team_id=None,
                coin_cost_bound=tournament.coin_cost,
            )
        )
        if free is not None:
            free[entry.user_id] -= tournament.coin_cost
        _stage_log_entry(
            'participant-promoted',
            tournament.id,
            initiator_id,
            entry,
            participant_id=str(participant.id),
            **(log_details or {}),
        )
        promoted.append((entry, participant))
        if slots is not None:
            slots -= 1

    promoted_teams, skipped_teams = _promote_teams_flush(
        tournament,
        now,
        initiator_id,
        entries=team_entries,
        rosters=rosters,
        slots=team_slots,
        free=free,
        off_site=off_site,
        only=only,
        log_details=log_details,
    )

    return PromotionOutcome(
        promoted=tuple(promoted),
        skipped=tuple(skipped),
        promoted_teams=promoted_teams,
        skipped_teams=skipped_teams,
    )


def _promote_teams_flush(
    tournament: Tournament,
    now: datetime,
    initiator_id: UserID | None,
    *,
    entries: list[WaitlistEntry],
    rosters: Mapping[
        WaitlistEntryID, tuple[TournamentTeam, list[TournamentParticipant]]
    ],
    slots: int | None,
    free: dict[UserID, int] | None,
    off_site: set[UserID],
    only: WaitlistEntryID | None,
    log_details: Mapping[str, Any] | None,
) -> tuple[
    tuple[tuple[WaitlistEntry, tuple[TournamentParticipant, ...]], ...],
    tuple[tuple[WaitlistEntry, str], ...],
]:
    """Move waiting teams up, in queue order (flush only).

    Return the promoted and the skipped teams.
    """
    promoted: list[tuple[WaitlistEntry, tuple[TournamentParticipant, ...]]]
    promoted = []
    skipped: list[tuple[WaitlistEntry, str]] = []

    for entry in entries:
        if slots == 0:
            break

        team, members = rosters[entry.id]
        if not members:
            dissolve_waiting_team_flush(tournament, team)
            continue

        refusal = _team_promotion_refusal(
            tournament, members, free, off_site
        )
        if refusal is not None:
            changed = entry.last_skip_reason != refusal
            announce = changed and not tournament_log_service.has_skip_entry(
                tournament.id,
                'team-promotion-skipped',
                entry.id,
                refusal,
            )
            if changed:
                _stage_team_log_entry(
                    'team-promotion-skipped',
                    tournament.id,
                    initiator_id,
                    entry,
                    team,
                    reason=refusal,
                )
                tournament_waitlist_repository.set_entry_skip_flush(
                    entry.id, reason=refusal, at=now
                )
            if announce or only is not None:
                skipped.append((entry, refusal))
            continue

        closed = tournament_waitlist_repository.close_entry_flush(
            entry.id,
            reason=WaitlistCloseReason.PROMOTED,
            closed_at=now,
            closed_by=None,
        )
        if not closed:
            continue

        tournament_repository.set_participants_coin_cost_bound_flush(
            [member.id for member in members], tournament.coin_cost
        )
        if free is not None:
            for member in members:
                free[member.user_id] -= tournament.coin_cost
        _stage_team_log_entry(
            'team-promoted',
            tournament.id,
            initiator_id,
            entry,
            team,
            **(log_details or {}),
        )
        promoted.append(
            (
                entry,
                tuple(
                    dataclasses.replace(
                        member, coin_cost_bound=tournament.coin_cost
                    )
                    for member in members
                ),
            )
        )
        if slots is not None:
            slots -= 1

    return tuple(promoted), tuple(skipped)


def dissolve_waiting_team_flush(
    tournament: Tournament, team: TournamentTeam
) -> tuple[TournamentParticipant, ...]:
    """Sign the players of a waiting team off and delete the team.

    Return the members it had. Its waitlist entry goes with the team.

    Flush only: the caller holds the tournament lock and commits.
    """
    members = tuple(tournament_repository.get_participants_for_team(team.id))
    tournament_repository.delete_participants_by_ids({m.id for m in members})
    # Rows of former members still name the team.
    tournament_repository.remove_team_from_participants_flush(team.id)
    tournament_participant_service._close_team_substitutions_flush(
        tournament.id, team.id, now=datetime.now(UTC), initiator_id=None
    )
    tournament_repository.delete_team_flush(team.id)

    return members


def dispatch_promotion_signals(
    tournament_id: TournamentID,
    outcome: PromotionOutcome,
    *,
    initiator: User | None,
) -> None:
    """Send `participant_promoted`, `participant_joined`,
    `waitlist_promotion_skipped`, `team_promoted` and
    `team_promotion_skipped` after the commit.
    """
    for entry, participant in outcome.promoted:
        signals.participant_promoted.send(
            None,
            event=ParticipantPromotedEvent(
                occurred_at=participant.created_at,
                initiator=initiator,
                tournament_id=tournament_id,
                entry_id=entry.id,
                user_id=entry.user_id,
                participant_id=participant.id,
            ),
        )
        signals.participant_joined.send(
            None,
            event=ParticipantJoinedEvent(
                occurred_at=participant.created_at,
                initiator=None,
                tournament_id=tournament_id,
                participant_id=participant.id,
            ),
        )

    for entry, reason in outcome.skipped:
        if reason in _INTERNAL_SKIP_REASONS:
            continue

        signals.waitlist_promotion_skipped.send(
            None,
            event=WaitlistPromotionSkippedEvent(
                occurred_at=datetime.now(UTC),
                initiator=initiator,
                tournament_id=tournament_id,
                entry_id=entry.id,
                user_id=entry.user_id,
                reason=reason,
            ),
        )

    for entry, members in outcome.promoted_teams:
        if entry.team_id is None:
            continue

        signals.team_promoted.send(
            None,
            event=TeamPromotedEvent(
                occurred_at=datetime.now(UTC),
                initiator=initiator,
                tournament_id=tournament_id,
                team_id=entry.team_id,
                entry_id=entry.id,
                participant_ids=tuple(member.id for member in members),
            ),
        )

    for entry, reason in outcome.skipped_teams:
        if reason in _INTERNAL_SKIP_REASONS or entry.team_id is None:
            continue

        signals.team_promotion_skipped.send(
            None,
            event=TeamPromotionSkippedEvent(
                occurred_at=datetime.now(UTC),
                initiator=initiator,
                tournament_id=tournament_id,
                team_id=entry.team_id,
                entry_id=entry.id,
                reason=reason,
            ),
        )


def expire_open_entries_flush(
    tournament: Tournament, *, now: datetime, initiator_id: UserID | None
) -> int:
    """End the queue: dissolve the waiting teams, close the players'
    entries `EXPIRED` and stage the audit entries.

    Return the number of entries that were open.

    Flush only: the caller holds the tournament lock and commits. Nothing is
    staged when no entry was open.
    """
    team_entries = [
        entry
        for entry in tournament_waitlist_repository.get_open_entries(
            tournament.id, for_update=True
        )
        if entry.team_id is not None
    ]
    for entry, (team, _) in zip(
        team_entries,
        _lock_waiting_rosters(team_entries).values(),
        strict=True,
    ):
        _stage_dissolved_log_entry(
            'team-waitlist-expired',
            tournament,
            initiator_id,
            entry,
            team,
            dissolve_waiting_team_flush(tournament, team),
        )

    count = (
        tournament_waitlist_repository.close_open_entries_for_tournament_flush(
            tournament.id,
            reason=WaitlistCloseReason.EXPIRED,
            closed_at=now,
            closed_by=None,
        )
    )
    if count:
        tournament_log_service.create_log_entry(
            'participant-waitlist-expired',
            tournament.id,
            initiator_id,
            data={'count': count},
            commit=False,
        )

    return count + len(team_entries)


def _free_player_places(tournament: Tournament) -> int | None:
    return tournament_domain_service.free_slots(
        tournament, tournament_repository.get_participant_count(tournament.id)
    )


def _free_team_places(tournament: Tournament) -> int | None:
    # Waiting and removed teams hold no place.
    teams = tournament_repository.get_teams_for_tournament(tournament.id)
    return tournament_domain_service.free_team_slots(tournament, len(teams))


def _lock_waiting_rosters(
    entries: list[WaitlistEntry],
) -> dict[WaitlistEntryID, tuple[TournamentTeam, list[TournamentParticipant]]]:
    """Lock the waiting teams and then their members, each in ID order.

    The result keeps the order of `entries`.
    """
    team_ids = {e.team_id for e in entries if e.team_id is not None}
    teams = {
        team_id: tournament_repository.get_team_for_update(team_id)
        for team_id in sorted(team_ids, key=str)
    }
    members = {
        team_id: tournament_repository.get_participants_for_team(team_id)
        for team_id in team_ids
    }
    tournament_repository.get_participants_for_update(
        [member.id for roster in members.values() for member in roster]
    )

    return {
        entry.id: (teams[entry.team_id], members[entry.team_id])
        for entry in entries
        if entry.team_id is not None
    }


def _is_promoted(outcome: PromotionOutcome, entry: WaitlistEntry) -> bool:
    return any(
        promoted.id == entry.id
        for promoted, _ in (*outcome.promoted, *outcome.promoted_teams)
    )


def _find_off_site(
    tournament: Tournament, user_ids: set[UserID]
) -> set[UserID]:
    """Return the users whom the on-site rule keeps in the queue."""
    # Function-local: the check-in service imports the participant service.
    from . import tournament_checkin_service

    if not tournament_participant_service.must_be_on_site_now(tournament):
        return set()

    return tournament_checkin_service.get_missing_on_site(
        tournament.party_id, user_ids
    )


def _promotion_refusal(
    tournament: Tournament,
    user_id: UserID,
    free: Mapping[UserID, int] | None,
    off_site: set[UserID],
) -> str | None:
    """Return why the user cannot be promoted now, or `None`.

    `free` holds the free coins of the waiting users, or is `None` when the
    tournament binds no coins.
    """
    if tournament_participant_service.refuse_disqualified_flush(
        tournament.id, user_id
    ).is_err():
        return SKIP_DISQUALIFIED

    if user_service.find_active_user(user_id) is None:
        return SKIP_ACCOUNT_INACTIVE

    if tournament_participant_service._refuse_if_substituted_out(
        tournament.id, user_id
    ).is_err():
        return SKIP_HELD_ORIGINAL

    if not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return SKIP_NO_TICKET

    if user_id in off_site:
        return SKIP_NOT_ON_SITE

    if free is not None and free[user_id] < tournament.coin_cost:
        return SKIP_NO_COINS

    return None


def _team_promotion_refusal(
    tournament: Tournament,
    members: list[TournamentParticipant],
    free: Mapping[UserID, int] | None,
    off_site: set[UserID],
) -> str | None:
    """Return why the team cannot move up now, or `None`.

    One reason counts for the whole team, whatever the order of members.
    """
    user_ids = [member.user_id for member in members]

    if any(
        tournament_participant_service.refuse_disqualified_flush(
            tournament.id, u
        ).is_err()
        for u in user_ids
    ):
        return SKIP_DISQUALIFIED

    if len(members) < (tournament.min_players_in_team or 0):
        return TEAM_SKIP_INCOMPLETE

    if any(user_service.find_active_user(u) is None for u in user_ids):
        return SKIP_ACCOUNT_INACTIVE

    if any(
        tournament_participant_service._refuse_if_substituted_out(
            tournament.id, u
        ).is_err()
        for u in user_ids
    ):
        return SKIP_HELD_ORIGINAL

    if not all(
        ticket_service.uses_any_ticket_for_party(u, tournament.party_id)
        for u in user_ids
    ):
        return TEAM_SKIP_NO_TICKET

    if any(u in off_site for u in user_ids):
        return TEAM_SKIP_NOT_ON_SITE

    if free is not None and any(
        free[u] < tournament.coin_cost for u in user_ids
    ):
        return TEAM_SKIP_NO_COINS

    return None


def _stage_team_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    initiator_id: UserID | None,
    entry: WaitlistEntry,
    team: TournamentTeam,
    **details: Any,
) -> None:
    """Stage an audit entry for a waiting team (no commit)."""
    tournament_log_service.create_log_entry(
        event_type,
        tournament_id,
        initiator_id,
        data={
            'entry_id': str(entry.id),
            'team_id': str(team.id),
            'team_name': team.name,
            **details,
        },
        commit=False,
    )


def _stage_dissolved_log_entry(
    event_type: str,
    tournament: Tournament,
    initiator_id: UserID | None,
    entry: WaitlistEntry,
    team: TournamentTeam,
    members: tuple[TournamentParticipant, ...],
    **details: Any,
) -> None:
    """Stage an audit entry that keeps the names of a dissolved team."""
    users = [user_service.find_user(member.user_id) for member in members]
    _stage_team_log_entry(
        event_type,
        tournament.id,
        initiator_id,
        entry,
        team,
        member_ids=[str(member.user_id) for member in members],
        member_names=sorted(
            user.screen_name
            for user in users
            if user is not None and user.screen_name
        ),
        **details,
    )


def _stage_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    initiator_id: UserID | None,
    entry: WaitlistEntry,
    **details: Any,
) -> None:
    """Stage an audit entry for a waitlist change (no commit)."""
    tournament_log_service.create_log_entry(
        event_type,
        tournament_id,
        initiator_id,
        data={
            'entry_id': str(entry.id),
            'user_id': str(entry.user_id),
            **details,
        },
        commit=False,
    )
