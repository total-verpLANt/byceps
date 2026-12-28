"""
byceps.services.lan_tournament.tournament_projector_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from itertools import count
import re
from typing import Any
import unicodedata

from sqlalchemy.exc import IntegrityError

from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    tournament_draft_repository,
    tournament_log_service,
    tournament_projector_repository,
    tournament_repository,
)
from .db_error_helpers import extract_constraint_name
from .models.projector_screen import (
    MAX_NAME_LENGTH,
    MAX_SCREENS_PER_PARTY,
    MAX_SECONDS,
    MIN_SECONDS,
    ProjectorScreen,
    ProjectorScreenID,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from .models.tournament import Tournament, TournamentID
from .models.tournament_log_entry import TournamentLogEntry
from .models.tournament_status import TournamentStatus
from .text_validation import has_unstorable_character, name_key


SCREEN_NOT_FOUND_ERROR = 'Projector screen not found.'
SCREEN_STALE_ERROR = 'The screen was changed in the meantime. Please reload.'
SCREEN_NAME_INVALID_ERROR = (
    'The name must have 1 to 40 characters and no control characters.'
)
SCREEN_NAME_TAKEN_ERROR = 'A screen with this name exists already.'
SCREEN_LIMIT_ERROR = 'This party has the maximum number of screens.'
SCREEN_SECONDS_ERROR = 'The time per view must be 5 to 120 seconds.'
SCREEN_VIEWS_ERROR = 'Choose at least one view.'
SCREEN_TOURNAMENTS_ERROR = 'Choose at least one tournament of this party.'
SCREEN_BRACKET_ERROR = 'Choose a tournament of this party for the bracket.'

_UNIQUE_CONSTRAINTS = frozenset(
    {
        'uq_lan_tournament_projector_screens_name',
        'uq_lan_tournament_projector_screens_slug',
    }
)
_UNSELECTABLE = (None, TournamentStatus.DRAFT, TournamentStatus.CANCELLED)
_EVENT_TYPES = (
    'projector-screen-created',
    'projector-screen-deleted',
    'projector-screen-renamed',
    'projector-screen-settings-changed',
)
_LATEST_CHANGES_LIMIT = 20


def get_screens_for_party(party_id: PartyID) -> list[ProjectorScreen]:
    """Return the screens of the party."""
    return tournament_projector_repository.get_screens_for_party(party_id)


def find_screen_by_slug(party_id: PartyID, slug: str) -> ProjectorScreen | None:
    """Return the party's screen with that slug, or `None`."""
    if has_unstorable_character(slug):
        return None
    return tournament_projector_repository.find_screen_by_slug(party_id, slug)


def find_screen(
    party_id: PartyID, screen_id: ProjectorScreenID
) -> ProjectorScreen | None:
    """Return the party's screen with that ID, or `None`."""
    return tournament_projector_repository.find_screen(party_id, screen_id)


def get_latest_changes(party_id: PartyID) -> list[TournamentLogEntry]:
    """Return the newest logged changes of the party's screens."""
    return tournament_projector_repository.get_log_entries(
        party_id, _EVENT_TYPES, _LATEST_CHANGES_LIMIT
    )


def get_selectable_tournaments(party_id: PartyID) -> list[Tournament]:
    """Return the party's tournaments that a screen may show."""
    return [
        t
        for t in tournament_repository.get_tournaments_for_party(party_id)
        if t.tournament_status not in _UNSELECTABLE
    ]


def create_screen(
    party_id: PartyID, name: str, *, initiator_id: UserID
) -> Result[ProjectorScreen, str]:
    """Create a screen with the default settings."""
    cleaned = _clean_name(name)
    if cleaned is None:
        return Err(SCREEN_NAME_INVALID_ERROR)

    try:
        # Held until commit or rollback, so count and insert cannot race.
        tournament_draft_repository.lock_party(party_id)

        screens = get_screens_for_party(party_id)
        if len(screens) >= MAX_SCREENS_PER_PARTY:
            tournament_repository.rollback_session()
            return Err(SCREEN_LIMIT_ERROR)
        if _is_name_taken(screens, cleaned):
            tournament_repository.rollback_session()
            return Err(SCREEN_NAME_TAKEN_ERROR)

        now = tournament_repository.get_operation_time()
        screen = ProjectorScreen(
            id=ProjectorScreenID(generate_uuid7()),
            party_id=party_id,
            slug=_free_slug(cleaned, {s.slug for s in screens}),
            name=cleaned,
            settings=ScreenSettings(),
            revision=1,
            created_at=now,
            updated_at=now,
            updated_by=initiator_id,
        )
        tournament_projector_repository.insert_screen_flush(screen)
        _log('projector-screen-created', screen, initiator_id)
        tournament_repository.commit_session()
    except IntegrityError as error:
        tournament_repository.rollback_session()
        if extract_constraint_name(error) in _UNIQUE_CONSTRAINTS:
            return Err(SCREEN_NAME_TAKEN_ERROR)
        raise
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(screen)


