"""
byceps.services.lan_tournament.tournament_team_search_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Players and teams that look for each other, and team invitations.
"""

from dataclasses import dataclass
from datetime import datetime, UTC

from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_service
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    signals,
    tournament_domain_service,
    tournament_log_service,
    tournament_repository,
    tournament_team_search_repository as search_repository,
    tournament_waitlist_repository,
)
from .events import (
    ParticipantJoinedEvent,
    TeamInvitationAcceptedEvent,
    TeamInvitationSentEvent,
    TeamMemberJoinedEvent,
)
from .models.contestant_type import ContestantType
from .models.team_search import (
    TeamInvitation,
    TeamInvitationID,
    TeamInvitationStatus,
    TeamSearchPost,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_team import TournamentTeam, TournamentTeamID
from .text_validation import has_unstorable_character
from .tournament_participant_service import (
    _dispatch_roster_invitations_after_signals,
    _lock_roster_matches_flush,
    _refresh_roster_matches_flush,
    is_registration_open,
    refuse_disqualified_flush,
    run_due_actions,
)
from .tournament_team_service import (
    _find_locked_team,
    _is_acting_captain,
    _join_team_flush,
    _rollback_roster_on_failure,
    promote_joined_team,
    promote_queue_first,
)


MAX_NOTE_LENGTH = 200
MAX_OPEN_INVITATIONS_PER_TEAM = 10
MAX_INVITATIONS_PER_PLAYER = 2

INVITATION_NOT_FOUND_ERROR = 'Invitation not found.'
INVITATION_CLOSED_ERROR = 'Invitation is no longer open.'
NOT_CAPTAIN_ERROR = 'Only the team captain can update this team.'


@dataclass(frozen=True, kw_only=True)
class ListedTeam:
    """A team that looks for players and has a free active place."""

    team: TournamentTeam
    post: TeamSearchPost
    member_count: int
    waiting: bool


@dataclass(frozen=True, kw_only=True)
class TeamSearchBoard:
    """What one viewer sees of the team search of a tournament.

    `players` and `teams` stay empty for a viewer who may not see the
    search. `captain_team` and the two fields after it are set for the
    captain of a team only.
    """

    players: tuple[TeamSearchPost, ...] = ()
    teams: tuple[ListedTeam, ...] = ()
    own_post: TeamSearchPost | None = None
    invitations: tuple[TeamInvitation, ...] = ()
    captain_team: TournamentTeam | None = None
    sent_invitations: tuple[TeamInvitation, ...] = ()
    player_states: dict[UserID, TeamInvitationStatus] | None = None
    used_up_players: frozenset[UserID] = frozenset()


# -------------------------------------------------------------------- #
# reads


def may_see_search(tournament: Tournament, user_id: UserID) -> bool:
    """Tell if the user may see the lists of the team search.

    Participants may, and everybody with a ticket of the party.
    """
    if not _search_enabled(tournament):
        return False

    if (
        tournament_repository.find_participant_by_user(tournament.id, user_id)
        is not None
    ):
        return True

    return ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    )


