import dataclasses
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, UTC
from functools import wraps
import logging
from urllib.parse import urlparse


from sqlalchemy.exc import IntegrityError

from byceps.database import db
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    signals,
    tournament_domain_service,
    tournament_log_service,
    tournament_repository,
    tournament_request_domain_service,
    tournament_waitlist_repository,
)
from .db_error_helpers import extract_constraint_name
from .events import (
    CaptainTransferredEvent,
    ParticipantJoinedEvent,
    ParticipantLeftEvent,
    TeamCreatedEvent,
    TeamDeletedEvent,
    TeamMemberJoinedEvent,
    TeamMemberLeftEvent,
    TeamWaitlistedEvent,
)
from .models.contestant_type import ContestantType
from .models.tournament import Tournament, TournamentID
from .models.tournament_match import TournamentMatchID
from .models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeam, TournamentTeamID
from .text_validation import name_key, SINGLE_LINE_TEAM_NAME_ERROR
from .tournament_participant_service import (
    _changed,
    _close_team_search_flush,
    _close_team_substitutions_flush,
    _create_or_reactivate_participant,
    _delete_emptied_team_flush,
    _dispatch_roster_invitations_after_signals,
    _lock_roster_matches_flush,
    _operation_time_of,
    _reconcile_roster_timing_flush,
    _refresh_roster_matches_flush,
    _refuse_if_substituted_out,
    _stage_participant_log_entry,
    check_new_signup_flush,
    check_player_place,
    refuse_disqualified_flush,
)


log = logging.getLogger(__name__)


TEAM_DELETE_STARTED_ERROR = (
    'A team cannot be deleted after the tournament has started.'
    ' Remove its members instead.'
)

# A waiting team can be deleted in these states, too.
TEAM_DELETE_REFUSED_STATUSES = frozenset(
    {
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    }
)


def _rollback_roster_on_failure(operation):
    """The public roster operation owns rollback, commit and later effects."""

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


def _find_locked_team(team_id: TournamentTeamID) -> TournamentTeam | None:
    """Discover scope without locking; reload the team after tournament lock.

    Return `None` if a cleanup deleted the team while this call waited for
    the tournament lock.
    """
    team = tournament_repository.find_team(team_id)
    if team is None:
        return None
    tournament_repository.get_tournament_for_update(team.tournament_id)
    try:
        locked = tournament_repository.get_team_for_update(team_id)
    except ValueError:
        return None
    if locked.tournament_id != team.tournament_id:
        return None
    return locked


def _is_acting_captain(team: TournamentTeam, user_id: UserID) -> bool:
    """Return whether the user holds the captaincy and still sits on the team.

    Call it after the roster lock, so the membership is current.
    """
    return team.captain_user_id == user_id and any(
        m.user_id == user_id
        for m in tournament_repository.get_participants_for_team(team.id)
    )


def _clear_team_winner_flush(team: TournamentTeam) -> None:
    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )
    if tournament.winner_team_id == team.id:
        tournament_repository.clear_winner_for_tournament(
            team.tournament_id, commit=False
        )


def _remove_team_contestants_flush(
    team_id: TournamentTeamID,
    match_ids: Collection[TournamentMatchID],
    *,
    changed_at: datetime | None = None,
) -> None:
    """Keep the existing all-assignment cleanup and audit its backstop changes."""
    from . import tournament_match_service

    before = [
        tournament_repository.get_match_for_update(mid)
        for mid in sorted(set(match_ids))
    ]
    tournament_repository.remove_team_from_contestants_flush(
        team_id, **_changed(changed_at)
    )
    for match in before:
        tournament_match_service._audit_engine_pairing_change_flush(match)


def settle_substitutes_flush(
    tournament: Tournament,
    team_id: TournamentTeamID,
    *,
    bench_first_id: TournamentParticipantID | None = None,
) -> set[TournamentParticipantID] | None:
    """Set who of the team is a substitute (flush only).

    Members above the active places are substitutes, `bench_first_id`
    first, else the latest registration. Before the start, a free active
    place goes to the substitute who registered first. The captain is
    never a substitute. Without a team size there is none before the
    start. The caller holds the tournament lock.
    Return the substitutes, or `None` if there is nothing to settle.
    """
    has_started = tournament.tournament_status in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    )
    limit = tournament.max_players_in_team
    if limit is None and has_started:
        return None

    team = tournament_repository.find_team(team_id)
    if team is None or team.removed_at is not None:
        return None

    members = sorted(
        tournament_repository.get_participants_for_team(team_id),
        key=lambda m: (m.created_at, str(m.id)),
    )
    bench_first = str(bench_first_id)
    bench = {
        m.id
        for m in members
        if m.substitute_player
        and m.user_id != team.captain_user_id
        and str(m.id) != bench_first
    }
    active = [m for m in members if m.id not in bench]
    if limit is None:
        limit = len(members)

    excess = len(active) - limit
    if excess > 0:
        movable = sorted(
            (m for m in active if m.user_id != team.captain_user_id),
            key=lambda m: str(m.id) == bench_first,
        )
        bench.update(m.id for m in movable[-excess:])
    elif excess < 0 and not has_started:
        waiting = [m for m in members if m.id in bench]
        bench.difference_update(m.id for m in waiting[:-excess])

    for member in members:
        if member.substitute_player != (member.id in bench):
            tournament_repository.update_participant_flush(
                dataclasses.replace(
                    member, substitute_player=member.id in bench
                )
            )

    return bench


def _validate_image_url(image_url: str | None) -> Result[None, str]:
    """Validate image URL to prevent XSS/SSRF attacks."""
    if image_url is None or image_url == '':
        return Ok(None)

    try:
        parsed = urlparse(image_url)
        if parsed.scheme not in ('http', 'https'):
            return Err('Image URL must use http or https scheme.')
        if not parsed.netloc:
            return Err('Image URL must have a valid domain.')
    except Exception:
        return Err('Invalid image URL format.')

    return Ok(None)


_EMPTY_TEAM_NAME_ERROR = 'The team name must not be empty.'


def _breaks_single_line(*values: str | None) -> bool:
    return any(
        value is not None
        and tournament_request_domain_service.contains_unsafe_formatting_char(
            value
        )
        for value in values
    )


def _check_team_place(tournament: Tournament) -> Result[bool, str]:
    """Check a player's new team against the places and the queue.

    `Ok(True)` means that the team will wait.
    """
    team_count = len(
        tournament_repository.get_teams_for_tournament(tournament.id)
    )
    closed = tournament_domain_service.is_closed_for_newcomers(
        tournament,
        free=tournament_domain_service.free_team_slots(tournament, team_count),
        open_entries=len(
            tournament_waitlist_repository.get_waiting_team_ids(tournament.id)
        ),
    )
    if not closed:
        return Ok(False)
    if not tournament.details.waitlist_enabled:
        return Err('Maximum number of teams reached.')

    return Ok(True)


