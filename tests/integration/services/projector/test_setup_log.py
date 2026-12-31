"""
tests.integration.services.projector.test_setup_log
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Log entries for shows, and how the log pages show the entries for shows,
templates and display names.
"""

from datetime import timedelta
from html import unescape
from io import BytesIO
from pathlib import Path
import re

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
import flask_babel
import pytest
from sqlalchemy import event as sqlalchemy_event

from byceps.database import db
from byceps.services.announcement import (
    announcement_log_service as log_service,
    announcement_purge_service,
    announcement_template_service as templates,
    display_name_service,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import Accent, DisplayMode
from byceps.services.lan_tournament import tournament_projector_service
from byceps.services.projector import projector_show_service as show_service
from byceps.services.projector.models import Orientation, ProjectorShowItem

from .test_admin_routes import BASE_URL, make_message, make_orga_party  # noqa: F401

from tests.helpers import log_in_user


PERMISSIONS = {
    'admin.access',
    'projector.view',
    'onsite.view',
    'announcement.view_log',
}


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(PERMISSIONS)
    log_in_user(user.id)
    return user


@pytest.fixture
def client(admin_app, make_client, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture
def party(make_orga_party):  # noqa: F811
    return make_orga_party()


@pytest.fixture
def german(monkeypatch):
    """Translate with the `.po` file; the `.mo` file is built on deploy."""
    po = Path(__file__).parents[4] / (
        'byceps/translations/de/LC_MESSAGES/messages.po'
    )
    mo = BytesIO()
    with po.open('rb') as f:
        write_mo(mo, read_po(f, locale='de'))
    catalogue = Translations(BytesIO(mo.getvalue()))
    original = flask_babel.Domain.get_translations

    def get_translations(domain):
        if str(flask_babel.get_locale()) == 'de':
            return catalogue
        return original(domain)

    monkeypatch.setattr(
        flask_babel.Domain, 'get_translations', get_translations
    )


def _entries(party):
    """Return all entries, oldest first."""
    page = log_service.get_entries_for_party(party.id, page=1)
    return list(reversed(page.items))


def _create(party, admin, name='Foyer'):
    return show_service.create_show(
        party.id,
        name,
        orientation=Orientation.landscape,
        initiator_id=admin.id,
    ).unwrap()


def _update(show, admin, *keys, **changes):
    values = {
        'name': show.name,
        'orientation': show.orientation,
        'announcements_only': show.announcements_only,
        'expected_revision': show.revision,
    } | changes
    return show_service.update_show(
        show.party_id,
        show.id,
        items=[ProjectorShowItem(source_key=k, seconds=20) for k in keys],
        initiator_id=admin.id,
        **values,
    )


def _delete(show, admin):
    return show_service.delete_show(
        show.party_id, show.id, initiator_id=admin.id
    )


def _screen_key(party, admin, name='Stage'):
    screen = tournament_projector_service.create_screen(
        party.id, name, initiator_id=admin.id
    ).unwrap()
    return f'tournament:{screen.slug}'


def test_show_is_logged(party, admin):
    key = _screen_key(party, admin)
    show = _create(party, admin)
    show = _update(show, admin, key, name='Hall').unwrap()
    _delete(show, admin).unwrap()

    created, changed, deleted = _entries(party)

    for entry, operation in (
        (created, 'show-created'),
        (changed, 'show-changed'),
        (deleted, 'show-deleted'),
    ):
        assert (entry.operation, entry.module) == (operation, 'projector')
        assert (entry.party_id, entry.initiator_id) == (party.id, admin.id)
        assert (entry.announcement_id, entry.revision) == (None, None)

    items = [{'key': key, 'title': 'Stage', 'seconds': 20}]
    assert created.before is None
    assert (created.after['name'], created.after['items']) == ('Foyer', [])
    assert changed.before == {'name': 'Foyer', 'items': []}
    assert changed.after == {'name': 'Hall', 'items': items}
    assert deleted.after is None
    assert (deleted.before['name'], deleted.before['items']) == ('Hall', items)


def test_refused_and_unchanged_shows_are_not_logged(party, admin):
    show = _create(party, admin)
    entries = _entries(party)

    assert _update(show, admin).is_ok()
    assert _update(show, admin, name='').is_err()
    # The revision is stale after the update above.
    assert _update(show, admin, name='Hall').is_err()
    assert _update(show, admin, 'tournament:nope').is_err()
    assert show_service.create_show(
        party.id, '', orientation=Orientation.landscape, initiator_id=admin.id
    ).is_err()
    _delete(show, admin).unwrap()
    assert _delete(show, admin).is_err()

    assert _entries(party)[:-1] == entries
    assert _entries(party)[-1].operation == 'show-deleted'


@pytest.mark.parametrize('action', ['create', 'update', 'delete'])
def test_show_change_and_entry_are_rolled_back_together(
    party, admin, monkeypatch, action
):
    show = _create(party, admin)
    shows = show_service.get_shows_for_party(party.id)
    entries = _entries(party)

    def fail():
        raise RuntimeError('commit failed')

    monkeypatch.setattr(db.session, 'commit', fail)
    with pytest.raises(RuntimeError):
        if action == 'create':
            _create(party, admin, 'Second')
        elif action == 'update':
            _update(show, admin, name='Hall')
        else:
            _delete(show, admin)
    monkeypatch.undo()

    assert show_service.get_shows_for_party(party.id) == shows
    assert _entries(party) == entries


def _make_all_kinds(party, admin):
    key = _screen_key(party, admin)
    show = _create(party, admin, 'Foyer <b>')
    show = _update(
        show,
        admin,
        key,
        orientation=Orientation.portrait,
        announcements_only=True,
    ).unwrap()
    _delete(show, admin).unwrap()

    values = {
        'title': 'Car <i>',
        'highlight': '',
        'body': 'Move it.',
        'accent': Accent.red,
        'display_mode': DisplayMode.banner,
        'minutes': 10,
        'sensitive': True,
        'initiator_id': admin.id,
    }
    template = templates.save_template(party.id, **values).unwrap()
    templates.save_template(
        party.id,
        template_id=template.id,
        **(
            values
            | {
                'accent': Accent.blue,
                'display_mode': DisplayMode.rotation,
                'highlight': 'KA-1',
            }
        ),
    ).unwrap()
    templates.delete_template(
        party.id, template_id=template.id, initiator_id=admin.id
    ).unwrap()
    templates.delete_template(
        party.id, builtin_key='move-car', initiator_id=admin.id
    ).unwrap()
    templates.save_template(party.id, builtin_key='move-car', **values).unwrap()

    for value in 'Halle <u>', '':
        display_name_service.set_name(
            party.id,
            NameKey.guest_heading,
            'de',
            value,
            initiator_id=admin.id,
        ).unwrap()


def _log_table(client, party, area, language):
    # A context of its own, or the locale of an earlier request stays.
    with client.application.app_context():
        response = client.get(
            f'{BASE_URL}/{area}/parties/{party.id}?tab=log',
            headers={'Accept-Language': language},
        )
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    return re.search('<tbody>(.*?)</tbody>', html, re.DOTALL)[1]


# fmt: off
EXPECTED = {
    'en': [
        'Show created', 'Show changed', 'Show deleted',
        'Template created', 'Template changed', 'Template deleted',
        'Template hidden', 'Template restored',
        'Name changed', 'Name removed',
        'Heading of the guest page (German)', 'Portrait', 'Stage (20 s)',
        'GV orange', 'Red', 'Blue', 'Rotation', 'Banner', 'Projector Shows',
    ],
    'de': [
        'Show angelegt', 'Show geändert', 'Show gelöscht',
        'Vorlage angelegt', 'Vorlage geändert', 'Vorlage gelöscht',
        'Vorlage ausgeblendet', 'Vorlage wiederhergestellt',
        'Name geändert', 'Name entfernt',
        'Überschrift der Gästeseite (Deutsch)', 'Hochformat', 'Stage (20 s)',
        'Rot', 'Blau', 'Rotation', 'Banner',
    ],
}
# fmt: on


@pytest.mark.parametrize('area', ['projector', 'onsite'])
@pytest.mark.parametrize('language', ['de', 'en'])
def test_log_pages_show_the_new_entries(
    client, party, admin, german, area, language
):
    _make_all_kinds(party, admin)

    table = _log_table(client, party, area, language)
    text = unescape(table)

    expected = [e for e in EXPECTED[language] if e != 'GV orange']
    if language == 'en':
        expected.remove('Projector Shows')
    assert [e for e in expected if e not in text] == []
    for name in 'Foyer <b>', 'Car <i>', 'Halle <u>':
        assert name in text
        assert name not in table
    assert 'None' not in text
    assert '<a ' not in table
    for raw in (
        'guest_heading',
        'tournament:',
        'show-',
        'template-',
        'name-',
        'portrait',
        'landscape',
        'rotation',
    ):
        assert raw not in text


def _count_log_queries(client, party, area):
    statements = []

    def record(*args):
        statements.append(args[2])

    sqlalchemy_event.listen(db.engine, 'before_cursor_execute', record)
    try:
        _log_table(client, party, area, 'en')
    finally:
        sqlalchemy_event.remove(db.engine, 'before_cursor_execute', record)
    return len(statements)


@pytest.mark.parametrize('area', ['projector', 'onsite'])
def test_log_page_queries_do_not_grow(client, party, admin, area):
    make_message(party, admin)
    _make_all_kinds(party, admin)
    _count_log_queries(client, party, area)  # warm up
    count = _count_log_queries(client, party, area)
    entries = len(_entries(party))

    for number in range(3):
        show = _create(party, admin, f'Show {number}')
        _update(show, admin, name=f'Room {number}').unwrap()
        _delete(_create(party, admin, f'Gone {number}'), admin).unwrap()

    assert len(_entries(party)) == entries + 12
    assert _count_log_queries(client, party, area) == count


def test_purged_entries_say_that_the_text_is_gone(
    client,
    make_orga_party,  # noqa: F811
    admin,
):
    party = make_orga_party(ends_in=timedelta(seconds=-1))
    _create(party, admin)
    announcement_purge_service.purge_texts(
        party, initiator_id=admin.id
    ).unwrap()

    table = _log_table(client, party, 'onsite', 'en')

    assert 'Show created' in table
    assert table.count('Text deleted') == 1
    assert 'None' not in table
