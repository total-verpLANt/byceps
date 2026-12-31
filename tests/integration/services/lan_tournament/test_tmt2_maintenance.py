"""
tests.integration.services.lan_tournament.test_tmt2_maintenance
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The connector health and log in the maintenance tab, through a real admin
app.
"""

from datetime import datetime, timedelta, UTC
import html
from pathlib import Path
import re
from types import SimpleNamespace

from babel.messages.pofile import read_po
import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.lan_tournament import (
    tmt2_client,
    tmt2_gateway,
    tournament_repository,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.blueprints.admin import server_views
from byceps.services.lan_tournament.models.tmt2 import (
    Tmt2GameServer,
    Tmt2LogEntry,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'
TOKEN = 'tok-maint-NEVER-SHOWN'  # noqa: S105
TMT2_URL = 'http://tmt2.invalid:8080'
ROOT = Path(__file__).parents[4]

make_match = shared.make_match


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PartyID('tmt2-maint'), 'TMT2 maintenance')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Maint{i}') for i in range(6)]


@pytest.fixture(scope='module')
def settings(party, users):
    return _save(party, users, Tmt2Mode.SIMULATOR)


@pytest.fixture(scope='module')
def client(make_admin, make_client, admin_app):
    admin = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.maintain',
            'lan_tournament.administrate',
        }
    )
    log_in_user(admin.id)
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def maintainer_client(make_admin, make_client, admin_app):
    maintainer = make_admin(
        {'admin.access', 'lan_tournament.view', 'lan_tournament.maintain'}
    )
    log_in_user(maintainer.id)
    return make_client(admin_app, user_id=maintainer.id)


@pytest.fixture(autouse=True)
def jobs(monkeypatch):
    """Record the jobs instead of starting them."""
    started = []
    monkeypatch.setattr(service, '_call_later_module', lambda *a, **kw: None)
    fake = SimpleNamespace(
        enqueue=lambda *a: started.append(a),
        enqueue_at=lambda *a: started.append(a),
    )
    monkeypatch.setattr(reconciler, 'jobqueue', fake)
    return started


@pytest.fixture(autouse=True)
def clean_session(admin_app):
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def backend(monkeypatch):
    """Stand in for TMT2 and record what it was asked."""
    fake = SimpleNamespace(error=None, timeouts=[])
    servers = (
        Tmt2GameServer(
            ip='10.9.8.7', port=27015, usable=True, tmt_match_id='x'
        ),
        Tmt2GameServer(
            ip='10.9.8.7', port=27016, usable=False, tmt_match_id=None
        ),
    )

    def list_game_servers(base_url, token, *, timeout):
        fake.timeouts.append(timeout)
        return Err(fake.error) if fake.error else Ok(servers)

    monkeypatch.setattr(tmt2_client, 'list_game_servers', list_game_servers)
    return fake


@pytest.fixture
def make_own_party(make_party, brand):
    def _wrapper():
        token = generate_uuid7().hex[-12:]
        return make_party(brand, PartyID(f'tmt2-mnt-{token}'), f'Mnt {token}')

    return _wrapper


@pytest.fixture
def tmt2_party(make_own_party, users):
    party = make_own_party()
    _save(
        party,
        users,
        Tmt2Mode.TMT2,
        base_url=TMT2_URL,
        access_token=TOKEN,
        webhook_base_url='https://lan.example',
    )
    return party


def _save(party, users, mode, **values):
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
        expected_revision=None,
        initiator_id=users[5].id,
        **arguments,
    ).unwrap()


def _url(party, suffix=''):
    return f'{BASE_URL}/for_party/{party.id}/maintenance{suffix}'


def _text(response):
    return html.unescape(response.get_data(as_text=True))


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.status_code
    return _text(response)


def _section(page):
    return re.search(
        r'<section class="lt-srvadm lt-health".*?</section>', page, re.S
    )[0]


def _tiles(page):
    """Return value, note and level of each tile, in the order of the page."""
    return [
        (value, note, level)
        for level, value, note in re.findall(
            r'<div(?: class="(\w+)")?><dt>.*?</dt><dd><b>(.*?)</b>'
            r'<small>(.*?)</small>',
            _section(page),
        )
    ]


def _rows(page):
    body = re.search(r'<tbody>(.*?)</tbody>', _section(page), re.S)
    if body is None:
        return []
    return re.findall(r'<tr(?: class="warnrow")?>.*?</tr>', body[1], re.S)