def get_board(tournament: Tournament, viewer_id: UserID) -> TeamSearchBoard:
    """Return the team search as the viewer sees it."""
    if not _search_enabled(tournament):
        return TeamSearchBoard()

    invitations = tuple(
        _answerable_invitations([tournament], viewer_id)
        if is_registration_open(tournament)
        else []
    )
    if not may_see_search(tournament, viewer_id):
        return TeamSearchBoard(invitations=invitations)

    posts = search_repository.get_posts(tournament.id)
    teams = {
        team.id: team
        for team in tournament_repository.get_teams_for_tournament(
            tournament.id, include_waiting=True
        )
    }
    member_counts = tournament_repository.get_team_member_counts(tournament.id)
    waiting_ids = tournament_waitlist_repository.get_waiting_team_ids(
        tournament.id
    )
    listed_teams = tuple(
        ListedTeam(
            team=teams[post.team_id],
            post=post,
            member_count=member_counts.get(post.team_id, 0),
            waiting=post.team_id in waiting_ids,
        )
        for post in posts
        if post.team_id in teams
        and _has_free_active_place(
            tournament, member_counts.get(post.team_id, 0)
        )
    )

    participants = {
        p.user_id: p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    eligible = set(participants) | ticket_service.get_ticket_users_for_party(
        tournament.party_id
    )
    players = tuple(
        post
        for post in posts
        if post.user_id is not None
        and post.user_id in eligible
        and (
            post.user_id not in participants
            or participants[post.user_id].team_id is None
        )
    )

    viewer = participants.get(viewer_id)
    captain_team = None
    if viewer is not None and viewer.team_id in teams:
        if teams[viewer.team_id].captain_user_id == viewer_id:
            captain_team = teams[viewer.team_id]

    own_post = None
    sent_invitations: tuple[TeamInvitation, ...] = ()
    player_states = None
    used_up_players: frozenset[UserID] = frozenset()
    if captain_team is not None:
        own_post = next(
            (p for p in posts if p.team_id == captain_team.id), None
        )
        sent_invitations = tuple(
            search_repository.get_open_invitations_for_team(captain_team.id)
        )
        listed_ids = {post.user_id for post in players}
        player_states = {
            i.user_id: i.status
            for i in search_repository.get_open_or_declined_invitations_for_team(
                captain_team.id
            )
            if i.user_id in listed_ids
        }
        used_up_players = frozenset(
            search_repository.get_users_invited_at_least(
                captain_team.id, MAX_INVITATIONS_PER_PLAYER
            )
        )
    elif viewer is None or viewer.team_id is None:
        own_post = next((p for p in posts if p.user_id == viewer_id), None)

    return TeamSearchBoard(
        players=players,
        teams=listed_teams,
        own_post=own_post,
        invitations=invitations,
        captain_team=captain_team,
        sent_invitations=sent_invitations,
        player_states=player_states,
        used_up_players=used_up_players,
    )


def get_open_invitations_for_user(
    party_id: PartyID, user_id: UserID
) -> list[TeamInvitation]:
    """Return the invitations the user can answer at this party."""
    tournaments = [
        tournament
        for tournament in tournament_repository.get_tournaments_for_party(
            party_id
        )
        if _search_enabled(tournament) and is_registration_open(tournament)
    ]

    return _answerable_invitations(tournaments, user_id)


# -------------------------------------------------------------------- #
# posts


@_rollback_roster_on_failure
def set_player_post(
    tournament_id: TournamentID, user_id: UserID, note: str
) -> Result[TeamSearchPost, str]:
    """List the player as looking for a team."""
    checked = _check_note(note)
    if checked.is_err():
        return Err(checked.unwrap_err())

    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())
    allowed = refuse_disqualified_flush(tournament_id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())
    if not may_see_search(tournament, user_id):
        return Err('You cannot use the team search of this tournament.')
    participant = tournament_repository.find_participant_by_user(
        tournament_id, user_id
    )
    if participant is not None and participant.team_id is not None:
        return Err(
            'Only players without a team can list themselves in the team search.'
        )

    search_repository.delete_player_post_flush(tournament_id, user_id)
    post = search_repository.create_post_flush(
        tournament_id, checked.unwrap(), datetime.now(UTC), user_id=user_id
    )
    _stage_log_entry(
        'team-search-post-set', tournament_id, user_id, user_id=user_id
    )
    tournament_repository.commit_session()

    return Ok(post)


@_rollback_roster_on_failure
def clear_player_post(
    tournament_id: TournamentID, user_id: UserID
) -> Result[None, str]:
    """Take the player's own post off the list."""
    tournament = tournament_repository.get_tournament_for_update(tournament_id)
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())

    if search_repository.delete_player_post_flush(tournament_id, user_id):
        _stage_log_entry(
            'team-search-post-cleared', tournament_id, user_id, user_id=user_id
        )
    tournament_repository.commit_session()

    return Ok(None)


@_rollback_roster_on_failure
def set_team_post(
    team_id: TournamentTeamID, captain_id: UserID, note: str
) -> Result[TeamSearchPost, str]:
    """List the team as looking for players."""
    checked = _check_note(note)
    if checked.is_err():
        return Err(checked.unwrap_err())

    found = _find_captained_team(team_id, captain_id)
    if found is None:
        return Err(NOT_CAPTAIN_ERROR)
    team, tournament = found
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())

    search_repository.delete_team_post_flush(team.id)
    post = search_repository.create_post_flush(
        tournament.id, checked.unwrap(), datetime.now(UTC), team_id=team.id
    )
    _stage_log_entry(
        'team-search-post-set', tournament.id, captain_id, team_id=team.id
    )
    tournament_repository.commit_session()

    return Ok(post)


