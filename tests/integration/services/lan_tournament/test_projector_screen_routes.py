"""
tests.integration.services.lan_tournament.test_projector_screen_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from datetime import datetime, UTC
import html

from babel.support import NullTranslations
import flask_babel
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_projector_service as service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.blueprints.site import projector_views
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import create_site, http_client, log_in_user


HOSTILE_NAME = '<img src=x onerror=alert(1)>'


@pytest.fixture(scope='module')
def brand(make_brand, admin_app):
    token = generate_uuid7().hex[-10:]
    return make_brand(f'ltps{token}', f'Projector screens {token}')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user() for _ in range(2)]


@pytest.fixture(scope='module')
def admin(users):
    return users[0]


@pytest.fixture(scope='module')
def make_screen_party(make_party, make_site_app, brand):
    """Make a party and the app of a site that shows it."""

    def _wrapper(*, with_party=True):
        token = generate_uuid7().hex[-12:]
        party = make_party(
            brand, PartyID(f'ltps-{token}'), f'Screen party {token}'
        )
        server_name = f'ltps-{token}.test'
        create_site(
            SiteID(f'ltps-{token}'),
            brand.id,
            server_name=server_name,
            party_id=party.id if with_party else None,
        )
        return party, make_site_app(server_name, SiteID(f'ltps-{token}'))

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
def screen(party, admin):
    return service.create_screen(
        party.id, 'Halle', initiator_id=admin.id
    ).unwrap()


@pytest.fixture(scope='module')
def tournament(party, users, admin):
    """A running team match, one team with a hostile name."""
    tournament, _ = tournament_service.create_tournament(
        party.id,
        'Screen Cup',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        min_players_in_team=1,
        max_players_in_team=1,
    ).unwrap()
    for user, name in zip(users, [HOSTILE_NAME, 'Harmless'], strict=True):
        tournament_repository.create_participant(
            TournamentParticipant(
                id=TournamentParticipantID(generate_uuid7()),
                user_id=user.id,
                tournament_id=tournament.id,
                substitute_player=False,
                team_id=None,
                created_at=datetime.now(UTC),
            )
        )
        db.session.commit()
        tournament_team_service.create_team(
            tournament.id, name, user.id
        ).unwrap()
    db.session.commit()
    _set_status(tournament, admin, TournamentStatus.REGISTRATION_CLOSED)
    board = tournament_seeding_service.get_board(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    tournament_seeding_service.generate_from_seeding(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    ).unwrap()
    _set_status(tournament, admin, TournamentStatus.ONGOING)
    return tournament


def _set_status(tournament, admin, status):
    tournament_service.change_status(tournament.id, status, admin.id).unwrap()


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


def _get(app, path, *, user_id=None, method='GET', headers=None):
    with http_client(app, user_id=user_id) as client:
        return client.open(
            f'http://{app.config["SERVER_NAME"]}{path}',
            method=method,
            headers=headers,
        )


def _path(slug, *, state=False):
    return f'/lan-tournaments/screens/{slug}' + ('/state' if state else '')


@contextmanager
def _writes():
    recorded = []

    def record(conn, cursor, statement, parameters, context, executemany):
        verb = statement.lstrip().split(None, 1)[0].upper()
        if verb in {'INSERT', 'UPDATE', 'DELETE'}:
            recorded.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield recorded
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def test_anonymous_sees_the_screen(app, party, screen, tournament):
    response = _get(app, _path(screen.slug))

    assert response.status_code == 200
    assert response.content_type.startswith('text/html')
    assert response.headers['Cache-Control'] == 'no-store'
    body = response.get_data(as_text=True)
    assert '<html lang="de">' in body
    assert '<meta name="robots" content="noindex">' in body
    assert f'<title>{screen.name}</title>' in body
    assert f'data-state-url="{_path(screen.slug, state=True)}"' in body
    assert 'data-time-zone="Europe/Berlin"' in body
    assert html.escape(party.title) in body
    assert 'Screen Cup' in body
    assert '&lt;img src=x onerror=alert(1)&gt;' in body
    assert '<img src=x' not in body


def test_state_is_json_without_cache(app, screen, tournament):
    response = _get(app, _path(screen.slug, state=True))

    assert response.status_code == 200
    assert response.content_type == 'application/json'
    assert response.headers['Cache-Control'] == 'no-store'
    payload = response.get_json()
    assert set(payload) == {'revision', 'seconds', 'now', 'pages'}
    assert payload['revision'] == screen.revision
    assert payload['seconds'] == screen.settings.seconds_per_view
    assert datetime.strptime(payload['now'], '%Y-%m-%dT%H:%M:%SZ')
    assert payload['pages']
    for page in payload['pages']:
        assert set(page) == {'key', 'html'}
        assert page['html'].count('<section ') == 1
        assert f'data-page-key="{page["key"]}"' in page['html']
    markup = ''.join(page['html'] for page in payload['pages'])
    assert '&lt;img src=x onerror=alert(1)&gt;' in markup
    assert '<img src=x' not in markup


@pytest.mark.parametrize('state', [False, True])
def test_answer_is_the_same_for_every_viewer(
    app, screen, tournament, users, monkeypatch, state
):
    now = datetime.now(UTC)
    monkeypatch.setattr(projector_views, '_now', lambda: now)
    log_in_user(users[1].id)
    path = _path(screen.slug, state=state)

    anonymous = _get(app, path)
    logged_in = _get(
        app, path, user_id=users[1].id, headers={'Accept-Language': 'en'}
    )

    assert logged_in.status_code == 200
    assert logged_in.data == anonymous.data


@pytest.mark.parametrize('state', [False, True])
def test_texts_are_german_for_every_browser(
    app, screen, tournament, monkeypatch, state
):
    locales = []
    real = projector_views.tournament_projector_show_service.build_pages

    def spy(*args):
        locales.append(str(flask_babel.get_locale()))
        return real(*args)

    monkeypatch.setattr(
        projector_views.tournament_projector_show_service, 'build_pages', spy
    )

    _get(
        app,
        _path(screen.slug, state=state),
        headers={'Accept-Language': 'en'},
    )

    assert locales == ['de']


@pytest.mark.parametrize('state', [False, True])
def test_screen_of_another_party_is_404(
    app, admin, make_screen_party, screen, state
):
    other_party, other_app = make_screen_party()
    foreign = service.create_screen(
        other_party.id, 'Foreign stage', initiator_id=admin.id
    ).unwrap()

    assert _get(app, _path(foreign.slug, state=state)).status_code == 404
    assert _get(other_app, _path(screen.slug, state=state)).status_code == 404
    assert _get(other_app, _path(foreign.slug, state=state)).status_code == 200


@pytest.mark.parametrize('method', ['GET', 'HEAD'])
@pytest.mark.parametrize('state', [False, True])
@pytest.mark.parametrize(
    'slug',
    [
        'nope',
        'halle%00',
        '%00',
        'ha/lle',
        '..%2Fhalle',
        '%ED%A0%80',
        'a' * 5000,
    ],
    ids=[
        'unknown',
        'nul-suffix',
        'nul',
        'slash',
        'traversal',
        'surrogate',
        'long',
    ],
)
def test_unknown_slug_is_404(app, screen, method, state, slug):
    response = _get(app, _path(slug, state=state), method=method)

    assert response.status_code == 404


@pytest.mark.parametrize('state', [False, True])
def test_site_without_party_is_404(make_screen_party, admin, state):
    party, app = make_screen_party(with_party=False)
    screen = service.create_screen(
        party.id, 'Halle', initiator_id=admin.id
    ).unwrap()

    assert _get(app, _path(screen.slug, state=state)).status_code == 404


@pytest.mark.parametrize('logged_in', [False, True])
def test_state_writes_nothing(app, screen, tournament, users, logged_in):
    user_id = users[1].id if logged_in else None
    if user_id:
        log_in_user(user_id)

    with _writes() as writes:
        for state in (False, True):
            response = _get(
                app, _path(screen.slug, state=state), user_id=user_id
            )
            assert response.status_code == 200

    assert writes == []


@pytest.mark.parametrize('state', [False, True])
def test_only_reading_methods_are_allowed(app, screen, state):
    for method in ['POST', 'PUT', 'PATCH', 'DELETE']:
        response = _get(app, _path(screen.slug, state=state), method=method)

        assert response.status_code == 405