def _cells(row):
    return [
        ' '.join(re.sub(r'<[^>]+>', ' ', cell).split())
        for cell in re.findall(r'<td>(.*?)</td>', row, re.S)
    ]


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _log(party, kind, message, *, is_error=False, age=timedelta(), **values):
    entry = Tmt2LogEntry(
        **{
            'id': generate_uuid7(),
            'party_id': party.id,
            'session_id': None,
            'match_id': None,
            'occurred_at': _now() - age,
            'kind': kind,
            'is_error': is_error,
            'message': message,
            'duration_ms': None,
        }
        | values
    )
    repository.add_event_flush(entry)
    db.session.commit()
    return entry


def _health(party, **values):
    repository.merge_health_flush(party.id, **values)
    db.session.commit()


def test_health_without_settings(client, make_own_party, backend, jobs):
    party = make_own_party()

    page = _get(client, _url(party))

    section = _section(page)
    assert f'/for_party/{party.id}/servers/settings' in section
    assert 'maintenance/server-check' not in section
    assert [(level) for _, _, level in _tiles(page)] == [''] * 6
    assert all(value for value, _, _ in _tiles(page))
    assert _rows(page) == []
    assert 'lan_tournament_server.css' in page
    assert backend.timeouts == []
    assert jobs == []


def test_health_with_a_stopped_tick(client, tmt2_party, backend, jobs):
    party = tmt2_party
    long_ago = _now() - timedelta(hours=1)
    _health(party, tick_at=long_ago, tick_due_at=long_ago)

    value, note, level = _tiles(_get(client, _url(party)))[4]

    assert value in ('Stopped', 'Steht')
    assert level == 'warn'
    assert note
    assert backend.timeouts == []
    assert jobs == []


# fmt: off
@pytest.mark.parametrize(
    ('health', 'tile', 'values', 'level'),
    [
        ({'last_contact_at': 0, 'last_duration_ms': 38},              0, ('Reachable', 'Erreichbar'),              'ok'),
        ({'last_contact_at': -60, 'last_error_at': 0,
          'last_error': tmt2_client.Tmt2Error.UNREACHABLE.value},     0, ('Not reachable', 'Nicht erreichbar'),    'warn'),
        ({'last_contact_at': 0, 'last_error_at': -60,
          'last_error': tmt2_client.Tmt2Error.UNREACHABLE.value},     0, ('Reachable', 'Erreichbar'),              'ok'),
        ({'token_ok': True, 'token_checked_at': 0},                   1, ('Is accepted', 'Wird angenommen'),       'ok'),
        ({'token_ok': False, 'token_checked_at': 0},                  1, ('Is refused', 'Wird abgelehnt'),         'warn'),
        ({'servers_total': 4, 'servers_free': 2, 'servers_disabled': 0}, 2, ('4 found', '4 gefunden'),             'ok'),
        ({'servers_total': 4, 'servers_free': 0, 'servers_disabled': 1}, 2, ('4 found', '4 gefunden'),             'warn'),
        ({'webhook_at': 0},                                           3, ('Arrives', 'Kommt an'),                  'ok'),
        ({},                                                          3, ('None has arrived yet', 'Noch keiner angekommen'), ''),
        ({'tick_due_at': 5},                                          4, ('Running', 'Läuft'),                     'ok'),
        ({'tick_at': 0, 'tick_due_at': None},                         4, ('Running', 'Läuft'),                     'ok'),
        ({},                                                          4, ('Idle', 'Ruht'),                         ''),
    ],
)
# fmt: on
def test_health_tiles(client, tmt2_party, health, tile, values, level):
    changes = {
        name: _now() + timedelta(seconds=value)
        if name.endswith('_at') and value is not None
        else value
        for name, value in health.items()
    }
    _health(tmt2_party, **changes)

    value, _, found_level = _tiles(_get(client, _url(tmt2_party)))[tile]

    assert value in values
    assert found_level == level


def test_simulator_does_not_look_like_a_real_connection(
    client, make_own_party, users
):
    party = make_own_party()
    _save(party, users, Tmt2Mode.SIMULATOR)

    before = _get(client, _url(party))
    after = _text(_check(client, party))

    for page in (before, after):
        section = _section(page)
        assert 'notification color-warning' in section
        assert f'/for_party/{party.id}/servers/simulator' in section
        assert all(level != 'ok' for _, _, level in _tiles(page)[:4])
        assert _tiles(page)[0][0] in ('Simulated', 'Simuliert')
        assert _tiles(page)[1][0] in ('Not needed', 'Nicht nötig')
    assert _tiles(after)[2][0] in ('2 simulated', '2 simuliert')
    assert re.search('No real TMT2 was asked|kein echtes TMT2 gefragt', after)