def rename_screen(
    party_id: PartyID,
    screen_id: ProjectorScreenID,
    name: str,
    *,
    expected_revision: int,
    initiator_id: UserID,
) -> Result[ProjectorScreen, str]:
    """Rename the screen; its slug, and thus its URL, stays."""
    cleaned = _clean_name(name)
    if cleaned is None:
        return Err(SCREEN_NAME_INVALID_ERROR)

    try:
        # As in `create_screen`: the check of the names must not race.
        tournament_draft_repository.lock_party(party_id)

        screen = find_screen(party_id, screen_id)
        if screen is None:
            tournament_repository.rollback_session()
            return Err(SCREEN_NOT_FOUND_ERROR)
        if screen.revision != expected_revision:
            tournament_repository.rollback_session()
            return Err(SCREEN_STALE_ERROR)
        if screen.name == cleaned:
            tournament_repository.rollback_session()
            return Ok(screen)

        others = [
            s for s in get_screens_for_party(party_id) if s.id != screen.id
        ]
        if _is_name_taken(others, cleaned):
            tournament_repository.rollback_session()
            return Err(SCREEN_NAME_TAKEN_ERROR)

        saved = tournament_projector_repository.update_screen_flush(
            party_id,
            screen_id,
            expected_revision=expected_revision,
            name=cleaned,
            updated_at=tournament_repository.get_operation_time(),
            updated_by=initiator_id,
        )
        if saved is None:
            tournament_repository.rollback_session()
            return Err(SCREEN_STALE_ERROR)

        _log(
            'projector-screen-renamed',
            saved,
            initiator_id,
            old_name=screen.name,
        )
        tournament_repository.commit_session()
    except IntegrityError as error:
        tournament_repository.rollback_session()
        if extract_constraint_name(error) in _UNIQUE_CONSTRAINTS:
            return Err(SCREEN_NAME_TAKEN_ERROR)
        raise
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(saved)


def delete_screen(
    party_id: PartyID,
    screen_id: ProjectorScreenID,
    *,
    initiator_id: UserID,
) -> Result[None, str]:
    """Delete the screen."""
    screen = find_screen(party_id, screen_id)
    if screen is None:
        return Err(SCREEN_NOT_FOUND_ERROR)

    try:
        if not tournament_projector_repository.delete_screen_flush(
            party_id, screen_id
        ):
            tournament_repository.rollback_session()
            return Err(SCREEN_NOT_FOUND_ERROR)

        _log('projector-screen-deleted', screen, initiator_id)
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(None)


