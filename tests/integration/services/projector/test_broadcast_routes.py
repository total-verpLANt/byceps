"""
tests.integration.services.projector.test_broadcast_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta

from flask_babel import format_time
import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.announcement import (
    announcement_repository,
    announcement_service,
    announcement_template_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    to_local_input,
)
from byceps.services.announcement.dbmodels import DbAnnouncement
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
from byceps.services.site.models import SiteID

from tests.helpers import create_site, generate_token, log_in_user
from tests.integration.services.announcement.conftest import expire


BASE_URL = 'http://admin.acmecon.test'
PERMISSIONS = {'admin.access', 'projector.view', 'announcement.publish'}


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(PERMISSIONS)
    log_in_user(user.id)
    return user


@pytest.fixture
def client(admin_app, make_client, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def site_of():
    return {}


@pytest.fixture(scope='module')
def make_orga_party(make_brand, admin, site_of):
    def _wrapper(*, ends_in: timedelta = timedelta(days=3)):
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
        token = generate_token()
        site_of[party.id] = f'{token}.test'.lower()
        create_site(
            SiteID(token.lower()),
            brand.id,
            server_name=site_of[party.id],
            party_id=party.id,
        )
        return party

    return _wrapper


@pytest.fixture
def party(make_orga_party):
    return make_orga_party()


@pytest.fixture
def screen(party, admin):
    created = tournament_projector_service.create_screen(
        party.id, 'Stage', initiator_id=admin.id
    ).unwrap()
    return f'tournament:{created.slug}'


def url(party, path: str) -> str:
    return f'{BASE_URL}/projector/parties/{party.id}{path}'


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


def form(*keys, **overrides) -> dict:
    return {
        'title': 'Move your car',
        'highlight': 'B-XY 123',
        'body': 'The gate is blocked.',
        'mode': 'banner',
        'at_top': '',
        'accent': 'blue',
        'minutes': '10',
        'shown_minutes': '',
        'seconds': '15',
        'all_screens': '',
        'screen_key': list(keys),
        'reach': 'none',
        'start': '',
    } | overrides


def found(party, message_id):
    return announcement_repository.find_announcement(party.id, message_id)


def messages(party):
    return announcement_repository.get_announcements_for_party(party.id)


def test_editor_and_tabs_render(client, party, admin, screen):
    message = make_message(party, admin)

    for path in (
        '/broadcasts/new',
        f'/broadcasts/{message.id}',
        '/templates/edit',
        '/templates/edit?tpl=builtin:move-car',
        '/broadcasts/new?tpl=builtin:move-car',
        f'/broadcasts/new?again={message.id}',
        '?tab=news',
        '?tab=news&status=ended',
        f'?tab=news&dialog=end&message={message.id}',
        '?tab=tpl',
    ):
        assert client.get(url(party, path)).status_code == 200, path

    html = client.get(url(party, '/broadcasts/new')).get_data(as_text=True)
    assert 'projector_banner.js' in html
    assert 'name="reach" value="none" checked' in html


def test_template_with_personal_details_keeps_website_off(
    client, party, screen
):
    response = client.post(
        url(party, '/broadcasts'),
        data=form(screen, action='load-template', template='builtin:move-car'),
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'value="Bitte umparken"' in html
    assert 'name="sensitive" value="1" checked' in html
    assert 'name="reach" value="none" checked' in html
    assert messages(party) == []


def test_review_releases_nothing(client, party, screen):
    response = client.post(
        url(party, '/broadcasts'), data=form(screen, action='review')
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert '<dialog' in html
    assert f'name="screen_key" value="{screen}"' in html
    assert messages(party) == []

    response = client.post(url(party, '/broadcasts/release'), data=form(screen))
    assert response.status_code == 302
    (released,) = messages(party)
    assert released.screen_keys == (screen,)
    assert not released.in_guest_feed
    assert not released.is_draft


@pytest.mark.parametrize('reach', ['feed', 'pin'])
def test_sensitive_message_needs_a_confirmation_for_the_feed(
    client, party, screen, reach
):
    data = form(screen, sensitive='1', reach=reach)

    response = client.post(url(party, '/broadcasts/release'), data=data)

    assert response.status_code == 422
    assert 'Please confirm that the personal details' in response.get_data(
        as_text=True
    )
    assert messages(party) == []

    response = client.post(
        url(party, '/broadcasts/release'),
        data=data | {'confirm_sensitive': '1'},
    )
    assert response.status_code == 302
    (released,) = messages(party)
    assert released.in_guest_feed


def test_sensitive_screen_only_message_needs_no_confirmation(
    client, party, screen
):
    response = client.post(
        url(party, '/broadcasts/release'), data=form(screen, sensitive='1')
    )

    assert response.status_code == 302


def test_publish_of_a_sensitive_draft_needs_the_confirmation(
    client, party, screen
):
    response = client.post(
        url(party, '/broadcasts'),
        data=form(screen, sensitive='1', reach='feed', action='draft'),
    )
    assert response.status_code == 302
    (draft,) = messages(party)
    assert draft.is_draft

    data = form(
        screen,
        sensitive='1',
        reach='feed',
        expected_revision=str(draft.revision),
        shown_minutes='10',
    )
    path = f'/broadcasts/{draft.id}/release'
    response = client.post(url(party, path), data=data)

    assert response.status_code == 422
    assert found(party, draft.id) == draft

    response = client.post(
        url(party, path), data=data | {'confirm_sensitive': '1'}
    )
    assert response.status_code == 302
    assert not found(party, draft.id).is_draft


def test_running_version_stays_until_release(client, party, admin, screen):
    message = make_message(party, admin)
    data = form(
        screen,
        title='New headline',
        expected_revision=str(message.revision),
    )

    response = client.post(
        url(party, f'/broadcasts/{message.id}'),
        data=data | {'action': 'review'},
    )
    assert response.status_code == 200
    assert found(party, message.id) == message

    response = client.post(
        url(party, f'/broadcasts/{message.id}'),
        data=data | {'action': 'draft'},
    )
    assert response.status_code == 422
    assert found(party, message.id) == message

    response = client.post(
        url(party, f'/broadcasts/{message.id}/release'), data=data
    )
    assert response.status_code == 302
    assert found(party, message.id).title == 'New headline'


def test_review_of_a_stale_revision_is_refused(client, party, admin, screen):
    message = make_message(party, admin)
    data = form(screen, expected_revision=str(message.revision + 1))

    response = client.post(
        url(party, f'/broadcasts/{message.id}'),
        data=data | {'action': 'review'},
    )

    assert response.status_code == 422
    assert announcement_service.STALE_ERROR in response.get_data(as_text=True)


def test_second_try_after_a_conflict_can_be_released(
    client, party, admin, screen
):
    message = make_message(
        party, admin, expires_at=datetime.utcnow() + timedelta(hours=9)
    )
    path = url(party, f'/broadcasts/{message.id}/release')
    data = form(
        screen,
        minutes='120',
        shown_minutes='120',
        expected_revision=str(message.revision + 1),
    )

    refused = client.post(path, data=data).get_data(as_text=True)

    revision = f'name="expected_revision" value="{message.revision}"'
    assert revision in refused
    assert 'name="shown_minutes" value=""' in refused
    data |= {
        'expected_revision': str(message.revision),
        'shown_minutes': '',
    }
    assert client.post(path, data=data).status_code == 302
    # The form showed two hours.
    duration = found(party, message.id).expires_at - datetime.utcnow()
    assert timedelta(minutes=119) < duration <= timedelta(minutes=120)


@pytest.mark.parametrize(
    ('shown', 'expected'),
    [
        ('180', timedelta(hours=2)),
        # The pin ended between review and release.
        ('3', timedelta(minutes=3)),
    ],
)
def test_duration_after_the_pin_has_ended(
    client, party, admin, screen, shown, expected
):
    now = datetime.utcnow()
    message = make_message(party, admin, pinned_until=now + timedelta(hours=1))
    db.session.execute(
        update(DbAnnouncement)
        .filter_by(id=message.id)
        .values(
            publish_at=now - timedelta(hours=1),
            pinned_until=now - timedelta(minutes=1),
        )
    )
    db.session.commit()

    response = client.post(
        url(party, f'/broadcasts/{message.id}/release'),
        data=form(
            screen,
            minutes=shown,
            shown_minutes=shown,
            expected_revision=str(message.revision),
        ),
    )

    assert response.status_code == 302
    left = found(party, message.id).expires_at - now
    assert abs(left - expected) < timedelta(seconds=30)


def test_new_start_of_a_running_message_is_not_dropped(
    client, party, admin, screen
):
    message = make_message(party, admin)
    start = datetime.utcnow() + timedelta(hours=5)

    response = client.post(
        url(party, f'/broadcasts/{message.id}/release'),
        data=form(
            screen,
            start='1',
            start_at=to_local_input(start),
            expected_revision=str(message.revision),
        ),
    )

    assert response.status_code == 422
    assert announcement_service.ALREADY_PUBLISHED_ERROR in response.get_data(
        as_text=True
    )
    assert found(party, message.id) == message


def test_old_draft_keeps_its_pin_in_the_editor(client, party, admin):
    saved = datetime.utcnow() - timedelta(minutes=30)
    message = make_message(
        party,
        admin,
        is_draft=True,
        publish_at=saved,
        expires_at=saved + timedelta(minutes=10),
        pinned_until=saved + timedelta(minutes=10),
    )

    html = client.get(url(party, f'/broadcasts/{message.id}')).get_data(
        as_text=True
    )

    assert 'name="reach" value="pin" checked' in html


@pytest.mark.parametrize('path', ['/release', ''])
@pytest.mark.parametrize('action', ['review', 'draft'])
def test_text_of_an_ended_message_becomes_a_new_one(
    client, party, admin, screen, path, action
):
    message = make_message(party, admin)
    expire(message)
    before = found(party, message.id)

    response = client.post(
        url(party, f'/broadcasts/{message.id}{path}'),
        data=form(
            screen, action=action, expected_revision=str(message.revision)
        ),
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert 'This announcement has ended in the meantime.' in html
    assert 'value="Move your car"' in html
    assert f'/broadcasts/{message.id}' not in html.split('<form')[-1]
    assert found(party, message.id) == before


def test_times_of_a_pin_that_ends_before_the_message(
    admin_app, client, party, admin, screen
):
    now = datetime.utcnow()
    message = make_message(
        party,
        admin,
        expires_at=now + timedelta(hours=10),
        pinned_until=now + timedelta(minutes=30),
    )
    data = form(
        screen,
        minutes='30',
        shown_minutes='30',
        reach='pin',
        expected_revision=str(message.revision),
    )

    review = client.post(
        url(party, f'/broadcasts/{message.id}'),
        data=data | {'action': 'review'},
    ).get_data(as_text=True)
    with admin_app.test_request_context():
        pin_end = format_time(message.pinned_until, 'short')
        message_end = format_time(message.expires_at, 'short')
    dialog = review.split('<dialog')[-1]
    assert pin_end in dialog
    assert message_end not in dialog

    released = client.post(
        url(party, f'/broadcasts/{message.id}/release'),
        data=data | {'reach': 'none'},
    )
    assert released.status_code == 302
    after = found(party, message.id)
    assert after.pinned_until is None
    assert after.expires_at == message.pinned_until


def test_unchanged_duration_keeps_the_stored_times(
    client, party, admin, screen
):
    message = make_message(party, admin)

    response = client.post(
        url(party, f'/broadcasts/{message.id}/release'),
        data=form(
            screen,
            minutes='120',
            shown_minutes='120',
            expected_revision=str(message.revision),
        ),
    )

    assert response.status_code == 302
    saved = found(party, message.id)
    assert saved.publish_at == message.publish_at
    assert saved.expires_at == message.expires_at


@pytest.mark.parametrize(
    ('overrides', 'error'),
    [
        ({'screen_key': ['tournament:nope']}, 'The screen is unknown.'),
        ({'screen_key': []}, 'Please choose at least one screen.'),
        ({'body': '', 'highlight': ''}, 'fill in the headline'),
        ({'minutes': '721'}, '1 to 720 minutes'),
        ({'seconds': 'x'}, '5 to 120 seconds'),
        ({'mode': 'huge'}, 'Please check your input.'),
        (
            {'start': '1', 'start_at': '2020-01-01T10:00'},
            'must be in the future',
        ),
    ],
)
def test_typed_values_survive_a_refusal(
    client, party, screen, overrides, error
):
    data = form(screen, title='Typed headline') | overrides

    for path, extra in (
        ('/broadcasts', {'action': 'review'}),
        ('/broadcasts/release', {}),
    ):
        response = client.post(url(party, path), data=data | extra)
        html = response.get_data(as_text=True)
        assert response.status_code == 422, path
        assert error in html, path
        assert 'value="Typed headline"' in html, path
        assert '<dialog' not in html, path
    assert messages(party) == []


def test_extend_ends_at_party_end(client, make_orga_party, admin):
    party = make_orga_party(ends_in=timedelta(hours=2, minutes=3))
    message = make_message(
        party, admin, expires_at=datetime.utcnow() + timedelta(hours=2)
    )

    def extend(revision):
        return client.post(
            url(party, f'/broadcasts/{message.id}/extend'),
            data={'expected_revision': str(revision), 'tab': 'news'},
        )

    assert extend(message.revision).status_code == 302
    extended = found(party, message.id)
    assert extended.expires_at == party_service.get_party(party.id).ends_at

    response = extend(extended.revision)
    assert response.status_code == 422
    assert announcement_service.PARTY_END_ERROR in response.get_data(
        as_text=True
    )


def test_extend_on_a_stale_revision_is_refused(client, party, admin):
    message = make_message(party, admin)

    response = client.post(
        url(party, f'/broadcasts/{message.id}/extend'),
        data={'expected_revision': str(message.revision + 1)},
    )

    assert response.status_code == 422
    assert found(party, message.id) == message


def test_end_takes_the_message_off_the_screens(client, party, admin):
    message = make_message(party, admin)

    response = client.post(
        url(party, f'/broadcasts/{message.id}/end'),
        data={'expected_revision': str(message.revision)},
    )

    assert response.status_code == 302
    assert not found(party, message.id).all_screens


def test_single_message_link_shows_nothing_after_the_end(
    client, make_site_app, make_client, party, admin, site_of
):
    message = make_message(party, admin)
    guest = make_client(
        make_site_app(site_of[party.id], site_of[party.id].split('.')[0])
    )
    state = f'http://{site_of[party.id]}/projector/messages/{message.id}/state'
    assert guest.get(state).get_json()['message']['title'] == 'Parking'

    client.post(
        url(party, f'/broadcasts/{message.id}/end'),
        data={'expected_revision': str(message.revision)},
    )

    assert guest.get(state).get_json() == {'message': None}


def test_templates_are_saved_and_deleted(client, party, screen):
    response = client.post(
        url(party, '/broadcasts'), data=form(screen, action='template')
    )
    assert response.status_code == 200
    own = announcement_template_service.get_templates(party.id)[-1]
    assert (own.title, own.highlight) == ('Move your car', '')
    assert messages(party) == []

    data = form(template_id=str(own.id), title='Renamed', highlight='42')
    assert client.post(url(party, '/templates'), data=data).status_code == 302
    own = announcement_template_service.get_templates(party.id)[-1]
    assert (own.title, own.highlight) == ('Renamed', '42')

    for data in ({'template_id': str(own.id)}, {'builtin_key': 'move-car'}):
        response = client.post(url(party, '/templates/delete'), data=data)
        assert response.status_code == 302
    titles = [
        t.title for t in announcement_template_service.get_templates(party.id)
    ]
    assert 'Renamed' not in titles
    assert 'Bitte umparken' not in titles


def test_message_of_onsite_is_not_edited_here(client, party, admin):
    message = make_message(party, admin, origin=Origin.onsite)

    for path in ('', '/release', '/delete'):
        response = client.post(
            url(party, f'/broadcasts/{message.id}{path}'),
            data=form(expected_revision=str(message.revision)),
        )
        assert response.status_code == 404, path
    assert found(party, message.id) == message
    assert client.get(url(party, '?tab=news')).status_code == 200


POST_PATHS = [
    '/broadcasts',
    '/broadcasts/release',
    '/broadcasts/{id}',
    '/broadcasts/{id}/release',
    '/broadcasts/{id}/delete',
    '/broadcasts/{id}/extend',
    '/broadcasts/{id}/end',
    '/templates',
    '/templates/delete',
]


def test_post_table_lists_every_post_route(admin_app):
    rules = [
        rule
        for rule in admin_app.url_map.iter_rules()
        if rule.endpoint.startswith(
            ('projector_admin.broadcast_', 'projector_admin.template_')
        )
        and 'POST' in rule.methods
    ]

    assert len(rules) == len(POST_PATHS)


@pytest.mark.parametrize('path', POST_PATHS)
def test_post_without_permission_is_forbidden(
    admin_app, make_client, make_admin, party, admin, path
):
    message = make_message(party, admin)
    reader = make_admin({'admin.access', 'projector.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    response = reader_client.post(
        url(party, path.format(id=message.id)),
        data=form(expected_revision=str(message.revision)),
    )

    assert response.status_code == 403
    assert messages(party) == [message]


def test_message_and_template_of_another_party_are_not_found(
    client, make_orga_party, admin
):
    party, other = make_orga_party(), make_orga_party()
    message = make_message(other, admin)
    template = announcement_template_service.save_template(
        other.id,
        title='Theirs',
        highlight='',
        body='',
        accent=Accent.blue,
        display_mode=DisplayMode.banner,
        minutes=5,
        sensitive=False,
        initiator_id=admin.id,
    ).unwrap()

    for path in (
        f'/broadcasts/{message.id}',
        f'/broadcasts/new?again={message.id}',
        f'?dialog=end&message={message.id}',
        f'/templates/edit?tpl={template.id}',
        f'/broadcasts/new?tpl={template.id}',
    ):
        assert client.get(url(party, path)).status_code == 404, path

    data = form(expected_revision=str(message.revision))
    for suffix in ('', '/release', '/delete', '/extend', '/end'):
        path = f'/broadcasts/{message.id}{suffix}'
        response = client.post(url(party, path), data=data)
        assert response.status_code == 404, path

    for path, extra in (
        ('/templates', {'template_id': str(template.id)}),
        ('/templates/delete', {'template_id': str(template.id)}),
        (
            '/broadcasts',
            {'action': 'load-template', 'template': str(template.id)},
        ),
    ):
        response = client.post(url(party, path), data=form(**extra))
        assert response.status_code == 404, path

    assert found(other, message.id) == message
    assert template in announcement_template_service.get_templates(other.id)


def test_website_preview_of_the_editor(client, party, admin, screen):
    now = datetime.utcnow()
    for title in ('First pin', 'Second pin'):
        make_message(
            party,
            admin,
            title=title,
            in_guest_feed=True,
            pinned_until=now + timedelta(hours=1),
        )

    html = client.get(url(party, '/broadcasts/new')).get_data(as_text=True)

    assert 'projector_fonts.css' in html
    assert 'data-pra-web-switch hidden' in html
    for part in ('data-pra-web="out"', 'data-pra-web="device"'):
        assert part in html
    assert 'data-others="2"' in html
    assert '>All (2)</span>' in html
    assert 'data-with="All (3)"' in html
    assert '2 pinned messages in the strip' in html
    assert 'data-with="3 pinned messages in the strip"' in html
    assert '<span data-pra-own data-pra-own-title hidden>' in html


@pytest.mark.parametrize(
    ('overrides', 'error'),
    [
        ({'title': ''}, 'fill in the headline'),
        ({'body': '', 'highlight': ''}, 'fill in the headline'),
        ({'title': 'x' * 33}, 'must have 1 to 32 characters'),
    ],
)
def test_incomplete_or_long_text_is_refused(
    client, party, screen, overrides, error
):
    response = client.post(
        url(party, '/broadcasts'),
        data=form(screen, action='review', **overrides),
    )

    assert response.status_code == 422
    assert error in response.get_data(as_text=True)


@pytest.mark.parametrize('sensitive', ['1', ''])
def test_release_dialog_focuses_the_confirmation_only(
    client, party, screen, sensitive
):
    response = client.post(
        url(party, '/broadcasts'),
        data=form(screen, action='review', sensitive=sensitive, reach='feed'),
    )

    html = response.get_data(as_text=True)
    assert ('required autofocus' in html) == bool(sensitive)
    assert html.count('autofocus') == bool(sensitive)


def test_new_announcement_takes_the_screen_of_the_overview(
    client, party, admin, screen
):
    tournament_projector_service.create_screen(
        party.id, 'Aula', initiator_id=admin.id
    ).unwrap()
    link = f'/broadcasts/new?screen={screen}'

    html = client.get(url(party, f'?tab=over&screen={screen}')).get_data(
        as_text=True
    )
    assert link in html.replace('%3A', ':')

    html = client.get(url(party, '?tab=news')).get_data(as_text=True)
    assert '/broadcasts/new"' in html


def test_an_unchanged_stored_title_may_stay_long(client, party, admin, screen):
    message = make_message(party, admin)
    title = 'x' * 40
    db.session.execute(
        update(DbAnnouncement)
        .where(DbAnnouncement.id == message.id)
        .values(title=title)
    )
    db.session.commit()
    revision = str(found(party, message.id).revision)

    def release(headline: str):
        return client.post(
            url(party, f'/broadcasts/{message.id}/release'),
            data=form(screen, title=headline, expected_revision=revision),
        )

    refused = release('y' * 40)
    assert refused.status_code == 422
    assert 'must have 1 to 32 characters' in refused.get_data(as_text=True)

    assert release(title).status_code == 302
    assert found(party, message.id).title == title
