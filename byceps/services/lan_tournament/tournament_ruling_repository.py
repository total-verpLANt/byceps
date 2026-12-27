"""
byceps.services.lan_tournament.tournament_ruling_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import ColumnElement, func, or_, Select, select

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.uuid import generate_uuid7

from . import tournament_repository
from .dbmodels.match_ruling import DbMatchRuling, DbTournamentDisqualification
from .dbmodels.tournament import DbTournament
from .models.match_ruling import (
    DisputeResolution,
    MatchRuling,
    MatchRulingID,
    NewRuling,
    PublicMatchRulings,
    PublicRuling,
    RulingKind,
    RulingReason,
    TournamentDisqualification,
    TournamentDisqualificationID,
)
from .models.tournament import TournamentID
from .models.tournament_match import TournamentMatchID


# No function here commits; the caller owns the transaction. Reads either
# select columns or repopulate, so a read after a lock sees fresh data.

_IS_OPEN_DISPUTE = (
    DbMatchRuling.kind == RulingKind.DISPUTE.value,
    DbMatchRuling.closed_at.is_(None),
)
_IS_ACTIVE_DECISION = (
    DbMatchRuling.kind != RulingKind.DISPUTE.value,
    DbMatchRuling.closed_at.is_(None),
)

# The internal note is not selected, so it cannot reach a public reader.
_PUBLIC_COLUMNS = (
    DbMatchRuling.match_id,
    DbMatchRuling.kind,
    DbMatchRuling.subject_name,
    DbMatchRuling.created_at,
    DbMatchRuling.created_by,
    DbMatchRuling.reason_code,
    DbMatchRuling.public_text,
    DbMatchRuling.subject_participant_id,
    DbMatchRuling.subject_team_id,
    DbMatchRuling.closed_at,
    DbMatchRuling.resolution,
    DbMatchRuling.resolution_text,
)


# -------------------------------------------------------------------- #
# rulings


def create_ruling_flush(
    new_ruling: NewRuling, *, created_at: datetime | None = None
) -> MatchRuling:
    """Store an open ruling; `created_at` is naive UTC."""
    reason = new_ruling.reason_code
    db_ruling = DbMatchRuling(
        generate_uuid7(),
        new_ruling.tournament_id,
        new_ruling.match_id,
        new_ruling.kind.value,
        new_ruling.subject_name,
        created_at or tournament_repository.get_operation_time(),
        new_ruling.created_by,
        reason_code=reason.value if reason else None,
        public_text=new_ruling.public_text,
        internal_note=new_ruling.internal_note,
        subject_participant_id=new_ruling.subject_participant_id,
        subject_team_id=new_ruling.subject_team_id,
    )
    db.session.add(db_ruling)
    db.session.flush()

    return _db_to_ruling(db_ruling)


def close_active_rulings_flush(
    match_id: TournamentMatchID,
    resolution: DisputeResolution,
    closed_by: UserID,
    *,
    kinds: Collection[RulingKind],
    resolution_text: str | None = None,
) -> list[MatchRuling]:
    """Close the open rulings of those kinds and return them."""
    db_rulings = db.session.scalars(
        select(DbMatchRuling)
        .filter(
            DbMatchRuling.match_id == match_id,
            DbMatchRuling.kind.in_([kind.value for kind in kinds]),
            DbMatchRuling.closed_at.is_(None),
        )
        .order_by(DbMatchRuling.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    if not db_rulings:
        return []

    closed_at = tournament_repository.get_operation_time()
    for db_ruling in db_rulings:
        db_ruling.closed_at = closed_at
        db_ruling.closed_by = closed_by
        db_ruling.resolution = resolution.value
        db_ruling.resolution_text = resolution_text
    db.session.flush()

    return [_db_to_ruling(db_ruling) for db_ruling in db_rulings]


def find_open_dispute(match_id: TournamentMatchID) -> MatchRuling | None:
    """Return the open dispute of the match, or `None`."""
    db_ruling = db.session.scalars(
        select(DbMatchRuling)
        .filter(DbMatchRuling.match_id == match_id, *_IS_OPEN_DISPUTE)
        .execution_options(populate_existing=True)
    ).one_or_none()

    return _db_to_ruling(db_ruling) if db_ruling else None


def has_dispute_since(
    match_id: TournamentMatchID, confirmed_at: datetime
) -> bool:
    """Tell if a dispute, open or closed, was sent since that time."""
    statement = select(DbMatchRuling.id).filter(
        DbMatchRuling.match_id == match_id,
        DbMatchRuling.kind == RulingKind.DISPUTE.value,
        DbMatchRuling.created_at >= confirmed_at,
    )

    return bool(db.session.scalar(select(statement.exists())))


def get_public_rulings_for_matches(
    match_ids: Collection[TournamentMatchID],
) -> dict[TournamentMatchID, PublicMatchRulings]:
    """Return the public rulings of those matches that have any."""
    if not match_ids:
        return {}

    return _get_public_rulings(DbMatchRuling.match_id.in_(match_ids))


def get_public_rulings_for_tournament(
    tournament_id: TournamentID,
) -> dict[TournamentMatchID, PublicMatchRulings]:
    """Return the public rulings of the tournament's matches."""
    return _get_public_rulings(DbMatchRuling.tournament_id == tournament_id)


