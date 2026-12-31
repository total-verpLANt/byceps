"""
byceps.services.projector.projector_show_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Combined shows of several screens of a party.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import count
import re
import unicodedata

from byceps.database import db
from byceps.services.announcement import announcement_log_service
from byceps.services.announcement.models import Origin
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import projector_show_repository, screen_source_service
from .models import (
    Orientation,
    PlayableShowItem,
    ProjectorShow,
    ProjectorShowID,
    ProjectorShowItem,
    ScreenSource,
)


MAX_SHOWS_PER_PARTY = 20
MAX_ITEMS_PER_SHOW = 20
MIN_SECONDS = 5
MAX_SECONDS = 300
MAX_NAME_LENGTH = 40
_MAX_SLUG_LENGTH = 40

UNKNOWN_SHOW_ERROR = 'The show does not exist.'
TOO_MANY_SHOWS_ERROR = 'A party can have at most 20 shows.'
TOO_MANY_ITEMS_ERROR = 'A show can have at most 20 screens.'
NAME_MISSING_ERROR = 'Enter a name.'
NAME_TOO_LONG_ERROR = 'The name must not be longer than 40 characters.'
FORBIDDEN_CHARACTER_ERROR = 'The name contains a forbidden character.'
SECONDS_OUT_OF_RANGE_ERROR = 'A screen must be shown for 5 to 300 seconds.'
NESTED_SHOW_ERROR = 'A show cannot contain another show.'
UNKNOWN_SOURCE_ERROR = 'The screen does not exist.'
STALE_REVISION_ERROR = (
    'The show has been changed in the meantime. Reload the page.'
)


@dataclass(frozen=True, kw_only=True)
class _LoggedShow:
    """A show as the log holds it, with the titles of its screens."""

    party_id: PartyID
    name: str
    orientation: Orientation
    announcements_only: bool
    items: tuple[dict[str, str | int], ...]


def create_show(
    party_id: PartyID,
    name: str,
    *,
    orientation: Orientation,
    initiator_id: UserID,
) -> Result[ProjectorShow, str]:
    """Create an empty show."""
    cleaned = _clean_name(name)
    if cleaned.is_err():
        return Err(cleaned.unwrap_err())
    name = cleaned.unwrap()

    try:
        taken = projector_show_repository.lock_party_slugs(party_id)
        if len(taken) >= MAX_SHOWS_PER_PARTY:
            db.session.rollback()
            return Err(TOO_MANY_SHOWS_ERROR)

        show = ProjectorShow(
            id=ProjectorShowID(generate_uuid7()),
            party_id=party_id,
            slug=_make_slug(name, taken),
            name=name,
            orientation=orientation,
            announcements_only=False,
            revision=1,
            items=(),
        )
        projector_show_repository.add_show(show)
        _log(None, _to_logged(show, {}), 'show-created', initiator_id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return Ok(show)


def update_show(
    party_id: PartyID,
    show_id: ProjectorShowID,
    *,
    name: str,
    orientation: Orientation,
    announcements_only: bool,
    items: Sequence[ProjectorShowItem],
    expected_revision: int,
    initiator_id: UserID,
) -> Result[ProjectorShow, str]:
    """Change a show and replace its items.

    A source that no longer exists may stay if the show already has it.
    """
    cleaned = _clean_name(name)
    if cleaned.is_err():
        return Err(cleaned.unwrap_err())

    if len(items) > MAX_ITEMS_PER_SHOW:
        return Err(TOO_MANY_ITEMS_ERROR)

    for item in items:
        if not MIN_SECONDS <= item.seconds <= MAX_SECONDS:
            return Err(SECONDS_OUT_OF_RANGE_ERROR)

        if item.source_key.startswith('show:'):
            return Err(NESTED_SHOW_ERROR)

    sources = _get_sources_by_key(party_id)

    try:
        show = projector_show_repository.lock_show(party_id, show_id)
        if show is None:
            db.session.rollback()
            return Err(UNKNOWN_SHOW_ERROR)

        if show.revision != expected_revision:
            db.session.rollback()
            return Err(STALE_REVISION_ERROR)

        allowed_keys = sources.keys() | {item.source_key for item in show.items}
        if any(item.source_key not in allowed_keys for item in items):
            db.session.rollback()
            return Err(UNKNOWN_SOURCE_ERROR)

        changed_show = replace(
            show,
            name=cleaned.unwrap(),
            orientation=orientation,
            announcements_only=announcements_only,
            revision=show.revision + 1,
            items=tuple(items),
        )
        projector_show_repository.update_show(changed_show)
        _log(
            _to_logged(show, sources),
            _to_logged(changed_show, sources),
            'show-changed',
            initiator_id,
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return Ok(changed_show)


def delete_show(
    party_id: PartyID, show_id: ProjectorShowID, *, initiator_id: UserID
) -> Result[ProjectorShow, str]:
    """Delete a show and return what it was."""
    sources = _get_sources_by_key(party_id)

    try:
        show = projector_show_repository.lock_show(party_id, show_id)
        if show is None:
            db.session.rollback()
            return Err(UNKNOWN_SHOW_ERROR)

        projector_show_repository.delete_show(show.id)
        _log(_to_logged(show, sources), None, 'show-deleted', initiator_id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return Ok(show)


def find_show(
    party_id: PartyID, show_id: ProjectorShowID
) -> ProjectorShow | None:
    """Return the party's show, or `None` if not found."""
    return projector_show_repository.find_show(party_id, show_id)


