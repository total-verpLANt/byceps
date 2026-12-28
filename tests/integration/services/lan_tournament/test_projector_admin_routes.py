"""
tests.integration.services.lan_tournament.test_projector_admin_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import html
import re

from babel.support import NullTranslations
from flask import render_template
import flask_babel
import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_projector_service as service,
    tournament_service,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_SESSION_KEY,
    CSRF_TOKEN_LENGTH,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.projector_screen import (
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.projector_form_helpers import (
    build_form_context,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.services.user.dbmodels import DbUser
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, log_in_user


BASE = 'http://admin.acmecon.test/lan-tournaments'


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    token = generate_uuid7().hex[-10:]
    return make_brand(f'ltpa{token}', f'Projector admin {token}')


@pytest.fixture
def make_screen_party(make_party, brand):
    def _wrapper(*, with_site=True):
        token = generate_uuid7().hex[-12:]
        party = make_party(
            brand, PartyID(f'ltpa-{token}'), f'Projector party {token}'
        )
        if with_site:
            create_site(
                SiteID(f'ltpa-{token}'),
                brand.id,
                server_name=f'ltpa-{token}.test',
                party_id=party.id,
            )
        return party

    return _wrapper


@pytest.fixture
def party(make_screen_party):
    return make_screen_party()


def _logged_in(make_admin, permissions):
    user = make_admin({'admin.access'} | permissions)
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin, {'lan_tournament.view', 'lan_tournament.administrate'}
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _logged_in(
        make_admin,
        {
            'lan_tournament.view',
            'lan_tournament.update',
            'lan_tournament.maintain',
        },
    )


@pytest.fixture
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(autouse=True)
def english(monkeypatch):
    """Show the msgids, whatever catalogue is compiled."""
    translations = NullTranslations()
    monkeypatch.setattr(
        flask_babel.Domain, 'get_translations', lambda self: translations
    )


@pytest.fixture(autouse=True)
def _context(admin_app):
    yield
    db.session.rollback()


# -- helpers --


def _list_url(party):
    return f'{BASE}/for_party/{party.id}/screens'


def _url(party, screen, action):
    return f'{_list_url(party)}/{screen.id}/{action}'


def _create(party, admin, name='Halle'):
    return service.create_screen(party.id, name, initiator_id=admin.id).unwrap()


def _reload(screen):
    db.session.rollback()
    return service.find_screen(screen.party_id, screen.id)


def _get(client, party, screen=None):
    query = {} if screen is None else {'screen': str(screen.id)}
    response = client.get(_list_url(party), query_string=query)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _token(client, party):
    page = _get(client, party)
    return re.search(r'name="csrf_token" value="([^"]+)"', page)[1]


def _settings_form(client, screen, **changes):
    return {
        'csrf_token': _token(client, _Party(screen.party_id)),
        'expected_revision': str(screen.revision),
        'mode': 'show',
        'all_tournaments': '1',
        'view': ['now', 'winners'],
        'seconds': '30',
    } | changes


class _Party:
    def __init__(self, party_id):
        self.id = party_id


def _input_value(page, element_id):
    tag = re.search(rf'<input[^>]*id="{element_id}"[^>]*>', page)[0]
    return html.unescape(re.search(r'value="([^"]*)"', tag)[1])


def _rename_revision(page):
    form = re.search(r'/rename">(.*?)</form>', page, re.DOTALL)[1]
    return re.search(r'name="expected_revision" value="([^"]*)"', form)[1]


def _open_dialogs(page):
    """Return the dialogs that show the reason of a refusal."""
    return re.findall(
        r'<dialog[^>]*id="ltp-dialog-(\w+)"[^>]* open data-ltp-reopen>'
        r'(?:(?!</dialog>).)*role="alert"',
        page,
        re.DOTALL,
    )


def _field_names(form):
    return set(re.findall(r'<(?:input|select)[^>]* name="([^"]+)"', form))


def _event_types(party):
    db.session.rollback()
    return [
        entry.event_type
        for entry in db.session.scalars(
            select(DbTournamentLogEntry).order_by(
                DbTournamentLogEntry.occurred_at
            )
        )
        if entry.data.get('party_id') == str(party.id)
    ]


def _screen_names(party):
    db.session.rollback()
    return [s.name for s in service.get_screens_for_party(party.id)]


def _latest_changes(page):
    return re.search(
        r'<details class="ltp-card ltp-changes">\s*<summary>Latest changes'
        r'</summary>(.*?)\n  </details>',
        page,
        re.DOTALL,
    )[1]


# -- tests --


def test_create_rename_delete(client, party, admin):
    response = client.post(
        _list_url(party),
        data={'csrf_token': _token(client, party), 'name': ' Halle '},
    )

    assert response.status_code == 303
    (screen,) = service.get_screens_for_party(party.id)
    assert screen.name == 'Halle'
    assert response.location.endswith(f'/screens?screen={screen.id}')

    address = f'https://{party.id}.test/lan-tournaments/screens/halle'
    assert f'href="{address}"' in _get(client, party)

    # A second screen of the same name is refused, the input stays.
    response = client.post(
        _list_url(party),
        data={'csrf_token': _token(client, party), 'name': 'halle'},
    )
    assert response.status_code == 400
    page = response.get_data(as_text=True)
    assert service.SCREEN_NAME_TAKEN_ERROR in page
    assert _input_value(page, 'ltp-create-name') == 'halle'
    assert _open_dialogs(page) == ['create']

    token = _token(client, party)
    response = client.post(
        _url(party, screen, 'rename'),
        data={
            'csrf_token': token,
            'expected_revision': str(screen.revision),
            'name': 'Bühne',
        },
    )
    assert response.status_code == 303
    renamed = _reload(screen)
    assert (renamed.name, renamed.slug) == ('Bühne', 'halle')

    for revision in str(screen.revision), 'x':
        response = client.post(
            _url(party, screen, 'rename'),
            data={
                'csrf_token': token,
                'expected_revision': revision,
                'name': 'Catering',
            },
        )
        assert response.status_code == 409
        page = response.get_data(as_text=True)
        assert _input_value(page, 'ltp-rename-name') == 'Catering'
        assert _open_dialogs(page) == ['rename']
        # A refused stale page stays stale until it is reloaded.
        sent = revision if revision.isdigit() else str(renamed.revision)
        assert _rename_revision(page) == sent
    assert _screen_names(party) == ['Bühne']

    response = client.post(
        _url(party, screen, 'delete'), data={'csrf_token': token}
    )
    assert response.status_code == 303
    assert response.location.endswith(f'/for_party/{party.id}/screens')
    assert _screen_names(party) == []
    assert _event_types(party) == [
        'projector-screen-created',
        'projector-screen-renamed',
        'projector-screen-deleted',
    ]


def test_party_without_site_gets_a_notice(client, make_screen_party, admin):
    party = make_screen_party(with_site=False)
    _create(party, admin)

    page = _get(client, party)

    assert 'so the screens have no public address yet' in page
    assert '<iframe' not in page
    assert 'data-ltp-copy' not in page
    assert '/lan-tournaments/screens/halle' not in page


def test_party_without_screens(client, party):
    page = _get(client, party)

    assert 'No screen yet' in page
    assert 'ltp-dialog-create' in page
    assert 'ltp-dialog-delete' not in page
    assert '<iframe' not in page


def test_preview_shows_the_selected_screen(client, party, admin):
    _create(party, admin)
    screen = _create(party, admin, 'Stage')

    page = _get(client, party, screen)

    address = f'https://{party.id}.test/lan-tournaments/screens/stage'
    assert re.findall(r'<iframe src="([^"]*)"', page) == [address]
    assert f'data-ltp-copy="{address}"' in page
    assert _open_dialogs(page) == []
    assert 'data-ltp-unsaved' not in page


def test_admin_and_orga_forms_send_the_same_fields(
    client, party, admin, admin_app
):
    screen = _create(party, admin)
    tournament_service.create_tournament(
        party.id,
        'Open Cup',
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    ).unwrap()
    page = _get(client, party, screen)
    admin_form = re.search(r'/settings".*?</form>', page, re.DOTALL)[0]

    context = build_form_context(
        screen, service.get_selectable_tournaments(party.id)
    ) | {'csrf_token': 'token'}
    with admin_app.test_request_context():
        orga_form = render_template(
            'common/lan_tournament/_projector_form.html',
            projector_form=context,
        )

    names = _field_names(admin_form)
    assert names == _field_names(orga_form)
    assert names == {
        'csrf_token',
        'expected_revision',
        'mode',
        'bracket_tournament_id',
        'all_tournaments',
        'tournament_id',
        'seconds',
        'view',
    }


def test_settings(client, party, admin):
    screen = _create(party, admin)
    tournament, _ = tournament_service.create_tournament(
        party.id,
        'Open Cup',
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    ).unwrap()
    tournament_service.create_tournament(
        party.id, 'Secret Draft', tournament_status=TournamentStatus.DRAFT
    ).unwrap()

    page = _get(client, party, screen)
    assert 'Open Cup' in page
    assert 'Secret Draft' not in page
    assert 'behavior/lan_tournament_projector_form.js' in page

    url = _url(party, screen, 'settings')
    form = _settings_form(client, screen)
    response = client.post(url, data=form)

    assert response.status_code == 303
    assert response.location.endswith(f'/screens?screen={screen.id}')
    changed = _reload(screen)
    assert changed.settings == ScreenSettings(
        mode=ScreenMode.SHOW,
        views=(ScreenView.NOW, ScreenView.WINNERS),
        seconds_per_view=30,
    )
    assert _event_types(party)[-1] == 'projector-screen-settings-changed'

    bracket_form = _settings_form(
        client,
        changed,
        mode='bracket',
        bracket_tournament_id=str(tournament.id),
    )
    assert client.post(url, data=bracket_form).status_code == 303
    assert _reload(screen).settings.bracket_tournament_id == tournament.id


@pytest.mark.parametrize(
    ('changes', 'error'),
    [
        ({'seconds': '4'}, service.SCREEN_SECONDS_ERROR),
        ({'mode': 'evil'}, 'The form contained an invalid value.'),
        ({'view': []}, service.SCREEN_VIEWS_ERROR),
    ],
)
def test_refused_settings_change_nothing(client, party, admin, changes, error):
    screen = _create(party, admin)

    response = client.post(
        _url(party, screen, 'settings'),
        data=_settings_form(client, screen, **changes),
    )

    assert response.status_code == 400
    page = response.get_data(as_text=True)
    assert error in page
    assert 'data-ltp-unsaved' in page
    assert _open_dialogs(page) == []
    assert _input_value(page, 'ltp-form-seconds') == changes.get(
        'seconds', '30'
    )
    assert _reload(screen) == screen


def test_stale_settings_stay_stale(client, party, admin):
    screen = _create(party, admin)
    url = _url(party, screen, 'settings')
    assert (
        client.post(url, data=_settings_form(client, screen)).status_code == 303
    )
    stored = _reload(screen)

    response = client.post(
        url, data=_settings_form(client, screen, seconds='99')
    )

    assert response.status_code == 409
    page = response.get_data(as_text=True)
    assert service.SCREEN_STALE_ERROR in page
    assert _input_value(page, 'ltp-form-seconds') == '99'
    assert f'name="expected_revision" value="{screen.revision}"' in page
    assert _reload(screen) == stored


def test_forms_are_not_restored_by_the_browser(client, party, admin):
    screen = _create(party, admin)

    forms = re.findall(r'<form[^>]*method="post"[^>]*>', _get(client, party))

    own = [f for f in forms if f'/for_party/{party.id}/screens' in f]
    assert len(own) == 4
    assert all('autocomplete="off"' in f for f in own)
    assert any(f'/{screen.id}/settings' in f for f in own)


def test_names_are_escaped(client, party, admin):
    screen = _create(party, admin, '<script>alert(1)</script>')

    assert '<script>alert' not in _get(client, party, screen)

    response = client.post(
        _url(party, screen, 'delete'),
        data={'csrf_token': _token(client, party)},
        follow_redirects=True,
    )
    assert '<script>alert' not in response.get_data(as_text=True)


def test_needs_administrate(make_client, admin_app, party, admin, viewer):
    screen = _create(party, admin)
    viewer_client = make_client(admin_app, user_id=viewer.id)
    anonymous = make_client(admin_app)

    # A valid token, so that only the permission can refuse.
    token = 'v' * CSRF_TOKEN_LENGTH
    with viewer_client.session_transaction(base_url=BASE) as session:
        session[CSRF_SESSION_KEY] = {'user_id': str(viewer.id), 'token': token}
    data = {
        'csrf_token': token,
        'expected_revision': str(screen.revision),
        'name': 'Neu',
        'mode': 'matches',
        'all_tournaments': '1',
        'seconds': '30',
    }

    for client in viewer_client, anonymous:
        responses = [
            client.get(_list_url(party)),
            client.post(_list_url(party), data=data),
            client.post(_url(party, screen, 'settings'), data=data),
            client.post(_url(party, screen, 'rename'), data=data),
            client.post(_url(party, screen, 'delete'), data=data),
        ]
        assert [r.status_code for r in responses] == [403] * 5

    assert _screen_names(party) == ['Halle']
    assert _reload(screen) == screen


def test_screen_of_another_party_is_404(
    client, party, make_screen_party, admin
):
    foreign = _create(make_screen_party(), admin, 'Fremd')
    token = _token(client, party)
    data = _settings_form(client, foreign) | {
        'csrf_token': token,
        'name': 'Meins',
    }

    for screen_id in str(foreign.id), str(generate_uuid7()), 'nonsense', '':
        response = client.get(
            _list_url(party), query_string={'screen': screen_id}
        )
        assert response.status_code == 404

    for action in 'settings', 'rename', 'delete':
        response = client.post(_url(party, foreign, action), data=data)
        assert response.status_code == 404

    assert _reload(foreign) == foreign


def test_missing_csrf_token_is_refused(client, party, admin):
    screen = _create(party, admin)
    _get(client, party)  # The session holds a token now.
    settings = _settings_form(client, screen)
    del settings['csrf_token']
    posts = [
        (_list_url(party), {'name': 'Neu'}),
        (_url(party, screen, 'settings'), settings),
        (
            _url(party, screen, 'rename'),
            {'name': 'Neu', 'expected_revision': str(screen.revision)},
        ),
        (_url(party, screen, 'delete'), {}),
    ]

    for url, data in posts:
        for token in None, '', 'A' * 43:
            sent = data if token is None else data | {'csrf_token': token}
            assert client.post(url, data=sent).status_code == 403

    assert _screen_names(party) == ['Halle']
    assert _reload(screen) == screen


def test_tab_only_with_permission(
    make_client, admin_app, client, party, admin, viewer
):
    link = f'href="/lan-tournaments/for_party/{party.id}/screens"'
    load_url = f'{BASE}/for_party/{party.id}/load'

    viewer_page = make_client(admin_app, user_id=viewer.id).get(load_url)
    admin_page = client.get(load_url)

    assert viewer_page.status_code == admin_page.status_code == 200
    assert link not in viewer_page.get_data(as_text=True)
    assert link in admin_page.get_data(as_text=True)


def test_latest_changes(client, party, make_screen_party, admin, make_user):
    _create(make_screen_party(), admin, 'Fremd')
    assert 'No changes yet.' in _latest_changes(_get(client, party))

    gone = make_user()
    hostile = '<img src=x onerror=alert(1)>'
    screen = service.create_screen(
        party.id, hostile, initiator_id=gone.id
    ).unwrap()
    service.rename_screen(
        party.id,
        screen.id,
        'Foyer',
        expected_revision=1,
        initiator_id=admin.id,
    ).unwrap()
    service.delete_screen(party.id, screen.id, initiator_id=admin.id).unwrap()
    db_user = db.session.get(DbUser, gone.id)
    db_user.screen_name = None
    db_user.deleted = True
    db.session.commit()

    section = _latest_changes(_get(client, party))

    assert re.findall(r'<td><b>([^<]*)</b>', section) == [
        'Projector screen deleted',
        'Projector screen renamed',
        'Projector screen created',
    ]
    assert f'<td>{admin.screen_name}</td>' in section
    assert '<td>Unknown</td>' in section
    assert '<dt>Previous name</dt>' in section
    assert '&lt;img src=x onerror=alert(1)&gt;' in section
    assert '<img' not in section
    for unwanted in 'Fremd', 'party_id', str(party.id), str(screen.id):
        assert unwanted not in section
    assert 'No changes yet.' not in section
