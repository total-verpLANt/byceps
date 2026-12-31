"""
byceps.services.projector.projector_show_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Functions flush only; the caller commits.
"""

from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import delete, func, select, update

from byceps.database import db
from byceps.services.party.models import PartyID

from .dbmodels import DbProjectorShow, DbProjectorShowItem
from .models import (
    Orientation,
    ProjectorShow,
    ProjectorShowID,
    ProjectorShowItem,
)


def find_show(
    party_id: PartyID, show_id: ProjectorShowID
) -> ProjectorShow | None:
    """Return the party's show, or `None` if not found."""
    return _find_one(
        select(DbProjectorShow).filter_by(party_id=party_id, id=show_id)
    )


def find_show_by_slug(party_id: PartyID, slug: str) -> ProjectorShow | None:
    """Return the party's show with that slug, or `None` if not found."""
    return _find_one(
        select(DbProjectorShow).filter_by(party_id=party_id, slug=slug)
    )


def lock_show(
    party_id: PartyID, show_id: ProjectorShowID
) -> ProjectorShow | None:
    """Lock the party's show and return it."""
    return _find_one(
        select(DbProjectorShow)
        .filter_by(party_id=party_id, id=show_id)
        .with_for_update()
    )


def get_shows_for_party(party_id: PartyID) -> list[ProjectorShow]:
    """Return the party's shows, ordered by name."""
    stmt = (
        select(DbProjectorShow)
        .filter_by(party_id=party_id)
        .order_by(DbProjectorShow.name, DbProjectorShow.slug)
    )

    return _to_shows(_scalars(stmt))


def lock_party_slugs(party_id: PartyID) -> set[str]:
    """Serialize additions to the party, then return its slugs."""
    # Without this, two requests could both pass the limit of shows.
    db.session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f'projector_show:{party_id}', 0)
            )
        )
    )

    return set(
        db.session.scalars(
            select(DbProjectorShow.slug).filter_by(party_id=party_id)
        )
    )


def add_show(show: ProjectorShow) -> None:
    """Add a show and its items."""
    db.session.add(
        DbProjectorShow(
            show.id,
            show.party_id,
            show.slug,
            show.name,
            show.orientation.value,
            show.announcements_only,
            show.revision,
        )
    )
    db.session.flush()

    _add_items(show.id, show.items)


def update_show(show: ProjectorShow) -> None:
    """Write the show's settings and replace its items."""
    db.session.execute(
        update(DbProjectorShow)
        .filter_by(id=show.id)
        .values(
            name=show.name,
            orientation=show.orientation.value,
            announcements_only=show.announcements_only,
            revision=show.revision,
        )
    )
    db.session.execute(delete(DbProjectorShowItem).filter_by(show_id=show.id))

    _add_items(show.id, show.items)


def delete_show(show_id: ProjectorShowID) -> None:
    """Delete the show; its items go with it."""
    db.session.execute(delete(DbProjectorShow).filter_by(id=show_id))
    db.session.flush()


def _add_items(
    show_id: ProjectorShowID, items: Sequence[ProjectorShowItem]
) -> None:
    db.session.add_all(
        DbProjectorShowItem(show_id, position, item.source_key, item.seconds)
        for position, item in enumerate(items)
    )
    db.session.flush()


def _scalars(stmt) -> Sequence[DbProjectorShow]:
    return db.session.scalars(
        stmt.execution_options(populate_existing=True)
    ).all()


def _find_one(stmt) -> ProjectorShow | None:
    shows = _to_shows(_scalars(stmt))
    return shows[0] if shows else None


def _to_shows(db_shows: Sequence[DbProjectorShow]) -> list[ProjectorShow]:
    if not db_shows:
        return []

    rows = db.session.execute(
        select(
            DbProjectorShowItem.show_id,
            DbProjectorShowItem.source_key,
            DbProjectorShowItem.seconds,
        )
        .filter(DbProjectorShowItem.show_id.in_([s.id for s in db_shows]))
        .order_by(DbProjectorShowItem.position)
    )
    items = defaultdict(list)
    for show_id, source_key, seconds in rows:
        items[show_id].append(
            ProjectorShowItem(source_key=source_key, seconds=seconds)
        )

    return [
        ProjectorShow(
            id=s.id,
            party_id=s.party_id,
            slug=s.slug,
            name=s.name,
            orientation=Orientation(s.orientation),
            announcements_only=s.announcements_only,
            revision=s.revision,
            items=tuple(items[s.id]),
        )
        for s in db_shows
    ]