def test_simulated_outage_stays_visible(client, make_own_party, users):
    party = make_own_party()
    _save(party, users, Tmt2Mode.SIMULATOR)
    _health(
        party,
        last_error_at=_now(),
        last_error=tmt2_client.Tmt2Error.UNREACHABLE.value,
        token_ok=False,
        token_checked_at=_now(),
    )

    connection, token = _tiles(_get(client, _url(party)))[:2]

    assert connection[0] in ('Not reachable', 'Nicht erreichbar')
    assert token[0] in ('Is refused', 'Wird abgelehnt')
    for tile in (connection, token):
        assert tile[1] in ('Simulated', 'Simuliert')
        assert tile[2] == 'warn'


def test_real_backend_has_no_simulator_notice(client, tmt2_party):
    section = _section(_get(client, _url(tmt2_party)))

    assert '/servers/simulator' not in section
    assert 'notification' not in section


@pytest.mark.parametrize('change', ['mode', 'base_url', None])
def test_health_is_forgotten_with_the_backend(tmt2_party, users, change):
    party = tmt2_party
    due = _now() + timedelta(seconds=30)
    _health(
        party,
        last_contact_at=_now(),
        token_ok=True,
        servers_total=4,
        webhook_at=_now(),
        tick_due_at=due,
    )

    settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.SIMULATOR if change == 'mode' else Tmt2Mode.TMT2,
        base_url=TMT2_URL + '/x' if change == 'base_url' else TMT2_URL,
        access_token=TOKEN,
        webhook_base_url=None,
        log_address=None,
        bot_user_id=users[5].id,
        expected_revision=settings_service.get_settings(party.id).revision,
        initiator_id=users[5].id,
    ).unwrap()

    health = repository.find_health(party.id)
    kept = change is None
    assert (health.last_contact_at is not None) is kept
    assert (health.token_ok is True) is kept
    assert (health.servers_total == 4) is kept
    assert (health.webhook_at is not None) is kept
    assert health.tick_due_at is not None


def test_open_matches_are_counted(client, party, make_match, users):
    setup = make_match()
    shared._start(setup)

    value, note, level = _tiles(_get(client, _url(party)))[5]

    assert int(value) >= 1
    assert note
    assert level == ''

    shared._force(
        shared._session(setup),
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.STOPPED,
    )

    assert _tiles(_get(client, _url(party)))[5][2] == 'warn'
    service.on_match_gone(setup.match_id, 'match_gone')


def test_log_lines_name_the_match(client, party, make_match, users):
    setup = make_match()
    _log(
        party,
        tmt2_gateway.KIND_CREATE,
        tmt2_client.Tmt2Error.UNREACHABLE.value,
        is_error=True,
        match_id=setup.match_id,
        duration_ms=5003,
        age=timedelta(seconds=3),
    )
    _log(party, 'state', 'LIVE', age=timedelta(seconds=2))
    _log(party, 'problem', 'STOPPED', is_error=True, age=timedelta(seconds=1))
    _log(party, 'new_kind', '<b>raw</b>', match_id=generate_uuid7())

    page = _get(client, _url(party))

    newest, problem, result, create = [_cells(r) for r in _rows(page)[:4]]
    assert newest[1] == 'new_kind'
    assert newest[2] in ('unknown', 'unbekannt')
    source = client.get(_url(party)).get_data(as_text=True)
    assert '&lt;b&gt;raw&lt;/b&gt;' in source
    assert '<b>raw</b>' not in source
    assert problem[2] == '–'
    assert problem[3].split()[0] in ('Error', 'Fehler')
    assert result[1] in ('Match started', 'Spiel gestartet')
    assert result[3] == 'OK'
    for user in users[:2]:
        assert user.screen_name in create[2]
    assert f'/matches/{setup.match_id}' in _rows(page)[3]
    assert re.fullmatch(r'5[.,]003 ms', create[4])
    assert re.fullmatch(r'\d\d:\d\d:\d\d', create[0])


