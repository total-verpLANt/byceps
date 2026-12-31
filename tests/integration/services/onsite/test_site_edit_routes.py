"""
tests.integration.services.onsite.test_site_edit_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta
import re
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db

from byceps.services.announcement import (
    announcement_repository,
    announcement_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    build_message_form,
    CONFIRM_SENSITIVE_ERROR,
    to_local_input,
)
from byceps.services.announcement.dbmodels import DbAnnouncementUpdate
from byceps.services.announcement.models import Origin
from byceps.services.authz import authz_service
from byceps.services.authz.models import PermissionID, RoleID
from byceps.services.global_setting import global_setting_service
from byceps.services.onsite import onsite_service
from byceps.services.onsite.models import OnsiteMode, ServerKind
from byceps.services.orga_team import orga_team_service
from byceps.services.projector import screen_source_service

from tests.helpers import create_role_with_permissions_assigned, generate_token

from . import test_site_routes
from .test_site_routes import (
    _add_entry,
    _add_server,
    _text,
    ADDRESS,
    HIDDEN_ADDRESS,
)


site = test_site_routes.site

BOTH = {'onsite.manage', 'announcement.publish'}


def _grant(user, permissions):
    role_id = RoleID(f'orga_{generate_token()}')
    create_role_with_permissions_assigned(
        role_id, [PermissionID(p) for p in permissions]
    )
    authz_service.assign_role_to_user(role_id, user)


def _make_permitted(site, permissions):
    user = site.make_user()
    _grant(user, permissions)
    return user


def _make_orga(site, party_id, permissions=frozenset()):
    """Create a member of the party's orga team."""
    user = site.make_user()
    team = orga_team_service.create_team(party_id, generate_token())
    orga_team_service.create_membership(team.id, user.id, None)
    if permissions:
        _grant(user, permissions)
    return user


@pytest.fixture()
def orga(site):
    _grant(site.orga, BOTH)
    return site.orga


def _make_note(site, body='Ask at the counter.'):
    return onsite_service.create_note(
        site.party.id,
        title='Lost and found',
        body=body,
        initiator_id=site.orga.id,
    ).unwrap()


def _fill(site):
    """Add content that only orgas may see."""
    _add_server(site, 'Secret server', HIDDEN_ADDRESS, hidden=True)
    _make_note(site)
    withdrawn = site.publish('Taken back')
    site.publish('Still a draft', is_draft=True)
    site.publish(
        'Planned', publish_at=datetime.utcnow() + timedelta(minutes=30)
    )
    site.publish('Screens only', in_guest_feed=False, all_screens=True)
    announcement_service.withdraw(
        site.party.id,
        withdrawn.id,
        withdrawn.revision,
        initiator_id=site.orga.id,
        module=Origin.onsite,
    ).unwrap()


ONLY_FOR_ORGAS = (
    'Taken back',
    'Still a draft',
    'Planned',
    'Secret server',
    HIDDEN_ADDRESS,
)
EDIT_MARKUP = (
    'ons-orga',
    'ons-ed',
    'edit=1',
    '<dialog',
    'announcement_admin',
)


@pytest.mark.parametrize(
    'path',
    [
        '/onsite/?edit=1',
        '/onsite/?edit=1&dialog=new',
        '/onsite/?edit=1&dialog=entry',
        '/onsite/?edit=1&dialog=edit&id=nonsense',
    ],
)
def test_guest_gets_no_edit_markup_or_drafts(site, path):
    _fill(site)
    guest = site.guest()

    plain = _text(site.get(guest))
    response = site.get(guest, path)
    state = site.get(guest, '/onsite/state?edit=1').get_json()['html']

    assert response.status_code == 200
    text = _text(response)
    clock = re.compile(r'\d\d:\d\d')
    assert clock.sub('', text) == clock.sub('', plain)
    for fragment in ONLY_FOR_ORGAS + EDIT_MARKUP + ('Screens only',):
        assert fragment not in text
        assert fragment not in state


def test_orga_sees_drafts_but_no_screen_only_message(site, orga):
    _fill(site)

    text = _text(site.get(orga, '/onsite/?edit=1'))
    plain = _text(site.get(orga))

    for fragment in ONLY_FOR_ORGAS:
        assert fragment in text
        assert fragment not in plain
    assert 'Screens only' not in text
    assert 'edit=1' in plain  # the entry point
    assert 'data-state-url="/onsite/state?edit=1"' in text
    state = site.get(orga, '/onsite/state?edit=1').get_json()
    assert 'Still a draft' in state['html']
    assert 'Screens only' not in state['html']
    assert (
        'Still a draft'
        not in site.get(orga, '/onsite/state').get_json()['html']
    )


