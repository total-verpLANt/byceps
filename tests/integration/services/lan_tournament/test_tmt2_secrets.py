"""
tests.integration.services.lan_tournament.test_tmt2_secrets
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

One automatic match is driven through the site routes against a fake
TMT2 with unique secrets. Then every place that could repeat them is
searched.
"""

from dataclasses import dataclass, field
import html
import io
import json
import logging
import re
import zipfile

import httpx
import pytest
import respx
from sqlalchemy import select
from structlog.testing import capture_logs

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    tmt2_simulator,
    tournament_notification_service as notifications,
    tournament_orga_service,
    tournament_projector_service,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import (
    DbTmt2Event,
    DbTmt2Health,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models.tmt2 import Tmt2Mode, Tmt2State
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_tmt2_flow as flow,
    test_tmt2_match_page as match_page,
)


pytestmark = pytest.mark.usefixtures('admin_app')

A, B = flow.A, flow.B

TMT2_URL = 'http://tmt2.secrets.test:8080'
API_TOKEN = 'api-token-SENTINEL-8c1d2a'
SERVER_PASSWORD = 'pw-SENTINEL-55e1'
RCON_PASSWORD = 'rcon-SENTINEL-90bf'
SERVER_IP = '10.213.7.99'
SERVER_PORT = 27917
SIM_PASSWORD = 'sim-SENTINEL-31aa'
ADDRESS = f'{SERVER_IP}:{SERVER_PORT}'
CONNECT_LINE = f'password "{SERVER_PASSWORD}"; connect {ADDRESS}'

SIDES = ('side_a', 'side_b')
MAY_CONNECT = (*SIDES, 'orga', 'admin')
MAY_NOT_CONNECT = ('guest', 'stranger', 'other_match', 'foreign_orga')

BASE = '/lan-tournaments'
ADMIN = 'http://admin.acmecon.test/lan-tournaments'


class FakeTmt2:
    """Answer as TMT2 does, rcon passwords included."""

    def __init__(self):
        self.webhook_token = None
        self.match = None
        self.unreachable = False

    def __call__(self, request):
        if self.unreachable:
            raise httpx.ConnectError(f'refused by {request.url}')
        assert request.headers['Authorization'] == f'Bearer {API_TOKEN}'
        path = request.url.path
        server = {
            'ip': SERVER_IP,
            'port': SERVER_PORT,
            'rconPassword': RCON_PASSWORD,
        }

        if path == '/api/gameservers':
            used_by = self.match['id'] if self.match else None
            return httpx.Response(
                200,
                json=[server | {'canBeUsed': True, 'usedBy': used_by}],
            )
        if path.startswith('/api/gameservers/'):
            return httpx.Response(
                200, json=[f'sv_password = {SERVER_PASSWORD}']
            )
        if path == '/api/matches' and request.method == 'GET':
            return httpx.Response(200, json=[])
        if path == '/api/matches':
            payload = json.loads(request.content)
            (self.webhook_token,) = payload['webhookHeaders'].values()
            self.match = {
                'id': 'remote-secrets',
                'passthrough': payload['passthrough'],
                'state': 'MATCH_MAP',
                'isStopped': False,
                'isLive': True,
                'gameServer': server,
                'currentMap': 0,
                'matchMaps': [
                    {
                        'name': name,
                        'state': 'WARMUP',
                        'score': {'teamA': 0, 'teamB': 0},
                    }
                    for name in payload['mapPool']
                ],
            }
            return httpx.Response(201, json=self.match)
        if request.method == 'DELETE':
            self.match = None
            return httpx.Response(200, json={})
        return httpx.Response(200, json=self.match)


@dataclass
class Scene:
    party: object
    tournament: object
    match_id: object
    other_match_id: object
    screen: object
    apps: dict
    admin_app: object
    users: dict
    admin: object
    make_client: object
    webhook_token: str = ''
    webhook_hash: str = ''
    flashes: list = field(default_factory=list)
    mails: list = field(default_factory=list)
    fake: object = None
    world: object = None
    queue: object = None
    logs: list = field(default_factory=list)
    structured: list = field(default_factory=list)
    clients: dict = field(default_factory=dict)

    def client(self, viewer, app):
        """Return one client per viewer: CSRF tokens belong to it."""
        if (viewer, app) not in self.clients:
            user = self.users.get(viewer)
            self.clients[viewer, app] = self.make_client(
                app, user_id=user.id if user else None
            )
        return self.clients[viewer, app]

    def side_of(self, viewer):
        return A if viewer == 'side_a' else B

    def match_page(self, viewer, site='gv'):
        response = self.client(viewer, self.apps[site]).get(
            f'{BASE}/matches/{self.match_id}'
        )
        assert response.status_code == 200
        return html.unescape(response.get_data(as_text=True))


