"""
tests.integration.services.lan_tournament.test_tmt2_simulator_page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The TMT2 simulator page through a real admin app.
"""

import html
import re
from uuid import UUID

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tmt2_simulator,
    tournament_repository,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2State,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_tmt2_session_service as shared,
)


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

make_match = shared.make_match
_queue = shared._queue
_session = shared._session


@pytest.fixture
def party(make_party, brand):
    token = generate_uuid7().hex[-12:]
    return make_party(brand, PartyID(f'tmt2-sim-{token}'), f'Sim {token}')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2SimPage{i}') for i in range(6)]


@pytest.fixture
def settings(party, users):
    _save(party, users, Tmt2Mode.SIMULATOR)
    _flow(party, users, 2)
    return settings_service.get_settings(party.id)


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
def queue(monkeypatch):
    """Record the jobs instead of running them."""
    jobs = []

    class Queue:
        def enqueue(self, func, *args):
            jobs.append((func.__name__, args))

        def enqueue_at(self, at, func, *args):
            pass

    monkeypatch.setattr(reconciler, 'jobqueue', Queue())
    monkeypatch.setattr(reconciler, '_send_mail', lambda *a: None)
    monkeypatch.setattr(service, '_call_later_module', lambda *a, **kw: None)
    return jobs


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


def _save(party, users, mode, **values):
    existing = settings_service.get_settings(party.id)
    arguments = {
        'base_url': None,
        'access_token': None,
        'webhook_base_url': None,
        'log_address': None,
    } | values
    settings_service.save_settings(
        party.id,
        mode=mode,
        bot_user_id=users[5].id,
        expected_revision=existing.revision if existing else None,
        initiator_id=users[5].id,
        **arguments,
    ).unwrap()


def _flow(party, users, count):
    settings_service.save_sim_flow(
        party.id, server_count=count, auto=False, initiator_id=users[5].id
    ).unwrap()


def _url(party, suffix=''):
    return f'{BASE_URL}/for_party/{party.id}/servers/simulator{suffix}'


def _text(response):
    return html.unescape(response.get_data(as_text=True))


def _page(client, party):
    response = client.get(_url(party))
    assert response.status_code == 200, response.status_code
    return _text(response)


