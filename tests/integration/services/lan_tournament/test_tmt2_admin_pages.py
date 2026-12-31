"""
tests.integration.services.lan_tournament.test_tmt2_admin_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The CS2 server page and the TMT2 settings through a real admin app.
"""

from dataclasses import replace
import html
import re
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event
from structlog.testing import capture_logs

from byceps.database import db
from byceps.services.lan_tournament import (
    tmt2_client,
    tournament_repository,
    tournament_service,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import (
    DbTmt2Event,
    DbTmt2Session,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2GameServer,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SeriesScore,
    TournamentDetails,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)
from tests.integration.services.lan_tournament.edit_form_helpers import (
    opened_fingerprint,
)


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'
TOKEN = 'tok-9f3a7c-NEVER-SHOWN'  # noqa: S105
NEW_TOKEN = 'tok-51bd02-ALSO-HIDDEN'  # noqa: S105
TMT2_URL = 'http://tmt2.invalid:8080'

make_match = shared.make_match
_assigned = shared._assigned
_force = shared._force
_queue = shared._queue
_session = shared._session
_start = shared._start


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-admin'), 'TMT2 admin')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Admin{i}') for i in range(6)]


@pytest.fixture(scope='module')
def settings(party, users):
    return _save(party, users, Tmt2Mode.SIMULATOR)


@pytest.fixture(scope='module')
def client(make_admin, make_client, admin_app):
    admin = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.update',
            'lan_tournament.administrate',
        }
    )
    log_in_user(admin.id)
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def viewer_client(make_admin, make_client, admin_app):
    viewer = make_admin({'admin.access', 'lan_tournament.view'})
    log_in_user(viewer.id)
    return make_client(admin_app, user_id=viewer.id)


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    """Keep the services from starting jobs or sending mails."""
    monkeypatch.setattr(service, '_call_later_module', lambda *a, **kw: None)
    fake = SimpleNamespace(enqueue=lambda *a: None, enqueue_at=lambda *a: None)
    monkeypatch.setattr(reconciler, 'jobqueue', fake)


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def tmt2_party(make_party, brand, users):
    """A party of its own that talks to TMT2."""
    token = generate_uuid7().hex[-12:]
    party = make_party(brand, PartyID(f'tmt2-adm-{token}'), f'Adm {token}')
    _save(party, users, Tmt2Mode.TMT2, base_url=TMT2_URL, access_token=TOKEN)
    return party


@pytest.fixture
def backend(monkeypatch):
    """Stand in for TMT2 and record what it was asked."""
    fake = SimpleNamespace(
        servers=(
            _server('10.0.0.1', True, None),
            _server('10.0.0.2', True, 'remote-by-hand'),
            _server('10.0.0.3', False, None),
        ),
        error=None,
        put_back=[],
        timeouts=[],
    )

    def list_game_servers(base_url, token, *, timeout):
        fake.timeouts.append(timeout)
        return Err(fake.error) if fake.error else Ok(fake.servers)

    def put_back_game_server(base_url, token, ip, port):
        fake.put_back.append((ip, port))
        return Ok(None)

    monkeypatch.setattr(tmt2_client, 'list_game_servers', list_game_servers)
    monkeypatch.setattr(
        tmt2_client, 'put_back_game_server', put_back_game_server
    )
    return fake


def _server(ip, usable, tmt_match_id):
    return Tmt2GameServer(
        ip=ip, port=27015, usable=usable, tmt_match_id=tmt_match_id
    )


def _save(party, users, mode, **values):
    existing = settings_service.get_settings(party.id)
    arguments = {
        'base_url': None,
        'access_token': None,
        'webhook_base_url': None,
        'log_address': None,
    } | values
    return settings_service.save_settings(
        party.id,
        mode=mode,
        bot_user_id=users[5].id,
        expected_revision=existing.revision if existing else None,
        initiator_id=users[5].id,
        **arguments,
    ).unwrap()


def _url(party, suffix=''):
    return f'{BASE_URL}/for_party/{party.id}/servers{suffix}'


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.status_code
    return html.unescape(response.get_data(as_text=True))


def _csrf(client, party):
    page = _get(client, _url(party, '/settings'))
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def _post(client, party, suffix, **data):
    data.setdefault('csrf_token', _csrf(client, party))
    return client.post(_url(party, suffix), data=data, follow_redirects=True)