def _is_waiting(team_id: TournamentTeamID) -> bool:
    return (
        tournament_waitlist_repository.find_open_entry_by_team(team_id)
        is not None
    )


def _free_coins_flush(participant_id: TournamentParticipantID) -> None:
    """Unbind the coins of a player of a waiting team (flush only)."""
    tournament_repository.set_participants_coin_cost_bound_flush(
        [participant_id], 0
    )


def _send_participants_left(
    tournament_id: TournamentID,
    members: Sequence[TournamentParticipant],
    *,
    occurred_at: datetime,
) -> None:
    """Announce the sign-offs; call it after the commit only."""
    for member in members:
        signals.participant_left.send(
            None,
            event=ParticipantLeftEvent(
                occurred_at=occurred_at,
                initiator=None,
                tournament_id=tournament_id,
                participant_id=member.id,
            ),
        )


def _stage_sign_off_log_entries(
    tournament_id: TournamentID,
    members: Sequence[TournamentParticipant],
    actor_id: UserID | None,
    *,
    roster_before: int,
) -> None:
    for member in members:
        _stage_participant_log_entry(
            'participant-left'
            if member.user_id == actor_id
            else 'participant-removed',
            tournament_id,
            member,
            actor_id,
            roster_before=roster_before,
            roster_after=roster_before - 1,
        )
        roster_before -= 1


def _signs_off(tournament: Tournament, *, waiting: bool) -> bool:
    """Tell if whoever loses the team is signed off the tournament.

    Always for a waiting team, else while registration is open or closed.
    """
    return waiting or tournament.tournament_status in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    )


def _sign_off_flush(
    tournament_id: TournamentID,
    members: Sequence[TournamentParticipant],
    actor_id: UserID | None,
) -> None:
    """Sign players who lose their team off the tournament (flush only)."""
    if not members:
        return
    roster_before = tournament_repository.get_participant_count(tournament_id)
    tournament_repository.delete_participants_by_ids({m.id for m in members})
    _stage_sign_off_log_entries(
        tournament_id, members, actor_id, roster_before=roster_before
    )


