import pytest

from byceps.database import db
from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.menu_card import menu_card_service
from byceps.services.projector import screen_source_service
from byceps.services.projector.dbmodels import DbProjectorShow
from byceps.services.projector.models import Orientation, ScreenKind
from byceps.util.uuid import generate_uuid7


@pytest.fixture()
def brand(make_brand):
    return make_brand()


@pytest.fixture()
def party(make_party, brand):
    return make_party(brand)


@pytest.fixture()
def other_party(make_party, brand):
    return make_party(brand)


def _create_screen(party, user, name):
    return tournament_projector_service.create_screen(
        party.id, name, initiator_id=user.id
    ).unwrap()


def _create_menu(party, title, *, published):
    card = menu_card_service.create_card(party.id, title, 'catering').unwrap()
    if published:
        menu_card_service.set_published(card.id, True).unwrap()


def _create_show(party, slug, orientation, *, announcements_only):
    db.session.add(
        DbProjectorShow(
            generate_uuid7(),
            party.id,
            slug,
            slug.title(),
            orientation,
            announcements_only,
            1,
        )
    )
    db.session.commit()


def test_get_sources_lists_tournament_and_menu_screens(
    admin_app, make_user, party, other_party
):
    user = make_user()
    _create_screen(party, user, 'Main Stage')
    _create_screen(other_party, user, 'Elsewhere')
    _create_menu(party, 'Food', published=True)
    _create_menu(party, 'Draft', published=False)
    _create_menu(other_party, 'Foreign', published=True)

    sources = screen_source_service.get_sources(party.id)

    assert [
        (s.key, s.title, s.kind, s.orientation, s.path) for s in sources
    ] == [
        (
            'tournament:main-stage',
            'Main Stage',
            ScreenKind.tournament,
            Orientation.landscape,
            '/lan-tournaments/screens/main-stage',
        ),
        (
            'menu:food:landscape',
            'Food',
            ScreenKind.menu,
            Orientation.landscape,
            '/menu/screens/food/landscape',
        ),
        (
            'menu:food:portrait',
            'Food',
            ScreenKind.menu,
            Orientation.portrait,
            '/menu/screens/food/portrait',
        ),
    ]


def test_get_sources_lists_the_shows_of_the_party(
    admin_app, party, other_party
):
    _create_show(party, 'entrance', 'portrait', announcements_only=True)
    _create_show(other_party, 'foyer', 'landscape', announcements_only=False)

    [show] = screen_source_service.get_sources(party.id)

    assert (show.key, show.title, show.kind) == (
        'show:entrance',
        'Entrance',
        ScreenKind.show,
    )
    assert show.orientation is Orientation.portrait
    assert show.path == '/projector/shows/entrance'
    assert show.announcements_only

    assert screen_source_service.is_known_key(party.id, 'show:entrance')
    assert not screen_source_service.is_known_key(party.id, 'show:foyer')


def test_get_sources_skips_absent_modules(
    admin_app, make_user, party, monkeypatch
):
    _create_screen(party, make_user(), 'Main Stage')
    _create_menu(party, 'Food', published=True)
    monkeypatch.setattr(screen_source_service, 'find_spec', lambda name: None)

    assert screen_source_service.get_sources(party.id) == []