def get_public_rulings_for_tournaments(
    tournament_ids: Collection[TournamentID],
) -> dict[TournamentMatchID, PublicMatchRulings]:
    """Return the public rulings of those tournaments' matches."""
    return _get_public_rulings(DbMatchRuling.tournament_id.in_(tournament_ids))


def get_open_disputes_for_tournament(
    tournament_id: TournamentID,
) -> list[MatchRuling]:
    """Return the open disputes of the tournament, oldest first."""
    return _get_disputes(
        select(DbMatchRuling).filter(
            DbMatchRuling.tournament_id == tournament_id, *_IS_OPEN_DISPUTE
        )
    )


def get_open_disputes_for_scope(
    party_id: PartyID, tournament_ids: Collection[TournamentID] | None
) -> list[MatchRuling]:
    """Return the open disputes of the party, oldest first.

    `None` stands for all tournaments of the party.
    """
    return _get_disputes(
        _restrict_to_scope(select(DbMatchRuling), party_id, tournament_ids)
    )


def count_open_disputes_for_scope(
    party_id: PartyID, tournament_ids: Collection[TournamentID] | None
) -> int:
    """Count the open disputes of the party, like the list above."""
    statement = select(func.count()).select_from(DbMatchRuling)

    return db.session.scalar(
        _restrict_to_scope(statement, party_id, tournament_ids)
    )


def find_internal_note(match_id: TournamentMatchID) -> str | None:
    """Return the internal note of the match's active decision.

    Only for admins and the orgas of the tournament.
    """
    return db.session.scalar(
        select(DbMatchRuling.internal_note).filter(
            DbMatchRuling.match_id == match_id, *_IS_ACTIVE_DECISION
        )
    )


def _restrict_to_scope(
    statement: Select,
    party_id: PartyID,
    tournament_ids: Collection[TournamentID] | None,
) -> Select:
    statement = statement.join(
        DbTournament, DbTournament.id == DbMatchRuling.tournament_id
    ).filter(DbTournament.party_id == party_id, *_IS_OPEN_DISPUTE)
    if tournament_ids is not None:
        statement = statement.filter(
            DbMatchRuling.tournament_id.in_(tournament_ids)
        )

    return statement


def _get_disputes(statement: Select) -> list[MatchRuling]:
    db_rulings = db.session.scalars(
        statement.order_by(
            DbMatchRuling.created_at, DbMatchRuling.id
        ).execution_options(populate_existing=True)
    ).all()

    return [_db_to_ruling(db_ruling) for db_ruling in db_rulings]


def _get_public_rulings(
    condition: ColumnElement[bool],
) -> dict[TournamentMatchID, PublicMatchRulings]:
    rows = db.session.execute(
        select(*_PUBLIC_COLUMNS)
        .filter(
            condition,
            or_(
                DbMatchRuling.closed_at.is_(None),
                DbMatchRuling.kind == RulingKind.DISPUTE.value,
            ),
        )
        # Oldest first, so the newest dispute of a match is assigned last.
        .order_by(DbMatchRuling.created_at, DbMatchRuling.id)
    ).all()

    decisions: dict[TournamentMatchID, PublicRuling] = {}
    disputes: dict[TournamentMatchID, PublicRuling] = {}
    for row in rows:
        ruling = _row_to_public_ruling(row)
        target = disputes if ruling.kind is RulingKind.DISPUTE else decisions
        target[ruling.match_id] = ruling

    return {
        match_id: PublicMatchRulings(
            decision=decisions.get(match_id), dispute=disputes.get(match_id)
        )
        for match_id in decisions.keys() | disputes.keys()
    }


def _row_to_public_ruling(row) -> PublicRuling:
    return PublicRuling(
        match_id=row.match_id,
        kind=RulingKind(row.kind),
        subject_name=row.subject_name,
        created_at=row.created_at,
        created_by=row.created_by,
        reason_code=_to_reason(row.reason_code),
        public_text=row.public_text,
        subject_participant_id=row.subject_participant_id,
        subject_team_id=row.subject_team_id,
        closed_at=row.closed_at,
        resolution=_to_resolution(row.resolution),
        resolution_text=row.resolution_text,
    )