@pytest.fixture(scope='module')
def brand_with_templates(make_brand, make_email_config, make_user):
    creator = make_user('Tmt2SecretCreator')
    brand = make_brand()
    make_email_config(brand.id, sender_address='noreply@tmt2.test')
    scope = SnippetScope.for_brand(brand.id)
    for language in ('en', 'de'):
        snippet_service.create_snippet(
            scope, 'email_footer', language, creator, 'footer'
        )
    assert notifications.create_match_ready_email_snippets(brand, creator)
    return brand


@pytest.fixture(scope='module')
def party(make_party, brand_with_templates):
    token = generate_uuid7().hex[-12:]
    return make_party(
        brand_with_templates, PartyID(f'tmt2-sec-{token}'), f'Sec {token}'
    )


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, party):
    yield from match_page._app_for(
        make_site_app,
        party,
        match_page.GV_SITE_ID,
        'tmt2-secrets-gv.acmecon.test',
    )


@pytest.fixture(scope='module')
def plain_app(database, make_site_app, party):
    yield from match_page._app_for(
        make_site_app,
        party,
        SiteID('tmt2-secrets-plain'),
        'tmt2-secrets-plain.acmecon.test',
    )


def _logged_in(user):
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def players(make_user):
    return [_logged_in(make_user(f'Tmt2Secret{i}')) for i in range(4)]


@pytest.fixture(scope='module')
def people(make_user, make_admin):
    admin = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.update',
            'lan_tournament.administrate',
            'lan_tournament.maintain',
        }
    )
    return {
        'admin': _logged_in(admin),
        'bot': make_user('Tmt2SecretBot'),
        'orga': _logged_in(make_user('Tmt2SecretOrga')),
        'foreign_orga': _logged_in(make_user('Tmt2SecretForeign')),
        'stranger': _logged_in(make_user('Tmt2SecretStranger')),
    }


@pytest.fixture(scope='module')
def scene(
    admin_app,
    gv_app,
    plain_app,
    party,
    players,
    people,
    make_client,
    make_ticket_category,
):
    """Run one match up to the assigned server, recording all output."""
    notification_handlers.enable_match_notifications()
    fake = FakeTmt2()
    queue = flow.FakeQueue()
    mails = []
    logs = []

    handler = logging.Handler(level=logging.DEBUG)
    handler.emit = lambda record: logs.append(record.getMessage())
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)

    with (
        pytest.MonkeyPatch.context() as monkeypatch,
        respx.mock(assert_all_called=False) as router,
        capture_logs() as structured,
    ):
        monkeypatch.setattr(reconciler, 'jobqueue', queue)
        monkeypatch.setattr(
            notifications.email_service, 'enqueue_message', mails.append
        )
        router.route(host='tmt2.secrets.test').mock(side_effect=fake)

        settings_service.save_settings(
            party.id,
            mode=Tmt2Mode.TMT2,
            base_url=TMT2_URL,
            access_token=API_TOKEN,
            webhook_base_url='https://lan.secrets.test',
            log_address=None,
            bot_user_id=people['bot'].id,
            expected_revision=None,
            initiator_id=people['admin'].id,
        ).unwrap()
        world = _World(
            party,
            make_ticket_category(party.id, 'Secrets entry'),
            players,
            people['bot'],
            people['orga'],
            queue,
        )
        tournament = world.tournament(best_of=1)
        other_tournament = world.tournament(best_of=1)
        match, other_match = world.playable(tournament)
        tournament_orga_service.assign_orga(
            tournament.id, people['orga'].id, people['admin'].id
        ).unwrap()
        tournament_orga_service.assign_orga(
            other_tournament.id,
            people['foreign_orga'].id,
            people['admin'].id,
        ).unwrap()
        screen = tournament_projector_service.create_screen(
            party.id, 'Secrets', initiator_id=people['admin'].id
        ).unwrap()

        by_id = {user.id: user for user in players}
        users = dict(people)
        users['side_a'] = by_id[world.captain(match.id, A)]
        users['side_b'] = by_id[world.captain(match.id, B)]
        users['other_match'] = by_id[world.captain(other_match.id, A)]
        scene = Scene(
            party=party,
            tournament=tournament,
            match_id=match.id,
            other_match_id=other_match.id,
            screen=screen,
            apps={'gv': gv_app, 'plain': plain_app},
            admin_app=admin_app,
            users=users,
            admin=people['admin'],
            make_client=make_client,
            mails=mails,
        )

        _play_to_server(scene, world, queue, fake)
        scene.webhook_token = fake.webhook_token
        scene.webhook_hash = world.session(match.id).webhook_token_hash
        scene.fake, scene.world, scene.queue = fake, world, queue
        scene.logs, scene.structured = logs, structured
        yield scene

    root.removeHandler(handler)
    root.setLevel(level)


