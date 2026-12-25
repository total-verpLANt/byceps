"""
byceps.services.lan_tournament.tournament_team_search_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.sql.dml import Delete, Update

from byceps.database import db
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from .dbmodels.team_search import DbTeamInvitation, DbTeamSearchPost
from .models.team_search import (
    TeamInvitation,
    TeamInvitationID,
    TeamInvitationStatus,
    TeamSearchPost,
    TeamSearchPostID,
)
from .models.tournament import TournamentID
from .models.tournament_team import TournamentTeamID


# -------------------------------------------------------------------- #
# posts


def create_post_flush(
    tournament_id: TournamentID,
    note: str,
    created_at: datetime,
    *,
    user_id: UserID | None = None,
    team_id: TournamentTeamID | None = None,
) -> TeamSearchPost:
    """List the player, or the team, in the team search (flush only,
    caller commits). Exactly one of the two must be given.
    """
    db_post = DbTeamSearchPost(
        TeamSearchPostID(generate_uuid7()),
        tournament_id,
        note,
        created_at,
        user_id=user_id,
        team_id=team_id,
    )
    db.session.add(db_post)
    db.session.flush()
    return _db_entity_to_post(db_post)


def find_player_post(
    tournament_id: TournamentID, user_id: UserID
) -> TeamSearchPost | None:
    """Return the player's post, or `None` if the player is not listed."""
    db_post = db.session.scalars(
        select(DbTeamSearchPost)
        .filter_by(tournament_id=tournament_id, user_id=user_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_post is None:
        return None
    return _db_entity_to_post(db_post)


def find_team_post(team_id: TournamentTeamID) -> TeamSearchPost | None:
    """Return the team's post, or `None` if the team is not listed."""
    db_post = db.session.scalars(
        select(DbTeamSearchPost)
        .filter_by(team_id=team_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_post is None:
        return None
    return _db_entity_to_post(db_post)


def get_posts(tournament_id: TournamentID) -> list[TeamSearchPost]:
    """Return the posts of the tournament, oldest first."""
    db_posts = db.session.scalars(
        select(DbTeamSearchPost)
        .filter_by(tournament_id=tournament_id)
        .order_by(DbTeamSearchPost.created_at, DbTeamSearchPost.id)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_post(db_post) for db_post in db_posts]


def delete_player_post_flush(
    tournament_id: TournamentID, user_id: UserID
) -> bool:
    """Remove the player's post (flush only).

    Return whether there was one.
    """
    num_deleted = _execute_flush(
        delete(DbTeamSearchPost).filter_by(
            tournament_id=tournament_id, user_id=user_id
        )
    )
    return num_deleted == 1


def delete_team_post_flush(team_id: TournamentTeamID) -> bool:
    """Remove the team's post (flush only).

    Return whether there was one.
    """
    num_deleted = _execute_flush(
        delete(DbTeamSearchPost).filter_by(team_id=team_id)
    )
    return num_deleted == 1


# -------------------------------------------------------------------- #
# invitations


def create_invitation_flush(
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    user_id: UserID,
    invited_by: UserID,
    created_at: datetime,
) -> TeamInvitation:
    """Create an open invitation (flush only, caller commits)."""
    db_invitation = DbTeamInvitation(
        TeamInvitationID(generate_uuid7()),
        tournament_id,
        team_id,
        user_id,
        invited_by,
        TeamInvitationStatus.OPEN.value,
        created_at,
    )
    db.session.add(db_invitation)
    db.session.flush()
    return _db_entity_to_invitation(db_invitation)


def find_invitation(
    invitation_id: TeamInvitationID,
) -> TeamInvitation | None:
    """Return the invitation, whatever its status, or `None`.

    The caller must check who may see or answer it.
    """
    db_invitation = db.session.scalars(
        select(DbTeamInvitation)
        .filter_by(id=invitation_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_invitation is None:
        return None
    return _db_entity_to_invitation(db_invitation)


def find_open_or_declined_invitation(
    team_id: TournamentTeamID, user_id: UserID
) -> TeamInvitation | None:
    """Return the invitation that forbids another one, or `None`."""
    db_invitation = db.session.scalars(
        select(DbTeamInvitation)
        .filter_by(team_id=team_id, user_id=user_id)
        .where(
            DbTeamInvitation.status.in_(
                [
                    TeamInvitationStatus.OPEN.value,
                    TeamInvitationStatus.DECLINED.value,
                ]
            )
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_invitation is None:
        return None
    return _db_entity_to_invitation(db_invitation)


def count_invitations_for_player(
    team_id: TournamentTeamID, user_id: UserID
) -> int:
    """Return how often the team invited the player, whatever became of it."""
    return (
        db.session.scalar(
            select(func.count(DbTeamInvitation.id)).filter_by(
                team_id=team_id, user_id=user_id
            )
        )
        or 0
    )


def get_users_invited_at_least(
    team_id: TournamentTeamID, times: int
) -> set[UserID]:
    """Return the users the team invited that often or more."""
    return set(
        db.session.scalars(
            select(DbTeamInvitation.user_id)
            .filter_by(team_id=team_id)
            .group_by(DbTeamInvitation.user_id)
            .having(func.count(DbTeamInvitation.id) >= times)
        ).all()
    )


def get_open_or_declined_invitations_for_team(
    team_id: TournamentTeamID,
) -> list[TeamInvitation]:
    """Return the team's invitations that forbid another one."""
    db_invitations = db.session.scalars(
        select(DbTeamInvitation)
        .filter_by(team_id=team_id)
        .where(
            DbTeamInvitation.status.in_(
                [
                    TeamInvitationStatus.OPEN.value,
                    TeamInvitationStatus.DECLINED.value,
                ]
            )
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_invitation(i) for i in db_invitations]


def count_open_invitations_for_team(team_id: TournamentTeamID) -> int:
    """Return the number of the team's open invitations."""
    return (
        db.session.scalar(
            select(func.count(DbTeamInvitation.id)).filter_by(
                team_id=team_id, status=TeamInvitationStatus.OPEN.value
            )
        )
        or 0
    )


def get_open_invitations_for_team(
    team_id: TournamentTeamID,
) -> list[TeamInvitation]:
    """Return the team's open invitations, oldest first."""
    db_invitations = db.session.scalars(
        select(DbTeamInvitation)
        .filter_by(team_id=team_id, status=TeamInvitationStatus.OPEN.value)
        .order_by(DbTeamInvitation.created_at, DbTeamInvitation.id)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_invitation(i) for i in db_invitations]


def get_open_invitations_for_user(
    user_id: UserID, tournament_ids: Collection[TournamentID]
) -> list[TeamInvitation]:
    """Return the user's open invitations in those tournaments, oldest
    first.
    """
    if not tournament_ids:
        return []
    db_invitations = db.session.scalars(
        select(DbTeamInvitation)
        .filter_by(user_id=user_id, status=TeamInvitationStatus.OPEN.value)
        .where(DbTeamInvitation.tournament_id.in_(tournament_ids))
        .order_by(DbTeamInvitation.created_at, DbTeamInvitation.id)
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_invitation(i) for i in db_invitations]


def close_invitation_flush(
    invitation_id: TeamInvitationID,
    *,
    status: TeamInvitationStatus,
    closed_at: datetime,
) -> bool:
    """Close the open invitation (flush only).

    Return whether an open invitation was closed.
    """
    num_updated = _execute_flush(
        update(DbTeamInvitation)
        .where(
            DbTeamInvitation.id == invitation_id,
            DbTeamInvitation.status == TeamInvitationStatus.OPEN.value,
        )
        .values(status=status.value, closed_at=closed_at)
    )
    return num_updated == 1


def close_open_invitations_for_user_flush(
    tournament_id: TournamentID,
    user_id: UserID,
    *,
    status: TeamInvitationStatus,
    closed_at: datetime,
) -> int:
    """Close the user's open invitations in the tournament (flush only).

    Return the number of closed invitations.
    """
    return _execute_flush(
        update(DbTeamInvitation)
        .where(
            DbTeamInvitation.tournament_id == tournament_id,
            DbTeamInvitation.user_id == user_id,
            DbTeamInvitation.status == TeamInvitationStatus.OPEN.value,
        )
        .values(status=status.value, closed_at=closed_at)
    )


# -------------------------------------------------------------------- #
# helpers


def _execute_flush(stmt: Delete | Update) -> int:
    """Execute the statement, flush and return the number of matched rows."""
    result = cast(CursorResult[Any], db.session.execute(stmt))
    db.session.flush()
    return result.rowcount


def _db_entity_to_post(db_post: DbTeamSearchPost) -> TeamSearchPost:
    return TeamSearchPost(
        id=db_post.id,
        tournament_id=db_post.tournament_id,
        user_id=db_post.user_id,
        team_id=db_post.team_id,
        note=db_post.note,
        created_at=db_post.created_at,
    )


def _db_entity_to_invitation(
    db_invitation: DbTeamInvitation,
) -> TeamInvitation:
    return TeamInvitation(
        id=db_invitation.id,
        tournament_id=db_invitation.tournament_id,
        team_id=db_invitation.team_id,
        user_id=db_invitation.user_id,
        invited_by=db_invitation.invited_by,
        status=TeamInvitationStatus(db_invitation.status),
        created_at=db_invitation.created_at,
        closed_at=db_invitation.closed_at,
    )
