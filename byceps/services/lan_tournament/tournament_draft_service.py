"""
byceps.services.lan_tournament.tournament_draft_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
from datetime import datetime, UTC
from typing import cast

from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    editor_values,
    tournament_draft_repository,
    tournament_repository,
    tournament_template_service,
)
from .models.tournament_draft import (
    TournamentDraft,
    TournamentDraftID,
    TournamentDraftKind,
)
from .models.tournament_image import TournamentImageID
from .text_validation import has_unstorable_character
from .tournament_config_domain_service import MAX_NAME_LENGTH


MAX_DRAFTS_PER_PARTY = 100

_LAST_STEP = 7
_MAX_VERSION = 2**31 - 1


def save_draft(
    party_id: PartyID,
    user_id: UserID,
    kind: TournamentDraftKind,
    title: str,
    values: Mapping[str, str],
    step: int,
    image_id: TournamentImageID | None,
    *,
    draft_id: TournamentDraftID | None = None,
    version: int | None = None,
) -> Result[TournamentDraft, str]:
    """Create a draft of the party, or overwrite one at the given version."""
    values_result = editor_values.clean_values(values)
    if values_result.is_err():
        return Err(values_result.unwrap_err())
    form_values = values_result.unwrap()

    title = ''.join(c for c in title if not has_unstorable_character(c))
    title = title.strip()[:MAX_NAME_LENGTH]
    step = min(max(step, 1), _LAST_STEP)
    if version is not None and not 0 < version <= _MAX_VERSION:
        version = None  # No draft has it: a conflict.

    party = party_service.find_party(party_id)
    if party is None:
        return Err('The draft does not exist anymore.')

    now = datetime.now(UTC)

    if draft_id is None:
        tournament_draft_repository.lock_party(party_id)

        count = tournament_draft_repository.count_drafts_for_party(party_id)
        if count >= MAX_DRAFTS_PER_PARTY:
            tournament_repository.rollback_session()
            return Err('The maximum number of drafts has been reached.')

        draft_id = TournamentDraftID(generate_uuid7())
        tournament_draft_repository.create_draft(
            TournamentDraft(
                id=draft_id,
                party_id=party_id,
                kind=kind,
                title=title,
                form_values=form_values,
                step=step,
                image_id=tournament_template_service.lock_attachable_image_id(
                    image_id, party.brand_id
                ),
                version=1,
                created_at=now,
                creator_id=user_id,
                updated_at=now,
                updated_by_id=user_id,
            )
        )
    elif version is None or not tournament_draft_repository.update_draft(
        draft_id,
        party_id,
        version,
        kind=kind,
        title=title,
        form_values=form_values,
        step=step,
        image_id=tournament_template_service.lock_attachable_image_id(
            image_id, party.brand_id
        ),
        updated_at=now,
        updated_by_id=user_id,
    ):
        exists = find_draft_for_party(draft_id, party_id) is not None
        tournament_repository.rollback_session()
        if exists:
            return Err('The draft was changed in the meantime.')
        return Err('The draft does not exist anymore.')

    draft = tournament_draft_repository.find_draft_for_party(draft_id, party_id)
    tournament_repository.commit_session()

    return Ok(cast(TournamentDraft, draft))


def get_drafts_for_party(party_id: PartyID) -> list[TournamentDraft]:
    """Return the party's drafts, last changed first."""
    return tournament_draft_repository.get_drafts_for_party(party_id)


def count_drafts_for_party(party_id: PartyID) -> int:
    """Return the number of the party's drafts."""
    return tournament_draft_repository.count_drafts_for_party(party_id)


def find_draft_for_party(
    draft_id: TournamentDraftID, party_id: PartyID
) -> TournamentDraft | None:
    """Return the draft if it belongs to the party."""
    return tournament_draft_repository.find_draft_for_party(draft_id, party_id)


def delete_draft(
    draft_id: TournamentDraftID, party_id: PartyID
) -> Result[None, str]:
    """Delete the party's draft."""
    if not tournament_draft_repository.delete_draft(draft_id, party_id):
        tournament_repository.rollback_session()
        return Err('The draft does not exist anymore.')

    tournament_repository.commit_session()

    return Ok(None)