def find_show_by_slug(party_id: PartyID, slug: str) -> ProjectorShow | None:
    """Return the party's show with that slug, or `None` if not found."""
    # PostgreSQL rejects NUL in text parameters.
    if '\x00' in slug:
        return None

    return projector_show_repository.find_show_by_slug(party_id, slug)


def get_shows_for_party(party_id: PartyID) -> list[ProjectorShow]:
    """Return the party's shows, ordered by name."""
    return projector_show_repository.get_shows_for_party(party_id)


def get_playable_items(show: ProjectorShow) -> list[PlayableShowItem]:
    """Return the show's items whose source exists at the moment."""
    sources = {
        s.key: s for s in screen_source_service.get_sources(show.party_id)
    }

    return [
        PlayableShowItem(source=sources[item.source_key], seconds=item.seconds)
        for item in show.items
        if item.source_key in sources
    ]


def _get_sources_by_key(party_id: PartyID) -> dict[str, ScreenSource]:
    return {s.key: s for s in screen_source_service.get_sources(party_id)}


def _to_logged(
    show: ProjectorShow, sources: dict[str, ScreenSource]
) -> _LoggedShow:
    return _LoggedShow(
        party_id=show.party_id,
        name=show.name,
        orientation=show.orientation,
        announcements_only=show.announcements_only,
        items=tuple(
            {
                'key': item.source_key,
                # empty if the screen no longer exists
                'title': sources[item.source_key].title
                if item.source_key in sources
                else '',
                'seconds': item.seconds,
            }
            for item in show.items
        ),
    )


def _log(
    before: _LoggedShow | None,
    after: _LoggedShow | None,
    operation: str,
    initiator_id: UserID,
) -> None:
    announcement_log_service.log_change(
        before,
        after,
        operation,
        Origin.projector,
        initiator_id,
        datetime.utcnow(),
        subject_fields=('name',),
    )


def _clean_name(name: str) -> Result[str, str]:
    if any(unicodedata.category(c) in ('Cc', 'Cs') for c in name):
        return Err(FORBIDDEN_CHARACTER_ERROR)

    name = ' '.join(unicodedata.normalize('NFC', name).split())

    if not name:
        return Err(NAME_MISSING_ERROR)

    if len(name) > MAX_NAME_LENGTH:
        return Err(NAME_TOO_LONG_ERROR)

    return Ok(name)


def _make_slug(name: str, taken: set[str]) -> str:
    text = name.lower()
    for char, replacement in ('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss'):
        text = text.replace(char, replacement)
    slug = re.sub('[^a-z0-9]+', '-', text).strip('-')
    base = slug[:_MAX_SLUG_LENGTH].rstrip('-') or 'show'

    if base not in taken:
        return base
    return next(s for n in count(2) if (s := f'{base}-{n}') not in taken)
