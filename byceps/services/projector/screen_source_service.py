"""
byceps.services.projector.screen_source_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The screens of a party that a show can play and a message can target.
"""

from importlib.util import find_spec

from sqlalchemy import select

from byceps.database import db
from byceps.services.party.models import PartyID

from .dbmodels import DbProjectorShow
from .models import Orientation, ScreenKind, ScreenSource


def get_sources(party_id: PartyID) -> list[ScreenSource]:
    """Return the party's tournament screens, menu screens, and shows."""
    return [
        *_get_tournament_sources(party_id),
        *_get_menu_sources(party_id),
        *_get_show_sources(party_id),
    ]


def is_known_key(party_id: PartyID, key: str) -> bool:
    """Return `True` if the party has a screen with that key."""
    return any(source.key == key for source in get_sources(party_id))


def _is_installed(package: str) -> bool:
    return find_spec(f'byceps.services.{package}') is not None


def _get_tournament_sources(party_id: PartyID) -> list[ScreenSource]:
    if not _is_installed('lan_tournament'):
        return []

    from byceps.services.lan_tournament import tournament_projector_service

    return [
        ScreenSource(
            key=f'tournament:{screen.slug}',
            title=screen.name,
            kind=ScreenKind.tournament,
            orientation=Orientation.landscape,
            path=f'/lan-tournaments/screens/{screen.slug}',
        )
        for screen in tournament_projector_service.get_screens_for_party(
            party_id
        )
    ]


def _get_menu_sources(party_id: PartyID) -> list[ScreenSource]:
    if not _is_installed('menu_card'):
        return []

    from byceps.services.menu_card import menu_card_service

    return [
        ScreenSource(
            key=f'menu:{card.slug}:{orientation.value}',
            title=card.title,
            kind=ScreenKind.menu,
            orientation=orientation,
            path=f'/menu/screens/{card.slug}/{orientation.value}',
        )
        for card in menu_card_service.get_published_cards_for_party(party_id)
        for orientation in Orientation
    ]


def _get_show_sources(party_id: PartyID) -> list[ScreenSource]:
    shows = db.session.scalars(
        select(DbProjectorShow)
        .filter_by(party_id=party_id)
        .order_by(DbProjectorShow.name, DbProjectorShow.slug)
    ).all()

    return [
        ScreenSource(
            key=f'show:{show.slug}',
            title=show.name,
            kind=ScreenKind.show,
            orientation=Orientation(show.orientation),
            path=f'/projector/shows/{show.slug}',
            announcements_only=show.announcements_only,
        )
        for show in shows
    ]