@_rollback_roster_on_failure
def clear_team_post(
    team_id: TournamentTeamID, captain_id: UserID
) -> Result[None, str]:
    """Take the team's post off the list."""
    found = _find_captained_team(team_id, captain_id)
    if found is None:
        return Err(NOT_CAPTAIN_ERROR)
    team, tournament = found
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())

    if search_repository.delete_team_post_flush(team.id):
        _stage_log_entry(
            'team-search-post-cleared',
            tournament.id,
            captain_id,
            team_id=team.id,
        )
    tournament_repository.commit_session()

    return Ok(None)


def close_for_disqualified_flush(
    tournament_id: TournamentID, user_id: UserID, *, initiator_id: UserID
) -> None:
    """Drop the post and close the invitations to a disqualified user.

    Flush only: the caller holds the tournament lock.
    """
    if search_repository.delete_player_post_flush(tournament_id, user_id):
        _stage_log_entry(
            'team-search-post-cleared',
            tournament_id,
            initiator_id,
            user_id=user_id,
        )
    search_repository.close_open_invitations_for_user_flush(
        tournament_id,
        user_id,
        status=TeamInvitationStatus.EXPIRED,
        closed_at=datetime.now(UTC),
    )


# -------------------------------------------------------------------- #
# invitations


@_rollback_roster_on_failure
def invite(
    team_id: TournamentTeamID, captain_id: UserID, user_id: UserID
) -> Result[TeamInvitation, str]:
    """Invite a listed player into the captain's team."""
    found = _find_captained_team(team_id, captain_id)
    if found is None:
        return Err(NOT_CAPTAIN_ERROR)
    team, tournament = found
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())
    allowed = refuse_disqualified_flush(tournament.id, user_id)
    if allowed.is_err():
        return Err(allowed.unwrap_err())

    participant = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    if (
        search_repository.find_player_post(tournament.id, user_id) is None
        or (participant is not None and participant.team_id is not None)
        or not may_see_search(tournament, user_id)
    ):
        return Err('This player is not looking for a team.')

    previous = search_repository.find_open_or_declined_invitation(
        team.id, user_id
    )
    if previous is not None:
        if previous.status == TeamInvitationStatus.DECLINED:
            return Err('This player has declined an invitation of this team.')
        return Err('This player is already invited.')

    sent_before = search_repository.count_invitations_for_player(
        team.id, user_id
    )
    if sent_before >= MAX_INVITATIONS_PER_PLAYER:
        return Err('This team cannot invite this player again.')

    # A new team does not reset what the captain already sent.
    invited, declined = tournament_log_service.get_captain_invitation_history(
        tournament.id, captain_id, user_id
    )
    if declined:
        return Err('This player has declined one of your invitations.')
    if invited >= MAX_INVITATIONS_PER_PLAYER:
        return Err('You cannot invite this player again.')

    open_count = search_repository.count_open_invitations_for_team(team.id)
    if open_count >= MAX_OPEN_INVITATIONS_PER_TEAM:
        return Err('The team has too many open invitations.')

    roster = tournament.max_team_roster
    if roster is not None and (
        len(tournament_repository.get_participants_for_team(team.id)) >= roster
    ):
        return Err('Team is full.')

    now = datetime.now(UTC)
    invitation = search_repository.create_invitation_flush(
        tournament.id, team.id, user_id, captain_id, now
    )
    _stage_invitation_log_entry('team-invitation-sent', invitation, captain_id)
    tournament_repository.commit_session()

    signals.team_invitation_sent.send(
        None,
        event=TeamInvitationSentEvent(
            occurred_at=now,
            initiator=None,
            tournament_id=tournament.id,
            team_id=team.id,
            invitation_id=invitation.id,
            user_id=user_id,
        ),
    )

    return Ok(invitation)


