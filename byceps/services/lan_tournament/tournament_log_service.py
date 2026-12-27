"""
byceps.services.lan_tournament.tournament_log_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import exists, or_, select

from byceps.database import db, paginate, Pagination
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament import tournament_repository
from byceps.services.lan_tournament.models.tournament import TournamentID
from byceps.services.lan_tournament.models.tournament_log_entry import (
    TournamentLogEntry,
    TournamentLogEntryID,
)
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7


def create_log_entry(
    event_type: str,
    tournament_id: TournamentID | None,
    initiator_id: UserID | None,
    *,
    data: dict[str, Any] | None = None,
    commit: bool = True,
) -> None:
    """Create and persist a log entry.

    With `commit=False`, only flush; the caller commits.
    """
    entry = TournamentLogEntry(
        id=TournamentLogEntryID(generate_uuid7()),
        occurred_at=datetime.now(UTC),
        event_type=event_type,
        tournament_id=tournament_id,
        initiator_id=initiator_id,
        data=data if data is not None else {},
    )

    persist_log_entry(entry, commit=commit)


def persist_log_entry(
    entry: TournamentLogEntry, *, commit: bool = True
) -> None:
    """Store a log entry."""
    db_entry = _to_db_entry(entry)

    db.session.add(db_entry)

    if commit:
        db.session.commit()
    else:
        db.session.flush()


def get_entries_for_tournament(
    tournament_id: TournamentID,
) -> list[TournamentLogEntry]:
    """Return the log entries for that tournament, oldest first."""
    db_entries = db.session.scalars(
        select(DbTournamentLogEntry)
        .filter_by(tournament_id=tournament_id)
        .order_by(DbTournamentLogEntry.occurred_at)
    ).all()

    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def get_recent_entries_for_tournament(
    tournament_id: TournamentID,
    prefixes: Sequence[str],
    *,
    limit: int,
    registration_statuses: Sequence[str] = (),
) -> list[TournamentLogEntry]:
    """Return the bounded matching audit entries, newest first."""
    return tournament_repository.get_log_entries_with_prefixes(
        tournament_id,
        prefixes,
        limit,
        registration_statuses=registration_statuses,
    )


def get_page_for_tournament(
    tournament_id: TournamentID,
    *,
    prefixes: Sequence[str],
    page: int,
    per_page: int,
) -> Pagination:
    """Return one page of the log entries, newest first.

    With empty `prefixes`, entries of every type are included.
    """
    stmt = (
        select(DbTournamentLogEntry)
        .filter_by(tournament_id=tournament_id)
        .order_by(
            DbTournamentLogEntry.occurred_at.desc(),
            DbTournamentLogEntry.id.desc(),
        )
    )
    if prefixes:
        stmt = stmt.where(
            or_(
                *(
                    DbTournamentLogEntry.event_type.startswith(
                        prefix, autoescape=True
                    )
                    for prefix in prefixes
                )
            )
        )

    return paginate(stmt, page, per_page, item_mapper=_db_entity_to_entry)


def get_captain_invitation_history(
    tournament_id: TournamentID, captain_id: UserID, user_id: UserID
) -> tuple[int, bool]:
    """Return how often the captain invited the player, and whether the
    player declined one of those teams.

    The audit entries outlive the team and its invitations.
    """
    invited_user_id = DbTournamentLogEntry.data['user_id'].astext
    team_id = DbTournamentLogEntry.data['team_id'].astext
    invited_team_ids = db.session.scalars(
        select(team_id).where(
            DbTournamentLogEntry.tournament_id == tournament_id,
            DbTournamentLogEntry.event_type == 'team-invitation-sent',
            DbTournamentLogEntry.initiator_id == captain_id,
            invited_user_id == str(user_id),
        )
    ).all()
    if not invited_team_ids:
        return 0, False

    declined = db.session.scalar(
        select(
            exists().where(
                DbTournamentLogEntry.tournament_id == tournament_id,
                DbTournamentLogEntry.event_type == 'team-invitation-declined',
                invited_user_id == str(user_id),
                team_id.in_(invited_team_ids),
            )
        )
    )
    return len(invited_team_ids), bool(declined)


def purge_entries_older_than(occurred_before: datetime) -> Result[int, str]:
    """Delete log entries older than the cutoff; return their number.

    Commit, unlike other services; call this only from the CLI.
    """
    try:
        num_deleted = tournament_repository.delete_log_entries_older_than(
            occurred_before
        )
    except Exception as exc:
        # Do not hand a failed session back to the caller.
        tournament_repository.rollback_session()
        return Err(f'failed to purge log entries: {exc}')
    return Ok(num_deleted)


def _to_db_entry(entry: TournamentLogEntry) -> DbTournamentLogEntry:
    return DbTournamentLogEntry(
        entry.id,
        entry.occurred_at,
        entry.event_type,
        entry.tournament_id,
        entry.initiator_id,
        entry.data,
    )


def _db_entity_to_entry(
    db_entry: DbTournamentLogEntry,
) -> TournamentLogEntry:
    return TournamentLogEntry(
        id=db_entry.id,
        occurred_at=db_entry.occurred_at,
        event_type=db_entry.event_type,
        tournament_id=db_entry.tournament_id,
        initiator_id=db_entry.initiator_id,
        data=db_entry.data.copy(),
    )