def _csrf(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def _buttons(page):
    """Return the URL of each play button by its action."""
    urls = re.findall(r'formaction="([^"]+)"', page)
    return {url.rsplit('/', 1)[1]: url for url in urls}


def _post(client, party, url, **data):
    data.setdefault('csrf_token', _csrf(_page(client, party)))
    return client.post(url, data=data, follow_redirects=True)


def _reconcile(jobs):
    """Run the reconcile jobs that are queued."""
    due = [args for name, args in jobs if name == 'reconcile']
    jobs.clear()
    for args in due:
        reconciler.reconcile(*args)
    db.session.rollback()


def _click(client, party, action, jobs):
    page = _page(client, party)
    jobs.clear()
    response = client.post(
        _buttons(page)[action], data={'csrf_token': _csrf(page)}
    )
    assert response.status_code == 303, response.status_code
    assert [name for name, _ in jobs] == ['reconcile'], action
    _reconcile(jobs)


def _assign(setup):
    session = _queue(setup)
    reconciler.reconcile(session.id)
    db.session.rollback()
    session = repository.find_session(session.id)
    assert session.state == Tmt2State.ASSIGNED, session
    return session


def test_page_is_missing_in_tmt2_mode(client, party, users):
    routes = ('/answer', '/flow', f'/matches/{generate_uuid7()}/JOIN')

    def check():
        assert client.get(_url(party)).status_code == 404
        for suffix in routes:
            assert client.post(_url(party, suffix)).status_code == 404

    check()  # no settings at all

    _save(
        party,
        users,
        Tmt2Mode.TMT2,
        base_url='http://tmt2.invalid:8080',
        access_token='token-12345',  # noqa: S106
    )
    check()


def test_buttons_drive_a_match_to_the_result(
    client, party, users, settings, make_match, queue
):
    setup = make_match(best_of=3, map_veto=False)
    queued = _queue(setup)

    page = _page(client, party)
    assert not _buttons(page)
    assert f'/matches/{setup.match_id}"' in page
    for side in (shared.A, shared.B):
        assert setup.captain[side].screen_name in page

    reconciler.reconcile(queued.id)
    db.session.rollback()
    assert repository.find_session(queued.id).state == Tmt2State.ASSIGNED
    assert set(_buttons(_page(client, party))) == {'JOIN', 'STOP'}

    _click(client, party, 'JOIN', queue)
    assert repository.find_session(queued.id).state == Tmt2State.LIVE
    assert set(_buttons(_page(client, party))) == {
        'ROUND_A',
        'ROUND_B',
        'MAP_A',
        'MAP_B',
        'CRASH',
        'STOP',
    }

    _click(client, party, 'ROUND_A', queue)
    _click(client, party, 'ROUND_A', queue)
    _click(client, party, 'ROUND_B', queue)
    assert re.search(
        r'<small>[^<]*0 : 0, \w+ 2 : 1</small>', _page(client, party)
    )

    _click(client, party, 'MAP_A', queue)
    _click(client, party, 'MAP_B', queue)
    session = repository.find_session(queued.id)
    assert [(m.score_a, m.score_b) for m in session.maps][:2] == [
        (13, 1),
        (0, 13),
    ]
    _click(client, party, 'MAP_A', queue)

    match = tournament_repository.find_match_fresh(setup.match_id)
    assert match.confirmed_by == users[5].id
    rows = tournament_repository.get_contestants_for_match(setup.match_id)
    assert {row.id: row.score for row in rows} == {
        session.contestant_a_id: 2,
        session.contestant_b_id: 1,
    }
    assert repository.find_session(queued.id).state == Tmt2State.CLOSED
    assert not _buttons(_page(client, party))


def test_impossible_action_shows_a_message(
    client, party, settings, make_match, queue
):
    _assign(make_match(map_veto=False))
    page = _page(client, party)
    join = _buttons(page)['JOIN']
    round_url = join.replace('/JOIN', '/ROUND_A')

    early = _post(client, party, round_url)
    assert early.status_code == 200
    assert re.search(r'not joined yet|noch nicht beigetreten', _text(early))

    _post(client, party, join)
    queue.clear()
    again = _post(client, party, join)
    assert again.status_code == 200
    assert re.search(r'already joined|schon beigetreten', _text(again))
    assert not queue

    stop = join.replace('/JOIN', '/STOP')
    _post(client, party, stop)
    over = _post(client, party, stop)
    assert over.status_code == 200
    assert re.search(r'already over|schon vorbei', _text(over))


def test_unknown_match_or_action_is_not_found(
    client, party, users, settings, make_match, make_party, brand
):
    _assign(make_match(map_veto=False))
    page = _page(client, party)
    join = _buttons(page)['JOIN']
    sim_match_id = join.rsplit('/', 2)[1]
    token = generate_uuid7().hex[-12:]
    other = make_party(brand, PartyID(f'tmt2-oth-{token}'), f'Oth {token}')
    _save(other, users, Tmt2Mode.SIMULATOR)

    for url in (
        _url(other, f'/matches/{sim_match_id}/JOIN'),
        _url(party, f'/matches/{generate_uuid7()}/JOIN'),
        _url(party, '/matches/nonsense/JOIN'),
        join.replace('/JOIN', '/EXPLODE'),
    ):
        response = client.post(url, data={'csrf_token': _csrf(page)})
        assert response.status_code == 404, url

    match = tmt2_simulator.get_matches(party.id)[0]
    assert match.id == UUID(sim_match_id)
    assert all(m.state == 'NEXT' for m in match.maps)


def test_post_needs_permission_and_csrf_token(
    client, viewer_client, party, settings, make_match
):
    _assign(make_match(map_veto=False))
    page = _page(client, party)
    join = _buttons(page)['JOIN']
    forms = {
        _url(party, '/answer'): {'answer': 'UNREACHABLE'},
        _url(party, '/flow'): {'server_count': '7', 'auto': '1'},
        join: {},
    }

    assert viewer_client.get(_url(party)).status_code == 403
    for url, data in forms.items():
        signed = data | {'csrf_token': _csrf(page)}
        assert viewer_client.post(url, data=signed).status_code == 403
        refused = client.post(url, data=signed | {'csrf_token': 'x'})
        assert refused.status_code == 303
    assert settings_service.get_settings(party.id) == settings
    match = tmt2_simulator.get_matches(party.id)[0]
    assert all(m.state == 'NEXT' for m in match.maps)


def test_answer_and_flow_are_saved(client, party, settings):
    response = _post(
        client, party, _url(party, '/answer'), answer='UNREACHABLE'
    )
    assert response.status_code == 200
    saved = settings_service.get_settings(party.id)
    assert saved.sim_answer == SimAnswer.UNREACHABLE
    assert re.search(r'value="UNREACHABLE" checked', _text(response))

    response = _post(
        client, party, _url(party, '/flow'), server_count='5', auto='1'
    )
    assert response.status_code == 200
    saved = settings_service.get_settings(party.id)
    assert (saved.sim_server_count, saved.sim_auto) == (5, True)

    for count in ('33', '-1', 'many', ''):
        refused = _post(
            client, party, _url(party, '/flow'), server_count=count, auto='0'
        )
        assert re.search(r'from 0 to 32|von 0 bis 32', _text(refused)), count
    assert settings_service.get_settings(party.id) == saved

    for url, data in (
        (_url(party, '/answer'), {'answer': 'NONSENSE'}),
        (_url(party, '/flow'), {'server_count': '1', 'auto': 'yes'}),
    ):
        assert _post(client, party, url, **data).status_code == 400


def test_queue_is_listed_by_place(client, party, users, settings, make_match):
    _flow(party, users, 0)
    first = make_match(map_veto=False)
    _queue(first)
    second = make_match(map_veto=False)
    _queue(second)

    page = _page(client, party)

    assert page.index(str(first.match_id)) < page.index(str(second.match_id))
    assert len(re.findall(r'(Place|Platz) [12]<', page)) == 2
    assert len(re.findall(r'No server is free|Kein Server frei', page)) == 2
    assert not _buttons(page)

    _flow(party, users, 1)
    page = _page(client, party)
    assert re.search(r'Waiting for a server|Wartet auf einen Server', page)
