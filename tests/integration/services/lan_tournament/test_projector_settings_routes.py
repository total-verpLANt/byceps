"""
tests.integration.services.lan_tournament.test_projector_settings_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import html
import pathlib
import re
from types import SimpleNamespace

from babel.support import NullTranslations
import flask_babel
from jinja2 import DictLoader, Environment, StrictUndefined
import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_projector_service as service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.projector_screen import ScreenMode
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, log_in_user


BASE = '/lan-tournaments'
_GV_NAV = pathlib.Path(
    'sites/genial-verplant/template_overrides/site/lan_tournament/'
    '_overview_nav.html'
)


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    token = generate_uuid7().hex[-10:]
    return make_brand(f'ltpo{token}', f'Projector orga {token}')


@pytest.fixture(scope='module')
def make_screen_party(make_party, make_site_app, brand):
    """Make a party and the app of a site that shows it."""

    def _wrapper():
        token = generate_uuid7().hex[-12:]
        party = make_party(
            brand, PartyID(f'ltpo-{token}'), f'Orga screen party {token}'
        )
        server_name = f'ltpo-{token}.test'
        create_site(
            SiteID(f'ltpo-{token}'),
            brand.id,
            server_name=server_name,
            party_id=party.id,
        )
        return party, make_site_app(server_name, SiteID(f'ltpo-{token}'))

    return _wrapper


@pytest.fixture(scope='module')
def party_and_app(make_screen_party):
    return make_screen_party()


@pytest.fixture(scope='module')
def party(party_and_app):
    return party_and_app[0]


@pytest.fixture(scope='module')
def app(party_and_app):
    return party_and_app[1]


@pytest.fixture(scope='module')
def other_party(make_screen_party):
    return make_screen_party()[0]


@pytest.fixture(scope='module')
def creator(make_user):
    return make_user()


@pytest.fixture(scope='module')
def make_logged_in(make_user):
    def _wrapper():
        user = make_user()
        log_in_user(user.id)
        return user

    return _wrapper


def _create_tournament(party, name, status):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        name,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=status,
        min_players_in_team=1,
        max_players_in_team=1,
    ).unwrap()
    db.session.commit()
    return tournament


@pytest.fixture(scope='module')
def tournament(party):
    return _create_tournament(
        party, 'Settings Cup', TournamentStatus.REGISTRATION_OPEN
    )


@pytest.fixture(scope='module')
def draft(party):
    return _create_tournament(party, 'Secret Draft', TournamentStatus.DRAFT)


@pytest.fixture(scope='module')
def orga(make_logged_in, creator, draft):
    """An orga of a draft only, who is an orga of the party nonetheless."""
    user = make_logged_in()
    tournament_orga_service.assign_orga(draft.id, user.id, creator.id).unwrap()
    return user


@pytest.fixture(scope='module')
def foreign_orga(make_logged_in, creator, other_party):
    user = make_logged_in()
    elsewhere = _create_tournament(
        other_party, 'Elsewhere', TournamentStatus.REGISTRATION_OPEN
    )
    tournament_orga_service.assign_orga(
        elsewhere.id, user.id, creator.id
    ).unwrap()
    return user


@pytest.fixture(scope='module')
def participant(make_logged_in):
    return make_logged_in()


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin({'lan_tournament.administrate'})
    log_in_user(user.id)
    return user


@pytest.fixture
def make_screen(party, creator, tournament, draft):
    def _wrapper(name=None):
        name = name or f'Halle {generate_uuid7().hex[-8:]}'
        return service.create_screen(
            party.id, name, initiator_id=creator.id
        ).unwrap()

    yield _wrapper

    db.session.rollback()
    for screen in service.get_screens_for_party(party.id):
        service.delete_screen(party.id, screen.id, initiator_id=creator.id)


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


@pytest.fixture
def client_of(make_client, app):
    def _wrapper(user=None):
        return make_client(app, user_id=None if user is None else user.id)

    return _wrapper


def _url(app, path):
    return f'http://{app.config["SERVER_NAME"]}{BASE}{path}'


def _page(client, app, screen):
    response = client.get(_url(app, f'/orga/screens/{screen.slug}'))
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _token(client, app, screen):
    page = _page(client, app, screen)
    return re.search(r'name="csrf_token" value="([^"]+)"', page)[1]


def _form(token, screen, **changes):
    return {
        'csrf_token': token,
        'expected_revision': str(screen.revision),
        'mode': 'show',
        'all_tournaments': '1',
        'view': ['now', 'winners'],
        'seconds': '30',
    } | changes


def _post(client, app, screen, data):
    return client.post(_url(app, f'/orga/screens/{screen.slug}'), data=data)


def _reload(screen):
    db.session.rollback()
    return service.find_screen(screen.party_id, screen.id)


def _log_entries(screen):
    db.session.rollback()
    return [
        entry
        for entry in db.session.scalars(
            select(DbTournamentLogEntry).order_by(
                DbTournamentLogEntry.occurred_at
            )
        )
        if entry.data.get('screen_id') == str(screen.id)
    ]


def _input_value(page, name):
    tag = re.search(rf'<input[^>]*name="{name}"[^>]*>', page)[0]
    return html.unescape(re.search(r'value="([^"]*)"', tag)[1])


# -- tests --


@pytest.mark.parametrize('who', ['orga', 'admin'])
def test_orga_of_the_party_changes_any_screen(
    request, app, client_of, make_screen, tournament, who
):
    user = request.getfixturevalue(who)
    screens = [make_screen(), make_screen()]
    client = client_of(user)

    for screen in screens:
        token = _token(client, app, screen)
        response = _post(
            client,
            app,
            screen,
            _form(
                token,
                screen,
                mode='bracket',
                bracket_tournament_id=str(tournament.id),
                seconds='42',
            ),
        )

        assert response.status_code == 303
        assert response.location.endswith(f'{BASE}/orga/screens/{screen.slug}')
        saved = _reload(screen)
        assert saved.settings.mode is ScreenMode.BRACKET
        assert saved.settings.seconds_per_view == 42
        assert saved.settings.bracket_tournament_id == tournament.id
        entry = _log_entries(screen)[-1]
        assert entry.event_type == 'projector-screen-settings-changed'
        assert entry.initiator_id == user.id
        following = client.get(response.location).get_data(as_text=True)
        assert f'Saved. “{screen.name}” shows the change' in following


def test_settings_page(app, party, client_of, make_screen, orga):
    first = make_screen('Alpha <b>&"')
    second = make_screen('Beta')
    client = client_of(orga)

    response = client.get(_url(app, '/orga/screens'))

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'Alpha &lt;b&gt;' in page
    assert '<b>&"' not in page
    current = re.findall(r'<a [^>]*aria-current="page"[^>]*>', page)
    assert any(f'/orga/screens/{first.slug}"' in a for a in current)
    assert f'/orga/screens/{second.slug}"' in page
    public = f'https://{app.config["SERVER_NAME"]}{BASE}/screens/{first.slug}'
    assert f'href="{public}" target="_blank" rel="noopener"' in page
    assert re.search(r'<form method="post" autocomplete="off" ', page)
    assert re.search(
        r'<script src="[^"]*lan_tournament_projector_form\.js[^"]*" defer>',
        page,
    )
    assert 'Settings Cup' in page
    assert 'Secret Draft' not in page


def test_no_screens_yet(app, client_of, make_screen, orga):
    response = client_of(orga).get(_url(app, '/orga/screens'))

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'An admin has to create one.' in page
    assert 'name="csrf_token"' not in page


def test_orga_of_another_party_is_refused(
    app, client_of, make_screen, orga, foreign_orga
):
    screen = make_screen()
    token = _token(client_of(orga), app, screen)
    client = client_of(foreign_orga)

    for path in ('/orga/screens', f'/orga/screens/{screen.slug}'):
        assert client.get(_url(app, path)).status_code == 403
    assert _post(client, app, screen, _form(token, screen)).status_code == 403

    assert _reload(screen).revision == screen.revision


def test_screen_of_another_party_is_404(
    app, client_of, make_screen, orga, other_party, creator
):
    own = make_screen()
    foreign = service.create_screen(
        other_party.id,
        f'Foreign {generate_uuid7().hex[-8:]}',
        initiator_id=creator.id,
    ).unwrap()
    client = client_of(orga)
    token = _token(client, app, own)

    assert (
        client.get(_url(app, f'/orga/screens/{foreign.slug}')).status_code
        == 404
    )
    response = _post(client, app, foreign, _form(token, foreign))
    assert response.status_code == 404
    assert _reload(foreign).revision == foreign.revision


def test_visitor_and_participant_are_refused(
    app, client_of, make_screen, orga, participant
):
    screen = make_screen()
    token = _token(client_of(orga), app, screen)
    paths = ('/orga/screens', f'/orga/screens/{screen.slug}')

    visitor = client_of()
    for path in paths:
        response = visitor.get(_url(app, path))
        assert response.status_code == 302
        assert 'log_in' in response.location
    response = _post(visitor, app, screen, _form(token, screen))
    assert response.status_code == 302
    assert 'log_in' in response.location

    client = client_of(participant)
    for path in paths:
        assert client.get(_url(app, path)).status_code == 403
    response = _post(client, app, screen, _form(token, screen))
    assert response.status_code == 403

    assert _reload(screen).revision == screen.revision


def test_revoked_orga_is_refused(
    app, client_of, make_screen, make_logged_in, creator, tournament
):
    screen = make_screen()
    user = make_logged_in()
    tournament_orga_service.assign_orga(
        tournament.id, user.id, creator.id
    ).unwrap()
    client = client_of(user)
    token = _token(client, app, screen)

    tournament_orga_service.revoke_orga(
        tournament.id, user.id, creator.id
    ).unwrap()

    assert client.get(_url(app, '/orga/screens')).status_code == 403
    assert _post(client, app, screen, _form(token, screen)).status_code == 403
    assert _reload(screen).revision == screen.revision


@pytest.mark.parametrize('token', [None, '', 'x' * 43])
def test_missing_csrf_token_is_refused(
    app, client_of, make_screen, orga, token
):
    screen = make_screen()
    client = client_of(orga)
    _token(client, app, screen)
    data = _form(token, screen)
    if token is None:
        del data['csrf_token']

    response = _post(client, app, screen, data)

    assert response.status_code == 403
    assert _input_value(response.get_data(as_text=True), 'seconds') == '30'
    assert _reload(screen).revision == screen.revision


# fmt: off
@pytest.mark.parametrize(
    ('changes', 'error'),
    [
        ({'seconds': '4'},       service.SCREEN_SECONDS_ERROR),
        ({'view': []},           service.SCREEN_VIEWS_ERROR),
        ({'mode': 'evil'},       'The form contained an invalid value.'),
    ],
)
# fmt: on
def test_refused_settings_change_nothing(
    app, client_of, make_screen, orga, changes, error
):
    screen = make_screen()
    client = client_of(orga)
    token = _token(client, app, screen)

    response = _post(client, app, screen, _form(token, screen, **changes))

    assert response.status_code == 400
    assert error in html.unescape(response.get_data(as_text=True))
    assert _reload(screen).revision == screen.revision


def test_draft_tournament_is_refused(
    app, client_of, make_screen, orga, draft
):
    screen = make_screen()
    client = client_of(orga)
    token = _token(client, app, screen)

    response = _post(
        client,
        app,
        screen,
        _form(
            token,
            screen,
            mode='bracket',
            bracket_tournament_id=str(draft.id),
        ),
    )

    assert response.status_code == 400
    assert _reload(screen).revision == screen.revision


def test_bracket_mode_ignores_an_empty_selection(
    app, client_of, make_screen, orga, tournament
):
    screen = make_screen()
    client = client_of(orga)
    data = _form(
        _token(client, app, screen),
        screen,
        mode='bracket',
        bracket_tournament_id=str(tournament.id),
    )
    del data['all_tournaments']

    response = _post(client, app, screen, data)

    assert response.status_code == 303
    settings = _reload(screen).settings
    assert settings.mode is ScreenMode.BRACKET
    assert settings.tournament_ids is None


def test_stale_form_keeps_the_input(
    app, client_of, make_screen, orga, admin
):
    screen = make_screen()
    client = client_of(orga)
    token = _token(client, app, screen)
    other = client_of(admin)
    first = _post(
        other,
        app,
        screen,
        _form(_token(other, app, screen), screen, seconds='20'),
    )
    assert first.status_code == 303

    response = _post(
        client, app, screen, _form(token, screen, seconds='77')
    )

    assert response.status_code == 409
    page = response.get_data(as_text=True)
    assert service.SCREEN_STALE_ERROR in page
    assert _input_value(page, 'seconds') == '77'
    assert _input_value(page, 'expected_revision') == str(screen.revision)
    assert _reload(screen).settings.seconds_per_view == 20


def test_orga_cannot_create_rename_or_delete(
    app, party, client_of, make_screen, orga
):
    screen = make_screen('Halle')
    client = client_of(orga)
    token = _token(client, app, screen)
    data = {
        'csrf_token': token,
        'name': 'Renamed',
        'expected_revision': str(screen.revision),
    }

    rules = {
        (rule.rule, method)
        for rule in app.url_map.iter_rules()
        if 'orga/screens' in rule.rule
        for method in rule.methods - {'HEAD', 'OPTIONS'}
    }
    assert rules == {
        (f'{BASE}/orga/screens', 'GET'),
        (f'{BASE}/orga/screens/<slug>', 'GET'),
        (f'{BASE}/orga/screens/<slug>', 'POST'),
    }

    admin_path = f'/for_party/{party.id}/screens'
    for path in (
        '/orga/screens',
        f'/orga/screens/{screen.slug}/rename',
        f'/orga/screens/{screen.slug}/delete',
        admin_path,
        f'{admin_path}/{screen.id}/rename',
        f'{admin_path}/{screen.id}/delete',
    ):
        response = client.post(_url(app, path), data=data)
        assert response.status_code in {404, 405}, path

    _post(client, app, screen, _form(token, screen, name='Renamed'))

    db.session.rollback()
    assert [s.name for s in service.get_screens_for_party(party.id)] == [
        'Halle'
    ]


@pytest.mark.parametrize(
    ('who', 'entitled'),
    [
        (None, False),
        ('participant', False),
        ('foreign_orga', False),
        ('orga', True),
        ('admin', True),
    ],
)
def test_navigation_link_only_for_the_entitled(
    request, app, client_of, tournament, who, entitled
):
    user = None if who is None else request.getfixturevalue(who)

    response = client_of(user).get(_url(app, '/'))

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert (f'href="{BASE}/orga/screens"' in page) is entitled


@pytest.mark.parametrize('mode', ['all', 'personal', 'supervised'])
@pytest.mark.parametrize('entitled', [False, True])
def test_genial_verplant_navigation_links(mode, entitled):
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {
                'nav': _GV_NAV.read_text(),
                'lan_tournament/_category_filter.html': '',
            }
        ),
    )

    page = env.get_template('nav').render(
        _=lambda message: message,
        url_for=lambda endpoint, **kwargs: endpoint,
        g=SimpleNamespace(user=SimpleNamespace(authenticated=True)),
        overview_mode=mode,
        has_orga_assignments=False,
        category_filter=None,
        may_change_projector_screens=entitled,
    )

    assert page.count('href=".orga_screens"') == int(entitled)