def _form(users, **values):
    return {
        'mode': 'TMT2',
        'base_url': TMT2_URL,
        'access_token': '',
        'bot_user': users[5].screen_name,
        'webhook_base_url': '',
        'log_address': '',
        'revision': '',
    } | values


def _text(response):
    return html.unescape(response.get_data(as_text=True))


def test_token_is_never_shown(client, tmt2_party, users, backend):
    party = tmt2_party
    pages = []

    with capture_logs() as logs:
        pages.append(_get(client, _url(party)))
        pages.append(_get(client, _url(party, '/settings')))
        revision = str(settings_service.get_settings(party.id).revision)
        refused = _post(
            client,
            party,
            '/settings',
            **_form(
                users,
                access_token=NEW_TOKEN,
                log_address='ftp://nope',
                revision=revision,
            ),
        )
        assert refused.status_code == 422
        pages.append(_text(refused))
        saved = _post(
            client,
            party,
            '/settings',
            **_form(users, access_token=NEW_TOKEN, revision=revision),
        )
        assert saved.status_code == 200
        pages.append(_text(saved))
        pages.append(_text(_post(client, party, '/settings/test')))
        backend.error = tmt2_client.Tmt2Error.UNAUTHORIZED
        pages.append(_text(_post(client, party, '/settings/test')))
        pages.append(_get(client, _url(party)))

    assert settings_service.get_settings(party.id).access_token == NEW_TOKEN
    events = repository.get_event_page(party.id)
    for secret in (TOKEN, NEW_TOKEN):
        assert all(secret not in page for page in pages)
        assert secret not in repr(logs)
        assert secret not in repr(events)
    assert re.search(
        r'placeholder="(Saved\. Leave|Gespeichert\. Leer)', pages[1]
    )


def test_settings_are_saved_and_shown(client, tmt2_party, users):
    party = tmt2_party
    revision = settings_service.get_settings(party.id).revision

    response = _post(
        client,
        party,
        '/settings',
        **_form(
            users,
            webhook_base_url='https://lan.example',
            log_address='http://10.0.0.5:8080',
            revision=str(revision),
        ),
    )

    assert response.status_code == 200
    stored = settings_service.get_settings(party.id)
    assert stored.access_token == TOKEN
    assert stored.webhook_base_url == 'https://lan.example'
    assert stored.log_address == 'http://10.0.0.5:8080'
    assert stored.revision == revision + 1
    assert 'value="https://lan.example"' in _text(response)


# fmt: off
@pytest.mark.parametrize(
    ('change', 'error'),
    [
        ({'bot_user': 'nobody-at-all'}, settings_service.BOT_USER_ERROR),
        ({'bot_user': 'x\x00y'},        settings_service.BOT_USER_ERROR),
        ({'revision': '999'},           settings_service.STALE_SETTINGS_ERROR),
        ({'revision': 'abc'},           settings_service.STALE_SETTINGS_ERROR),
        ({'base_url': 'http://other'},  settings_service.TOKEN_REQUIRED_ERROR),
    ],
)
# fmt: on
def test_refused_settings_keep_the_stored_ones(
    client, tmt2_party, users, change, error
):
    party = tmt2_party
    before = settings_service.get_settings(party.id)
    form = _form(users, revision=str(before.revision)) | change

    response = _post(client, party, '/settings', **form)

    assert response.status_code == 422
    assert 'role="alert"' in _text(response)
    assert settings_service.get_settings(party.id) == before


def test_connection_test_reports_the_servers(client, tmt2_party, backend):
    response = _post(client, tmt2_party, '/settings/test')

    assert response.status_code == 200
    page = _text(response)
    assert re.search(r'notification color-success.*?3\.', page, re.S)


def test_server_list_shows_each_state(client, tmt2_party, backend):
    page = _get(client, _url(tmt2_party))

    assert '10.0.0.1:27015' in page
    assert page.count('name="ip"') == 1
    assert 'value="10.0.0.3"' in page
    assert len(backend.timeouts) == 1
    assert backend.timeouts[0].read == 3.0
    assert f'href="{TMT2_URL}"' in page
    assert '/servers/simulator' not in page


