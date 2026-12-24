"""
byceps.services.lan_tournament.tournament_template_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from sqlalchemy import delete, func, select

from byceps.database import db
from byceps.services.brand.dbmodels import DbBrand
from byceps.services.brand.models import BrandID

from .dbmodels.tournament_template import DbTournamentTemplate
from .models.tournament_template import (
    TournamentTemplate,
    TournamentTemplateID,
)


def lock_brand(brand_id: BrandID) -> None:
    """Lock the brand row, so that counting and inserting cannot race."""
    db.session.execute(
        select(DbBrand.id)
        .where(DbBrand.id == brand_id)
        .with_for_update(key_share=True)
    )


def create_template(template: TournamentTemplate) -> None:
    """Persist a template (flush only -- caller commits)."""
    db.session.add(
        DbTournamentTemplate(
            template.id,
            template.brand_id,
            template.name,
            dict(template.form_values),
            template.image_id,
            template.created_at,
            template.creator_id,
        )
    )
    db.session.flush()


def count_templates_for_brand(brand_id: BrandID) -> int:
    """Return the number of templates created for the brand."""
    return (
        db.session.scalar(
            select(func.count())
            .select_from(DbTournamentTemplate)
            .where(DbTournamentTemplate.brand_id == brand_id)
        )
        or 0
    )


def count_templates() -> int:
    """Return the number of templates of all brands."""
    return (
        db.session.scalar(
            select(func.count()).select_from(DbTournamentTemplate)
        )
        or 0
    )


def get_templates() -> list[TournamentTemplate]:
    """Return the templates of all brands, ordered by name."""
    db_templates = db.session.scalars(
        select(DbTournamentTemplate).order_by(
            func.lower(DbTournamentTemplate.name), DbTournamentTemplate.id
        )
    ).all()

    return [_db_template_to_template(t) for t in db_templates]


def find_template(
    template_id: TournamentTemplateID,
) -> TournamentTemplate | None:
    """Return the template, or `None` if it does not exist."""
    db_template = db.session.scalars(
        select(DbTournamentTemplate).where(
            DbTournamentTemplate.id == template_id
        )
    ).one_or_none()

    if db_template is None:
        return None

    return _db_template_to_template(db_template)


def delete_template(template_id: TournamentTemplateID) -> bool:
    """Delete the template (flush only). Return `False` if unknown."""
    deleted_id = db.session.scalar(
        delete(DbTournamentTemplate)
        .where(DbTournamentTemplate.id == template_id)
        .returning(DbTournamentTemplate.id)
    )
    db.session.flush()

    return deleted_id is not None


def _db_template_to_template(
    db_template: DbTournamentTemplate,
) -> TournamentTemplate:
    return TournamentTemplate(
        id=db_template.id,
        brand_id=db_template.brand_id,
        name=db_template.name,
        form_values=dict(db_template.form_values),
        image_id=db_template.image_id,
        created_at=db_template.created_at,
        creator_id=db_template.creator_id,
    )