@pytest.mark.parametrize(
    ('permission', 'shown', 'hidden'),
    [
        ('onsite.manage', ['dialog=entry', 'dialog=note'], ['dialog=new']),
        (
            'announcement.publish',
            ['dialog=new'],
            ['dialog=entry', 'dialog=server', 'dialog=note'],
        ),
    ],
)
def test_one_right_shows_only_its_controls(
    site,
    permission,
    shown,
    hidden,
):
    _fill(site)
    user = _make_permitted(site, {permission})

    text = _text(site.get(user, '/onsite/?edit=1'))

    for fragment in shown:
        assert fragment in text
    for fragment in hidden:
        assert fragment not in text
    assert ('Still a draft' in text) == (permission == 'announcement.publish')
    assert (HIDDEN_ADDRESS in text) == (permission == 'onsite.manage')
    refused = 'dialog=new' if permission == 'onsite.manage' else 'dialog=entry'
    assert '<dialog' not in _text(site.get(user, f'/onsite/?edit=1&{refused}'))


def _post_routes(app):
    """Return a path for each POST route of the site blueprint but `read`."""
    return [
        re.sub('<[^>]+>', lambda _: str(uuid4()), rule.rule)
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith('onsite.')
        and rule.endpoint != 'onsite.mark_read'
        and 'POST' in rule.methods
    ]


@pytest.mark.parametrize(
    'kind', ['anonymous', 'guest', 'stranger', 'viewer', 'team member']
)
def test_guest_post_to_an_edit_route_is_refused(site, kind):
    routes = _post_routes(site.app)
    assert len(routes) >= 22

    if kind == 'anonymous':
        user = None
    elif kind == 'guest':
        user = site.guest()
    elif kind == 'stranger':
        user = site.make_user()
    elif kind == 'viewer':
        user = _make_permitted(site, {'onsite.view'})
    else:
        user = _make_orga(site, site.party.id)

    for path in routes:
        # Unknown IDs: 403 shows that nothing was looked up.
        response = site.post(user, path, {'title': 'x', 'body': 'x'})
        assert response.status_code == 403, path

    assert (
        announcement_repository.get_announcements_for_party(site.party.id) == []
    )
    assert onsite_service.get_notes(site.party.id) == []


def test_team_membership_alone_gives_no_access(site):
    _fill(site)
    user = _make_orga(site, site.party.id)

    for path in ('/onsite/', '/onsite/?edit=1'):
        response = site.get(user, path)
        assert response.status_code == 403, path
        assert 'ons-gate' in _text(response)
    assert site.get(user, '/onsite/state').status_code == 403
    assert site.get(user, '/onsite/state?edit=1').status_code == 403
    assert (
        test_site_routes._call_global(site, user, 'onsite_navigation()')
        == 'null'
    )


def test_role_without_a_team_gets_page_navigation_and_edit_mode(site):
    site.publish('Doors open')
    user = _make_permitted(site, BOTH)

    page = site.get(user)
    edit = site.get(user, '/onsite/?edit=1')
    saved = site.post(
        user, '/onsite/notes', {'title': 'WLAN', 'body': 'No password.'}
    )

    assert page.status_code == 200
    assert 'Doors open' in _text(page)
    assert 'edit=1' in _text(page)
    assert 'ons-orga' in _text(edit)
    assert saved.status_code == 302
    assert [n.title for n in onsite_service.get_notes(site.party.id)] == [
        'WLAN'
    ]
    assert (
        test_site_routes._call_global(
            site, user, '(onsite_navigation().unread)', permissions=BOTH
        )
        == '1'
    )


def test_viewer_sees_the_page_but_no_edit_mode(site):
    site.publish('Still a draft', is_draft=True)
    user = _make_permitted(site, {'onsite.view'})

    response = site.get(user, '/onsite/?edit=1')

    assert response.status_code == 200
    assert 'ons-orga' not in _text(response)
    assert 'Still a draft' not in _text(response)


