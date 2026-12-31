"""
tests.integration.services.projector.test_show_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import pytest

from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.menu_card import menu_card_service
from byceps.services.orga_team import orga_team_service
from byceps.services.projector import projector_show_service as show_service
from byceps.services.projector.models import Orientation, ProjectorShowItem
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


@pytest.fixture()
def orga(make_user, party):
    return _make_orga(make_user, party)


def _make_orga(make_user, party):
    user = make_user()
    team = orga_team_service.create_team(party.id, f'Team {generate_uuid7()}')
    orga_team_service.create_membership(team.id, user.id, None)
    return user


def _create(party, orga, name='Entrance'):
    return show_service.create_show(
        party.id, name, orientation=Orientation.landscape, initiator_id=orga.id
    )


def _update(show, orga, *items, **changes):
    values = {
        'name': show.name,
        'orientation': show.orientation,
        'announcements_only': show.announcements_only,
        'expected_revision': show.revision,
    } | changes
    return show_service.update_show(
        show.party_id,
        show.id,
        items=[ProjectorShowItem(source_key=k, seconds=s) for k, s in items],
        initiator_id=orga.id,
        **values,
    )


def _create_menu(party, title):
    card = menu_card_service.create_card(party.id, title, 'catering').unwrap()
    menu_card_service.set_published(card.id, True).unwrap()
    return card


def test_create_show_starts_empty_and_slug_is_unique_per_party(
    admin_app, make_user, party, other_party, orga
):
    show = _create(party, orga, '  Große   Bühne ').unwrap()

    assert (show.name, show.slug) == ('Große Bühne', 'grosse-buehne')
    assert (show.revision, show.items, show.announcements_only) == (
        1,
        (),
        False,
    )
    assert _create(party, orga, 'Große Bühne').unwrap().slug == (
        'grosse-buehne-2'
    )
    other_orga = _make_orga(make_user, other_party)
    assert _create(other_party, other_orga, 'Große Bühne').unwrap().slug == (
        'grosse-buehne'
    )


@pytest.mark.parametrize(
    ('name', 'error'),
    [
        ('   ', show_service.NAME_MISSING_ERROR),
        ('x' * 41, show_service.NAME_TOO_LONG_ERROR),
        ('a\x00b', show_service.FORBIDDEN_CHARACTER_ERROR),
    ],
)
def test_bad_name_is_refused(admin_app, party, orga, name, error):
    assert _create(party, orga, name).unwrap_err() == error

    show = _create(party, orga).unwrap()
    assert _update(show, orga, name=name).unwrap_err() == error
    assert show_service.find_show(party.id, show.id) == show


def test_show_limit(admin_app, party, orga):
    for _ in range(20):
        _create(party, orga).unwrap()

    assert _create(party, orga).unwrap_err() == (
        show_service.TOO_MANY_SHOWS_ERROR
    )
    assert len(show_service.get_shows_for_party(party.id)) == 20


def test_show_of_another_party_is_unknown(
    admin_app, make_user, party, other_party, orga
):
    show = _create(party, orga).unwrap()
    foreign_orga = _make_orga(make_user, other_party)

    assert show_service.find_show(other_party.id, show.id) is None
    assert show_service.find_show_by_slug(other_party.id, show.slug) is None
    assert show_service.update_show(
        other_party.id,
        show.id,
        name='Taken',
        orientation=Orientation.landscape,
        announcements_only=False,
        items=[],
        expected_revision=1,
        initiator_id=foreign_orga.id,
    ).unwrap_err() == (show_service.UNKNOWN_SHOW_ERROR)
    assert show_service.delete_show(
        other_party.id, show.id, initiator_id=foreign_orga.id
    ).unwrap_err() == (show_service.UNKNOWN_SHOW_ERROR)
    assert show_service.find_show(party.id, show.id) == show


def test_update_replaces_items_and_keeps_the_slug(admin_app, party, orga):
    _create_menu(party, 'Food')
    show = _create(party, orga).unwrap()
    show = _update(show, orga, ('menu:food:landscape', 5)).unwrap()

    changed = _update(
        show,
        orga,
        ('menu:food:portrait', 300),
        ('menu:food:landscape', 20),
        name='Renamed',
        orientation=Orientation.portrait,
        announcements_only=True,
    ).unwrap()

    assert changed == show_service.find_show_by_slug(party.id, 'entrance')
    assert (changed.name, changed.revision) == ('Renamed', 3)
    assert changed.orientation is Orientation.portrait
    assert changed.announcements_only
    assert [(i.source_key, i.seconds) for i in changed.items] == [
        ('menu:food:portrait', 300),
        ('menu:food:landscape', 20),
    ]


@pytest.mark.parametrize(
    ('items', 'error'),
    [
        (
            [('menu:food:landscape', 4)],
            show_service.SECONDS_OUT_OF_RANGE_ERROR,
        ),
        (
            [('menu:food:landscape', 301)],
            show_service.SECONDS_OUT_OF_RANGE_ERROR,
        ),
        (
            [('menu:food:landscape', 10)] * 21,
            show_service.TOO_MANY_ITEMS_ERROR,
        ),
        ([('menu:gone:landscape', 10)], show_service.UNKNOWN_SOURCE_ERROR),
    ],
)
def test_bad_items_are_refused(admin_app, party, orga, items, error):
    _create_menu(party, 'Food')
    show = _create(party, orga).unwrap()

    assert _update(show, orga, *items).unwrap_err() == error
    assert show_service.find_show(party.id, show.id) == show


def test_screen_of_another_party_is_refused(
    admin_app, party, other_party, orga
):
    _create_menu(other_party, 'Foreign')
    show = _create(party, orga).unwrap()

    assert _update(show, orga, ('menu:foreign:landscape', 10)).unwrap_err() == (
        show_service.UNKNOWN_SOURCE_ERROR
    )


def test_show_cannot_contain_a_show(admin_app, party, orga):
    show = _create(party, orga).unwrap()
    other = _create(party, orga, 'Foyer').unwrap()

    for key in f'show:{show.slug}', f'show:{other.slug}':
        assert _update(show, orga, (key, 10)).unwrap_err() == (
            show_service.NESTED_SHOW_ERROR
        )


def test_stale_revision_is_refused(admin_app, party, orga):
    show = _create(party, orga).unwrap()
    current = _update(show, orga, name='First').unwrap()

    assert _update(show, orga, name='Second').unwrap_err() == (
        show_service.STALE_REVISION_ERROR
    )
    assert show_service.find_show(party.id, show.id) == current


def test_missing_source_is_left_out(admin_app, make_user, party, orga):
    tournament_projector_service.create_screen(
        party.id, 'Main Stage', initiator_id=orga.id
    ).unwrap()
    card = _create_menu(party, 'Food')
    show = _create(party, orga).unwrap()
    show = _update(
        show,
        orga,
        ('menu:food:landscape', 10),
        ('tournament:main-stage', 20),
    ).unwrap()

    def playable():
        return [
            (p.source.key, p.source.path, p.seconds)
            for p in show_service.get_playable_items(show)
        ]

    tournament_item = (
        'tournament:main-stage',
        '/lan-tournaments/screens/main-stage',
        20,
    )
    menu_item = ('menu:food:landscape', '/menu/screens/food/landscape', 10)
    assert playable() == [menu_item, tournament_item]

    menu_card_service.set_published(card.id, False).unwrap()

    assert playable() == [tournament_item]

    # The vanished source may stay, but not come into another show.
    changed = _update(
        show,
        orga,
        ('tournament:main-stage', 20),
        ('menu:food:landscape', 30),
    ).unwrap()
    assert [i.source_key for i in changed.items] == [
        'tournament:main-stage',
        'menu:food:landscape',
    ]
    fresh = _create(party, orga, 'Fresh').unwrap()
    assert _update(fresh, orga, ('menu:food:landscape', 10)).unwrap_err() == (
        show_service.UNKNOWN_SOURCE_ERROR
    )

    menu_card_service.set_published(card.id, True).unwrap()

    assert len(show_service.get_playable_items(changed)) == 2


def test_delete_show(admin_app, party, orga):
    _create_menu(party, 'Food')
    show = _create(party, orga).unwrap()
    show = _update(show, orga, ('menu:food:landscape', 10)).unwrap()

    deleted = show_service.delete_show(
        party.id, show.id, initiator_id=orga.id
    ).unwrap()

    assert deleted == show
    assert show_service.get_shows_for_party(party.id) == []