def _validate_new_team(
    tournament: Tournament,
    name: str,
    tag: str | None,
    image_url: str | None,
    captain_user_id: UserID,
    *,
    check_count: bool = True,
) -> Result[tuple[str | None, TournamentParticipant | None], str]:
    """Check a new team against the tournament it is created in.

    Read-only. Return the upper-cased tag and the locked captain
    participant, or `None` for a captain who is not registered. The caller
    holds the tournament lock and decides what a missing captain means.
    `check_count=False` leaves the places to a caller that may queue.
    """
    allowed = refuse_disqualified_flush(tournament.id, captain_user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    validation_result = _validate_image_url(image_url)
    if validation_result.is_err():
        return Err(validation_result.unwrap_err())

    if check_count:
        count_result = tournament_domain_service.validate_team_count(
            tournament,
            len(tournament_repository.get_teams_for_tournament(tournament.id)),
        )
        if count_result.is_err():
            return Err(count_result.unwrap_err())

    # Normalize tag to uppercase
    tag = tag.upper() if tag else None

    if _breaks_single_line(name, tag):
        return Err(SINGLE_LINE_TEAM_NAME_ERROR)

    if not name_key(name):
        return Err(_EMPTY_TEAM_NAME_ERROR)

    # Check for duplicate team name
    existing = tournament_repository.find_active_team_by_name(
        tournament.id, name
    )
    if existing is not None:
        return Err('A team with this name already exists in this tournament.')

    # Check for duplicate team tag
    if tag:
        existing = tournament_repository.find_active_team_by_tag(
            tournament.id, tag
        )
        if existing is not None:
            return Err(
                'A team with this tag already exists in this tournament.'
            )

    captain_participant = tournament_repository.find_participant_by_user(
        tournament.id, captain_user_id
    )
    if captain_participant is None:
        return Ok((tag, None))

    captain_participant = tournament_repository.get_participant_for_update(
        captain_participant.id
    )
    # Captain must not already be on a team
    if captain_participant.team_id is not None:
        return Err(
            'The team captain is already assigned to a team.'
        )

    return Ok((tag, captain_participant))


def _create_team_flush(
    tournament_id: TournamentID,
    name: str,
    captain: TournamentParticipant,
    *,
    tag: str | None,
    description: str | None,
    image_url: str | None,
    join_code: str | None,
) -> Result[TournamentTeam, str]:
    """Insert the team and seat its captain (flush only).

    The caller owns the commit, the rollback on `Err` and the signal.
    """
    now = datetime.now(UTC)
    team_id = TournamentTeamID(generate_uuid7())

    team = TournamentTeam(
        id=team_id,
        tournament_id=tournament_id,
        name=name,
        tag=tag,
        description=description,
        image_url=image_url,
        captain_user_id=captain.user_id,
        join_code=join_code,
        created_at=now,
    )

    try:
        tournament_repository.create_team(team)
    except IntegrityError as e:
        db.session.rollback()
        constraint = extract_constraint_name(e)
        if 'uq_lan_tournament_teams_active_name_ci' in constraint:
            return Err(
                'A team with this name already exists in this tournament.'
            )
        if 'uq_lan_tournament_teams_active_tag_ci' in constraint:
            return Err(
                'A team with this tag already exists in this tournament.'
            )
        raise

    # Auto-assign captain to the new team
    tournament_repository.update_participant_flush(
        dataclasses.replace(captain, team_id=team_id, substitute_player=False)
    )
    _close_team_search_flush(tournament_id, captain.user_id)
    return Ok(team)


def _register_for_team_flush(
    tournament: Tournament, user_id: UserID, *, waits: bool
) -> Result[TournamentParticipant, str]:
    """Sign up a player who creates or joins a team (flush only).

    Coins are free while a team waits.
    """
    # Function-local: the coin service imports the match service.
    from . import tournament_coin_service

    allowed = check_new_signup_flush(tournament, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    place = check_player_place(tournament)
    if place.is_err():
        return Err(place.unwrap_err())

    coin_cost_bound = 0
    if not waits:
        coin_cost = tournament_coin_service.require_free_coins_flush(
            tournament, user_id
        )
        if coin_cost.is_err():
            return Err(coin_cost.unwrap_err())
        coin_cost_bound = coin_cost.unwrap()

    return Ok(
        _create_or_reactivate_participant(
            tournament.id,
            user_id,
            substitute_player=False,
            team_id=None,
            coin_cost_bound=coin_cost_bound,
        )
    )


def check_team_creation(
    tournament: Tournament, user_id: UserID
) -> Result[bool, str]:
    """Tell if `create_team` can succeed for the user (unlocked read).

    `Ok(True)` means that the team will wait.
    """
    participant = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    if participant is None:
        return _check_new_captain(tournament, user_id)

    if participant.team_id is not None:
        return Err('You are already in a team in this tournament.')

    return _check_team_place(tournament)


def _check_new_captain(
    tournament: Tournament, user_id: UserID
) -> Result[bool, str]:
    """Check an unregistered captain in the order `create_team` does."""
    # Function-local: the coin service imports the match service.
    from . import tournament_coin_service

    allowed = _check_player_signup(tournament, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    team_place = _check_team_place(tournament)
    if team_place.is_err():
        return Err(team_place.unwrap_err())
    waits = team_place.unwrap()

    allowed = check_new_signup_flush(tournament, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    player_place = check_player_place(tournament)
    if player_place.is_err():
        return Err(player_place.unwrap_err())

    # Coins are free while a team waits.
    if (
        not waits
        and tournament_coin_service.is_enabled(tournament.party_id)
        and tournament_coin_service.lacks_free_coins(
            tournament,
            tournament_coin_service.get_balance(tournament.party_id, user_id),
        )
    ):
        return Err(tournament_coin_service.COIN_INSUFFICIENT_ERROR)

    return Ok(waits)


def _check_player_signup(
    tournament: Tournament, user_id: UserID
) -> Result[None, str]:
    """Apply the sign-up rules to a player's own action, under the lock."""
    # Function-local: keeps the module's import list free of the helpers.
    from . import tournament_participant_service

    if not tournament_participant_service.is_registration_open(tournament):
        return Err('Registration is not open.')

    return tournament_participant_service.check_onsite_signup(
        tournament, user_id
    )


@_rollback_roster_on_failure
def create_team(
    tournament_id: TournamentID,
    name: str,
    captain_user_id: UserID,
    *,
    tag: str | None = None,
    description: str | None = None,
    image_url: str | None = None,
    join_code: str | None = None,
    by_player: bool = False,
) -> Result[tuple[TournamentTeam, TeamCreatedEvent], str]:
    """Create a team in a tournament.

    `by_player` applies the sign-up rules; orgas are not limited by them.
    A player's team in a full tournament is put on the waitlist. It also
    registers an unregistered captain.
    """
    if by_player:
        from . import tournament_participant_service

        tournament_participant_service.run_due_actions(tournament_id)

        promote_queue_first(tournament_id, captain_user_id)

    # Use SELECT FOR UPDATE to prevent race conditions
    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if by_player:
        allowed = _check_player_signup(tournament, captain_user_id)
        if allowed.is_err():
            return Err(allowed.unwrap_err())

    # Only a player's team waits; orgas are bound by the places.
    waits = False
    if by_player:
        place = _check_team_place(tournament)
        if place.is_err():
            return Err(place.unwrap_err())
        waits = place.unwrap()

    validated = _validate_new_team(
        tournament,
        name,
        tag,
        image_url,
        captain_user_id,
        check_count=not by_player,
    )
    if validated.is_err():
        return Err(validated.unwrap_err())
    tag, captain_participant = validated.unwrap()

    registered = None
    if captain_participant is None and by_player:
        signup = _register_for_team_flush(
            tournament, captain_user_id, waits=waits
        )
        if signup.is_err():
            return Err(signup.unwrap_err())
        captain_participant = registered = signup.unwrap()

    # Captain must be a registered participant in this tournament
    if captain_participant is None:
        return Err(
            'The team captain must be a registered participant'
            ' in this tournament.'
        )

    created = _create_team_flush(
        tournament_id,
        name,
        captain_participant,
        tag=tag,
        description=description,
        image_url=image_url,
        join_code=join_code,
    )
    if created.is_err():
        return Err(created.unwrap_err())
    team = created.unwrap()
    entry = None
    if waits:
        from . import tournament_waitlist_service

        _free_coins_flush(captain_participant.id)
        entry = tournament_waitlist_service.queue_team_flush(
            tournament, team, team.created_at, captain_user_id
        )
    tournament_repository.commit_session()

    event = TeamCreatedEvent(
        occurred_at=team.created_at,
        initiator=None,
        tournament_id=tournament_id,
        team_id=team.id,
    )
    if registered is not None:
        signals.participant_joined.send(
            None,
            event=ParticipantJoinedEvent(
                occurred_at=registered.created_at,
                initiator=None,
                tournament_id=tournament_id,
                participant_id=registered.id,
            ),
        )
    if entry is None:
        signals.team_created.send(None, event=event)
    else:
        signals.team_waitlisted.send(
            None,
            event=TeamWaitlistedEvent(
                occurred_at=team.created_at,
                initiator=None,
                tournament_id=tournament_id,
                team_id=team.id,
                entry_id=entry.id,
            ),
        )

    return Ok((team, event))


@_rollback_roster_on_failure
def admin_create_team_with_members(
    tournament_id: TournamentID,
    name: str,
    member_ids: Sequence[UserID],
    *,
    initiator: User,
) -> Result[TournamentTeam, str]:
    """Register the users and create their team, all or nothing.

    The first user is the captain. A registered user without a team joins
    the new one. The action never acknowledges a coin overbooking: it
    refuses with `COIN_OVERBOOK_ACK_REQUIRED_ERROR` instead.
    """
    # Function-local: the coin service imports the match service.
    from . import tournament_coin_service

    tournament = tournament_repository.get_tournament_for_update(tournament_id)

    if (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        != ContestantType.TEAM
    ):
        return Err('This tournament is not a team tournament.')
    if tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ):
        return Err('Participants can only be added during registration.')
    if not member_ids:
        return Err('Name at least one member.')
    if len(set(member_ids)) != len(member_ids):
        return Err('Each member can only be named once.')
    if (
        tournament.max_team_roster is not None
        and len(member_ids) > tournament.max_team_roster
    ):
        return Err('Team is full.')
    for user_id in member_ids:
        allowed = refuse_disqualified_flush(tournament_id, user_id)
        if allowed.is_err():
            return Err(allowed.unwrap_err())

    validated = _validate_new_team(tournament, name, None, None, member_ids[0])
    if validated.is_err():
        return Err(validated.unwrap_err())

    existing: dict[UserID, TournamentParticipant] = {}
    new_ids: list[UserID] = []
    for user_id in member_ids:
        participant = tournament_repository.find_participant_by_user(
            tournament_id, user_id
        )
        if participant is None:
            held = _refuse_if_substituted_out(tournament_id, user_id)
            if held.is_err():
                return Err(held.unwrap_err())
            new_ids.append(user_id)
            continue
        participant = tournament_repository.get_participant_for_update(
            participant.id
        )
        if participant.team_id is not None:
            return Err('Participant is already on a team.')
        existing[user_id] = participant

    roster_before = tournament_repository.get_participant_count(tournament_id)
    if (
        tournament.max_players is not None
        and roster_before + len(new_ids) > tournament.max_players
    ):
        return Err('Tournament is full.')

    free_before = tournament_coin_service.snapshot_free_flush(
        tournament.party_id, new_ids
    )
    created_participants = {
        user_id: _create_or_reactivate_participant(
            tournament_id,
            user_id,
            substitute_player=False,
            team_id=None,
            coin_cost_bound=tournament.coin_cost,
        )
        for user_id in new_ids
    }
    members = existing | created_participants

    created = _create_team_flush(
        tournament_id,
        name,
        members[member_ids[0]],
        tag=None,
        description=None,
        image_url=None,
        join_code=None,
    )
    if created.is_err():
        return Err(created.unwrap_err())
    team = created.unwrap()
    for user_id in member_ids[1:]:
        tournament_repository.update_participant_flush(
            dataclasses.replace(members[user_id], team_id=team.id)
        )
        _close_team_search_flush(tournament_id, user_id)
        settle_substitutes_flush(
            tournament, team.id, bench_first_id=members[user_id].id
        )

    overbooked = tournament_coin_service.require_overbook_ack_flush(
        tournament,
        free_before,
        acknowledged=False,
        initiator_id=initiator.id,
        reason=None,
        trigger='admin_create_team_with_members',
    )
    if overbooked.is_err():
        return Err(overbooked.unwrap_err())

    tournament_log_service.create_log_entry(
        'team-admin-created',
        tournament_id,
        initiator.id,
        data={
            'team_id': str(team.id),
            'name': team.name,
            'user_ids': [str(user_id) for user_id in member_ids],
            'participant_ids': [
                str(members[user_id].id) for user_id in member_ids
            ],
            'roster_before': roster_before,
            'roster_after': roster_before + len(new_ids),
        },
        commit=False,
    )
    tournament_repository.commit_session()

    for participant in created_participants.values():
        signals.participant_joined.send(
            None,
            event=ParticipantJoinedEvent(
                occurred_at=participant.created_at,
                initiator=initiator,
                tournament_id=tournament_id,
                participant_id=participant.id,
            ),
        )
    signals.team_created.send(
        None,
        event=TeamCreatedEvent(
            occurred_at=team.created_at,
            initiator=initiator,
            tournament_id=tournament_id,
            team_id=team.id,
        ),
    )
    for user_id, participant in existing.items():
        if user_id == member_ids[0]:
            continue
        signals.team_member_joined.send(
            None,
            event=TeamMemberJoinedEvent(
                occurred_at=team.created_at,
                initiator=initiator,
                tournament_id=tournament_id,
                team_id=team.id,
                participant_id=participant.id,
            ),
        )

    return Ok(team)


@_rollback_roster_on_failure
def update_team(
    team_id: TournamentTeamID,
    *,
    name: str,
    tag: str | None,
    description: str | None,
    image_url: str | None,
    join_code: str | None,
    current_user_id: UserID | None = None,
) -> Result[TournamentTeam, str]:
    """Update a team.

    SECURITY NOTE: Authorization must be checked at blueprint layer before
    calling this function. This function includes business logic validation
    for team captain ownership when current_user_id is provided.
    """
    # Validate image URL
    validation_result = _validate_image_url(image_url)
    if validation_result.is_err():
        return Err(validation_result.unwrap_err())

    # Normalize tag to uppercase
    tag = tag.upper() if tag else None

    team = tournament_repository.find_team(team_id)
    if team is None:
        return Err('Team not found.')

    # Serialize concurrent team updates within the same tournament
    tournament_repository.lock_tournament_for_update(team.tournament_id)

    # It may have changed or gone while this call waited for the lock.
    try:
        team = tournament_repository.get_team_for_update(team_id)
    except ValueError:
        return Err('Team not found.')

    # Business logic: Only team captain can update (unless admin bypass).
    # The captaincy may have moved while this call waited for the lock.
    if current_user_id is not None and not _is_acting_captain(
        team, current_user_id
    ):
        return Err('Only the team captain can update this team.')

    # An old name or tag that stays as it is does not block other fields.
    if _breaks_single_line(
        name if name != team.name else None,
        tag if tag != (team.tag.upper() if team.tag else None) else None,
    ):
        return Err(SINGLE_LINE_TEAM_NAME_ERROR)

    if name != team.name and not name_key(name):
        return Err(_EMPTY_TEAM_NAME_ERROR)

    # Check for duplicate team name (skip if unchanged)
    if name_key(name) != name_key(team.name):
        existing = tournament_repository.find_active_team_by_name(
            team.tournament_id, name, exclude_team_id=team.id
        )
        if existing is not None:
            return Err(
                'A team with this name already exists in this tournament.'
            )

    # Check for duplicate team tag (skip if unchanged or empty)
    if tag and name_key(tag) != name_key(team.tag or ''):
        existing = tournament_repository.find_active_team_by_tag(
            team.tournament_id, tag, exclude_team_id=team.id
        )
        if existing is not None:
            return Err(
                'A team with this tag already exists in this tournament.'
            )

    updated = dataclasses.replace(
        team,
        name=name,
        tag=tag,
        description=description,
        image_url=image_url,
        join_code=join_code,
        updated_at=datetime.now(UTC),
    )

    try:
        tournament_repository.update_team(updated)
    except IntegrityError as e:
        db.session.rollback()
        constraint = extract_constraint_name(e)
        if 'uq_lan_tournament_teams_active_name_ci' in constraint:
            return Err(
                'A team with this name already exists in this tournament.'
            )
        if 'uq_lan_tournament_teams_active_tag_ci' in constraint:
            return Err(
                'A team with this tag already exists in this tournament.'
            )
        raise

    return Ok(updated)


def _coin_snapshot_flush(
    tournament: Tournament, user_ids: Collection[UserID] | None = None
) -> dict[UserID, int]:
    """Lock the coin accounts of the users, return their free coins.

    Take it under the roster locks, before a change that can put a
    contestant back in. The users are `user_ids`, or everybody of the
    tournament. Only a running tournament has contestants who are out.
    Return `{}` and lock nothing for any other tournament, and while the
    party runs no coins.
    """
    if tournament.tournament_status not in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
    ):
        return {}

    # Function-local: the coin service imports the match service.
    from . import tournament_coin_service

    if not tournament_coin_service.is_enabled(tournament.party_id):
        return {}

    if user_ids is None:
        user_ids = {
            p.user_id
            for p in tournament_repository.get_participants_for_tournament(
                tournament.id, include_removed=True
            )
        }
    return tournament_coin_service.snapshot_free_flush(
        tournament.party_id, user_ids
    )


def _coin_gate_flush(
    tournament: Tournament,
    before: Mapping[UserID, int],
    *,
    ack_coin_overbook: bool,
    coin_overbook_reason: str | None,
    initiator_id: UserID | None,
    trigger: str,
) -> Result[None, str]:
    """Refuse the flushed change if it overbooks coins and is not acknowledged.

    The caller rolls back on `Err`.
    """
    if not before:
        return Ok(None)

    # Function-local: the coin service imports the match service.
    from . import tournament_coin_service

    gate = tournament_coin_service.require_overbook_ack_flush(
        tournament,
        before,
        acknowledged=ack_coin_overbook,
        initiator_id=initiator_id,
        reason=coin_overbook_reason,
        trigger=trigger,
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    return Ok(None)


@_rollback_roster_on_failure
def delete_team(
    team_id: TournamentTeamID,
    *,
    current_user_id: UserID | None = None,
    initiator_id: UserID | None = None,
) -> Result[TeamDeletedEvent, str]:
    """Delete a team and clean up references.

    SECURITY NOTE: Authorization must be checked at blueprint layer before
    calling this function. This function includes business logic validation
    for team captain ownership when current_user_id is provided.

    Refused once the tournament has started, except for a waiting team.
    Remove the members instead.

    CASCADE HANDLING:
    - Participants: signed off while registration is open or closed (and
      always for a waiting team), else their team_id is set to NULL
    - Match contestants: Deletes contestant records referencing this team
    - Tournament winner: Clears winner_team_id if this team is the winner

    A regular team that goes before the start frees its place for the
    queue.
    """
    team = _find_locked_team(team_id)
    if team is None:
        return Err('Team not found.')

    # Business logic: Only team captain can delete (unless admin bypass)
    if current_user_id is not None and team.captain_user_id != current_user_id:
        return Err('Only the team captain can delete this team.')

    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )
    waiting = _is_waiting(team_id)
    if (
        not waiting
        and tournament.tournament_status in TEAM_DELETE_REFUSED_STATUSES
    ):
        return Err(TEAM_DELETE_STARTED_ERROR)

    affected = _lock_roster_matches_flush(team.tournament_id, team_ids=[team_id])
    deleted_scores = tournament_repository.delete_submissions_for_team_flush(
        team_id
    )
    if deleted_scores and tournament.tournament_status in (
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    ):
        return Err('This team has submitted scores and cannot be deleted.')
    changed_at = _operation_time_of(tournament)
    members = tuple(tournament_repository.get_participants_for_team(team_id))
    signed_off: tuple[TournamentParticipant, ...] = ()
    if _signs_off(tournament, waiting=waiting):
        signed_off = members
        _sign_off_flush(
            team.tournament_id, signed_off, initiator_id or current_user_id
        )
    # Remove references without committing before pairing/history cleanup.
    tournament_repository.remove_team_from_participants_flush(team_id)
    _remove_team_contestants_flush(team_id, affected, changed_at=changed_at)
    _clear_team_winner_flush(team)
    tournament_repository.delete_team_flush(team_id)
    _close_team_substitutions_flush(
        team.tournament_id,
        team_id,
        now=datetime.now(UTC),
        initiator_id=initiator_id,
    )
    timed = _reconcile_roster_timing_flush(team.tournament_id, changed_at)
    if timed.is_err():
        return Err(timed.unwrap_err())
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=datetime.now(UTC))
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    from . import tournament_waitlist_service

    # A waiting team held no place.
    promotion = tournament_waitlist_service.PromotionOutcome()
    if not waiting:
        promotion = tournament_waitlist_service.promote_after_free_slot_flush(
            tournament,
            now=datetime.now(UTC),
            initiator_id=initiator_id or current_user_id,
        )
    # The team row is gone, so the entry keeps the name.
    tournament_log_service.create_log_entry(
        'team-deleted',
        team.tournament_id,
        initiator_id or current_user_id,
        data={
            'team_id': str(team_id),
            'team_name': team.name,
            'user_ids': [str(member.user_id) for member in members],
        },
        commit=False,
    )
    tournament_repository.commit_session()

    now = datetime.now(UTC)
    event = TeamDeletedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team_id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        _send_participants_left(
            team.tournament_id, signed_off, occurred_at=now
        )
        signals.team_deleted.send(None, event=event)
        tournament_waitlist_service.dispatch_promotion_signals(
            team.tournament_id, promotion, initiator=None
        )

    return Ok(event)


def find_team(
    team_id: TournamentTeamID,
) -> TournamentTeam | None:
    """Return the team, or `None` if not found."""
    return tournament_repository.find_team(team_id)


def get_team(
    team_id: TournamentTeamID,
) -> TournamentTeam:
    """Return the team."""
    return tournament_repository.get_team(team_id)


def get_teams_for_tournament(
    tournament_id: TournamentID,
    *,
    include_waiting: bool = False,
) -> list[TournamentTeam]:
    """Return the teams of that tournament, by default without waiting ones."""
    return tournament_repository.get_teams_for_tournament(
        tournament_id, include_waiting=include_waiting
    )


def get_team_members(
    team_id: TournamentTeamID,
) -> list[TournamentParticipant]:
    """Return active members of a team."""
    return tournament_repository.get_participants_for_team(team_id)


def get_team_member_counts(
    tournament_id: TournamentID,
) -> dict[TournamentTeamID, int]:
    """Return active member count per team in a single query."""
    return tournament_repository.get_team_member_counts(tournament_id)


def get_team_counts_for_tournaments(
    tournament_ids: list[TournamentID],
) -> dict[TournamentID, int]:
    """Return active team counts per tournament in a single query."""
    return tournament_repository.get_team_counts_for_tournaments(tournament_ids)


def get_teams_by_ids(
    team_ids: set[TournamentTeamID],
) -> list[TournamentTeam]:
    """Return teams matching the given IDs."""
    return tournament_repository.get_teams_by_ids(team_ids)


@dataclasses.dataclass(frozen=True)
class TeamJoin:
    """What `_join_team_flush` staged, for the caller's commit and signals."""

    participant: TournamentParticipant
    registered: bool


def _join_team_flush(
    tournament: Tournament,
    team: TournamentTeam,
    user_id: UserID,
    *,
    join_code: str | None,
    invited: bool = False,
    by_player: bool = True,
    participant: TournamentParticipant | None = None,
) -> Result[TeamJoin, str]:
    """Put a user on a team (flush only).

    A player who is not registered yet is signed up. `invited` skips the
    join code and nothing else.
    `by_player=False` is the orga path, which the sign-up rules don't limit.

    The caller holds the tournament lock, has locked the roster with
    `_lock_roster_matches_flush` (the team, and the participant if there
    is one), refreshes those matches, commits, and sends the signals.
    """
    allowed = refuse_disqualified_flush(tournament.id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    if participant is None:
        participant = tournament_repository.find_participant_by_user(
            tournament.id, user_id
        )
    if participant is None:
        if not by_player:
            return Err('You must join the tournament first.')
    elif participant.team_id is not None:
        return Err('Participant is already on a team.')

    # Validate join code if team has one
    if not invited and team.join_code is not None:
        if join_code is None:
            return Err('Join code required.')
        if team.join_code != join_code:
            return Err('Invalid join code.')

    if by_player and participant is not None:
        allowed = _check_player_signup(tournament, user_id)
        if allowed.is_err():
            return Err(allowed.unwrap_err())

    # Check team capacity if max_players_in_team is set
    if tournament.max_team_roster is not None:
        current_members = tournament_repository.get_participants_for_team(
            team.id
        )
        if len(current_members) >= tournament.max_team_roster:
            return Err('Team is full.')

    waiting = _is_waiting(team.id)
    registered = participant is None
    if participant is None:
        signup = _register_for_team_flush(tournament, user_id, waits=waiting)
        if signup.is_err():
            return Err(signup.unwrap_err())
        participant = signup.unwrap()
    updated = dataclasses.replace(participant, team_id=team.id)
    tournament_repository.update_participant_flush(updated)
    _close_team_search_flush(tournament.id, user_id)
    if waiting:
        _free_coins_flush(participant.id)
    settle_substitutes_flush(
        tournament, team.id, bench_first_id=participant.id
    )

    return Ok(TeamJoin(updated, registered))


def promote_queue_first(tournament_id: TournamentID, user_id: UserID) -> None:
    """Let the waiting players and teams take free places first.

    Call it before the own transaction, which would roll this back on an
    `Err`.
    """
    if tournament_waitlist_repository.count_open_entries(tournament_id) > 0:
        from . import tournament_waitlist_service

        tournament_waitlist_service.promote_pending(
            tournament_id, initiator_id=user_id
        )


def promote_joined_team(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    initiator_id: UserID | None,
) -> None:
    """Let the queue move after a join: a waiting team may be complete now.

    Call it after the commit of the join. It has a transaction of its own,
    because it locks the coin accounts of all waiting players in order.
    """
    from . import tournament_waitlist_service

    if _is_waiting(team_id):
        tournament_waitlist_service.promote_pending(
            tournament_id, initiator_id=initiator_id
        )


def _promote_after_roster_loss(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    initiator_id: UserID | None,
) -> None:
    """Let the queue move: the member who left may have blocked the team.

    Call it after the commit of the removal, which stands either way.
    """
    try:
        promote_joined_team(tournament_id, team_id, initiator_id)
    except Exception:
        log.exception(
            'Could not promote after a removal from team %s', team_id
        )
        tournament_repository.rollback_session()


@_rollback_roster_on_failure
def join_team(
    participant_id: TournamentParticipantID,
    team_id: TournamentTeamID,
    join_code: str | None = None,
    *,
    by_player: bool = False,
) -> Result[TeamMemberJoinedEvent, str]:
    """Add a participant to a team.

    `by_player` applies the sign-up rules; orgas are not limited by them.
    """
    if by_player:
        from . import tournament_participant_service

        unlocked = tournament_repository.find_team(team_id)
        if unlocked is not None:
            tournament_participant_service.run_due_actions(
                unlocked.tournament_id
            )

    team = _find_locked_team(team_id)
    if team is None:
        return Err('Unknown team.')
    team_id = team.id

    participant = tournament_repository.find_participant_fresh(participant_id)
    if participant is None or participant.removed_at is not None:
        return Err('Participant not found.')
    if team.removed_at is not None:
        return Err('Unknown team.')
    if participant.tournament_id != team.tournament_id:
        return Err('Participant does not belong to this tournament.')

    # Get tournament to check team capacity limits (with lock)
    tournament = tournament_repository.get_tournament(team.tournament_id, fresh=True)

    affected = _lock_roster_matches_flush(
        team.tournament_id, participant_ids=[participant_id], team_ids=[team_id]
    )
    joined = _join_team_flush(
        tournament,
        team,
        participant.user_id,
        join_code=join_code,
        by_player=by_player,
        participant=participant,
    )
    if joined.is_err():
        return Err(joined.unwrap_err())
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=datetime.now(UTC))
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    tournament_repository.commit_session()

    now = datetime.now(UTC)
    event = TeamMemberJoinedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team_id,
        participant_id=participant_id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        signals.team_member_joined.send(None, event=event)
    promote_joined_team(tournament.id, team.id, participant.user_id)

    return Ok(event)


@_rollback_roster_on_failure
def join_team_by_user(
    team_id: TournamentTeamID,
    user_id: UserID,
    join_code: str | None = None,
) -> Result[TeamMemberJoinedEvent, str]:
    """Let a player join a team, under the sign-up rules.

    It also registers an unregistered player, in the same transaction.
    """
    from . import tournament_participant_service

    unlocked = tournament_repository.find_team(team_id)
    if unlocked is not None:
        tournament_participant_service.run_due_actions(unlocked.tournament_id)
        promote_queue_first(unlocked.tournament_id, user_id)

    team = _find_locked_team(team_id)
    if team is None or team.removed_at is not None:
        return Err('Unknown team.')
    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )

    participant = tournament_repository.find_participant_by_user(
        team.tournament_id, user_id
    )
    affected = _lock_roster_matches_flush(
        team.tournament_id,
        participant_ids=[] if participant is None else [participant.id],
        team_ids=[team.id],
    )
    joined = _join_team_flush(
        tournament,
        team,
        user_id,
        join_code=join_code,
        participant=participant,
    )
    if joined.is_err():
        return Err(joined.unwrap_err())
    join = joined.unwrap()
    refreshed = _refresh_roster_matches_flush(
        affected, occurred_at=datetime.now(UTC)
    )
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    tournament_repository.commit_session()

    event = TeamMemberJoinedEvent(
        occurred_at=datetime.now(UTC),
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team.id,
        participant_id=join.participant.id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        if join.registered:
            signals.participant_joined.send(
                None,
                event=ParticipantJoinedEvent(
                    occurred_at=join.participant.created_at,
                    initiator=None,
                    tournament_id=team.tournament_id,
                    participant_id=join.participant.id,
                ),
            )
        signals.team_member_joined.send(None, event=event)
    promote_joined_team(tournament.id, team.id, user_id)

    return Ok(event)


@_rollback_roster_on_failure
def leave_team(
    participant_id: TournamentParticipantID,
) -> Result[TeamMemberLeftEvent, str]:
    """Leave the team, which signs the participant off the tournament."""
    participant = tournament_repository.find_participant(participant_id)
    if participant is None:
        return Err('Participant not found.')

    tournament_repository.get_tournament_for_update(participant.tournament_id)
    participant = tournament_repository.find_participant_fresh(participant_id)
    if participant is None:
        return Err('Participant not found.')
    if participant.team_id is None:
        return Err('Participant is not in a team.')

    team_id = participant.team_id
    team = tournament_repository.get_team_for_update(team_id)

    # Captain validation: Cannot leave if other members exist
    if team.captain_user_id == participant.user_id:
        members = tournament_repository.get_participants_for_team(team_id)
        if len(members) > 1:
            return Err(
                'Team captain cannot leave while team has other members. '
                'Transfer captain role first or have other members leave.'
            )
        # If captain is only member, will delete team after leaving (below)

    # Status validation: Cannot leave after tournament has started
    tournament = tournament_repository.get_tournament(participant.tournament_id, fresh=True)
    if tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ):
        return Err(
            'Cannot leave team after tournament has started or completed.'
        )

    affected = _lock_roster_matches_flush(
        participant.tournament_id, participant_ids=[participant_id], team_ids=[team_id]
    )
    waiting = _is_waiting(team_id)
    _sign_off_flush(
        participant.tournament_id, [participant], participant.user_id
    )
    settle_substitutes_flush(tournament, team_id)

    now = datetime.now(UTC)
    event = TeamMemberLeftEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=participant.tournament_id,
        team_id=team_id,
        participant_id=participant_id,
    )
    # Auto-delete empty team: If captain was the last member, delete team
    remaining_members = tournament_repository.get_participants_for_team(team_id)
    emptied = len(remaining_members) == 0
    if emptied:
        _clear_team_winner_flush(team)
        _delete_emptied_team_flush(
            participant.tournament_id,
            team_id,
            initiator_id=participant.user_id,
        )

    refreshed = _refresh_roster_matches_flush(affected, occurred_at=now)
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    from . import tournament_waitlist_service

    promotion = tournament_waitlist_service.PromotionOutcome()
    if emptied and not waiting:
        promotion = tournament_waitlist_service.promote_after_free_slot_flush(
            tournament, now=now, initiator_id=participant.user_id
        )
    tournament_repository.commit_session()
    with _dispatch_roster_invitations_after_signals(pending):
        signals.team_member_left.send(None, event=event)
        _send_participants_left(
            participant.tournament_id, [participant], occurred_at=now
        )
        if emptied:
            signals.team_deleted.send(
                None,
                event=TeamDeletedEvent(
                    occurred_at=now,
                    initiator=None,
                    tournament_id=participant.tournament_id,
                    team_id=team_id,
                ),
            )
        tournament_waitlist_service.dispatch_promotion_signals(
            participant.tournament_id, promotion, initiator=None
        )
    if waiting and not emptied:
        _promote_after_roster_loss(
            tournament.id, team_id, participant.user_id
        )

    return Ok(event)


