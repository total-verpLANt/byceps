"""
byceps.services.lan_tournament.tournament_template_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Mapping
from datetime import datetime, UTC

from byceps.services.brand.models import BrandID
from byceps.services.party import party_service
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    editor_values,
    tournament_image_repository,
    tournament_log_service,
    tournament_repository,
    tournament_template_repository,
)
from .models.tournament_image import TournamentImageID
from .models.tournament_template import (
    TournamentTemplate,
    TournamentTemplateID,
)
from .text_validation import has_unstorable_character
from .tournament_config_domain_service import MAX_NAME_LENGTH


MAX_TEMPLATES_PER_BRAND = 100


def create_template(
    brand_id: BrandID,
    name: str,
    values: Mapping[str, str],
    image_id: TournamentImageID | None,
    creator_id: UserID,
) -> Result[TournamentTemplate, str]:
    """Store the editor values as a template.

    Every party can use it; the brand is where it was created.
    """
    name = name.strip()
    if not name:
        return Err('Please enter a name.')
    if len(name) > MAX_NAME_LENGTH:
        return Err('The name is too long.')
    if has_unstorable_character(name):
        return Err('The name contains invalid characters.')

    values_result = editor_values.clean_values(values)
    if values_result.is_err():
        return Err(values_result.unwrap_err())

    tournament_template_repository.lock_brand(brand_id)

    count = tournament_template_repository.count_templates_for_brand(brand_id)
    if count >= MAX_TEMPLATES_PER_BRAND:
        tournament_repository.rollback_session()
        return Err('The maximum number of templates has been reached.')

    template = TournamentTemplate(
        id=TournamentTemplateID(generate_uuid7()),
        brand_id=brand_id,
        name=name,
        form_values=editor_values.without_schedule(values_result.unwrap()),
        image_id=lock_attachable_image_id(image_id, brand_id),
        created_at=datetime.now(UTC),
        creator_id=creator_id,
    )
    tournament_template_repository.create_template(template)
    _stage_log_entry('template-created', template, creator_id)
    tournament_repository.commit_session()

    return Ok(template)


def get_templates() -> list[TournamentTemplate]:
    """Return the templates of all brands, ordered by name."""
    return tournament_template_repository.get_templates()


def count_templates() -> int:
    """Return the number of templates of all brands."""
    return tournament_template_repository.count_templates()


def find_template(
    template_id: TournamentTemplateID,
) -> TournamentTemplate | None:
    """Return the template, or `None` if it does not exist."""
    return tournament_template_repository.find_template(template_id)


def delete_template(
    template_id: TournamentTemplateID, initiator_id: UserID
) -> Result[None, str]:
    """Delete the template."""
    template = tournament_template_repository.find_template(template_id)
    if template is None or not (
        tournament_template_repository.delete_template(template_id)
    ):
        tournament_repository.rollback_session()
        return Err('The template does not exist.')

    _stage_log_entry('template-deleted', template, initiator_id)
    tournament_repository.commit_session()

    return Ok(None)


def lock_attachable_image_id(
    image_id: TournamentImageID | None, brand_id: BrandID
) -> TournamentImageID | None:
    """Return the ID if the brand may use that image, else `None`.

    That is an image of one of its parties, or the image of a template.

    The image row stays locked until the commit, so that the cleanup cannot
    delete it before the new reference is visible.
    """
    if image_id is None:
        return None

    images = tournament_image_repository.lock_images_for_update([image_id])
    if not images:
        return None

    party = party_service.find_party(images[0].party_id)
    if (
        party is None or party.brand_id != brand_id
    ) and not tournament_image_repository.is_image_in_template(images[0].id):
        return None

    return images[0].id


def _stage_log_entry(
    event_type: str, template: TournamentTemplate, initiator_id: UserID
) -> None:
    """Stage the audit entry of a template action (no commit)."""
    tournament_log_service.create_log_entry(
        event_type,
        None,
        initiator_id,
        data={
            'template_id': str(template.id),
            'name': template.name,
            'brand_id': str(template.brand_id),
        },
        commit=False,
    )