def test_orga_sees_the_closed_page(site, orga):
    site.publish('Doors open')
    _add_server(site, 'CS2', ADDRESS)
    site.set_party_times(timedelta(days=30), timedelta(days=32))
    site.set_mode(OnsiteMode.closed)

    gate = site.get(orga)
    page = site.get(orga, '/onsite/?edit=1')
    state = site.get(orga, '/onsite/state?edit=1')

    assert gate.status_code == 200
    assert 'ons-gate' in _text(gate)
    assert 'edit=1' in _text(gate)
    assert ADDRESS not in _text(gate)
    assert page.status_code == 200
    for fragment in ('Doors open', ADDRESS, 'ons-orga'):
        assert fragment in _text(page)
        assert fragment in state.get_json()['html']
    assert site.get(orga, '/onsite/state').status_code == 404


def test_row_actions_carry_the_revision(site, orga):
    message = site.publish('Network down')
    resolved = announcement_service.resolve(
        site.party.id,
        message.id,
        'Network is back',
        message.revision,
        initiator_id=orga.id,
        module=Origin.onsite,
    ).unwrap()

    text = _text(site.get(orga, '/onsite/?edit=1'))
    withdrawn = site.post(
        orga,
        f'/onsite/messages/{message.id}/withdraw',
        {'expected_revision': resolved.revision},
    )
    restore_form = re.search(
        rf'action="/onsite/messages/{message.id}/restore">\s*'
        r'<input type="hidden" name="expected_revision" value="(\d+)">',
        _text(site.get(orga, '/onsite/?edit=1')),
    )

    assert f'dialog=reopen&id={message.id}' in text
    assert withdrawn.status_code == 302
    assert restore_form
    assert int(restore_form[1]) == resolved.revision + 1


def test_edit_keeps_the_pin_time(site, orga):
    pinned_until = datetime.utcnow() + timedelta(minutes=47, seconds=13)
    message = site.publish('Pinned', pinned_until=pinned_until)
    now = datetime.utcnow()
    with site.app.test_request_context():
        form = build_message_form(message, site.party, now)
    form = {k: v for k, v in form.items() if v} | {'title': 'Renamed'}

    response = site.post(orga, f'/onsite/messages/{message.id}/edit', form)

    assert response.status_code == 302
    assert response.location.endswith('/onsite/?edit=1')
    after = announcement_repository.find_announcement(site.party.id, message.id)
    assert after.title == 'Renamed'
    assert after.pinned_until == pinned_until
    assert after.expires_at == message.expires_at


def test_dialogs_render_with_the_stored_values(site, orga):
    message = site.publish('Doors open', pinned_until=None)
    note = _make_note(site)
    server = onsite_service.create_server(
        site.party.id,
        name='Voice',
        address=ADDRESS,
        kind=ServerKind.voice,
        hidden=False,
        initiator_id=orga.id,
    ).unwrap()
    _add_entry(site, 'Quiz', timedelta(hours=1), timedelta(hours=2))
    entry = onsite_service.get_entries(site.party.id)[0]

    dialogs = {
        'new': None,
        'edit': message.id,
        'update': message.id,
        'resolve': message.id,
        'pin': message.id,
        'withdraw': message.id,
        'entry': entry.id,
        'server': server.id,
        'note': note.id,
        'delete-server': server.id,
        'delete-note': note.id,
    }
    for name, item_id in dialogs.items():
        query = f'&id={item_id}' if item_id else ''

        response = site.get(orga, f'/onsite/?edit=1&dialog={name}{query}')

        assert response.status_code == 200, name
        text = _text(response)
        assert 'ons-dialog' in text, name
        # The dialog is outside of the part that a refresh replaces.
        assert text.index('<dialog') > text.index('data-ons-toast'), name


def test_refused_save_keeps_the_typed_values(site, orga):
    response = site.post(
        orga, '/onsite/notes', {'title': 'Typed title', 'body': ' '}
    )

    assert response.status_code == 422
    assert 'value="Typed title"' in _text(response)
    assert onsite_service.get_notes(site.party.id) == []


def test_writes_go_to_the_services(site, orga):
    response = site.post(
        orga, '/onsite/notes', {'title': 'WLAN', 'body': 'No password.'}
    )
    note = onsite_service.get_notes(site.party.id)[0]
    deleted = site.post(orga, f'/onsite/notes/{note.id}/delete', {})

    assert response.status_code == 302
    assert deleted.status_code == 302
    assert onsite_service.get_notes(site.party.id) == []