@_rollback_roster_on_failure
def transfer_captain(
    team_id: TournamentTeamID,
    new_captain_user_id: UserID,
    *,
    acting_captain_id: UserID | None = None,
) -> Result[TournamentTeam, str]:
    """Transfer captain role to another team member.

    The site passes the `acting_captain_id`, who must hold the role and
    sit on the team once the locks are taken.
    """
    team = _find_locked_team(team_id)
    if team is None:
        return Err('Unknown team.')

    affected = _lock_roster_matches_flush(team.tournament_id, team_ids=[team_id])
    if acting_captain_id is not None and not _is_acting_captain(
        team, acting_captain_id
    ):
        return Err('Only the team captain can update this team.')
    if team.captain_user_id == new_captain_user_id:
        return Err('User is already the captain.')

    # Verify the new captain is a member of the team
    members = tournament_repository.get_participants_for_team(team_id)
    member_user_ids = {m.user_id for m in members}
    if new_captain_user_id not in member_user_ids:
        return Err('User is not a member of this team.')

    old_captain_user_id = team.captain_user_id
    tournament_repository.update_team_captain_flush(team_id, new_captain_user_id)
    # A substitute who takes over swaps places with the old captain.
    if any(
        m.substitute_player for m in members if m.user_id == new_captain_user_id
    ):
        settle_substitutes_flush(
            tournament_repository.get_tournament(
                team.tournament_id, fresh=True
            ),
            team_id,
            bench_first_id=next(
                (m.id for m in members if m.user_id == old_captain_user_id),
                None,
            ),
        )
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=datetime.now(UTC))
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    tournament_repository.commit_session()

    updated_team = tournament_repository.get_team(team_id)

    now = datetime.now(UTC)
    event = CaptainTransferredEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team_id,
        old_captain_user_id=old_captain_user_id,
        new_captain_user_id=new_captain_user_id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        signals.captain_transferred.send(None, event=event)

    return Ok(updated_team)