class _World(flow.World):
    """The flow's world without its simulator settings."""

    def servers(self, count):
        pass


def _post(scene, viewer, path, data, *, app='gv'):
    """Post as the viewer and keep what was flashed."""
    client = scene.client(viewer, scene.apps[app])
    response = client.post(f'{BASE}{path}', data=data)
    with client.session_transaction() as session:
        scene.flashes.extend(str(f) for f in session.pop('_flashes', []))
    return response


def _form(page_html, action):
    """Return the hidden fields of the form that posts to `action`."""
    form = re.search(
        rf'<form[^>]*action="[^"]*{action}"[^>]*>(.*?)</form>', page_html, re.S
    )
    assert form, f'no form for {action}'
    return dict(
        re.findall(
            r'<input type="hidden" name="(\w+)" value="([^"]*)"', form.group(1)
        )
    )


def _play_to_server(scene, world, queue, fake):
    """Claim, veto and confirm through the site routes."""
    for viewer in SIDES:
        world.claim(scene.match_id, scene.side_of(viewer))
    queue.pump()

    while world.session(scene.match_id).state == Tmt2State.VETO:
        session = world.session(scene.match_id)
        step = next(s for s in session.steps if s.map_name is None)
        viewer = 'side_a' if step.side == A else 'side_b'
        page_html = scene.match_page(viewer)
        taken = {s.map_name for s in session.steps}
        response = _post(
            scene,
            viewer,
            f'/matches/{scene.match_id}/server/veto',
            _form(page_html, '/server/veto')
            | {'map': next(m for m in session.map_pool if m not in taken)},
        )
        assert response.status_code == 302

    for viewer in SIDES:
        page_html = scene.match_page(viewer)
        data = _form(page_html, '/server/ready')
        _post(scene, viewer, f'/matches/{scene.match_id}/server/ready', data)
    queue.pump()

    session = world.session(scene.match_id)
    assert session.state == Tmt2State.ASSIGNED, session
    assert session.server_password == SERVER_PASSWORD


def _secrets(scene):
    """What nobody may ever read."""
    assert scene.webhook_token and scene.webhook_hash
    return (
        API_TOKEN,
        RCON_PASSWORD,
        scene.webhook_token,
        scene.webhook_hash,
    )


def _assert_none(text, needles, where):
    for needle in needles:
        assert needle not in text, f'{needle!r} shows in {where}'


def _connect_data():
    return (SERVER_PASSWORD, f'connect {ADDRESS}', SERVER_IP)


def _site_paths(scene):
    match, tournament = scene.match_id, scene.tournament.id
    slug = scene.screen.slug
    return (
        f'/matches/{match}',
        f'/{tournament}',
        f'/{tournament}/matches',
        f'/{tournament}/bracket',
        f'/matches/{match}/live',
        f'/{tournament}/live',
        '/mine',
        '/mine/live',
        f'/screens/{slug}',
        f'/screens/{slug}/state',
        '/orga-dashboard',
        '/orga-dashboard/poll',
        '/orga/screens',
        f'/orga/screens/{slug}',
    )


def _body(response):
    return html.unescape(response.get_data(as_text=True))


def _is_match_page(scene, path):
    return path == f'/matches/{scene.match_id}'