def test_unreachable_tmt2_shows_a_notice(client, tmt2_party, backend):
    backend.error = tmt2_client.Tmt2Error.UNREACHABLE

    page = _get(client, _url(tmt2_party))

    assert 'notification color-danger' in page
    assert '10.0.0.1' not in page
    assert '/servers/settings' in page


def test_page_without_settings_offers_the_setup(client, make_party, brand):
    token = generate_uuid7().hex[-12:]
    party = make_party(brand, PartyID(f'tmt2-none-{token}'), f'None {token}')

    page = _get(client, _url(party))

    assert f'/for_party/{party.id}/servers/settings' in page
    assert '<table' not in page


def test_put_back(client, tmt2_party, backend):
    response = _post(
        client, tmt2_party, '/put_back', ip='10.0.0.3', port='27015'
    )

    assert response.status_code == 200
    assert backend.put_back == [('10.0.0.3', 27015)]


@pytest.mark.parametrize(
    ('ip', 'port'),
    [('10.9.9.9', '27015'), ('10.0.0.3', '1'), ('../matches', '27015')],
)
def test_put_back_needs_a_listed_server(
    client, tmt2_party, backend, ip, port
):
    response = _post(client, tmt2_party, '/put_back', ip=ip, port=port)

    assert response.status_code == 404
    assert backend.put_back == []


def test_posts_need_the_csrf_token(client, tmt2_party, users, backend):
    party = tmt2_party
    before = settings_service.get_settings(party.id)

    _post(
        client,
        party,
        '/put_back',
        ip='10.0.0.3',
        port='27015',
        csrf_token='x' * 43,
    )
    saved = _post(
        client,
        party,
        '/settings',
        csrf_token='',
        **_form(users, revision=str(before.revision)),
    )
    backend.timeouts.clear()
    tested = _post(client, party, '/settings/test', csrf_token='')

    assert backend.put_back == []
    assert saved.status_code == tested.status_code == 403
    assert settings_service.get_settings(party.id) == before
    assert backend.timeouts == []


def test_permission_needed(viewer_client, tmt2_party, backend):
    party = tmt2_party
    urls = [_url(party), _url(party, '/settings')]
    posts = [
        _url(party, '/put_back'),
        _url(party, '/settings'),
        _url(party, '/settings/test'),
        _url(party, f'/sessions/{generate_uuid7()}/release'),
    ]

    statuses = [viewer_client.get(url).status_code for url in urls]
    statuses += [viewer_client.post(url).status_code for url in posts]

    assert statuses == [403] * 6
    assert backend.put_back == []
    assert backend.timeouts == []


@pytest.fixture
def no_sessions(party, settings):
    """Drop the sessions that earlier tests left in the shared party."""

    def _clear():
        for model in (DbTmt2Session, DbTmt2Event):
            db.session.execute(delete(model).filter_by(party_id=party.id))
        db.session.commit()

    _clear()
    yield
    db.session.rollback()
    _clear()


def test_match_rows_show_state_and_actions(
    client, party, make_match, no_sessions
):
    live = _assigned(
        make_match(team_size=2),
        state=Tmt2State.LIVE,
        live_at=shared.NOW,
        maps=(
            SeriesMap(map_name='de_nuke', score_a=7, score_b=5, state='LIVE'),
        ),
    )
    failed = _force(
        _queue(make_match()),
        state=Tmt2State.FAILED,
        last_error=tmt2_client.Tmt2Error.UNREACHABLE.value,
    )
    unclear = _assigned(
        make_match(best_of=3),
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
        maps=(
            SeriesMap(
                map_name='de_nuke', score_a=13, score_b=11, state='FINISHED'
            ),
            SeriesMap(
                map_name='de_inferno', score_a=3, score_b=13, state='FINISHED'
            ),
            SeriesMap(
                map_name='de_mirage', score_a=13, score_b=11, state='FINISHED'
            ),
        ),
    )
    waiting = _queue(make_match())

    page = _get(client, _url(party))

    assert 'Nuke 7 : 5' in page
    assert '127.0.0.1:27015' in page
    assert re.search(r'2 : 1 (maps|Maps), 29 : 35', page)
    assert re.search(r'(Place|Platz) 1', page)
    for session, action in (
        (live, 'release'),
        (failed, 'retry'),
        (waiting, 'release'),
    ):
        assert f'/sessions/{session.id}/{action}' in page
    assert f'/sessions/{unclear.id}/' not in page
    assert f'/matches/{unclear.match_id}' in page
    # Rows that need an orga come first.
    assert page.index(f'/sessions/{failed.id}/') < page.index(
        f'/sessions/{live.id}/'
    )
    assert 'pw-secret-91' not in page
    assert '/servers/simulator' in page