# fmt: off
@pytest.mark.parametrize(
    ('kind', 'message', 'is_error', 'events', 'results'),
    [
        ('webhook', 'MAP_END',   False, ('Webhook MAP_END',),   ('Accepted', 'Angenommen')),
        ('webhook', 'ROUND_END', False, ('Webhook ROUND_END',), ('Accepted', 'Angenommen')),
        ('webhook', 'refused',   True,  ('Webhook',),           ('Refused, wrong key', 'Abgelehnt, falscher Schlüssel')),
        ('webhook', 'no <type>', False, ('Webhook',),           ('no <type>',)),
        ('webhook', 'MAP_END',   True,  ('Webhook',),           ('MAP_END',)),
        ('result',  '2:1',       False, ('Result entered', 'Ergebnis eingetragen'), ('2 : 1',)),
        ('result',  '<2>',       False, ('Result entered', 'Ergebnis eingetragen'), ('<2>',)),
    ],
)
# fmt: on
def test_webhook_and_result_lines(
    client, tmt2_party, kind, message, is_error, events, results
):
    _log(tmt2_party, kind, message, is_error=is_error)

    page = _get(client, _url(tmt2_party))

    # The page text is unescaped before the tags are stripped.
    source = client.get(_url(tmt2_party)).get_data(as_text=True)
    cells = [
        ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', cell)).split())
        for cell in re.findall(r'<td>(.*?)</td>', _rows(source)[0], re.S)
    ]
    assert len(_rows(page)) == 1
    assert cells[1] in events
    found = cells[3]
    if is_error:
        label, found = found.split(' ', 1)
        assert label in ('Error', 'Fehler')
    assert found in results


@pytest.mark.parametrize('reverse', [False, True])
def test_result_line_names_the_sides_in_score_order(
    client, party, make_match, monkeypatch, reverse
):
    setup = make_match()
    shared._start(setup)
    session = shared._session(setup)
    read = tournament_repository.get_contestants_for_matches
    rows = read([setup.match_id])[setup.match_id]
    names = server_views._names_by_contestant_id(setup.tournament_id, [rows])
    if reverse:
        monkeypatch.setattr(
            tournament_repository,
            'get_contestants_for_matches',
            lambda ids: {k: v[::-1] for k, v in read(ids).items()},
        )
    _log(
        party,
        'result',
        '13:7',
        session_id=session.id,
        match_id=setup.match_id,
    )

    cells = _cells(_rows(_get(client, _url(party)))[0])

    assert cells[2] == (
        f'{names[session.contestant_a_id]} vs. '
        f'{names[session.contestant_b_id]}'
    ) or cells[2] == (
        f'{names[session.contestant_a_id]} gegen '
        f'{names[session.contestant_b_id]}'
    )
    service.on_match_gone(setup.match_id, 'match_gone')


def test_errors_filter(client, tmt2_party):
    party = tmt2_party
    page_size = repository.EVENT_PAGE_SIZE
    _log(party, tmt2_gateway.KIND_CREATE, 'OK', age=timedelta(minutes=5))
    for i in range(page_size + 1):
        _log(
            party,
            'problem',
            f'error-{i:03}',
            is_error=True,
            age=timedelta(seconds=page_size + 10 - i),
        )

    everything = _get(client, _url(party, '?server_log=all'))
    errors = _get(client, _url(party, '?server_log=errors'))

    assert f'({page_size + 1})' in _section(everything)
    assert len(_rows(errors)) == page_size
    assert all('warnrow' in row for row in _rows(errors))

    older = re.search(r'<p class="more"><a href="([^"]+)"', errors)[1]
    assert 'server_log=errors' in older
    assert 'before=' in older
    second = _get(client, f'http://admin.acmecon.test{older}')
    assert [_cells(r)[3].split()[-1] for r in _rows(second)] == ['error-000']
    assert 'class="more"' not in second

    older = re.search(r'<p class="more"><a href="([^"]+)"', everything)[1]
    assert 'server_log' not in older
    second = _get(client, f'http://admin.acmecon.test{older}')
    assert len(_rows(second)) == 2


@pytest.mark.parametrize('before', ['nonsense', '%00', str(generate_uuid7())])
def test_odd_before_never_fails(client, tmt2_party, before):
    _log(tmt2_party, tmt2_gateway.KIND_CREATE, 'OK')

    page = _get(client, _url(tmt2_party, f'?before={before}'))

    # An ID that is no line of the party gives an empty page.
    assert len(_rows(page)) == (0 if '-' in before else 1)


def test_old_events_are_purged(client, tmt2_party):
    party = tmt2_party
    retention = reconciler.EVENT_RETENTION
    _log(party, 'state', 'LIVE', age=retention + timedelta(hours=1))
    kept = _log(party, 'state', 'LIVE', age=retention - timedelta(hours=1))

    reconciler.tick(party.id)

    assert [e.id for e in repository.get_event_page(party.id)] == [kept.id]
    assert len(_rows(_get(client, _url(party)))) == 1


def test_section_needs_administrate(maintainer_client, tmt2_party, backend):
    party = tmt2_party
    _log(party, tmt2_gateway.KIND_CREATE, 'OK')

    page = _get(maintainer_client, _url(party))

    assert 'lt-health' not in page
    assert 'lan_tournament_server.css' not in page
    response = maintainer_client.post(_url(party, '/server-check'))
    assert response.status_code == 403
    assert backend.timeouts == []


