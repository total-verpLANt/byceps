"""
byceps.services.lan_tournament.tournament_schedule_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

ORM access to the planned actions of tournaments.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import delete, select, text, update

from byceps.database import db
from byceps.util.uuid import generate_uuid7

from .dbmodels.scheduled_action import DbScheduledAction
from .models.scheduled_action import (
    ScheduledAction,
    ScheduledActionID,
    ScheduledActionKind,
)
from .models.tournament import TournamentID


@contextmanager
def tournament_run_lock(tournament_id: TournamentID) -> Iterator[None]:
    """Let one runner at a time work on the tournament's actions.

    An advisory lock on a connection of its own, so it outlives the
    commits of the actions. Take it before any row lock.
    """
    with db.engine.connect() as connection:
        connection.execute(
            text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
            {'key': f'lan_tournament_schedule:{tournament_id}'},
        )
        yield


def get_actions(tournament_id: TournamentID) -> list[ScheduledAction]:
    """Return all actions of the tournament in order of `due_at`."""
    return _select(DbScheduledAction.tournament_id == tournament_id)


def get_open_actions(tournament_id: TournamentID) -> list[ScheduledAction]:
    """Return the unfinished actions in order of `due_at`."""
    return _select(
        DbScheduledAction.tournament_id == tournament_id,
        DbScheduledAction.done_at.is_(None),
    )


def get_tournament_ids_with_open_actions(
    *, due_before: datetime | None = None
) -> list[TournamentID]:
    """Return the tournaments with unfinished actions."""
    stmt = (
        select(DbScheduledAction.tournament_id)
        .filter_by(done_at=None)
        .distinct()
    )
    if due_before is not None:
        stmt = stmt.where(DbScheduledAction.due_at < due_before)

    return list(db.session.scalars(stmt).all())


def find_action_for_update(
    action_id: ScheduledActionID,
) -> ScheduledAction | None:
    """Lock and re-read the action."""
    db_action = db.session.scalars(
        select(DbScheduledAction)
        .filter_by(id=action_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()

    return _to_action(db_action) if db_action is not None else None


def has_finished_action(
    tournament_id: TournamentID, kind: ScheduledActionKind, due_at: datetime
) -> bool:
    """Tell if this action ran already for this time."""
    return bool(
        _select(
            DbScheduledAction.tournament_id == tournament_id,
            DbScheduledAction.kind == kind.name,
            DbScheduledAction.due_at == due_at,
            DbScheduledAction.done_at.is_not(None),
        )
    )


def insert_action_flush(
    tournament_id: TournamentID, kind: ScheduledActionKind, due_at: datetime
) -> None:
    """Add an open action (flush only)."""
    db.session.add(
        DbScheduledAction(
            ScheduledActionID(generate_uuid7()),
            tournament_id,
            kind.name,
            due_at,
        )
    )
    db.session.flush()


def set_due_at_flush(action_id: ScheduledActionID, due_at: datetime) -> None:
    """Move an open action (flush only)."""
    db.session.execute(
        update(DbScheduledAction)
        .filter_by(id=action_id, done_at=None)
        .values(due_at=due_at)
    )


def delete_action_flush(action_id: ScheduledActionID) -> None:
    """Delete an open action (flush only)."""
    db.session.execute(
        delete(DbScheduledAction).filter_by(id=action_id, done_at=None)
    )


def close_action_flush(
    action_id: ScheduledActionID, *, done_at: datetime, outcome: str
) -> None:
    """Record how the action ended (flush only)."""
    db.session.execute(
        update(DbScheduledAction)
        .filter_by(id=action_id)
        .values(done_at=done_at, outcome=outcome)
    )


def _select(*criteria) -> list[ScheduledAction]:
    db_actions = db.session.scalars(
        select(DbScheduledAction)
        .where(*criteria)
        .execution_options(populate_existing=True)
    ).all()

    # The kind decides a tie: opening goes before closing.
    return sorted(
        map(_to_action, db_actions), key=lambda a: (a.due_at, a.kind.value)
    )


def _to_action(db_action: DbScheduledAction) -> ScheduledAction:
    return ScheduledAction(
        id=db_action.id,
        tournament_id=db_action.tournament_id,
        kind=ScheduledActionKind[db_action.kind],
        due_at=db_action.due_at,
        done_at=db_action.done_at,
        outcome=db_action.outcome,
    )