def test_row_of_a_team_match_names_both_teams(
    client, party, make_match, no_sessions
):
    setup = make_match(team_size=2)
    _queue(setup)
    teams = [
        tournament_repository.find_team(c.team_id).name
        for c in tournament_repository.get_contestants_for_match(
            setup.match_id
        )
    ]

    page = _get(client, _url(party))

    assert all(name in page for name in teams)


def test_retry_and_release_change_the_session(
    client, party, make_match, no_sessions
):
    setup = make_match()
    failed = _force(_queue(setup), state=Tmt2State.FAILED)

    response = _post(client, party, f'/sessions/{failed.id}/retry')

    assert response.status_code == 200
    db.session.rollback()
    assert _session(setup).state == Tmt2State.WAITING

    response = _post(client, party, f'/sessions/{failed.id}/release')

    assert response.status_code == 200
    db.session.rollback()
    assert _session(setup).state == Tmt2State.READY_CHECK


def test_session_of_another_party_is_not_found(
    client, party, tmt2_party, make_match, backend, no_sessions
):
    setup = make_match()
    session = _queue(setup)

    response = _post(client, tmt2_party, f'/sessions/{session.id}/release')

    assert response.status_code == 404
    db.session.rollback()
    assert _session(setup).state == Tmt2State.WAITING


@pytest.mark.parametrize(
    'suffix',
    [
        '/sessions/not-a-uuid/release',
        f'/sessions/{generate_uuid7()}/release',
        f'/sessions/{generate_uuid7()}/take-over',
    ],
)
def test_unknown_session_or_action_is_not_found(client, party, settings, suffix):
    assert _post(client, party, suffix).status_code == 404


@pytest.fixture
def connector_tournament(party):
    details = TournamentDetails(
        tmt2_enabled=True,
        tmt2_series_score=SeriesScore.ROUNDS,
        tmt2_first_step_minutes=7,
        tmt2_step_seconds=90,
        tmt2_ready_alert_minutes=12,
        map_pool='de_nuke, de_inferno, de_mirage',
        best_of=1,
    )
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Connector {generate_uuid7()}',
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=16,
        details=details,
    ).unwrap()
    return tournament


def _update(client, tournament, **extra):
    data = {
        'category': 'MAIN',
        'name': tournament.name,
        'contestant_type': 'SOLO',
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'SINGLE_ELIMINATION',
        'max_players': '16',
        'image_id': '',
        'has_details': 'y',
        'map_pool': 'de_nuke, de_inferno, de_mirage',
        'best_of': '1',
        'settings_fingerprint': opened_fingerprint(tournament.id),
    } | extra
    response = client.post(
        f'{BASE_URL}/tournaments/{tournament.id}', data=data
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    db.session.expire_all()
    return tournament_repository.get_tournament(tournament.id, fresh=True)


def test_update_without_marker_keeps_the_connector(
    client, connector_tournament
):
    before = connector_tournament.details

    stored = _update(client, connector_tournament).details

    assert replace(before, map_pool='', best_of=None) == replace(
        stored, map_pool='', best_of=None
    )


def test_update_with_marker_replaces_the_connector(
    client, connector_tournament
):
    stored = _update(
        client, connector_tournament, has_tmt2_enabled='y'
    ).details

    assert stored.tmt2_enabled is False
    assert stored.tmt2_step_seconds is None


def test_queries_do_not_grow_with_the_sessions(
    client, party, make_match, no_sessions
):
    def queries():
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        db.session.rollback()
        event.listen(db.engine, 'before_cursor_execute', record)
        try:
            _get(client, _url(party))
        finally:
            event.remove(db.engine, 'before_cursor_execute', record)
        return len(statements)

    for _ in range(2):
        _queue(make_match())
    queries()
    for_two = queries()
    for _ in range(8):
        _queue(make_match())

    assert queries() == for_two
