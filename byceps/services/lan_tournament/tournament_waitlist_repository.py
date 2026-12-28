"""
byceps.services.lan_tournament.tournament_waitlist_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select, update
from sqlalchemy.sql.dml import Update

from byceps.database import db
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.waitlist_entry import DbTournamentWaitlistEntry
from .models.tournament import TournamentID
from .models.tournament_team import TournamentTeamID
from .models.waitlist_entry import (
    WaitlistCloseReason,
    WaitlistEntry,
    WaitlistEntryID,
)


_PROMOTION_ORDER = (
    DbTournamentWaitlistEntry.prioritized_at.is_(None),
    DbTournamentWaitlistEntry.prioritized_at.desc(),
    DbTournamentWaitlistEntry.created_at,
    DbTournamentWaitlistEntry.id,
)


def create_entry_flush(
    tournament_id: TournamentID,
    user_id: UserID,
    created_at: datetime,
    *,
    team_id: TournamentTeamID | None = None,
) -> WaitlistEntry:
    """Queue the user, or the team, for the tournament (flush only,
    caller commits).
    """
    db_entry = DbTournamentWaitlistEntry(
        WaitlistEntryID(generate_uuid7()),
        tournament_id,
        user_id,
        created_at,
        team_id=team_id,
    )
    db.session.add(db_entry)
    db.session.flush()
    return _db_entity_to_entry(db_entry)


def find_open_entry_by_user(
    tournament_id: TournamentID, user_id: UserID
) -> WaitlistEntry | None:
    """Return the user's own open entry, or `None` if there is none."""
    db_entry = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .filter_by(tournament_id=tournament_id, user_id=user_id)
        .where(
            DbTournamentWaitlistEntry.team_id.is_(None),
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_entry is None:
        return None
    return _db_entity_to_entry(db_entry)


def find_open_entry_by_team(
    team_id: TournamentTeamID,
) -> WaitlistEntry | None:
    """Return the team's open entry, or `None` if the team does not wait."""
    db_entry = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .filter_by(team_id=team_id)
        .where(DbTournamentWaitlistEntry.closed_at.is_(None))
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_entry is None:
        return None
    return _db_entity_to_entry(db_entry)


def get_waiting_team_ids(tournament_id: TournamentID) -> set[TournamentTeamID]:
    """Return the IDs of the tournament's waiting teams."""
    team_ids = db.session.scalars(
        select(DbTournamentWaitlistEntry.team_id)
        .filter_by(tournament_id=tournament_id)
        .where(
            DbTournamentWaitlistEntry.team_id.is_not(None),
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
    ).all()
    return {team_id for team_id in team_ids if team_id is not None}


def get_team_promotion_times(
    tournament_id: TournamentID,
) -> dict[TournamentTeamID, datetime]:
    """Return when each promoted team of the tournament moved up."""
    rows = db.session.execute(
        select(
            DbTournamentWaitlistEntry.team_id,
            func.max(DbTournamentWaitlistEntry.closed_at),
        )
        .filter_by(
            tournament_id=tournament_id,
            close_reason=WaitlistCloseReason.PROMOTED.value,
        )
        .where(DbTournamentWaitlistEntry.team_id.is_not(None))
        .group_by(DbTournamentWaitlistEntry.team_id)
    ).tuples()
    return {
        team_id: closed_at
        for team_id, closed_at in rows
        if team_id is not None and closed_at is not None
    }


def find_open_entry(
    tournament_id: TournamentID, entry_id: WaitlistEntryID
) -> WaitlistEntry | None:
    """Return the open entry, or `None` if it is closed, unknown or
    belongs to another tournament.
    """
    db_entry = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .filter_by(tournament_id=tournament_id, id=entry_id)
        .where(DbTournamentWaitlistEntry.closed_at.is_(None))
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_entry is None:
        return None
    return _db_entity_to_entry(db_entry)


def find_latest_closed_entry_by_user(
    tournament_id: TournamentID, user_id: UserID
) -> WaitlistEntry | None:
    """Return the user's own most recently closed entry, or `None`."""
    db_entry = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .filter_by(tournament_id=tournament_id, user_id=user_id)
        .where(
            DbTournamentWaitlistEntry.team_id.is_(None),
            DbTournamentWaitlistEntry.closed_at.is_not(None),
        )
        .order_by(
            DbTournamentWaitlistEntry.closed_at.desc(),
            DbTournamentWaitlistEntry.id.desc(),
        )
        .limit(1)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_entry is None:
        return None
    return _db_entity_to_entry(db_entry)


def get_open_entries(
    tournament_id: TournamentID, *, for_update: bool = False
) -> list[WaitlistEntry]:
    """Return the open entries in promotion order: the most recently
    prioritized first, then first come, first served.

    With `for_update`, lock the rows; the caller must hold the
    tournament lock.
    """
    stmt = (
        select(DbTournamentWaitlistEntry)
        .filter_by(tournament_id=tournament_id)
        .where(DbTournamentWaitlistEntry.closed_at.is_(None))
        .order_by(*_PROMOTION_ORDER)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    db_entries = db.session.scalars(stmt).all()
    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def get_open_entries_for_tournaments(
    tournament_ids: Collection[TournamentID],
) -> dict[TournamentID, list[WaitlistEntry]]:
    """Return the open entries of each tournament in promotion order."""
    queues: dict[TournamentID, list[WaitlistEntry]] = {
        tournament_id: [] for tournament_id in tournament_ids
    }
    if not queues:
        return queues
    db_entries = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .where(
            DbTournamentWaitlistEntry.tournament_id.in_(queues),
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .order_by(*_PROMOTION_ORDER)
        .execution_options(populate_existing=True)
    ).all()
    for db_entry in db_entries:
        queues[db_entry.tournament_id].append(_db_entity_to_entry(db_entry))
    return queues


def get_open_entries_for_user(
    user_id: UserID, tournament_ids: Collection[TournamentID]
) -> list[WaitlistEntry]:
    """Return the user's own open entries in those tournaments."""
    if not tournament_ids:
        return []
    db_entries = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .filter_by(user_id=user_id)
        .where(
            DbTournamentWaitlistEntry.tournament_id.in_(tournament_ids),
            DbTournamentWaitlistEntry.team_id.is_(None),
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .order_by(
            DbTournamentWaitlistEntry.created_at,
            DbTournamentWaitlistEntry.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def get_open_team_entries_for_user(
    user_id: UserID, tournament_ids: Collection[TournamentID]
) -> list[WaitlistEntry]:
    """Return the open entries of the teams the user is a member of."""
    if not tournament_ids:
        return []
    db_entries = db.session.scalars(
        select(DbTournamentWaitlistEntry)
        .join(
            DbTournamentParticipant,
            DbTournamentParticipant.team_id
            == DbTournamentWaitlistEntry.team_id,
        )
        .where(
            DbTournamentParticipant.user_id == user_id,
            DbTournamentParticipant.removed_at.is_(None),
            DbTournamentWaitlistEntry.tournament_id.in_(tournament_ids),
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .order_by(
            DbTournamentWaitlistEntry.created_at,
            DbTournamentWaitlistEntry.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_entry(db_entry) for db_entry in db_entries]


def prioritize_entry_flush(
    entry_id: WaitlistEntryID, *, at: datetime, by: UserID
) -> bool:
    """Move the open entry to the head of the queue (flush only).

    Return whether an open entry was updated.
    """
    num_updated = _execute_update_flush(
        update(DbTournamentWaitlistEntry)
        .where(
            DbTournamentWaitlistEntry.id == entry_id,
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .values(prioritized_at=at, prioritized_by=by)
    )
    return num_updated == 1


def count_open_entries(tournament_id: TournamentID) -> int:
    """Return the number of open entries of the tournament."""
    return (
        db.session.scalar(
            select(func.count(DbTournamentWaitlistEntry.id))
            .filter_by(tournament_id=tournament_id)
            .where(DbTournamentWaitlistEntry.closed_at.is_(None))
        )
        or 0
    )


def count_open_entries_for_tournaments(
    tournament_ids: Collection[TournamentID],
) -> dict[TournamentID, int]:
    """Return the open entry count per tournament in a single query;
    tournaments without open entries are omitted.
    """
    if not tournament_ids:
        return {}
    rows = (
        db.session.execute(
            select(
                DbTournamentWaitlistEntry.tournament_id,
                func.count(DbTournamentWaitlistEntry.id),
            )
            .where(
                DbTournamentWaitlistEntry.tournament_id.in_(tournament_ids),
                DbTournamentWaitlistEntry.closed_at.is_(None),
            )
            .group_by(DbTournamentWaitlistEntry.tournament_id)
        )
        .tuples()
        .all()
    )
    return dict(rows)


def close_entry_flush(
    entry_id: WaitlistEntryID,
    *,
    reason: WaitlistCloseReason,
    closed_at: datetime,
    closed_by: UserID | None,
) -> bool:
    """Close the open entry (flush only).

    Return whether an open entry was closed.
    """
    num_updated = _execute_update_flush(
        update(DbTournamentWaitlistEntry)
        .where(
            DbTournamentWaitlistEntry.id == entry_id,
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .values(
            closed_at=closed_at,
            close_reason=reason.value,
            closed_by=closed_by,
        )
    )
    return num_updated == 1


def close_open_entries_for_tournament_flush(
    tournament_id: TournamentID,
    *,
    reason: WaitlistCloseReason,
    closed_at: datetime,
    closed_by: UserID | None,
) -> int:
    """Close all open entries of the tournament (flush only).

    Return the number of closed entries.
    """
    return _execute_update_flush(
        update(DbTournamentWaitlistEntry)
        .where(
            DbTournamentWaitlistEntry.tournament_id == tournament_id,
            DbTournamentWaitlistEntry.closed_at.is_(None),
        )
        .values(
            closed_at=closed_at,
            close_reason=reason.value,
            closed_by=closed_by,
        )
    )


def set_entry_skip_flush(
    entry_id: WaitlistEntryID, *, reason: str, at: datetime
) -> None:
    """Record the last skip of the entry (flush only)."""
    db.session.execute(
        update(DbTournamentWaitlistEntry)
        .where(DbTournamentWaitlistEntry.id == entry_id)
        .values(last_skip_reason=reason, last_skipped_at=at)
    )
    db.session.flush()


def delete_entries_for_tournament_flush(tournament_id: TournamentID) -> None:
    """Delete all entries of the tournament (flush only)."""
    db.session.execute(
        delete(DbTournamentWaitlistEntry).filter_by(tournament_id=tournament_id)
    )
    db.session.flush()


def _execute_update_flush(stmt: Update) -> int:
    """Execute the update, flush and return the number of matched rows."""
    result = cast(CursorResult[Any], db.session.execute(stmt))
    db.session.flush()
    return result.rowcount


def _db_entity_to_entry(db_entry: DbTournamentWaitlistEntry) -> WaitlistEntry:
    return WaitlistEntry(
        id=db_entry.id,
        tournament_id=db_entry.tournament_id,
        user_id=db_entry.user_id,
        created_at=db_entry.created_at,
        closed_at=db_entry.closed_at,
        close_reason=(
            WaitlistCloseReason(db_entry.close_reason)
            if db_entry.close_reason is not None
            else None
        ),
        closed_by=db_entry.closed_by,
        last_skip_reason=db_entry.last_skip_reason,
        last_skipped_at=db_entry.last_skipped_at,
        prioritized_at=db_entry.prioritized_at,
        prioritized_by=db_entry.prioritized_by,
        team_id=db_entry.team_id,
    )
