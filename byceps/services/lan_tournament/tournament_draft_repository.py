"""
byceps.services.lan_tournament.tournament_draft_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

from sqlalchemy import delete, func, select, update

from byceps.database import db
from byceps.services.party.dbmodels import DbParty
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .dbmodels.tournament_draft import DbTournamentDraft
from .models.tournament_draft import (
    TournamentDraft,
    TournamentDraftID,
    TournamentDraftKind,
)
from .models.tournament_image import TournamentImageID


def lock_party(party_id: PartyID) -> None:
    """Lock the party row, so that counting and inserting cannot race."""
    db.session.execute(
        select(DbParty.id)
        .where(DbParty.id == party_id)
        .with_for_update(key_share=True)
    )


def create_draft(draft: TournamentDraft) -> None:
    """Persist a new draft (flush only -- caller commits)."""
    db.session.add(
        DbTournamentDraft(
            draft.id,
            draft.party_id,
            draft.kind.value,
            draft.title,
            dict(draft.form_values),
            draft.step,
            draft.image_id,
            draft.created_at,
            draft.creator_id,
        )
    )
    db.session.flush()


def update_draft(
    draft_id: TournamentDraftID,
    party_id: PartyID,
    version: int,
    *,
    kind: TournamentDraftKind,
    title: str,
    form_values: dict[str, str],
    step: int,
    image_id: TournamentImageID | None,
    updated_at: datetime,
    updated_by_id: UserID,
) -> bool:
    """Overwrite the party's draft if it still has that version (no commit)."""
    updated_id = db.session.scalar(
        update(DbTournamentDraft)
        .where(DbTournamentDraft.id == draft_id)
        .where(DbTournamentDraft.party_id == party_id)
        .where(DbTournamentDraft.version == version)
        .values(
            kind=kind.value,
            title=title,
            form_values=form_values,
            step=step,
            image_id=image_id,
            version=DbTournamentDraft.version + 1,
            updated_at=updated_at,
            updated_by_id=updated_by_id,
        )
        .returning(DbTournamentDraft.id)
    )

    return updated_id is not None


def count_drafts_for_party(party_id: PartyID) -> int:
    """Return the number of the party's drafts."""
    return (
        db.session.scalar(
            select(func.count())
            .select_from(DbTournamentDraft)
            .where(DbTournamentDraft.party_id == party_id)
        )
        or 0
    )


def get_drafts_for_party(party_id: PartyID) -> list[TournamentDraft]:
    """Return the party's drafts, last changed first."""
    db_drafts = db.session.scalars(
        select(DbTournamentDraft)
        .where(DbTournamentDraft.party_id == party_id)
        .order_by(
            DbTournamentDraft.updated_at.desc(), DbTournamentDraft.id.desc()
        )
    ).all()

    return [_db_draft_to_draft(d) for d in db_drafts]


def find_draft_for_party(
    draft_id: TournamentDraftID, party_id: PartyID
) -> TournamentDraft | None:
    """Return the draft if it belongs to the party."""
    db_draft = db.session.scalars(
        select(DbTournamentDraft)
        .where(DbTournamentDraft.id == draft_id)
        .where(DbTournamentDraft.party_id == party_id)
    ).one_or_none()

    if db_draft is None:
        return None

    return _db_draft_to_draft(db_draft)


def delete_draft(draft_id: TournamentDraftID, party_id: PartyID) -> bool:
    """Delete the party's draft (flush only). Return `False` if unknown."""
    deleted_id = db.session.scalar(
        delete(DbTournamentDraft)
        .where(DbTournamentDraft.id == draft_id)
        .where(DbTournamentDraft.party_id == party_id)
        .returning(DbTournamentDraft.id)
    )
    db.session.flush()

    return deleted_id is not None


def _db_draft_to_draft(db_draft: DbTournamentDraft) -> TournamentDraft:
    return TournamentDraft(
        id=db_draft.id,
        party_id=db_draft.party_id,
        kind=TournamentDraftKind(db_draft.kind),
        title=db_draft.title,
        form_values=dict(db_draft.form_values),
        step=db_draft.step,
        image_id=db_draft.image_id,
        version=db_draft.version,
        created_at=db_draft.created_at,
        creator_id=db_draft.creator_id,
        updated_at=db_draft.updated_at,
        updated_by_id=db_draft.updated_by_id,
    )