@_rollback_roster_on_failure
def withdraw(
    invitation_id: TeamInvitationID,
    captain_id: UserID,
    *,
    party_id: PartyID,
) -> Result[None, str]:
    """Take back an open invitation of the captain's team."""
    unlocked = _find_invitation_at_party(invitation_id, party_id)
    if unlocked is None:
        return Err(INVITATION_NOT_FOUND_ERROR)

    found = _find_captained_team(unlocked.team_id, captain_id)
    invitation = search_repository.find_invitation(invitation_id)
    if found is None or invitation is None:
        return Err(INVITATION_NOT_FOUND_ERROR)
    _, tournament = found
    if invitation.status != TeamInvitationStatus.OPEN:
        return Err(INVITATION_CLOSED_ERROR)
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())

    search_repository.close_invitation_flush(
        invitation.id,
        status=TeamInvitationStatus.WITHDRAWN,
        closed_at=datetime.now(UTC),
    )
    _stage_invitation_log_entry(
        'team-invitation-withdrawn', invitation, captain_id
    )
    tournament_repository.commit_session()

    return Ok(None)


@_rollback_roster_on_failure
def decline(
    invitation_id: TeamInvitationID, user_id: UserID, *, party_id: PartyID
) -> Result[None, str]:
    """Turn down an invitation; this team cannot invite the player again."""
    unlocked = _find_invitation_at_party(invitation_id, party_id)
    if unlocked is None or unlocked.user_id != user_id:
        return Err(INVITATION_NOT_FOUND_ERROR)

    tournament = tournament_repository.get_tournament_for_update(
        unlocked.tournament_id
    )
    invitation = search_repository.find_invitation(invitation_id)
    if invitation is None:
        return Err(INVITATION_NOT_FOUND_ERROR)
    if invitation.status != TeamInvitationStatus.OPEN:
        return Err(INVITATION_CLOSED_ERROR)
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())

    search_repository.close_invitation_flush(
        invitation.id,
        status=TeamInvitationStatus.DECLINED,
        closed_at=datetime.now(UTC),
    )
    _stage_invitation_log_entry('team-invitation-declined', invitation, user_id)
    tournament_repository.commit_session()

    return Ok(None)


@_rollback_roster_on_failure
def accept(
    invitation_id: TeamInvitationID, user_id: UserID, *, party_id: PartyID
) -> Result[TeamMemberJoinedEvent, str]:
    """Join the inviting team, without its join code.

    The join, the closed invitations and the removed post are one
    transaction.
    """
    unlocked = _find_invitation_at_party(invitation_id, party_id)
    if unlocked is None or unlocked.user_id != user_id:
        return Err(INVITATION_NOT_FOUND_ERROR)

    run_due_actions(unlocked.tournament_id)
    promote_queue_first(unlocked.tournament_id, user_id)

    # A team that is gone took its invitations with it.
    team = _find_locked_team(unlocked.team_id)
    if team is None:
        return Err(INVITATION_NOT_FOUND_ERROR)
    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )
    invitation = search_repository.find_invitation(invitation_id)
    if invitation is None:
        return Err(INVITATION_NOT_FOUND_ERROR)
    if invitation.status != TeamInvitationStatus.OPEN:
        return Err(INVITATION_CLOSED_ERROR)
    is_open = _check_open(tournament)
    if is_open.is_err():
        return Err(is_open.unwrap_err())
    if team.removed_at is not None:
        return Err('Unknown team.')

    participant = tournament_repository.find_participant_by_user(
        tournament.id, user_id
    )
    # A new registration checks the ticket itself.
    if participant is not None and not ticket_service.uses_any_ticket_for_party(
        user_id, tournament.party_id
    ):
        return Err('You must have a valid ticket for this party to join.')

    # Before the join, which closes the player's other open invitations.
    now = datetime.now(UTC)
    search_repository.close_invitation_flush(
        invitation.id, status=TeamInvitationStatus.ACCEPTED, closed_at=now
    )

    affected = _lock_roster_matches_flush(
        tournament.id,
        participant_ids=[] if participant is None else [participant.id],
        team_ids=[team.id],
    )
    joined = _join_team_flush(
        tournament,
        team,
        user_id,
        join_code=None,
        invited=True,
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

    _stage_invitation_log_entry('team-invitation-accepted', invitation, user_id)
    tournament_repository.commit_session()

    event = TeamMemberJoinedEvent(
        occurred_at=now,
        initiator=None,
        tournament_id=tournament.id,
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
                    tournament_id=tournament.id,
                    participant_id=join.participant.id,
                ),
            )
        signals.team_member_joined.send(None, event=event)
        signals.team_invitation_accepted.send(
            None,
            event=TeamInvitationAcceptedEvent(
                occurred_at=now,
                initiator=None,
                tournament_id=tournament.id,
                team_id=team.id,
                invitation_id=invitation.id,
                user_id=user_id,
            ),
        )
    promote_joined_team(tournament.id, team.id, user_id)

    return Ok(event)