@pytest.mark.parametrize('site', ['gv', 'plain'])
@pytest.mark.parametrize('viewer', [*MAY_CONNECT, *MAY_NOT_CONNECT])
def test_site_pages_show_connect_data_only_on_the_own_match(
    scene, viewer, site
):
    client = scene.client(viewer, scene.apps[site])
    seen = {}

    for path in _site_paths(scene):
        response = client.get(f'{BASE}{path}')
        assert response.status_code < 500, path
        seen[path] = response.status_code
        text = _body(response)
        _assert_none(text, _secrets(scene), path)

        if viewer in MAY_CONNECT and _is_match_page(scene, path):
            assert CONNECT_LINE in text, f'{viewer} cannot connect'
        elif viewer == 'orga' and path.startswith('/orga-dashboard'):
            # A scoped orga may see the server's address, no password.
            _assert_none(text, (SERVER_PASSWORD, 'connect '), path)
        else:
            _assert_none(text, _connect_data(), path)

    # The search would prove nothing about pages that did not render.
    for path in _site_paths(scene)[:6]:
        assert seen[path] == 200, path
    slug = scene.screen.slug
    assert seen[f'/screens/{slug}/state'] == 200


@pytest.mark.parametrize('site', ['gv', 'plain'])
def test_each_side_sees_only_its_own_console_line(scene, site):

    for viewer, other in (('side_a', 'side_b'), ('side_b', 'side_a')):
        text = scene.match_page(viewer, site)
        assert f'say .team {scene.side_of(viewer).value}' in text
        assert f'say .team {scene.side_of(other).value}' not in text

    for viewer in MAY_NOT_CONNECT:
        assert 'say .team' not in scene.match_page(viewer, site)


def _admin_paths(scene):
    party, tournament = scene.party.id, scene.tournament.id
    return (
        f'/tournaments/{tournament}',
        f'/tournaments/{tournament}/matches',
        f'/tournaments/{tournament}/bracket',
        f'/matches/{scene.match_id}',
        f'/tournaments/{tournament}/audit-log',
        f'/for_party/{party}',
        f'/for_party/{party}/dashboard',
        f'/for_party/{party}/dashboard/poll',
        f'/for_party/{party}/screens',
        f'/for_party/{party}/maintenance',
        f'/for_party/{party}/servers',
        f'/for_party/{party}/servers/settings',
    )


def test_admin_pages_hold_no_secret(scene):
    client = scene.client('admin', scene.admin_app)

    for path in _admin_paths(scene):
        response = client.get(f'{ADMIN}{path}')
        assert response.status_code == 200, path
        _assert_none(
            _body(response),
            (*_secrets(scene), SERVER_PASSWORD, f'connect {ADDRESS}'),
            path,
        )


def test_exports_hold_no_connect_data(scene):
    client = scene.client('admin', scene.admin_app)
    needles = (*_secrets(scene), *_connect_data())

    one = client.post(f'{ADMIN}/tournaments/{scene.tournament.id}/export')
    assert one.status_code == 200
    _assert_none(one.get_data(as_text=True), needles, 'export')

    all_of_party = client.post(f'{ADMIN}/for_party/{scene.party.id}/export')
    assert all_of_party.status_code == 200
    with zipfile.ZipFile(io.BytesIO(all_of_party.data)) as archive:
        assert archive.namelist()
        for name in archive.namelist():
            _assert_none(archive.read(name).decode(), needles, name)


def test_mails_and_flashes_hold_no_connect_data(scene):
    needles = (*_secrets(scene), *_connect_data())

    subjects = [m.subject for m in scene.mails]
    assert len(subjects) >= 6, subjects  # veto, ready check and server
    for message in scene.mails:
        _assert_none(f'{message.subject}\n{message.body}', needles, 'a mail')

    assert scene.flashes
    _assert_none('\n'.join(scene.flashes), needles, 'a flash')


def test_audit_log_events_and_health_hold_no_connect_data(scene):
    needles = (*_secrets(scene), *_connect_data())

    audit = db.session.scalars(
        select(DbTournamentLogEntry).filter_by(
            tournament_id=scene.tournament.id
        )
    ).all()
    assert any(r.event_type == 'tmt2-server-assigned' for r in audit)
    _assert_none(
        '\n'.join(f'{r.event_type} {json.dumps(r.data)}' for r in audit),
        needles,
        'the audit log',
    )

    events = db.session.scalars(
        select(DbTmt2Event).filter_by(party_id=scene.party.id)
    ).all()
    assert events
    _assert_none(
        '\n'.join(f'{e.kind} {e.message}' for e in events),
        needles,
        'the connector log',
    )

    health = db.session.get(DbTmt2Health, scene.party.id)
    values = [getattr(health, c.key) for c in health.__table__.columns]
    _assert_none(str(values), needles, 'the health row')


