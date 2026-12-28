"""
byceps.services.lan_tournament.tournament_projector_repository
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Collection
from datetime import datetime, UTC
from typing import Any, cast
from uuid import UUID

from sqlalchemy import CursorResult, delete, func, select, update

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from .dbmodels.projector_screen import DbProjectorScreen
from .dbmodels.tournament_log_entry import DbTournamentLogEntry
from .models.projector_screen import (
    ProjectorScreen,
    ProjectorScreenID,
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from .models.tournament import TournamentID
from .models.tournament_log_entry import TournamentLogEntry


def get_screens_for_party(party_id: PartyID) -> list[ProjectorScreen]:
    """Return the screens of the party, ordered by name."""
    db_screens = db.session.scalars(
        select(DbProjectorScreen)
        .filter_by(party_id=party_id)
        .order_by(func.lower(DbProjectorScreen.name))
        .execution_options(populate_existing=True)
    ).all()
    return [_to_screen(db_screen) for db_screen in db_screens]


def find_screen_by_slug(party_id: PartyID, slug: str) -> ProjectorScreen | None:
    """Return the party's screen with that slug, or `None`."""
    return _find(party_id, DbProjectorScreen.slug == slug)


def find_screen(
    party_id: PartyID, screen_id: ProjectorScreenID
) -> ProjectorScreen | None:
    """Return the party's screen with that ID, or `None`."""
    return _find(party_id, DbProjectorScreen.id == screen_id)


def insert_screen_flush(screen: ProjectorScreen) -> None:
    """Add the screen; the caller commits."""
    db.session.add(
        DbProjectorScreen(
            screen.id,
            screen.party_id,
            screen.slug,
            screen.name,
            created_at=screen.created_at,
            updated_at=screen.updated_at,
            updated_by=screen.updated_by,
            revision=screen.revision,
            **_settings_values(screen.settings),
        )
    )
    db.session.flush()


def update_screen_flush(
    party_id: PartyID,
    screen_id: ProjectorScreenID,
    *,
    expected_revision: int,
    name: str | None = None,
    settings: ScreenSettings | None = None,
    updated_at: datetime,
    updated_by: UserID,
) -> ProjectorScreen | None:
    """Change the screen if it still has the expected revision."""
    values: dict[str, Any] = {
        'revision': expected_revision + 1,
        'updated_at': updated_at,
        'updated_by': updated_by,
    }
    if name is not None:
        values['name'] = name
    if settings is not None:
        values |= _settings_values(settings)

    result = db.session.execute(
        update(DbProjectorScreen)
        .where(
            DbProjectorScreen.id == screen_id,
            DbProjectorScreen.party_id == party_id,
            DbProjectorScreen.revision == expected_revision,
        )
        .values(**values)
    )
    if cast(CursorResult, result).rowcount != 1:
        return None

    return find_screen(party_id, screen_id)


def delete_screen_flush(
    party_id: PartyID, screen_id: ProjectorScreenID
) -> bool:
    """Delete the screen and tell if there was one."""
    result = db.session.execute(
        delete(DbProjectorScreen).where(
            DbProjectorScreen.id == screen_id,
            DbProjectorScreen.party_id == party_id,
        )
    )
    return cast(CursorResult, result).rowcount == 1


def get_log_entries(
    party_id: PartyID, event_types: Collection[str], limit: int
) -> list[TournamentLogEntry]:
    """Return the newest log entries of these types for the party."""
    db_entries = db.session.scalars(
        select(DbTournamentLogEntry)
        .where(
            DbTournamentLogEntry.event_type.in_(event_types),
            DbTournamentLogEntry.data['party_id'].astext == party_id,
        )
        .order_by(
            DbTournamentLogEntry.occurred_at.desc(),
            DbTournamentLogEntry.id.desc(),
        )
        .limit(limit)
    ).all()
    return [
        TournamentLogEntry(
            id=db_entry.id,
            occurred_at=db_entry.occurred_at,
            event_type=db_entry.event_type,
            tournament_id=db_entry.tournament_id,
            initiator_id=db_entry.initiator_id,
            data=db_entry.data.copy(),
        )
        for db_entry in db_entries
    ]


def get_completion_log_times(
    tournament_ids: Collection[TournamentID],
) -> dict[TournamentID, datetime]:
    """Return when each tournament was last logged as completed (UTC)."""
    if not tournament_ids:
        return {}

    rows = db.session.execute(
        select(
            DbTournamentLogEntry.tournament_id,
            func.max(DbTournamentLogEntry.occurred_at),
        )
        .where(
            DbTournamentLogEntry.tournament_id.in_(tournament_ids),
            DbTournamentLogEntry.event_type == 'tournament-status-changed',
            DbTournamentLogEntry.data['new_status'].astext == 'COMPLETED',
        )
        .group_by(DbTournamentLogEntry.tournament_id)
    ).all()

    return {
        tournament_id: occurred_at.astimezone(UTC)
        for tournament_id, occurred_at in rows
    }


def _find(party_id: PartyID, criterion) -> ProjectorScreen | None:
    db_screen = db.session.scalars(
        select(DbProjectorScreen)
        .where(DbProjectorScreen.party_id == party_id, criterion)
        .execution_options(populate_existing=True)
    ).one_or_none()
    return None if db_screen is None else _to_screen(db_screen)


def _settings_values(settings: ScreenSettings) -> dict[str, Any]:
    ids = settings.tournament_ids
    return {
        'mode': settings.mode.value,
        'tournament_ids': None if ids is None else [str(i) for i in ids],
        'views': [view.value for view in settings.views],
        'seconds_per_view': settings.seconds_per_view,
        'bracket_tournament_id': settings.bracket_tournament_id,
    }


def _to_screen(db_screen: DbProjectorScreen) -> ProjectorScreen:
    ids = db_screen.tournament_ids
    known_views = {view.value for view in ScreenView}
    return ProjectorScreen(
        id=db_screen.id,
        party_id=db_screen.party_id,
        slug=db_screen.slug,
        name=db_screen.name,
        settings=ScreenSettings(
            mode=ScreenMode(db_screen.mode),
            tournament_ids=None
            if ids is None
            else tuple(TournamentID(UUID(i)) for i in ids),
            views=tuple(
                ScreenView(v) for v in db_screen.views if v in known_views
            ),
            seconds_per_view=db_screen.seconds_per_view,
            bracket_tournament_id=db_screen.bracket_tournament_id,
        ),
        revision=db_screen.revision,
        created_at=db_screen.created_at,
        updated_at=db_screen.updated_at,
        updated_by=db_screen.updated_by,
    )