def test_publish_of_sensitive_draft_needs_the_editor(
    site,
    orga,
):
    draft = site.publish('Number plate', is_draft=True, sensitive=True)

    response = site.post(
        orga,
        f'/onsite/messages/{draft.id}/publish',
        {'expected_revision': draft.revision},
    )

    assert response.status_code == 422
    with site.app.test_request_context():
        from flask_babel import force_locale, gettext

        with force_locale('de'):
            assert gettext(CONFIRM_SENSITIVE_ERROR) in _text(response)
    after = announcement_repository.find_announcement(site.party.id, draft.id)
    assert after.is_draft


def test_screen_only_and_foreign_messages_are_not_found(
    site,
    orga,
):
    screen_only = site.publish(
        'Screens only', in_guest_feed=False, all_screens=True
    )
    data = {'expected_revision': screen_only.revision}

    for path in (
        f'/onsite/messages/{screen_only.id}/withdraw',
        f'/onsite/messages/{uuid4()}/withdraw',
        f'/onsite/notes/{uuid4()}/delete',
        f'/onsite/entries/{uuid4()}/start',
        f'/onsite/servers/{uuid4()}/delete',
    ):
        assert site.post(orga, path, data).status_code == 404, path

    dialog = f'/onsite/?edit=1&dialog=edit&id={screen_only.id}'
    assert site.get(orga, dialog).status_code == 404


def test_entry_edit_keeps_the_seconds(site, orga):
    _add_entry(site, 'Quiz', timedelta(hours=1), timedelta(hours=2))
    entry = onsite_service.get_entries(site.party.id)[0]
    with site.app.test_request_context():
        times = {
            'starts_at': to_local_input(entry.starts_at),
            'ends_at': to_local_input(entry.ends_at),
        }

    response = site.post(
        orga,
        f'/onsite/entries/{entry.id}',
        {
            'title': 'Big quiz',
            'place': entry.place,
            'tournament_id': '',
            'expected_revision': entry.revision,
        }
        | times,
    )

    assert response.status_code == 302
    after = onsite_service.get_entries(site.party.id)[0]
    assert after.title == 'Big quiz'
    assert (after.starts_at, after.ends_at) == (entry.starts_at, entry.ends_at)


def test_empty_notes_are_only_there_to_add_one(site, orga):
    for path in ('/onsite/', '/onsite/state'):
        response = site.get(site.guest(), path)
        text = (
            response.get_json()['html'] if 'state' in path else _text(response)
        )
        assert 'ons-info' not in text

    text = _text(site.get(orga, '/onsite/?edit=1'))

    assert 'href="#ons-info"' in text
    assert 'id="ons-info"' in text
    assert 'Nothing has been added yet.' in text


def test_orga_bar_links_the_admin_page_of_the_party(site, orga, monkeypatch):
    monkeypatch.setattr(
        global_setting_service,
        'find_setting_value',
        lambda name: 'admin.test' if name == 'admin_url_root' else None,
    )
    link = f'href="https://admin.test/onsite/parties/{site.party.id}"'

    assert link not in _text(site.get(orga))

    _grant(orga, {'onsite.view'})
    assert link not in _text(site.get(orga))

    _grant(orga, {'admin.access'})

    for path in ('/onsite/', '/onsite/?edit=1'):
        assert link in _text(site.get(orga, path))


def test_edit_mode_names_the_screens(site, orga, monkeypatch):
    monkeypatch.setattr(
        screen_source_service,
        'get_sources',
        lambda party_id: [SimpleNamespace(key='show:hall', title='Big hall')],
    )
    site.publish('On a screen', screen_keys=('show:hall',))

    text = _text(site.get(orga, '/onsite/?edit=1'))

    assert re.search(r'<svg[^>]*>.*?</svg>Big hall</span>', text)


def test_purged_updates_leave_nothing_behind(site, orga):
    message = site.publish('Network down')
    announcement_service.add_update(
        site.party.id,
        message.id,
        'Still down',
        message.revision,
        initiator_id=orga.id,
        module=Origin.onsite,
    ).unwrap()
    db.session.execute(update(DbAnnouncementUpdate).values(text=''))
    db.session.commit()

    text = _text(site.get(orga, '/onsite/?edit=1'))

    assert 'ons-thread' not in text
    assert '<strong>Update' not in text