def test_models_hide_the_secrets_in_repr(scene):
    settings = repository.find_settings(scene.party.id)
    session = repository.find_open_session_for_match(scene.match_id)

    assert settings.access_token == API_TOKEN
    _assert_none(
        repr(settings)
        + repr(session)
        + repr(repository.find_health(scene.party.id)),
        (*_secrets(scene), SERVER_PASSWORD),
        'repr',
    )


def test_webhooks_outage_and_release_leave_no_trace_of_secrets(scene):
    fake, world, queue = scene.fake, scene.world, scene.queue
    needles = (*_secrets(scene), *_connect_data())
    session = world.session(scene.match_id)
    path = f'/integrations/tmt2/sessions/{session.id}/webhook'
    client = scene.client('guest', scene.apps['gv'])

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(reconciler, 'jobqueue', queue)
        with respx.mock(assert_all_called=False) as router:
            router.route(host='tmt2.secrets.test').mock(side_effect=fake)
            for token, status in (
                (scene.webhook_token, 204),
                ('wrong-token', 404),
            ):
                response = client.post(
                    f'{BASE}{path}',
                    json={'type': 'MATCH_END', 'rcon': RCON_PASSWORD},
                    headers={'X-LT-TMT2-Token': token},
                )
                assert response.status_code == status

            fake.unreachable = True
            reconciler.reconcile(session.id)
            assert world.session(scene.match_id).state == Tmt2State.ASSIGNED
            page_html = scene.match_page('orga')
            _post(
                scene,
                'orga',
                f'/matches/{scene.match_id}/orga/server/release',
                _form(page_html, '/orga/server/release'),
            )
            queue.pump()
            fake.unreachable = False

    released = world.session(scene.match_id)
    assert released.state == Tmt2State.READY_CHECK
    assert released.release_pending  # the delete did not get through

    # A released server is shown to nobody, though the row still has it.
    for viewer in (*MAY_CONNECT, *MAY_NOT_CONNECT):
        text = scene.match_page(viewer)
        _assert_none(text, (*_secrets(scene), SERVER_PASSWORD), viewer)
        assert f'connect {ADDRESS}' not in text

    _assert_none('\n'.join(scene.flashes), needles, 'a flash')
    logged = scene.logs + [str(entry) for entry in scene.structured]
    assert any('tmt2' in line for line in logged)
    # The address alone stands in request paths; the connect line may not.
    for line in logged:
        _assert_none(
            line,
            (*_secrets(scene), SERVER_PASSWORD, f'connect {ADDRESS}'),
            f'the log line {line!r}',
        )


def test_simulator_pages_hold_no_password(
    make_party, brand, make_ticket_category, players, people, make_client,
    admin_app, monkeypatch,
):  # fmt: skip
    """The simulator page exists only in simulator mode."""
    monkeypatch.setattr(tmt2_simulator, 'SERVER_PASSWORD', SIM_PASSWORD)
    monkeypatch.setattr(
        notifications.email_service, 'enqueue_message', lambda message: None
    )
    queue = flow.FakeQueue()
    monkeypatch.setattr(reconciler, 'jobqueue', queue)
    token = generate_uuid7().hex[-12:]
    party = make_party(brand, PartyID(f'tmt2-ssim-{token}'), f'Sim {token}')
    settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.SIMULATOR,
        base_url=None,
        access_token=None,
        webhook_base_url=None,
        log_address=None,
        bot_user_id=people['bot'].id,
        expected_revision=None,
        initiator_id=people['admin'].id,
    ).unwrap()
    world = flow.World(
        party,
        make_ticket_category(party.id, 'Secrets entry'),
        players,
        people['bot'],
        people['orga'],
        queue,
    )
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    assert world.to_server(match.id).server_password == SIM_PASSWORD
    client = make_client(admin_app, user_id=people['admin'].id)

    for path in (
        f'/for_party/{party.id}/servers',
        f'/for_party/{party.id}/servers/simulator',
        f'/for_party/{party.id}/maintenance',
        f'/matches/{match.id}',
    ):
        response = client.get(f'{ADMIN}{path}')
        assert response.status_code == 200, path
        assert SIM_PASSWORD not in _body(response), path