def _db_to_ruling(db_ruling: DbMatchRuling) -> MatchRuling:
    return MatchRuling(
        id=MatchRulingID(db_ruling.id),
        tournament_id=db_ruling.tournament_id,
        match_id=db_ruling.match_id,
        kind=RulingKind(db_ruling.kind),
        subject_name=db_ruling.subject_name,
        created_at=db_ruling.created_at,
        created_by=db_ruling.created_by,
        reason_code=_to_reason(db_ruling.reason_code),
        public_text=db_ruling.public_text,
        internal_note=db_ruling.internal_note,
        subject_participant_id=db_ruling.subject_participant_id,
        subject_team_id=db_ruling.subject_team_id,
        closed_at=db_ruling.closed_at,
        closed_by=db_ruling.closed_by,
        resolution=_to_resolution(db_ruling.resolution),
        resolution_text=db_ruling.resolution_text,
    )


def _to_reason(value: str | None) -> RulingReason | None:
    return RulingReason(value) if value is not None else None


def _to_resolution(value: str | None) -> DisputeResolution | None:
    return DisputeResolution(value) if value is not None else None


# -------------------------------------------------------------------- #
# disqualifications


def create_disqualification_flush(
    tournament_id: TournamentID,
    user_id: UserID,
    public_text: str,
    created_by: UserID,
    *,
    team_name: str | None = None,
    match_id: TournamentMatchID | None = None,
    internal_note: str | None = None,
    created_at: datetime | None = None,
) -> TournamentDisqualification:
    """Store an active disqualification; `created_at` is naive UTC."""
    db_disqualification = DbTournamentDisqualification(
        generate_uuid7(),
        tournament_id,
        user_id,
        public_text,
        created_at or tournament_repository.get_operation_time(),
        created_by,
        team_name=team_name,
        match_id=match_id,
        internal_note=internal_note,
    )
    db.session.add(db_disqualification)
    db.session.flush()

    return _db_to_disqualification(db_disqualification)


def find_disqualification(
    disqualification_id: TournamentDisqualificationID,
) -> TournamentDisqualification | None:
    """Return the disqualification, lifted or not, or `None`."""
    db_disqualification = db.session.get(
        DbTournamentDisqualification,
        disqualification_id,
        populate_existing=True,
    )

    if db_disqualification is None:
        return None

    return _db_to_disqualification(db_disqualification)


def lift_disqualification_flush(
    disqualification_id: TournamentDisqualificationID, lifted_by: UserID
) -> TournamentDisqualification | None:
    """Lift an active disqualification.

    Return `None` if it is unknown or already lifted.
    """
    db_disqualification = db.session.scalars(
        select(DbTournamentDisqualification)
        .filter(
            DbTournamentDisqualification.id == disqualification_id,
            DbTournamentDisqualification.lifted_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if db_disqualification is None:
        return None

    db_disqualification.lifted_at = tournament_repository.get_operation_time()
    db_disqualification.lifted_by = lifted_by
    db.session.flush()

    return _db_to_disqualification(db_disqualification)


def get_active_for_tournament(
    tournament_id: TournamentID,
) -> list[TournamentDisqualification]:
    """Return the active disqualifications, oldest first."""
    db_disqualifications = db.session.scalars(
        select(DbTournamentDisqualification)
        .filter(
            DbTournamentDisqualification.tournament_id == tournament_id,
            DbTournamentDisqualification.lifted_at.is_(None),
        )
        .order_by(
            DbTournamentDisqualification.created_at,
            DbTournamentDisqualification.id,
        )
        .execution_options(populate_existing=True)
    ).all()

    return [_db_to_disqualification(d) for d in db_disqualifications]


def get_disqualified_user_ids(tournament_id: TournamentID) -> set[UserID]:
    """Return the users with an active disqualification."""
    user_ids = db.session.scalars(
        select(DbTournamentDisqualification.user_id).filter(
            DbTournamentDisqualification.tournament_id == tournament_id,
            DbTournamentDisqualification.lifted_at.is_(None),
        )
    )

    return set(user_ids)


def is_disqualified(tournament_id: TournamentID, user_id: UserID) -> bool:
    """Tell if the user has an active disqualification there."""
    statement = select(DbTournamentDisqualification.id).filter(
        DbTournamentDisqualification.tournament_id == tournament_id,
        DbTournamentDisqualification.user_id == user_id,
        DbTournamentDisqualification.lifted_at.is_(None),
    )

    return bool(db.session.scalar(select(statement.exists())))


def _db_to_disqualification(
    db_disqualification: DbTournamentDisqualification,
) -> TournamentDisqualification:
    return TournamentDisqualification(
        id=TournamentDisqualificationID(db_disqualification.id),
        tournament_id=db_disqualification.tournament_id,
        user_id=db_disqualification.user_id,
        public_text=db_disqualification.public_text,
        created_at=db_disqualification.created_at,
        created_by=db_disqualification.created_by,
        team_name=db_disqualification.team_name,
        match_id=db_disqualification.match_id,
        internal_note=db_disqualification.internal_note,
        lifted_at=db_disqualification.lifted_at,
        lifted_by=db_disqualification.lifted_by,
    )