def test_stale_note_save_is_refused_and_keeps_the_input(site, orga):
    note = _make_note(site)
    path = f'/onsite/notes/{note.id}'
    dialog = site.get(orga, f'/onsite/?edit=1&dialog=note&id={note.id}')
    assert 'name="expected_revision" value="1"' in _text(dialog)

    first = {'title': 'From A', 'body': 'A', 'expected_revision': 1}
    assert site.post(orga, path, first).status_code == 302

    second = {'title': 'From B', 'body': 'B', 'expected_revision': 1}
    refused = site.post(orga, path, second)

    html = _text(refused)
    assert refused.status_code == 422
    assert onsite_service.STALE_NOTE_ERROR in html
    assert 'value="From B"' in html
    assert 'name="expected_revision" value="2"' in html
    assert onsite_service.get_notes(site.party.id)[0].title == 'From A'

    second['expected_revision'] = 2
    assert site.post(orga, path, second).status_code == 302
    assert onsite_service.get_notes(site.party.id)[0].title == 'From B'


def _timed_objects(site, orga):
    """Return path, form, input error, finder and object of the forms that
    can be refused before the service is asked.
    """
    entry = onsite_service.create_entry(
        site.party.id,
        title='Quiz',
        place='Stage',
        starts_at=datetime(2099, 1, 1, 10),
        ends_at=datetime(2099, 1, 1, 11),
        initiator_id=orga.id,
    ).unwrap()
    server = onsite_service.create_server(
        site.party.id,
        name='TeamSpeak',
        address='10.0.0.5:9987',
        kind=ServerKind.voice,
        hidden=False,
        initiator_id=orga.id,
    ).unwrap()
    return {
        'entry': (
            f'/onsite/entries/{entry.id}',
            {
                'title': 'Quiz',
                'place': 'Stage',
                'starts_at': '2099-01-01T10:00',
                'ends_at': '2099-01-01T11:00',
            },
            'title',
            {'ends_at': '0026-01-01T11:00'},
            onsite_service.find_entry,
            entry,
            onsite_service.STALE_ENTRY_ERROR,
        ),
        'server': (
            f'/onsite/servers/{server.id}',
            {'name': 'TeamSpeak', 'address': '10.0.0.9', 'kind': 'game'},
            'name',
            {'kind': 'nonsense'},
            onsite_service.find_server,
            server,
            onsite_service.STALE_SERVER_ERROR,
        ),
    }


@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_input_error_does_not_lose_the_conflict(site, orga, kind):
    path, form, name, bad, find, item, stale = _timed_objects(site, orga)[kind]
    first = form | {name: 'From A', 'expected_revision': '1'}
    assert site.post(orga, path, first).status_code == 302

    second = form | {name: 'From B', 'expected_revision': '1'}
    refused = site.post(orga, path, second | bad)
    assert refused.status_code == 422
    assert 'name="expected_revision" value="1"' in _text(refused)

    conflict = site.post(orga, path, second)

    assert conflict.status_code == 422
    assert stale in _text(conflict)
    assert 'name="expected_revision" value="2"' in _text(conflict)
    assert getattr(find(site.party.id, item.id), name) == 'From A'

    second['expected_revision'] = '2'
    assert site.post(orga, path, second).status_code == 302
    assert getattr(find(site.party.id, item.id), name) == 'From B'


@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_corrected_input_saves_at_the_first_try(site, orga, kind):
    path, form, name, bad, find, item, _ = _timed_objects(site, orga)[kind]
    data = form | {name: 'Typed', 'expected_revision': '1'}
    refused = site.post(orga, path, data | bad)
    assert 'name="expected_revision" value="1"' in _text(refused)

    assert site.post(orga, path, data).status_code == 302
    assert getattr(find(site.party.id, item.id), name) == 'Typed'


@pytest.mark.parametrize('sent', [None, '"><script>x()</script>'])
@pytest.mark.parametrize('kind', ['entry', 'server'])
def test_bad_revision_is_not_reflected_or_replaced(site, orga, kind, sent):
    path, form, name, bad, find, item, stale = _timed_objects(site, orga)[kind]
    data = form | {name: 'Typed'}
    if sent is not None:
        data['expected_revision'] = sent

    refused = site.post(orga, path, data | bad)

    assert 'name="expected_revision" value=""' in _text(refused)
    assert '<script>x()' not in _text(refused)

    conflict = site.post(orga, path, data | {'expected_revision': ''})

    assert stale in _text(conflict)
    assert 'name="expected_revision" value="1"' in _text(conflict)
    assert getattr(find(site.party.id, item.id), name) != 'Typed'