# -------------------------------------------------------------------- #
# helpers


def _search_enabled(tournament: Tournament) -> bool:
    return bool(tournament.details.team_search) and (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )


def _check_open(tournament: Tournament) -> Result[None, str]:
    """Check what every writer needs, under the tournament lock."""
    if not _search_enabled(tournament):
        return Err('The team search is not available for this tournament.')
    if not is_registration_open(tournament):
        return Err('Registration is not open.')

    return Ok(None)


def _check_note(note: str) -> Result[str, str]:
    note = note.strip()
    if not 1 <= len(note) <= MAX_NOTE_LENGTH:
        return Err('The note must have 1 to 200 characters.')
    if len(note.splitlines()) != 1:
        return Err('The note must be a single line.')
    if has_unstorable_character(note):
        return Err('The note contains characters that cannot be stored.')

    return Ok(note)


def _find_captained_team(
    team_id: TournamentTeamID, captain_id: UserID
) -> tuple[TournamentTeam, Tournament] | None:
    """Lock the tournament and the team; `None` unless the user is its
    captain now.
    """
    team = _find_locked_team(team_id)
    if (
        team is None
        or team.removed_at is not None
        or not _is_acting_captain(team, captain_id)
    ):
        return None

    tournament = tournament_repository.get_tournament(
        team.tournament_id, fresh=True
    )

    return team, tournament


def _find_invitation_at_party(
    invitation_id: TeamInvitationID, party_id: PartyID
) -> TeamInvitation | None:
    invitation = search_repository.find_invitation(invitation_id)
    if invitation is None:
        return None
    tournament = tournament_repository.get_tournament(invitation.tournament_id)
    if tournament.party_id != party_id:
        return None

    return invitation


def _has_free_active_place(tournament: Tournament, member_count: int) -> bool:
    return (
        tournament.max_players_in_team is None
        or member_count < tournament.max_players_in_team
    )


def _answerable_invitations(
    tournaments: list[Tournament], user_id: UserID
) -> list[TeamInvitation]:
    """Return the open invitations, without those of removed teams and of
    tournaments in which the user has a team already.
    """
    invitations = search_repository.get_open_invitations_for_user(
        user_id, [t.id for t in tournaments]
    )
    if not invitations:
        return []

    teams = tournament_repository.get_teams_by_ids(
        {i.team_id for i in invitations}
    )
    live_team_ids = {team.id for team in teams if team.removed_at is None}
    with_team = set()
    for tournament_id in {i.tournament_id for i in invitations}:
        participant = tournament_repository.find_participant_by_user(
            tournament_id, user_id
        )
        if participant is not None and participant.team_id is not None:
            with_team.add(tournament_id)

    return [
        i
        for i in invitations
        if i.team_id in live_team_ids and i.tournament_id not in with_team
    ]


def _stage_log_entry(
    event_type: str,
    tournament_id: TournamentID,
    initiator_id: UserID,
    *,
    user_id: UserID | None = None,
    team_id: TournamentTeamID | None = None,
) -> None:
    """Stage an audit entry (no commit); the note is not logged."""
    data = {}
    if user_id is not None:
        data['user_id'] = str(user_id)
    if team_id is not None:
        data['team_id'] = str(team_id)
    tournament_log_service.create_log_entry(
        event_type, tournament_id, initiator_id, data=data, commit=False
    )


def _stage_invitation_log_entry(
    event_type: str, invitation: TeamInvitation, initiator_id: UserID
) -> None:
    _stage_log_entry(
        event_type,
        invitation.tournament_id,
        initiator_id,
        user_id=invitation.user_id,
        team_id=invitation.team_id,
    )
