"""
byceps.services.lan_tournament.tournament_substitute_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Update

from byceps.database import db
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from .db_error_helpers import extract_constraint_name
from .dbmodels.participant import DbTournamentParticipant
from .dbmodels.substitution import DbTournamentSubstitution
from .models.substitution import (
    Substitution,
    SubstitutionID,
    SubstitutionSource,
    SubstitutionStatus,
)
from .models.tournament import TournamentID
from .models.tournament_participant import TournamentParticipantID
from .models.tournament_team import TournamentTeamID


_OPEN_SLOT_CONSTRAINT = 'uq_lan_tournament_substitutions_open_slot'

_OPEN_REQUEST_STATUSES = (
    SubstitutionStatus.REQUESTED.value,
    SubstitutionStatus.ACCEPTED.value,
)

# The columns a status transition may write besides the status itself.
_TRANSITION_FIELDS = frozenset(
    {
        'candidate_previous_team_id',
        'substitute_participant_id',
        'note',
        'candidate_responded_at',
        'decline_reason',
        'reviewed_by',
        'reviewed_at',
        'review_reason',
        'returned_by',
        'returned_at',
        'return_reason',
    }
)


def create_substitution_flush(
    *,
    tournament_id: TournamentID,
    team_id: TournamentTeamID,
    outgoing_participant_id: TournamentParticipantID,
    outgoing_user_id: UserID,
    outgoing_was_captain: bool,
    candidate_user_id: UserID,
    candidate_previous_team_id: TournamentTeamID | None = None,
    source: SubstitutionSource,
    note: str | None = None,
    requested_by: UserID,
    requested_at: datetime,
) -> Substitution | None:
    """Create a `REQUESTED` substitution (flush only, caller commits).

    Return `None` if the outgoing participant already has an open
    substitution; the session stays usable.
    """
    db_substitution = DbTournamentSubstitution(
        SubstitutionID(generate_uuid7()),
        tournament_id,
        team_id,
        outgoing_participant_id,
        outgoing_user_id,
        outgoing_was_captain,
        candidate_user_id,
        candidate_previous_team_id,
        SubstitutionStatus.REQUESTED.value,
        source.value,
        note,
        requested_by,
        requested_at,
    )
    try:
        with db.session.begin_nested():
            db.session.add(db_substitution)
            db.session.flush()
    except IntegrityError as e:
        if extract_constraint_name(e) == _OPEN_SLOT_CONSTRAINT:
            return None
        raise
    return _db_entity_to_substitution(db_substitution)


def find_substitution(
    tournament_id: TournamentID,
    substitution_id: SubstitutionID,
    *,
    for_update: bool = False,
) -> Substitution | None:
    """Return the substitution, or `None` if it is unknown or belongs to
    another tournament.

    With `for_update`, lock the row; the caller must hold the
    tournament lock.
    """
    stmt = (
        select(DbTournamentSubstitution)
        .filter_by(tournament_id=tournament_id, id=substitution_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    db_substitution = db.session.scalars(stmt).one_or_none()
    if db_substitution is None:
        return None
    return _db_entity_to_substitution(db_substitution)


def transition_status_flush(
    substitution_id: SubstitutionID,
    *,
    expected: SubstitutionStatus,
    new: SubstitutionStatus,
    **fields: Any,
) -> bool:
    """Move the substitution from `expected` to `new` (flush only).

    Return whether the substitution had the expected status.
    """
    unknown = set(fields) - _TRANSITION_FIELDS
    if unknown:
        raise ValueError(f'Unknown substitution fields: {sorted(unknown)}')

    num_updated = _execute_update_flush(
        update(DbTournamentSubstitution)
        .where(
            DbTournamentSubstitution.id == substitution_id,
            DbTournamentSubstitution.status == expected.value,
        )
        .values(status=new.value, **fields)
    )
    return num_updated == 1


def get_substitutions_for_team(
    team_id: TournamentTeamID, *, for_update: bool = False
) -> list[Substitution]:
    """Return all substitutions of the team, oldest first.

    With `for_update`, lock the rows; the caller must hold the
    tournament lock.
    """
    stmt = (
        select(DbTournamentSubstitution)
        .filter_by(team_id=team_id)
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    db_substitutions = db.session.scalars(stmt).all()
    return [_db_entity_to_substitution(s) for s in db_substitutions]


def get_substitutions_for_tournament(
    tournament_id: TournamentID, *, for_update: bool = False
) -> list[Substitution]:
    """Return all substitutions of the tournament, oldest first.

    With `for_update`, lock the rows; the caller must hold the
    tournament lock.
    """
    stmt = (
        select(DbTournamentSubstitution)
        .filter_by(tournament_id=tournament_id)
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    db_substitutions = db.session.scalars(stmt).all()
    return [_db_entity_to_substitution(s) for s in db_substitutions]


def get_active_substitutions_for_tournament(
    tournament_id: TournamentID,
) -> list[Substitution]:
    """Return the `ACTIVE` substitutions, oldest first."""
    db_substitutions = db.session.scalars(
        select(DbTournamentSubstitution)
        .filter_by(tournament_id=tournament_id)
        .where(
            DbTournamentSubstitution.status == SubstitutionStatus.ACTIVE.value
        )
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_substitution(s) for s in db_substitutions]


def get_open_requests_for_tournament(
    tournament_id: TournamentID,
) -> list[Substitution]:
    """Return the `REQUESTED` and `ACCEPTED` substitutions, oldest first."""
    db_substitutions = db.session.scalars(
        select(DbTournamentSubstitution)
        .filter_by(tournament_id=tournament_id)
        .where(DbTournamentSubstitution.status.in_(_OPEN_REQUEST_STATUSES))
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_substitution(s) for s in db_substitutions]


def get_open_offers_for_candidate(
    tournament_id: TournamentID, user_id: UserID
) -> list[Substitution]:
    """Return the `REQUESTED` substitutions awaiting the user's answer."""
    db_substitutions = db.session.scalars(
        select(DbTournamentSubstitution)
        .filter_by(tournament_id=tournament_id, candidate_user_id=user_id)
        .where(
            DbTournamentSubstitution.status
            == SubstitutionStatus.REQUESTED.value
        )
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [_db_entity_to_substitution(s) for s in db_substitutions]


def get_open_offers_for_candidate_in_tournaments(
    tournament_ids: Collection[TournamentID], user_id: UserID
) -> list[tuple[Substitution, bool]]:
    """Return the user's `REQUESTED` substitutions in those tournaments,
    oldest first, each with whether the user has a participant row there
    (removed ones included).
    """
    if not tournament_ids:
        return []
    has_row = exists().where(
        DbTournamentParticipant.tournament_id
        == DbTournamentSubstitution.tournament_id,
        DbTournamentParticipant.user_id == user_id,
    )
    rows = db.session.execute(
        select(DbTournamentSubstitution, has_row)
        .where(
            DbTournamentSubstitution.tournament_id.in_(tournament_ids),
            DbTournamentSubstitution.candidate_user_id == user_id,
            DbTournamentSubstitution.status
            == SubstitutionStatus.REQUESTED.value,
        )
        .order_by(
            DbTournamentSubstitution.requested_at,
            DbTournamentSubstitution.id,
        )
        .execution_options(populate_existing=True)
    ).all()
    return [
        (_db_entity_to_substitution(substitution), registered)
        for substitution, registered in rows
    ]


def get_active_outgoing_participant_ids(
    tournament_ids: Collection[TournamentID],
) -> set[TournamentParticipantID]:
    """Return the outgoing participants of the `ACTIVE` substitutions."""
    if not tournament_ids:
        return set()
    return set(
        db.session.scalars(
            select(DbTournamentSubstitution.outgoing_participant_id).where(
                DbTournamentSubstitution.tournament_id.in_(tournament_ids),
                DbTournamentSubstitution.status
                == SubstitutionStatus.ACTIVE.value,
            )
        ).all()
    )


def get_active_substitute_participant_ids(
    tournament_id: TournamentID,
) -> set[TournamentParticipantID]:
    """Return the substitute participants of the `ACTIVE` substitutions."""
    substitute_participant_ids = db.session.scalars(
        select(DbTournamentSubstitution.substitute_participant_id).where(
            DbTournamentSubstitution.tournament_id == tournament_id,
            DbTournamentSubstitution.status == SubstitutionStatus.ACTIVE.value,
            DbTournamentSubstitution.substitute_participant_id.is_not(None),
        )
    ).all()
    return {pid for pid in substitute_participant_ids if pid is not None}


def delete_substitutions_for_tournament_flush(
    tournament_id: TournamentID,
) -> None:
    """Delete all substitutions of the tournament (flush only)."""
    db.session.execute(
        delete(DbTournamentSubstitution).filter_by(tournament_id=tournament_id)
    )
    db.session.flush()


def _execute_update_flush(stmt: Update) -> int:
    """Execute the update, flush and return the number of matched rows."""
    result = cast(CursorResult[Any], db.session.execute(stmt))
    db.session.flush()
    return result.rowcount


def _db_entity_to_substitution(
    db_substitution: DbTournamentSubstitution,
) -> Substitution:
    return Substitution(
        id=db_substitution.id,
        tournament_id=db_substitution.tournament_id,
        team_id=db_substitution.team_id,
        outgoing_participant_id=db_substitution.outgoing_participant_id,
        outgoing_user_id=db_substitution.outgoing_user_id,
        outgoing_was_captain=db_substitution.outgoing_was_captain,
        candidate_user_id=db_substitution.candidate_user_id,
        candidate_previous_team_id=db_substitution.candidate_previous_team_id,
        substitute_participant_id=db_substitution.substitute_participant_id,
        status=SubstitutionStatus(db_substitution.status),
        source=SubstitutionSource(db_substitution.source),
        note=db_substitution.note,
        requested_by=db_substitution.requested_by,
        requested_at=db_substitution.requested_at,
        candidate_responded_at=db_substitution.candidate_responded_at,
        decline_reason=db_substitution.decline_reason,
        reviewed_by=db_substitution.reviewed_by,
        reviewed_at=db_substitution.reviewed_at,
        review_reason=db_substitution.review_reason,
        returned_by=db_substitution.returned_by,
        returned_at=db_substitution.returned_at,
        return_reason=db_substitution.return_reason,
    )
