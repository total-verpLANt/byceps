"""
tests.integration.services.projector.test_admin_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from byceps.services.announcement import announcement_service
from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementPriority,
    DisplayMode,
    Origin,
)
from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.orga_team import orga_team_service
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.projector import projector_show_service
from byceps.services.projector.models import Orientation, ProjectorShowItem
from byceps.services.site.models import SiteID

from tests.helpers import create_site, generate_token, log_in_user


BASE_URL = 'http://admin.acmecon.test'
ALL_PERMISSIONS = {
    'admin.access',
    'projector.view',
    'projector.manage',
    'announcement.purge_texts',
    'announcement.view_log',
}
TABS = ('over', 'screens', 'news', 'tpl', 'log')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(ALL_PERMISSIONS)
    log_in_user(user.id)
    return user


@pytest.fixture
def client(admin_app, make_client, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def make_orga_party(make_brand, admin):
    def _wrapper(*, ends_in: timedelta = timedelta(days=3), site: bool = True):
        now = datetime.utcnow()
        brand = make_brand()
        party = party_service.create_party(
            PartyID(generate_token()),
            brand,
            generate_token(),
            now - timedelta(days=90),
            now + ends_in,
        )
        team = orga_team_service.create_team(party.id, generate_token())
        orga_team_service.create_membership(team.id, admin.id, None)
        if site:
            token = generate_token()
            create_site(
                SiteID(token),
                brand.id,
                server_name=f'{token}.test'.lower(),
                party_id=party.id,
            )
        return party

    return _wrapper


@pytest.fixture
def party(make_orga_party):
    return make_orga_party()


def url(party, path: str = '') -> str:
    return f'{BASE_URL}/projector/parties/{party.id}{path}'


def make_screen(party, admin, name='Stage'):
    return tournament_projector_service.create_screen(
        party.id, name, initiator_id=admin.id
    ).unwrap()


def make_show(party, admin, name='Foyer', keys=()):
    show = projector_show_service.create_show(
        party.id,
        name,
        orientation=Orientation.landscape,
        initiator_id=admin.id,
    ).unwrap()
    if not keys:
        return show

    return projector_show_service.update_show(
        party.id,
        show.id,
        name=show.name,
        orientation=show.orientation,
        announcements_only=False,
        items=[ProjectorShowItem(source_key=k, seconds=20) for k in keys],
        expected_revision=show.revision,
        initiator_id=admin.id,
    ).unwrap()


def make_vanished_show(party, admin):
    """Return a show with one present and one vanished screen."""
    kept = make_screen(party, admin, 'Stage')
    gone = make_screen(party, admin, 'Old hall')
    show = make_show(
        party,
        admin,
        keys=(f'tournament:{kept.slug}', f'tournament:{gone.slug}'),
    )
    tournament_projector_service.delete_screen(
        party.id, gone.id, initiator_id=admin.id
    ).unwrap()
    return show, kept, gone


def make_message(party, admin, **overrides):
    now = datetime.utcnow()
    values = {
        'origin': Origin.projector,
        'title': 'Parking',
        'highlight': '',
        'body': 'Keep the gate clear.',
        'screen_text': '',
        'category': AnnouncementCategory.orga,
        'priority': AnnouncementPriority.normal,
        'sensitive': False,
        'in_guest_feed': False,
        'screen_keys': (),
        'all_screens': True,
        'display_mode': DisplayMode.fullscreen,
        'banner_at_top': False,
        'accent': Accent.orange,
        'is_draft': False,
        'publish_at': now,
        'expires_at': now + timedelta(hours=2),
        'pinned_until': None,
        'hide_after_expiry': False,
    }
    return announcement_service.create_announcement(
        party.id,
        AnnouncementDraft(**(values | overrides)),
        initiator_id=admin.id,
        module=Origin.projector,
    ).unwrap()


def show_form(show, *keys, **overrides) -> dict:
    return {
        'name': show.name,
        'orientation': show.orientation.value,
        'content': 'screens',
        'item_key': list(keys),
        'item_seconds': ['20'] * len(keys),
        'add_key': '',
        'expected_revision': str(show.revision),
    } | overrides


def saved_keys(party, show) -> list[str]:
    found = projector_show_service.find_show(party.id, show.id)
    return [i.source_key for i in found.items]


def test_every_tab_renders_with_a_vanished_source(client, party, admin):
    show, _, _ = make_vanished_show(party, admin)
    make_message(party, admin, title='Move your car')

    expected = {
        'over': 'Move your car',
        'screens': 'Single fullscreen announcements',
        'news': 'Move your car',
        'tpl': 'Bitte umparken',
        'log': 'Move your car',
    }
    for tab in TABS:
        response = client.get(url(party, f'?tab={tab}'))
        assert response.status_code == 200, tab
        assert expected[tab] in response.get_data(as_text=True), tab

    response = client.get(url(party, f'/shows/{show.id}'))
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert html.count('No longer exists') == 1
    assert 'Former tournament screen' in html


def test_party_without_screens_and_site_renders(client, make_orga_party, admin):
    party = make_orga_party(site=False)

    for tab in TABS:
        assert client.get(url(party, f'?tab={tab}')).status_code == 200, tab

    show = make_show(party, admin)
    for path in ('', f'/shows/{show.id}'):
        response = client.get(url(party, path))
        html = response.get_data(as_text=True)
        assert response.status_code == 200, path
        assert 'No site serves this party' in html, path
        assert '<iframe' not in html, path


def test_link_and_embed_dialogs_show_the_site_address(client, party, admin):
    screen = make_screen(party, admin)
    message = make_message(party, admin)
    show = make_show(party, admin)
    banner = make_message(party, admin, display_mode=DisplayMode.banner)

    for query, path in (
        (f'source=tournament:{screen.slug}', f'/screens/{screen.slug}'),
        (f'source=show:{show.slug}', f'/projector/shows/{show.slug}'),
        (f'message={message.id}', f'/projector/messages/{message.id}'),
    ):
        link = client.get(url(party, f'?dialog=link&{query}'))
        html = link.get_data(as_text=True)
        assert link.status_code == 200, query
        assert '<dialog' in html, query
        textarea = html.split('readonly>')[1].split('</textarea>')[0]
        assert textarea.startswith('https://'), query
        assert textarea.endswith(path), query

        embed = client.get(url(party, f'?dialog=embed&{query}'))
        html = embed.get_data(as_text=True)
        assert '&lt;iframe src=&#34;https://' in html, query

    for query in (
        'source=tournament:nope',
        f'message={banner.id}',
        f'message={uuid4()}',
        'message=nonsense',
    ):
        response = client.get(url(party, f'?dialog=link&{query}'))
        assert response.status_code == 404, query


def test_show_is_created_and_deleted(client, party, admin):
    response = client.post(
        url(party, '/shows'),
        data={'name': 'Entrance', 'orientation': 'portrait'},
    )

    assert response.status_code == 302
    (show,) = projector_show_service.get_shows_for_party(party.id)
    assert (show.name, show.orientation) == ('Entrance', Orientation.portrait)
    assert response.location.endswith(f'/shows/{show.id}')

    dialog = client.get(url(party, f'/shows/{show.id}?dialog=delete-show'))
    assert 'gets no messages any more' in dialog.get_data(as_text=True)

    response = client.post(url(party, f'/shows/{show.id}/delete'))
    assert response.status_code == 302
    assert projector_show_service.get_shows_for_party(party.id) == []


def test_refused_new_show_keeps_the_typed_name(client, party):
    typed = 'x' * 41

    response = client.post(
        url(party, '/shows'),
        data={'name': typed, 'orientation': 'landscape'},
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert '<dialog' in html
    assert f'value="{typed}"' in html
    assert projector_show_service.get_shows_for_party(party.id) == []


def test_order_is_saved(client, party, admin):
    a, b, c = (
        f'tournament:{make_screen(party, admin, name).slug}'
        for name in ('One', 'Two', 'Three')
    )
    show = make_show(party, admin, keys=(a, b))

    def post(*keys, **overrides):
        current = projector_show_service.find_show(party.id, show.id)
        response = client.post(
            url(party, f'/shows/{show.id}'),
            data=show_form(current, *keys, **overrides),
        )
        assert response.status_code == 302
        return saved_keys(party, show)

    assert post(a, b, op='down:0') == [b, a]
    assert post(b, a, op='up:1') == [a, b]
    assert post(a, b, add_key=c) == [a, b, c]
    assert post(a, b, c, op='remove:1') == [a, c]
    assert post(c, a) == [c, a]
    assert post(c, a, op='up:0') == [c, a]

    page = client.get(url(party, f'/shows/{show.id}')).get_data(as_text=True)
    assert page.index(f'name="item_key" value="{c}"') < page.index(
        f'name="item_key" value="{a}"'
    )


def test_vanished_item_survives_a_save(client, party, admin):
    show, kept, gone = make_vanished_show(party, admin)
    keys = [f'tournament:{kept.slug}', f'tournament:{gone.slug}']

    response = client.post(
        url(party, f'/shows/{show.id}'),
        data=show_form(show, *keys, content='announcements'),
    )

    assert response.status_code == 302
    saved = projector_show_service.find_show(party.id, show.id)
    assert saved.announcements_only
    assert saved_keys(party, show) == keys


@pytest.mark.parametrize(
    ('overrides', 'message'),
    [
        ({'expected_revision': '99'}, 'changed in the meantime'),
        ({'item_seconds': ['4']}, '5 to 300 seconds'),
        ({'item_seconds': ['soon']}, '5 to 300 seconds'),
        ({'add_key': 'tournament:nope'}, 'The screen does not exist.'),
        ({'orientation': 'round'}, 'Please check your input.'),
    ],
)
def test_refused_save_keeps_typed_values(
    client, party, admin, overrides, message
):
    key = f'tournament:{make_screen(party, admin).slug}'
    show = make_show(party, admin, keys=(key,))

    response = client.post(
        url(party, f'/shows/{show.id}'),
        data=show_form(show, key, name='Typed name', **overrides),
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert message in html
    assert 'value="Typed name"' in html
    saved = projector_show_service.find_show(party.id, show.id)
    assert (saved.name, saved.revision) == (show.name, show.revision)


def test_permission_is_enough_without_an_orga_team(
    admin_app, make_client, make_admin, party
):
    outsider = make_admin(ALL_PERMISSIONS)
    log_in_user(outsider.id)
    outsider_client = make_client(admin_app, user_id=outsider.id)

    response = outsider_client.post(
        url(party, '/shows'),
        data={'name': 'Typed', 'orientation': 'landscape'},
    )

    assert response.status_code == 302
    shows = projector_show_service.get_shows_for_party(party.id)
    assert [s.name for s in shows] == ['Typed']


def test_reader_sees_no_write_controls(
    admin_app, make_client, make_admin, party, admin
):
    show = make_show(party, admin)
    reader = make_admin(
        {'admin.access', 'projector.view', 'announcement.view_log'}
    )
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    for tab in TABS:
        response = reader_client.get(url(party, f'?tab={tab}&dialog=new-show'))
        html = response.get_data(as_text=True)
        assert response.status_code == 200, tab
        assert '<dialog' not in html, tab
        assert 'dialog=new-show' not in html, tab
        assert f'/shows/{show.id}' not in html, tab
        assert 'purge-texts' not in html, tab

    assert reader_client.get(url(party, f'/shows/{show.id}')).status_code == 403


def test_page_needs_the_view_permission(
    admin_app, make_client, make_admin, party
):
    user = make_admin({'admin.access'})
    log_in_user(user.id)
    other_client = make_client(admin_app, user_id=user.id)

    for tab in TABS:
        response = other_client.get(url(party, f'?tab={tab}'))
        assert response.status_code == 403, tab


POST_PATHS = ['/shows', '/shows/{id}', '/shows/{id}/delete']


def test_post_table_lists_every_post_route(admin_app):
    rules = [
        rule
        for rule in admin_app.url_map.iter_rules()
        if rule.endpoint.startswith('projector_admin.show_')
        and 'POST' in rule.methods
    ]

    assert len(rules) == len(POST_PATHS)


@pytest.mark.parametrize('path', POST_PATHS)
def test_post_without_permission_is_forbidden(
    admin_app, make_client, make_admin, party, admin, path
):
    show = make_show(party, admin)
    reader = make_admin({'admin.access', 'projector.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    response = reader_client.post(
        url(party, path.format(id=show.id)),
        data={'name': 'Typed', 'orientation': 'landscape'},
    )

    assert response.status_code == 403
    assert projector_show_service.get_shows_for_party(party.id) == [show]


def test_show_of_another_party_is_not_found(client, make_orga_party, admin):
    party, other = make_orga_party(), make_orga_party()
    foreign = make_show(other, admin)
    message = make_message(other, admin)
    path = f'/shows/{foreign.id}'

    assert client.get(url(party, path)).status_code == 404
    response = client.post(url(party, path), data=show_form(foreign))
    assert response.status_code == 404
    assert client.post(url(party, f'{path}/delete')).status_code == 404
    for query in (f'source=show:{foreign.slug}', f'message={message.id}'):
        response = client.get(url(party, f'?dialog=link&{query}'))
        assert response.status_code == 404, query
    assert projector_show_service.find_show(other.id, foreign.id) == foreign


def test_overdue_purge_is_reminded(client, make_orga_party, admin):
    # The message keeps its text long after the party has ended.
    party = make_orga_party(ends_in=timedelta(days=-60))
    make_message(party, admin)

    response = client.get(url(party, '?tab=screens'))

    assert f'/onsite/parties/{party.id}/purge-texts' in response.get_data(
        as_text=True
    )


def test_more_menu_links_the_page(client, party):
    response = client.get(f'{BASE_URL}/more/parties/{party.id}')

    assert response.status_code == 200
    assert f'/projector/parties/{party.id}' in response.get_data(as_text=True)


def test_unknown_party_is_not_found(client):
    response = client.get(f'{BASE_URL}/projector/parties/nope')

    assert response.status_code == 404