@_rollback_roster_on_failure
def admin_add_member(
    team_id: TournamentTeamID,
    user_id: UserID,
    *,
    initiator_id: UserID | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[TeamMemberJoinedEvent, str]:
    """Admin: add a tournament participant to a team (no join code).

    In a running tournament a participant without a team is out, and
    their coins are free. A team takes them back in and binds the coins
    again: that needs `ack_coin_overbook`, a `coin_overbook_reason` and
    the `initiator_id` when it overbooks them.
    """
    team = _find_locked_team(team_id)
    if team is None or team.removed_at is not None:
        return Err('Unknown team.')
    allowed = refuse_disqualified_flush(team.tournament_id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    participant = tournament_repository.find_active_participant_by_user(
        team.tournament_id, user_id
    )
    if participant is None:
        return Err('User is not a participant in this tournament.')

    participant = tournament_repository.get_participant_for_update(participant.id)
    if participant.team_id is not None:
        return Err('Participant is already on a team.')

    # Check team capacity
    tournament = tournament_repository.get_tournament(team.tournament_id, fresh=True)
    if tournament.max_team_roster is not None:
        current_members = tournament_repository.get_participants_for_team(
            team_id
        )
        if len(current_members) >= tournament.max_team_roster:
            return Err('Team is full.')

    affected = _lock_roster_matches_flush(
        team.tournament_id, participant_ids=[participant.id], team_ids=[team_id]
    )
    before = _coin_snapshot_flush(tournament, [participant.user_id])
    updated = dataclasses.replace(participant, team_id=team_id)
    tournament_repository.update_participant_flush(updated)
    _close_team_search_flush(team.tournament_id, participant.user_id)
    if _is_waiting(team_id):
        _free_coins_flush(participant.id)
    settle_substitutes_flush(tournament, team_id, bench_first_id=participant.id)
    gate = _coin_gate_flush(
        tournament,
        before,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        initiator_id=initiator_id,
        trigger='admin_add_member',
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=datetime.now(UTC))
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    tournament_repository.commit_session()

    now = datetime.now(UTC)
    event = TeamMemberJoinedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team_id,
        participant_id=participant.id,
    )
    with _dispatch_roster_invitations_after_signals(pending):
        signals.team_member_joined.send(None, event=event)
    promote_joined_team(tournament.id, team.id, initiator_id)

    return Ok(event)


@_rollback_roster_on_failure
def remove_team_member(
    team_id: TournamentTeamID,
    user_id: UserID,
    *,
    initiator_id: UserID | None = None,
    acting_captain_id: UserID | None = None,
    ack_coin_overbook: bool = False,
    coin_overbook_reason: str | None = None,
) -> Result[TeamMemberLeftEvent, str]:
    """Remove a non-captain member from a team.

    While registration is open or closed, and always for a waiting team,
    this signs the member off the tournament.

    The `initiator_id` confirms the byes of an automatic playoff
    release that the removal makes due; it defaults to the captain.
    The site passes the `acting_captain_id`, who must hold the role and
    sit on the team once the locks are taken.

    In a running tournament an emptied team leaves the active set, and
    contestants it had beaten are back in with their coins bound again.
    That needs `ack_coin_overbook`, a `coin_overbook_reason` and the
    `initiator_id` when it overbooks someone.
    """
    # Note: Unlike self-service `leave_team`, this function
    # intentionally skips tournament status checks — callers are
    # responsible for enforcing status constraints where appropriate
    # (e.g. site views do, admin views don't).
    team = _find_locked_team(team_id)
    if team is None:
        return Err('Unknown team.')

    if team.captain_user_id == user_id:
        return Err('Cannot remove the captain. Transfer captain role first.')

    affected = _lock_roster_matches_flush(team.tournament_id, team_ids=[team_id])
    if acting_captain_id is not None and not _is_acting_captain(
        team, acting_captain_id
    ):
        return Err('Only the team captain can update this team.')
    # Find the participant
    members = tournament_repository.get_participants_for_team(team_id)
    participant = None
    for m in members:
        if m.user_id == user_id:
            participant = m
            break

    if participant is None:
        return Err('User is not a member of this team.')

    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )
    before = _coin_snapshot_flush(tournament)
    waiting = _is_waiting(team_id)
    signs_off = _signs_off(tournament, waiting=waiting)
    if signs_off:
        _sign_off_flush(
            team.tournament_id,
            [participant],
            initiator_id or acting_captain_id,
        )
    else:
        updated = dataclasses.replace(
            participant, team_id=None, substitute_player=False
        )
        tournament_repository.update_participant_flush(updated)
    settle_substitutes_flush(tournament, team_id)

    now = datetime.now(UTC)
    event = TeamMemberLeftEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=team.tournament_id,
        team_id=team_id,
        participant_id=participant.id,
    )
    # Auto-delete empty team
    release_due = False
    defwin = None
    team_deleted_event = None
    remaining_members = tournament_repository.get_participants_for_team(team_id)
    if len(remaining_members) == 0:
        changed_at = _operation_time_of(tournament)
        bracket_is_active = tournament.tournament_status in (
            TournamentStatus.ONGOING,
            TournamentStatus.PAUSED,
        )

        if bracket_is_active:
            # Defwin: advance opponents past the now-empty team
            from . import tournament_match_service

            defwin = tournament_match_service.handle_defwin_for_removed_team(
                team.tournament_id, team_id,
                initiator_id=initiator_id,
                **_changed(changed_at),
            )
            tournament_repository.remove_team_from_participants_flush(team_id)
            tournament_repository.soft_delete_team_flush(team_id, now)
            _close_team_substitutions_flush(
                team.tournament_id,
                team_id,
                now=now,
                initiator_id=initiator_id,
            )
            release_due = tournament.has_playoffs
        else:
            tournament_repository.remove_team_from_participants_flush(team_id)
            _remove_team_contestants_flush(
                team_id, affected, changed_at=changed_at
            )
            _clear_team_winner_flush(team)
            _close_team_substitutions_flush(
                team.tournament_id,
                team_id,
                now=now,
                initiator_id=initiator_id,
            )
            if tournament.tournament_status in (
                TournamentStatus.REGISTRATION_OPEN,
                TournamentStatus.REGISTRATION_CLOSED,
            ):
                tournament_repository.delete_submissions_for_team_flush(
                    team_id
                )
            tournament_repository.delete_team_flush(team_id)

        timed = _reconcile_roster_timing_flush(team.tournament_id, changed_at)
        if timed.is_err():
            return Err(timed.unwrap_err())

        team_deleted_event = TeamDeletedEvent(
            occurred_at=now,
            initiator=None,
            tournament_id=team.tournament_id,
            team_id=team_id,
        )
    gate = _coin_gate_flush(
        tournament,
        before,
        ack_coin_overbook=ack_coin_overbook,
        coin_overbook_reason=coin_overbook_reason,
        initiator_id=initiator_id,
        trigger='remove_team_member',
    )
    if gate.is_err():
        return Err(gate.unwrap_err())
    if defwin is not None:
        affected.extend(event.match_id for event in defwin.advanced)
    refreshed = _refresh_roster_matches_flush(affected, occurred_at=now)
    if refreshed.is_err():
        return Err(refreshed.unwrap_err())
    pending = refreshed.unwrap()
    from . import tournament_waitlist_service

    promotion = tournament_waitlist_service.PromotionOutcome()
    if team_deleted_event is not None and not waiting:
        promotion = tournament_waitlist_service.promote_after_free_slot_flush(
            tournament,
            now=now,
            initiator_id=initiator_id or acting_captain_id,
        )
    tournament_repository.commit_session()
    with _dispatch_roster_invitations_after_signals(pending):
        signals.team_member_left.send(None, event=event)
        if defwin is not None:
            for advanced_event in defwin.advanced:
                signals.contestant_advanced.send(None, event=advanced_event)
            for confirmed_event in defwin.confirmed:
                signals.match_confirmed.send(None, event=confirmed_event)
            for completed_event in defwin.completed:
                signals.tournament_completed.send(None, event=completed_event)
        if signs_off:
            _send_participants_left(
                team.tournament_id, [participant], occurred_at=now
            )
        if team_deleted_event is not None:
            signals.team_deleted.send(None, event=team_deleted_event)
        tournament_waitlist_service.dispatch_promotion_signals(
            team.tournament_id, promotion, initiator=None
        )
        if release_due:
            from . import tournament_qualification_service

            tournament_qualification_service.auto_release_after_commit(
                team.tournament_id,
                triggered_by=initiator_id or team.captain_user_id,
            )
    if waiting and team_deleted_event is None:
        _promote_after_roster_loss(
            tournament.id, team_id, initiator_id or acting_captain_id
        )

    return Ok(event)


def verify_team_join_code(
    team_id: TournamentTeamID,
    join_code: str,
) -> bool:
    """Verify if the provided join code matches the team's join code."""
    team = tournament_repository.find_team(team_id)
    if team is None:
        return False

    if team.join_code is None:
        return False

    return team.join_code == join_code
