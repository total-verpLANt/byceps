"""
tests.integration.services.onsite.test_admin_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.announcement import (
    announcement_log_service,
    announcement_purge_service,
    announcement_repository,
    announcement_service,
    display_name_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    CONFIRM_SENSITIVE_ERROR,
    to_local_input,
)
from byceps.services.announcement.dbmodels import (
    DbAnnouncement,
    DbAnnouncementLogEntry,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import (
    Accent,
    AnnouncementCategory,
    AnnouncementDraft,
    AnnouncementLogEntryID,
    AnnouncementPriority,
    DisplayMode,
    Origin,
)
from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.orga_team import orga_team_service
from byceps.services.onsite import onsite_service
from byceps.services.onsite.models import OnsiteMode, ServerKind
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import generate_token, log_in_user
from tests.integration.services.announcement.conftest import expire


BASE_URL = 'http://admin.acmecon.test'
ALL_PERMISSIONS = {
    'admin.access',
    'onsite.view',
    'onsite.manage',
    'announcement.publish',
    'announcement.purge_texts',
    'announcement.view_log',
}
TABS = ('news', 'plan', 'server', 'info', 'set', 'log')


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(ALL_PERMISSIONS)
    log_in_user(user.id)
    return user


@pytest.fixture
def client(admin_app, make_client, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture
def make_orga_party(make_brand, admin):
    def _wrapper(*, ends_in: timedelta = timedelta(days=3)):
        now = datetime.utcnow()
        party = party_service.create_party(
            PartyID(generate_token()),
            make_brand(),
            generate_token(),
            now - timedelta(days=1),
            now + ends_in,
        )
        team = orga_team_service.create_team(party.id, generate_token())
        orga_team_service.create_membership(team.id, admin.id, None)
        return party

    return _wrapper


@pytest.fixture
def party(make_orga_party):
    return make_orga_party()


def url(party, path: str = '') -> str:
    return f'{BASE_URL}/onsite/parties/{party.id}{path}'


def make_message(party, admin, **overrides):
    now = datetime.utcnow()
    values = {
        'origin': Origin.onsite,
        'title': 'Parking',
        'highlight': '',
        'body': 'Keep the gate clear.',
        'screen_text': '',
        'category': AnnouncementCategory.orga,
        'priority': AnnouncementPriority.normal,
        'sensitive': False,
        'in_guest_feed': True,
        'screen_keys': (),
        'all_screens': False,
        'display_mode': DisplayMode.banner,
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
        module=Origin.onsite,
    ).unwrap()


def find(party, a):
    return announcement_repository.find_announcement(party.id, a.id)


def make_entry(party, admin, **overrides):
    now = datetime.utcnow()
    values = {
        'title': 'Quiz',
        'place': 'Stage',
        'starts_at': now + timedelta(hours=1),
        'ends_at': now + timedelta(hours=2),
    }
    return onsite_service.create_entry(
        party.id, initiator_id=admin.id, **(values | overrides)
    ).unwrap()


def make_server(party, admin):
    return onsite_service.create_server(
        party.id,
        name='TeamSpeak',
        address='10.0.0.5:9987',
        kind=ServerKind.voice,
        hidden=False,
        initiator_id=admin.id,
    ).unwrap()


def make_note(party, admin):
    return onsite_service.create_note(
        party.id, title='Help', body='Ask at the desk.', initiator_id=admin.id
    ).unwrap()


def make_tournament(party):
    tournament = tournament_service.create_tournament(
        party.id,
        'Rocket Cup',
        start_time=datetime.utcnow() + timedelta(hours=3),
        contestant_type=ContestantType.SOLO,
    ).unwrap()[0]
    tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    )
    return tournament


def test_every_tab_renders(client, party, admin):
    message = make_message(party, admin, title='Showers until four')
    tournament = make_tournament(party)
    make_entry(party, admin)
    make_entry(party, admin, title='Cup entry', tournament_id=tournament.id)
    make_server(party, admin)
    make_note(party, admin)

    expected = {
        'news': 'Showers until four',
        'plan': 'Rocket Cup',
        'server': '10.0.0.5:9987',
        'info': 'Ask at the desk.',
        'set': 'name_guest_heading',
        'log': 'Showers until four',
    }
    for tab in TABS:
        response = client.get(url(party, f'?tab={tab}'))
        assert response.status_code == 200, tab
        assert expected[tab] in response.get_data(as_text=True), tab

    assert find(party, message) is not None


def test_dialogs_render(client, party, admin):
    a = make_message(party, admin)
    draft = make_message(party, admin, title='Later', is_draft=True)
    tournament = make_tournament(party)
    entry = make_entry(party, admin, tournament_id=tournament.id)
    server = make_server(party, admin)
    note = make_note(party, admin)

    pages = [
        'tab=news&dialog=new',
        *(
            f'tab=news&dialog={name}&id={a.id}'
            for name in ('edit', 'update', 'resolve', 'pin', 'withdraw')
        ),
        f'tab=news&dialog=delete&id={draft.id}',
        'tab=plan&dialog=entry',
        f'tab=plan&dialog=entry&id={entry.id}',
        'tab=server&dialog=server',
        f'tab=server&dialog=server&id={server.id}',
        f'tab=server&dialog=delete-server&id={server.id}',
        'tab=info&dialog=note',
        f'tab=info&dialog=note&id={note.id}',
        f'tab=info&dialog=delete-note&id={note.id}',
    ]
    for query in pages:
        response = client.get(url(party, f'?{query}'))
        assert response.status_code == 200, query
        assert '<dialog' in response.get_data(as_text=True), query


def test_purged_message_and_orphaned_entry_render(
    client, make_orga_party, admin
):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    a = make_message(party, admin, title='Secret plate')
    entry = make_entry(party, admin, tournament_id=make_tournament(party).id)
    tournament_service.delete_tournament(entry.tournament_id)
    announcement_purge_service.purge_texts(
        party, initiator_id=admin.id
    ).unwrap()

    for tab in ('news', 'log', 'plan'):
        response = client.get(url(party, f'?tab={tab}'))
        assert response.status_code == 200, tab
        assert 'Secret plate' not in response.get_data(as_text=True), tab

    assert client.get(url(party, f'?dialog=edit&id={a.id}')).status_code == 404
    response = client.get(url(party, f'?tab=plan&dialog=entry&id={entry.id}'))
    assert response.status_code == 200


def test_reader_sees_no_write_controls(
    admin_app, make_client, make_admin, party, admin
):
    make_message(party, admin)
    make_entry(party, admin)
    make_server(party, admin)
    make_note(party, admin)
    reader = make_admin(
        {'admin.access', 'onsite.view', 'announcement.view_log'}
    )
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)
    base = f'/onsite/parties/{party.id}'

    for tab in TABS:
        response = reader_client.get(url(party, f'?tab={tab}&dialog=new'))
        html = response.get_data(as_text=True)
        assert response.status_code == 200, tab
        assert '<dialog' not in html, tab
        assert 'purge-texts' not in html, tab
        assert 'dialog=new' not in html.split('class="ann-tabs"')[0], tab
        for path in ('entries', 'servers', 'notes'):
            assert f'action="{base}/{path}' not in html, tab
        if tab == 'set':
            assert 'class="ann-prim">' not in html


def test_reader_sees_messages_but_no_action_and_no_dialog(
    admin_app, make_client, make_admin, party, admin
):
    now = datetime.utcnow()
    current = make_message(party, admin, title='Running now')
    draft = make_message(party, admin, title='Still a draft', is_draft=True)
    outdated = make_message(
        party, admin, title='Old screen text', screen_text='Old'
    )
    db.session.execute(
        update(DbAnnouncement)
        .filter_by(id=outdated.id)
        .values(
            all_screens=True,
            screen_text_revision=outdated.text_revision - 1,
            expires_at=now + timedelta(hours=1),
        )
    )
    db.session.commit()
    reader = make_admin({'admin.access', 'onsite.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    for query in (
        '',
        '?dialog=new',
        f'?dialog=edit&id={current.id}',
        f'?dialog=delete&id={draft.id}',
    ):
        response = reader_client.get(url(party, query))
        client_html = response.get_data(as_text=True)
        assert response.status_code == 200, query
        for title in ('Running now', 'Still a draft', 'Old screen text'):
            assert title in client_html, query
        assert 'The screen text is older' in client_html, query
        for forbidden in ('<dialog', 'ann-acts', 'dialog=', '/messages'):
            assert forbidden not in client_html, (query, forbidden)

    writer_client = make_client(admin_app, user_id=admin.id)
    writer_html = writer_client.get(url(party)).get_data(as_text=True)
    for expected in ('ann-acts', 'Write a new screen text', '/messages/'):
        assert expected in writer_html, expected


def test_reader_of_an_empty_list_is_not_offered_a_message(
    admin_app, make_client, make_admin, party
):
    reader = make_admin({'admin.access', 'onsite.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    response = reader_client.get(url(party))

    html = response.get_data(as_text=True)
    assert 'No message is running right now.' in html
    assert 'dialog=new' not in html


POST_PATHS = [
    '/entries',
    '/entries/{id}',
    '/entries/{id}/delete',
    '/entries/{id}/start',
    '/entries/{id}/end',
    '/entries/{id}/accept',
    '/servers',
    '/servers/{id}',
    '/servers/{id}/visibility',
    '/servers/{id}/delete',
    '/notes',
    '/notes/{id}',
    '/notes/{id}/delete',
    '/settings',
    '/names',
    '/messages',
    *(
        f'/messages/{{id}}/{operation}'
        for operation in (
            'edit',
            'update',
            'resolve',
            'reopen',
            'pin',
            'unpin',
            'withdraw',
            'restore',
            'publish',
            'delete',
        )
    ),
    '/purge-texts',
]


def test_post_table_lists_every_post_route(admin_app):
    rules = [
        rule
        for rule in admin_app.url_map.iter_rules()
        if rule.endpoint.startswith('onsite_admin.') and 'POST' in rule.methods
    ]

    assert len(rules) == len(POST_PATHS)


@pytest.mark.parametrize('path', POST_PATHS)
def test_post_without_permission_is_forbidden(
    admin_app, make_client, make_admin, party, path
):
    reader = make_admin({'admin.access', 'onsite.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    response = reader_client.post(url(party, path.format(id=uuid4())))

    assert response.status_code == 403


@pytest.mark.parametrize('path', [p for p in POST_PATHS if '{id}' in p])
def test_object_of_another_party_is_not_found(
    client, make_orga_party, admin, path
):
    party, other = make_orga_party(), make_orga_party()
    kind = path.split('/')[1]
    make = {
        'entries': make_entry,
        'servers': make_server,
        'notes': make_note,
        'messages': make_message,
    }[kind]
    foreign = make(other, admin)

    response = client.post(url(party, path.format(id=foreign.id)))

    assert response.status_code == 404


def test_dialog_of_object_of_another_party_is_not_found(
    client, make_orga_party, admin
):
    party, other = make_orga_party(), make_orga_party()
    pages = [
        f'tab=news&dialog=edit&id={make_message(other, admin).id}',
        f'tab=plan&dialog=entry&id={make_entry(other, admin).id}',
        f'tab=server&dialog=server&id={make_server(other, admin).id}',
        f'tab=info&dialog=note&id={make_note(other, admin).id}',
        'tab=news&dialog=edit&id=nonsense',
    ]

    for query in pages:
        assert client.get(url(party, f'?{query}')).status_code == 404, query


def message_form(**overrides) -> dict[str, str]:
    return {
        'title': 'Lost keys',
        'body': 'Found at the bar.',
        'category': 'orga',
        'priority': 'normal',
        'publish': 'now',
        'expires_at': '2099-01-01T10:00',
        'action': 'publish',
        'expected_revision': '0',
    } | overrides


def test_message_is_created_and_changed(client, party, admin):
    response = client.post(url(party, '/messages'), data=message_form())
    assert response.status_code == 302

    (a,) = announcement_repository.get_announcements_for_party(party.id)
    assert a.title == 'Lost keys'

    response = client.post(
        url(party, f'/messages/{a.id}/resolve'),
        data={'text': 'Picked up.', 'expected_revision': str(a.revision)},
    )
    assert response.status_code == 302
    assert find(party, a).resolved_at is not None


def test_refused_message_keeps_typed_text(client, party, admin):
    response = client.post(
        url(party, '/messages'),
        data=message_form(title='Typed headline', expires_at='soon'),
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert '<dialog' in html
    assert 'value="Typed headline"' in html
    assert announcement_repository.get_announcements_for_party(party.id) == []


def test_stale_update_is_refused(client, party, admin):
    a = make_message(party, admin)

    response = client.post(
        url(party, f'/messages/{a.id}/update'),
        data={'text': 'Typed update', 'expected_revision': '99'},
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert 'Typed update' in html
    assert f'name="expected_revision" value="{a.revision}"' in html
    assert find(party, a).updates == ()


def test_refused_list_action_answers_422(client, party, admin):
    a = make_message(party, admin)

    response = client.post(
        url(party, f'/messages/{a.id}/restore'),
        data={'expected_revision': str(a.revision)},
    )

    assert response.status_code == 422


def test_publish_of_sensitive_draft_is_refused(client, party, admin):
    a = make_message(party, admin, sensitive=True, is_draft=True)

    response = client.post(
        url(party, f'/messages/{a.id}/publish'),
        data={'expected_revision': str(a.revision)},
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 422
    assert CONFIRM_SENSITIVE_ERROR in html
    assert 'value="Parking"' in html
    assert find(party, a).is_draft


def test_publish_of_sensitive_screen_only_draft_is_allowed(
    client, party, admin
):
    a = make_message(
        party,
        admin,
        sensitive=True,
        is_draft=True,
        in_guest_feed=False,
        screen_keys=(),
        all_screens=True,
    )

    response = client.post(
        url(party, f'/messages/{a.id}/publish'),
        data={'expected_revision': str(a.revision)},
    )

    assert response.status_code == 302
    assert not find(party, a).is_draft


def test_permission_is_enough_without_an_orga_team(
    admin_app, make_client, make_admin, party
):
    outsider = make_admin(ALL_PERMISSIONS)
    log_in_user(outsider.id)
    outsider_client = make_client(admin_app, user_id=outsider.id)

    response = outsider_client.post(
        url(party, '/notes'), data={'title': 'Typed', 'body': 'Text'}
    )

    assert response.status_code == 302
    assert [n.title for n in onsite_service.get_notes(party.id)] == ['Typed']

    response = outsider_client.post(
        url(party, '/messages'), data=message_form(pin='1', duration='30')
    )

    assert response.status_code == 302
    (a,) = announcement_repository.get_announcements_for_party(party.id)
    assert a.pinned_until is not None


def test_refused_entry_and_server_keep_typed_text(client, party):
    for path, data in (
        (
            '/entries',
            {
                'title': 'Typed entry',
                'place': 'Stage',
                'starts_at': '2099-01-01T10:00',
                'ends_at': '2099-01-01T09:00',
            },
        ),
        (
            '/servers',
            {'name': 'Typed entry', 'address': '', 'kind': 'game'},
        ),
    ):
        response = client.post(url(party, path), data=data)
        assert response.status_code == 422, path
        assert 'value="Typed entry"' in response.get_data(as_text=True), path


def test_unchanged_entry_times_keep_their_seconds(client, party, admin):
    entry = make_entry(
        party,
        admin,
        starts_at=datetime(2099, 1, 1, 10, 0, 42),
        ends_at=datetime(2099, 1, 1, 11, 0, 42),
    )
    page = client.get(url(party, f'?tab=plan&dialog=entry&id={entry.id}'))
    html = page.get_data(as_text=True)
    values = {
        name: html.split(f'name="{name}" value="')[1].split('"')[0]
        for name in ('starts_at', 'ends_at')
    }

    response = client.post(
        url(party, f'/entries/{entry.id}'),
        data={
            'title': 'Renamed',
            'place': 'Stage',
            'expected_revision': str(entry.revision),
            **values,
        },
    )

    assert response.status_code == 302
    saved = onsite_service.find_entry(party.id, entry.id)
    assert (saved.title, saved.starts_at) == ('Renamed', entry.starts_at)


def test_server_is_hidden_and_shown(client, party, admin):
    server = make_server(party, admin)

    for hidden in ('1', '0'):
        client.post(
            url(party, f'/servers/{server.id}/visibility'),
            data={'hidden': hidden},
        )
        saved = onsite_service.find_server(party.id, server.id)
        assert saved.hidden == (hidden == '1')


def test_default_opening_window_is_not_stored(client, party):
    page = client.get(url(party, '?tab=set')).get_data(as_text=True)
    opens_at = page.split('name="opens_at" value="')[1].split('"')[0]

    response = client.post(
        url(party, '/settings'),
        data={'mode': 'open', 'opens_at': opens_at, 'closes_at': ''},
    )

    assert response.status_code == 302
    settings = onsite_service.find_settings(party.id)
    assert settings.mode == OnsiteMode.open
    assert (settings.opens_at, settings.closes_at) == (None, None)


def test_names_are_set_and_reset(client, party):
    def heading() -> str:
        return display_name_service.resolve_name(
            NameKey.guest_heading, 'de', party
        )

    client.post(
        url(party, '/names'),
        data={'locale': 'de', 'name_guest_heading': 'verpLANt vor Ort'},
    )
    assert heading() == 'verpLANt vor Ort'

    client.post(
        url(party, '/names'),
        data={'locale': 'de', 'reset': 'guest_heading'},
    )
    assert heading() == 'Vor Ort'


@pytest.mark.parametrize(
    ('data', 'status'),
    [
        ({'locale': 'fr', 'name_guest_heading': 'Ici'}, 400),
        (
            {
                'locale': 'de',
                'name_guest_navigation': 'Kurz',
                'name_guest_heading': 'x' * 41,
            },
            422,
        ),
    ],
)
def test_bad_names_are_refused_entirely(client, party, data, status):
    response = client.post(url(party, '/names'), data=data)

    assert response.status_code == status
    for key in (NameKey.guest_navigation, NameKey.guest_heading):
        for locale in ('de', 'fr'):
            assert display_name_service.resolve_name(key, locale, party) in (
                'Vor Ort',
                'On Site',
            )


def test_purge_page_needs_its_permission(
    admin_app, make_client, make_admin, make_orga_party, admin, client
):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    a = make_message(party, admin)
    publisher = make_admin(ALL_PERMISSIONS - {'announcement.purge_texts'})
    log_in_user(publisher.id)
    publisher_client = make_client(admin_app, user_id=publisher.id)
    purge_url = url(party, '/purge-texts')

    assert publisher_client.get(purge_url).status_code == 403
    response = publisher_client.post(purge_url, data={'confirm': '1'})
    assert response.status_code == 403
    log = publisher_client.get(url(party, '?tab=log'))
    assert 'purge-texts' not in log.get_data(as_text=True)
    assert find(party, a).title == 'Parking'

    log = client.get(url(party, '?tab=log'))
    assert f'/onsite/parties/{party.id}/purge-texts' in log.get_data(
        as_text=True
    )
    assert client.get(purge_url).status_code == 200
    assert client.post(purge_url).status_code == 422
    assert find(party, a).title == 'Parking'

    assert client.post(purge_url, data={'confirm': '1'}).status_code == 302
    assert find(party, a).title == ''


def test_new_end_of_an_ended_message_is_not_dropped(client, party, admin):
    a = make_message(party, admin)
    expire(a)
    data = {
        'title': 'New',
        'body': 'Text',
        'category': 'orga',
        'priority': 'normal',
        'expires_at': to_local_input(datetime.utcnow() + timedelta(hours=8)),
        'expected_revision': str(a.revision),
    }
    path = url(party, f'/messages/{a.id}/edit')

    refused = client.post(path, data=data)

    assert refused.status_code == 422
    assert announcement_service.NOT_ACTIVE_ERROR in refused.get_data(
        as_text=True
    )
    assert find(party, a).title == 'Parking'

    del data['expires_at']
    assert client.post(path, data=data).status_code == 302
    assert find(party, a).title == 'New'


def test_name_with_a_forbidden_character_is_refused(client, party):
    response = client.post(
        url(party, '/names'),
        data={'locale': 'en', 'name_guest_heading': 'a\x00'},
    )

    assert response.status_code == 422


def test_log_needs_its_permission(admin_app, make_client, make_admin, party):
    reader = make_admin({'admin.access', 'onsite.view'})
    log_in_user(reader.id)
    reader_client = make_client(admin_app, user_id=reader.id)

    page = reader_client.get(url(party, ''))

    assert page.status_code == 200
    assert 'tab=log' not in page.get_data(as_text=True)
    assert reader_client.get(url(party, '?tab=log')).status_code == 403


def test_purge_is_refused_before_the_party_ends(client, party, admin):
    a = make_message(party, admin)

    response = client.post(url(party, '/purge-texts'), data={'confirm': '1'})

    assert response.status_code == 422
    assert find(party, a).title == 'Parking'


def test_overdue_purge_is_reminded(client, make_orga_party, admin):
    party = make_orga_party()
    a = make_message(party, admin)
    long_ago = datetime.utcnow() - timedelta(days=60)
    party_service.update_party(
        party.id,
        party.title,
        long_ago - timedelta(days=1),
        long_ago,
        party.max_ticket_quantity,
        party.ticket_management_enabled,
        party.seat_management_enabled,
        party.hidden,
        party.canceled,
        party.archived,
    )
    db.session.execute(
        update(DbAnnouncement).filter_by(id=a.id).values(expires_at=long_ago)
    )
    db.session.commit()

    response = client.get(url(party, '?tab=plan'))

    assert f'/onsite/parties/{party.id}/purge-texts' in response.get_data(
        as_text=True
    )


def test_unknown_party_is_not_found(client):
    assert client.get(f'{BASE_URL}/onsite/parties/nope').status_code == 404


def _edit_cases(party, admin):
    """Return path, form and query of the dialog for each editable object."""
    entry = make_entry(party, admin)
    server = make_server(party, admin)
    note = make_note(party, admin)
    return [
        (
            f'/entries/{entry.id}',
            {
                'place': 'Stage',
                'starts_at': '2099-01-01T10:00',
                'ends_at': '2099-01-01T11:00',
            },
            'title',
            entry,
            onsite_service.find_entry,
            onsite_service.STALE_ENTRY_ERROR,
        ),
        (
            f'/servers/{server.id}',
            {'address': '10.0.0.9', 'kind': 'game'},
            'name',
            server,
            onsite_service.find_server,
            onsite_service.STALE_SERVER_ERROR,
        ),
        (
            f'/notes/{note.id}',
            {'body': 'Typed body'},
            'title',
            note,
            onsite_service.find_note,
            onsite_service.STALE_NOTE_ERROR,
        ),
    ]


def test_stale_save_keeps_the_input_and_can_be_repeated(client, party, admin):
    for path, form, name_field, item, find_item, error in _edit_cases(
        party, admin
    ):
        first = form | {name_field: 'First', 'expected_revision': '1'}
        assert client.post(url(party, path), data=first).status_code == 302

        second = form | {name_field: 'Typed by B', 'expected_revision': '1'}
        refused = client.post(url(party, path), data=second)

        html = refused.get_data(as_text=True)
        assert refused.status_code == 422, path
        assert error in html, path
        assert 'value="Typed by B"' in html, path
        assert 'name="expected_revision" value="2"' in html, path
        stored = find_item(party.id, item.id)
        assert getattr(stored, name_field) == 'First', path

        second['expected_revision'] = '2'
        assert client.post(url(party, path), data=second).status_code == 302
        stored = find_item(party.id, item.id)
        assert getattr(stored, name_field) == 'Typed by B', path


def test_purge_names_the_number_of_messages(client, make_orga_party, admin):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    make_message(party, admin)
    make_message(party, admin, title='Second')

    client.post(url(party, '/purge-texts'), data={'confirm': '1'})

    with client.session_transaction() as session:
        flashes = [str(message) for message in session['_flashes']]
    assert any('2 messages' in message for message in flashes), flashes


def _refusable_case(party, admin, kind):
    """Return the edit case of a form that the view can refuse itself."""
    entry_case, server_case, _ = _edit_cases(party, admin)
    if kind == 'entry':
        return (*entry_case, {'ends_at': '0026-01-01T11:00'})
    return (*server_case, {'kind': 'nonsense'})


@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_input_error_does_not_lose_the_conflict(client, party, admin, kind):
    path, form, name, item, find_item, error, bad = _refusable_case(
        party, admin, kind
    )
    first = form | {name: 'From A', 'expected_revision': '1'}
    assert client.post(url(party, path), data=first).status_code == 302

    second = form | {name: 'From B', 'expected_revision': '1'}
    refused = client.post(url(party, path), data=second | bad)
    assert refused.status_code == 422
    assert 'name="expected_revision" value="1"' in refused.get_data(
        as_text=True
    )

    conflict = client.post(url(party, path), data=second)

    html = conflict.get_data(as_text=True)
    assert conflict.status_code == 422
    assert error in html
    assert 'name="expected_revision" value="2"' in html
    assert getattr(find_item(party.id, item.id), name) == 'From A'

    second['expected_revision'] = '2'
    assert client.post(url(party, path), data=second).status_code == 302
    assert getattr(find_item(party.id, item.id), name) == 'From B'


@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_corrected_input_saves_at_the_first_try(client, party, admin, kind):
    path, form, name, item, find_item, _, bad = _refusable_case(
        party, admin, kind
    )
    data = form | {name: 'Typed', 'expected_revision': '1'}
    refused = client.post(url(party, path), data=data | bad)
    assert 'name="expected_revision" value="1"' in refused.get_data(
        as_text=True
    )

    assert client.post(url(party, path), data=data).status_code == 302
    assert getattr(find_item(party.id, item.id), name) == 'Typed'


@pytest.mark.parametrize('sent', [None, '"><script>x()</script>'])
@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_bad_revision_is_not_reflected_or_replaced(
    client, party, admin, kind, sent
):
    path, form, name, item, find_item, error, bad = _refusable_case(
        party, admin, kind
    )
    data = form | {name: 'Typed'}
    if sent is not None:
        data['expected_revision'] = sent

    refused = client.post(url(party, path), data=data | bad)

    html = refused.get_data(as_text=True)
    assert 'name="expected_revision" value=""' in html
    assert '<script>x()' not in html

    conflict = client.post(
        url(party, path), data=data | {'expected_revision': ''}
    )

    html = conflict.get_data(as_text=True)
    assert error in html
    assert 'name="expected_revision" value="1"' in html
    assert getattr(find_item(party.id, item.id), name) != 'Typed'


def test_purge_stays_reported_behind_later_log_entries(
    client, make_orga_party, admin
):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    make_message(party, admin)
    client.post(url(party, '/purge-texts'), data={'confirm': '1'})
    for _ in range(announcement_log_service.ENTRIES_PER_PAGE + 1):
        db.session.add(
            DbAnnouncementLogEntry(
                AnnouncementLogEntryID(generate_uuid7()),
                datetime.utcnow(),
                party.id,
                None,
                'name-changed',
                None,
                Origin.onsite.value,
                admin.id,
                None,
                None,
            )
        )
    db.session.commit()

    html = client.get(url(party, '/purge-texts')).get_data(as_text=True)

    assert 'All texts of this party are deleted.' in html


def test_purge_is_offered_again_for_texts_logged_later(
    client, make_orga_party, admin
):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    make_message(party, admin)
    purge_url = url(party, '/purge-texts')
    client.post(purge_url, data={'confirm': '1'})
    display_name_service.set_name(
        party.id,
        NameKey.guest_heading,
        'de',
        'Vor Ort',
        initiator_id=admin.id,
    ).unwrap()

    html = client.get(purge_url).get_data(as_text=True)
    assert 'All texts of this party are deleted.' not in html
    assert 'name="confirm"' in html
    assert '0 messages' not in html
    assert 'has a text any more' in html

    client.post(purge_url, data={'confirm': '1'})
    html = client.get(purge_url).get_data(as_text=True)
    assert '0 messages' not in html
    assert 'Texts deleted.' in html
    assert 'All texts of this party are deleted.' in html