def change_settings(
    party_id: PartyID,
    screen_id: ProjectorScreenID,
    settings: ScreenSettings,
    *,
    expected_revision: int,
    initiator_id: UserID,
) -> Result[ProjectorScreen, str]:
    """Change the settings of the screen."""
    screen = find_screen(party_id, screen_id)
    if screen is None:
        return Err(SCREEN_NOT_FOUND_ERROR)

    checked = _check_settings(party_id, screen.settings, settings)
    if checked.is_err():
        return Err(checked.unwrap_err())
    new = checked.unwrap()

    if screen.revision != expected_revision:
        return Err(SCREEN_STALE_ERROR)
    if new == screen.settings:
        return Ok(screen)

    try:
        saved = tournament_projector_repository.update_screen_flush(
            party_id,
            screen_id,
            expected_revision=expected_revision,
            settings=new,
            updated_at=tournament_repository.get_operation_time(),
            updated_by=initiator_id,
        )
        if saved is None:
            tournament_repository.rollback_session()
            return Err(SCREEN_STALE_ERROR)

        _log(
            'projector-screen-settings-changed',
            saved,
            initiator_id,
            **_changed_settings(screen.settings, new),
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(saved)


def _check_settings(
    party_id: PartyID, old: ScreenSettings, new: ScreenSettings
) -> Result[ScreenSettings, str]:
    """Return the settings as they will be stored."""
    if not MIN_SECONDS <= new.seconds_per_view <= MAX_SECONDS:
        return Err(SCREEN_SECONDS_ERROR)

    views = tuple(view for view in ScreenView if view in new.views)
    if new.mode is ScreenMode.SHOW and not views:
        return Err(SCREEN_VIEWS_ERROR)

    tournaments = tournament_repository.get_tournaments_for_party(party_id)
    existing = [t.id for t in tournaments]
    selectable = {
        t.id for t in tournaments if t.tournament_status not in _UNSELECTABLE
    }

    selection: tuple[TournamentID, ...] | None = None
    if new.tournament_ids is not None:
        requested = set(new.tournament_ids)
        if requested - set(old.tournament_ids or ()) - selectable:
            return Err(SCREEN_TOURNAMENTS_ERROR)
        selection = tuple(i for i in existing if i in requested)
        if not selection:
            if new.mode is not ScreenMode.BRACKET:
                return Err(SCREEN_TOURNAMENTS_ERROR)
            # The form hides the list in this mode, so keep what is stored.
            stored = set(old.tournament_ids or ())
            selection = tuple(i for i in existing if i in stored) or None

    bracket_id = new.bracket_tournament_id
    if bracket_id is not None:
        if (
            bracket_id != old.bracket_tournament_id
            and bracket_id not in selectable
        ):
            return Err(SCREEN_BRACKET_ERROR)
        if bracket_id not in existing:
            bracket_id = None
    if new.mode is ScreenMode.BRACKET and bracket_id is None:
        return Err(SCREEN_BRACKET_ERROR)

    return Ok(
        replace(
            new,
            views=views,
            tournament_ids=selection,
            bracket_tournament_id=bracket_id,
        )
    )


def _clean_name(name: str) -> str | None:
    cleaned = unicodedata.normalize('NFC', name).strip()
    if not 1 <= len(cleaned) <= MAX_NAME_LENGTH:
        return None
    if (
        has_unstorable_character(cleaned)
        or any(unicodedata.category(c) == 'Cc' for c in cleaned)
        or not name_key(cleaned)
    ):
        return None
    return cleaned


def _is_name_taken(screens: list[ProjectorScreen], name: str) -> bool:
    key = name_key(name)
    return any(name_key(s.name) == key for s in screens)


def _free_slug(name: str, taken: set[str]) -> str:
    text = name.lower()
    for char, replacement in ('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss'):
        text = text.replace(char, replacement)
    base = re.sub('[^a-z0-9]+', '-', text).strip('-') or 'screen'

    if base not in taken:
        return base
    return next(s for n in count(2) if (s := f'{base}-{n}') not in taken)


def _settings_data(settings: ScreenSettings) -> dict[str, Any]:
    ids = settings.tournament_ids
    bracket_id = settings.bracket_tournament_id
    return {
        'mode': settings.mode.value,
        'tournament_ids': None if ids is None else [str(i) for i in ids],
        'views': [view.value for view in settings.views],
        'seconds_per_view': settings.seconds_per_view,
        'bracket_tournament_id': None
        if bracket_id is None
        else str(bracket_id),
    }


def _changed_settings(
    old: ScreenSettings, new: ScreenSettings
) -> dict[str, Any]:
    """Return the old and new value of each changed setting."""
    before = _settings_data(old)
    after = _settings_data(new)
    values = {
        'old_mode': before['mode'],
        'mode': after['mode'],
        'old_tournament_ids': before['tournament_ids'],
        'tournament_ids': after['tournament_ids'],
        'old_views': before['views'],
        'views': after['views'],
        'old_seconds_per_view': before['seconds_per_view'],
        'seconds_per_view': after['seconds_per_view'],
        'old_bracket_tournament_id': before['bracket_tournament_id'],
        'bracket_tournament_id': after['bracket_tournament_id'],
    }
    changed = {key for key in after if after[key] != before[key]}
    return {
        key: value
        for key, value in values.items()
        if key.removeprefix('old_') in changed
    }


def _log(
    event_type: str,
    screen: ProjectorScreen,
    initiator_id: UserID,
    **extra: Any,
) -> None:
    tournament_log_service.create_log_entry(
        event_type,
        None,
        initiator_id,
        data={
            'party_id': str(screen.party_id),
            'screen_id': str(screen.id),
            'name': screen.name,
            **extra,
        },
        commit=False,
    )