@pytest.mark.parametrize(
    'card', ['dashboard-thresholds', 'load-thresholds']
)
def test_refused_threshold_page_keeps_the_section(
    client, maintainer_client, tmt2_party, card
):
    url = _url(tmt2_party, f'/{card}')

    response = client.post(url, data={'csrf_token': 'wrong'})
    refused = maintainer_client.post(url, data={'csrf_token': 'wrong'})

    assert response.status_code >= 400
    assert 'lt-health' in _text(response)
    assert refused.status_code >= 400
    assert 'lt-health' not in _text(refused)


def _check(client, party, **data):
    page = _get(client, _url(party))
    data.setdefault(
        'csrf_token',
        re.search(
            r'server-check">\s*<input type="hidden" name="csrf_token" '
            r'value="([^"]+)"',
            page,
        )[1],
    )
    return client.post(
        _url(party, '/server-check'), data=data, follow_redirects=True
    )


def test_server_check_refreshes_the_health(client, tmt2_party, backend):
    party = tmt2_party

    response = _check(client, party)

    assert response.status_code == 200
    assert [t.read for t in backend.timeouts] == [3.0]
    page = _text(response)
    assert 'notification color-success' in page
    tiles = _tiles(page)
    assert tiles[0][2] == 'ok'
    assert tiles[1][2] == 'ok'
    assert tiles[2][2] == 'warn'
    for secret in (TOKEN, '10.9.8.7'):
        assert secret not in page


def test_server_check_shows_a_failure(client, tmt2_party, backend):
    backend.error = tmt2_client.Tmt2Error.UNREACHABLE

    response = _check(client, tmt2_party)

    assert response.status_code == 200
    page = _text(response)
    assert 'notification color-danger' in page
    assert _tiles(page)[0][2] == 'warn'
    assert len(_rows(page)) == 1
    assert TOKEN not in page


def test_server_check_needs_the_csrf_token(client, tmt2_party, backend):
    response = _check(client, tmt2_party, csrf_token='wrong')

    assert response.status_code == 200
    assert backend.timeouts == []


def _labelled_values():
    """Return every kind and message that the connector writes."""
    kinds = {
        value
        for module, prefix in ((tmt2_gateway, 'KIND_'), (reconciler, 'EVENT_'))
        for name, value in vars(module).items()
        if name.startswith(prefix) and isinstance(value, str)
    }
    states = {s.value for s in Tmt2State}
    return kinds, states


def test_every_kind_and_state_has_a_label():
    kinds, states = _labelled_values()

    assert kinds | {'webhook'} <= set(server_views._KIND_LABELS)
    assert states <= set(server_views._STATE_EVENT_LABELS)
    assert set(Tmt2Problem) <= set(server_views._PROBLEM_TEXTS)


def test_only_known_modules_write_log_lines():
    package = ROOT / 'byceps/services/lan_tournament'
    writers = {
        path.relative_to(package).as_posix()
        for path in package.rglob('*.py')
        if re.search(r'(?<!class )\bTmt2LogEntry\(', path.read_text())
    }

    assert writers <= {
        'tmt2_gateway.py',
        'tournament_tmt2_reconcile_service.py',
        'tournament_tmt2_repository.py',
        'blueprints/site/server_views.py',
    }


def test_new_texts_have_a_german_translation():
    with (ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po').open(
        'rb'
    ) as f:
        catalog = read_po(f)
    source = (
        ROOT / 'byceps/services/lan_tournament/blueprints/admin'
    )
    template = (
        source / 'templates/admin/lan_tournament/_server_health.html'
    ).read_text()
    views = (source / 'server_views.py').read_text()

    wanted = {(None, m) for m in re.findall(r"_\('([^']+)'", template)}
    wanted |= {
        (context, msgid)
        for context, msgid in re.findall(
            r"pgettext\(\s*'([^']+)',\s*'([^']+)'", template + views
        )
    }
    missing = [
        (context, msgid)
        for context, msgid in wanted
        if not getattr(catalog.get(msgid, context=context), 'string', '')
    ]

    assert len(wanted) > 20
    assert missing == []


def test_log_queries_do_not_grow_with_the_sessions(client, party, make_match):
    def add(count):
        for _ in range(count):
            session = shared._queue(make_match())
            _log(
                party,
                'result',
                '13:7',
                session_id=session.id,
                match_id=session.match_id,
            )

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

    add(2)
    queries()
    for_two = queries()
    add(8)

    assert queries() == for_two
