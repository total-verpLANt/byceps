"""
tests.integration.services.lan_tournament.test_dashboard_disputes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The open disputes on the orga dashboard and their count in the navigation:
who sees which, what a dispute reads like, and what the group costs.
"""

from contextlib import contextmanager
from datetime import timedelta
import html as htmllib
import re
from uuid import uuid4

import pytest
from sqlalchemy import event, update
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.authn.session.models import CurrentUser
from byceps.services.lan_tournament import (
    permissions as _permissions,  # noqa: F401 -- registers the permissions
    tournament_dashboard_service as dashboard_service,
    tournament_dashboard_settings_service as settings_service,
    tournament_dispute_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_ruling import DbMatchRuling
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_dashboard import (
    DashboardQuery,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_dispute_service import (
    _join,
    Setup,
)
from tests.integration.services.lan_tournament.test_start_check_routes import (  # noqa: F401
    _bind_site,
    german,
    german_translations,
)


PARTY_ID = PartyID('lan-party-dashboard-disputes')
OTHER_PARTY_ID = PartyID('lan-party-dashboard-disputes-b')

ADMIN = 'http://admin.acmecon.test/lan-tournaments'

SITES = {
    'generic': (SiteID('dashdisputes-generic'), 'dashdisputes.acmecon.test'),
    'genial-verplant': (
        SiteID('genial-verplant'),
        'gv-dashdisputes.acmecon.test',
    ),
    'totalverplant-36': (
        SiteID('totalverplant-36'),
        'tv36-dashdisputes.acmecon.test',
    ),
}

REASON = 'Es stand <b>3 : 2</b>, nicht 3 : 1.'
ESCAPED_REASON = 'Es stand &lt;b&gt;3 : 2&lt;/b&gt;, nicht 3 : 1.'
HINT = 'Folgepartien bleiben gesperrt, bis eine Orga entscheidet.'
TEXT = 'Demo geprüft, der Endstand war 3 : 1.'

GLOBAL_NAME = 'lan_tournament_open_dispute_count'
COUNT_QUERY = re.compile(
    r'count\(\*\).*FROM lan_tournament_match_rulings', re.S | re.I
)
# The count over the whole party, not the one of single tournaments.
PARTY_COUNT_QUERY = re.compile(
    r'count\(\*\)(?!.*tournament_id IN).*FROM lan_tournament_match_rulings',
    re.S | re.I,
)


# -------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('dashdisputesbrand', 'Dashboard Disputes Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Dashboard Disputes')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party Dashboard Disputes B')


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    bindings = []
    apps = {}
    for name, (site_id, server_name) in SITES.items():
        binding = _bind_site(site_id, server_name, party)
        site = next(binding)
        bindings.append(binding)
        apps[name] = (
            make_site_app(site.server_name, site_id),
            f'http://{site.server_name}/lan-tournaments',
        )

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


def _logged_in(user):
    log_in_user(user.id)
    return user


def _user(make_user, name):
    return _logged_in(make_user(f'{name}{uuid4().hex[:8]}'))


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin(
            {
                'admin.access',
                'lan_tournament.administrate',
                'lan_tournament.view',
            }
        )
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    """Hold the view permission, but not the administration one."""
    return _logged_in(make_admin({'admin.access', 'lan_tournament.view'}))


@pytest.fixture(scope='module')
def orga_a(make_user):
    return _user(make_user, 'DashOrgaA')


@pytest.fixture(scope='module')
def orga_b(make_user):
    return _user(make_user, 'DashOrgaB')


@pytest.fixture(scope='module')
def users(make_user):
    return [_user(make_user, f'DashSeite{i}x') for i in range(8)]


@pytest.fixture
def created():
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def make_tournament(party, other_party, users, admin, created):
    """Make a running tournament with a bracket and its orga."""

    def _make(orga, *, party_id=PARTY_ID, players=4, playoffs=False):
        settings = {
            'contestant_type': ContestantType.SOLO,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
        }
        if playoffs:
            players = 8
            settings |= {
                'elimination_mode': EliminationMode.ROUND_ROBIN,
                'playoff_game_format': GameFormat.ONE_V_ONE,
                'playoff_elimination_mode': EliminationMode.SINGLE_ELIMINATION,
                'playoff_group_count': 2,
                'playoff_qualifiers_per_group': 2,
                'playoff_release_mode': PlayoffReleaseMode.MANUAL,
            }
        name = f'Dashboard disputes {uuid4().hex[:8]}'
        tournament, _ = tournament_service.create_tournament(
            party_id,
            name,
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            **settings,
        ).unwrap()
        created.append(tournament.id)

        for user in users[:players]:
            _join(tournament.id, user)
        tournament_orga_service.assign_orga(
            tournament.id, orga.id, orga.id
        ).unwrap()

        if playoffs:
            tournament_match_service.generate_round_robin_bracket(
                tournament.id
            ).unwrap()
        else:
            tournament_match_service.generate_single_elimination_bracket(
                tournament.id, initiator_id=admin.id
            ).unwrap()
        tournament_service.change_status(
            tournament.id, TournamentStatus.ONGOING, admin.id
        ).unwrap()

        return Setup(tournament.id, admin, users)

    return _make


def _first_round(setup):
    return sorted(
        (m for m in setup.matches if m.round == 0),
        key=lambda m: (m.group_order or 0, m.match_order),
    )


def _report(setup, match_id):
    """Report a 3:1 and return the side that may dispute it."""
    _, other = setup.report(match_id)
    return other


def _dispute(setup, match_id, user, reason=REASON):
    tournament_dispute_service.send_dispute(match_id, user.id, reason).unwrap()


def _disputed(setup, index=0):
    """Report and dispute a match of the first round."""
    match = _first_round(setup)[index]
    _dispute(setup, match.id, _report(setup, match.id))
    return match


def _disputed_minutes_ago(match_id, minutes):
    """Move the dispute and the result it disputes into the past."""
    disputed_at = tournament_repository.get_operation_time() - timedelta(
        minutes=minutes
    )
    db.session.execute(
        update(DbTournamentMatch)
        .where(DbTournamentMatch.id == match_id)
        .values(confirmed_at=disputed_at - timedelta(minutes=1))
    )
    db.session.execute(
        update(DbMatchRuling)
        .where(DbMatchRuling.match_id == match_id)
        .values(created_at=disputed_at)
    )
    db.session.commit()


def _name(setup, side_id):
    return setup.user_of(side_id).screen_name


# ------------------------------------------------------------------ reading


def _viewer(user, *permissions):
    return CurrentUser.create_authenticated(user, None, frozenset(permissions))


def _read_page(user, party_id=PARTY_ID, **query):
    settings = settings_service.get_effective_dashboard_settings(
        party_id
    ).unwrap()
    return dashboard_service.get_dashboard_page(
        _viewer(user),
        party_id,
        DashboardQuery(per_page=settings.page_size, **query),
        settings=settings,
    ).unwrap()


def _disputed_ids(page):
    return [dispute.match.id for dispute in page.disputes]


@contextmanager
def _statements():
    """Record what the real engine executes."""
    executed = []

    def record(conn, cursor, statement, parameters, context, executemany):
        executed.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield executed
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def _text(fragment):
    stripped = re.sub(r'<[^>]+>', ' ', fragment)
    return ' '.join(htmllib.unescape(stripped).split())


def _group(html):
    """Return the group of open disputes on a page, or `None`."""
    found = re.findall(r'<section class="ltd-disp".*?</section>', html, re.S)
    assert len(found) <= 1
    return found[0] if found else None


def _entries(group):
    return re.findall(r'<li>.*?</li>', group, re.S)


def _get(app, user, url):
    with http_client(app, user_id=user.id if user else None) as client:
        response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    return response


def _page(app, user, url):
    return _get(app, user, url).get_data(as_text=True)


def _decide_href(entry):
    return htmllib.unescape(
        re.search(r'<a [^>]*href="([^"]*)">Entscheiden</a>', entry).group(1)
    )


# -------------------------------------------------------------------- scope


def test_scope_of_disputes(make_tournament, admin, orga_a, orga_b, other_party):
    a = make_tournament(orga_a)
    b = make_tournament(orga_b)
    elsewhere = make_tournament(orga_a, party_id=OTHER_PARTY_ID)
    # The later dispute of `a` is made the older one: oldest first.
    match_b = _disputed(b)
    match_a = _disputed(a)
    match_elsewhere = _disputed(elsewhere)
    _disputed_minutes_ago(match_a.id, 12)

    assert _disputed_ids(_read_page(orga_a)) == [match_a.id]
    assert _disputed_ids(_read_page(orga_b)) == [match_b.id]
    # An orga cannot widen the scope.
    assert _disputed_ids(_read_page(orga_a, scope='all')) == [match_a.id]
    # An admin without assignments sees the party only when asking for it.
    assert _disputed_ids(_read_page(admin, scope='assigned')) == []
    assert _disputed_ids(_read_page(admin, scope='all')) == [
        match_a.id,
        match_b.id,
    ]
    assert _disputed_ids(_read_page(orga_a, OTHER_PARTY_ID)) == [
        match_elsewhere.id
    ]
    # The filters of the list do not hide a dispute of the scope.
    for query in (
        {'view': 'upcoming'},
        {'state': 'pinned'},
        {'tournament_id': b.id},
    ):
        assert _disputed_ids(_read_page(orga_a, **query)) == [match_a.id]


@pytest.mark.parametrize('surface', ['admin', *SITES])
def test_the_group_on_page_and_poll(
    surface, admin_app, site_apps, make_tournament, admin, orga_a, orga_b
):
    setup = make_tournament(orga_a)
    hidden = make_tournament(orga_b)
    match = _disputed(setup)
    _disputed(hidden)
    _disputed_minutes_ago(match.id, 12)
    if surface == 'admin':
        app, user = admin_app, admin
        url = f'{ADMIN}/for_party/{PARTY_ID}/dashboard'
        poll = f'{url}/poll?scope=all'
        url += '?scope=all'
    else:
        app, base = site_apps[surface]
        user = orga_a
        # A site ignores a wider scope that the URL asks for.
        url = f'{base}/orga-dashboard?scope=all'
        poll = f'{base}/orga-dashboard/poll?scope=all'

    html = _page(app, user, url)

    group = _group(html)
    text = _text(group)
    count = 2 if surface == 'admin' else 1
    heading = '2 Widersprüche offen' if count == 2 else '1 Widerspruch offen'
    assert f'{heading} {HINT}' in text
    # Above the tiles of the due matches.
    assert html.index('class="ltd-disp"') < html.index('class="ltd-sum"')
    entries = _entries(group)
    assert len(entries) == count
    # The 12 minutes make this the oldest.
    entry = entries[0]
    winner, loser = setup.sides(match.id)
    name = setup.tournament.name
    assert re.search(
        r'12 min offen seit \d\d:\d\d '
        + re.escape(f'{name} · ')
        + r'(\w+, )?Runde 1, Partie [12] ',
        _text(entry),
    ), _text(entry)
    assert (
        f'<h3>{_name(setup, winner)} 3 : 1 {_name(setup, loser)}</h3>' in entry
    )
    assert f'<q>{ESCAPED_REASON}</q>' in entry
    assert REASON not in html
    # The semifinal holds the final and the match for third place.
    assert f'von {_name(setup, winner)} · sperrt 2 Partien' in _text(entry)
    assert 'Playoff' not in entry
    assert (hidden.tournament.name in group) is (surface == 'admin')

    polled = _get(app, user, poll).get_json()['html']

    assert _text(_group(polled)).startswith(heading)

    # "Entscheiden" leads to the form that decides the dispute, and the page
    # knows the way back.
    href = _decide_href(entry)
    origin = url.split('/lan-tournaments')[0]
    assert str(match.id) in href
    assert 'return=' in href
    assert f'/matches/{match.id}/dispute/resolve' in _page(
        app, user, f'{origin}{href}'
    )

    for dispute in (match, _first_round(hidden)[0]):
        tournament_dispute_service.uphold_result(
            dispute.id, admin.id, TEXT
        ).unwrap()

    assert _group(_get(app, user, poll).get_json()['html']) is None
    assert _group(_page(app, user, url)) is None


def test_dashboard_of_the_themed_site_styles_the_group(
    site_apps, make_tournament, orga_a
):
    _disputed(make_tournament(orga_a))

    for name, (app, base) in site_apps.items():
        html = _page(app, orga_a, f'{base}/orga-dashboard')
        assert 'style/lan_tournament_rulings.css' in html, name


def test_group_dispute_holds_the_playoff_release(
    admin_app, make_tournament, admin, orga_a
):
    setup = make_tournament(orga_a, playoffs=True)
    match = _disputed(setup)

    html = _page(
        admin_app,
        admin,
        f'{ADMIN}/for_party/{PARTY_ID}/dashboard?scope=all',
    )

    (entry,) = _entries(_group(html))
    winner, _ = setup.sides(match.id)
    assert 'Gruppe A, Runde 1, Partie 1' in _text(entry)
    assert (
        f'von {_name(setup, winner)} · hält die Playoff-Freigabe auf'
        in _text(entry)
    )
    assert 'sperrt' not in entry


def test_dispute_of_the_final_names_no_locked_match(
    admin_app, make_tournament, admin, orga_a
):
    setup = make_tournament(orga_a, players=2)
    match = _disputed(setup)

    html = _page(
        admin_app,
        admin,
        f'{ADMIN}/for_party/{PARTY_ID}/dashboard?scope=all',
    )

    (entry,) = _entries(_group(html))
    winner, _ = setup.sides(match.id)
    assert f'<p class="c">von {_name(setup, winner)}</p>' in entry


# ------------------------------------------------------------------ queries


def test_disputes_add_one_query(make_tournament, orga_a, monkeypatch):
    setup = make_tournament(orga_a, players=8)
    reported = [
        (match.id, _report(setup, match.id))
        for match in _first_round(setup)[:3]
    ]
    _read_page(orga_a)  # Warm up the permission and settings caches.

    def count():
        with _statements() as executed:
            page = _read_page(orga_a)
        return len(executed), len(page.disputes)

    without_dispute = count()
    with monkeypatch.context() as patched:
        patched.setattr(
            tournament_dispute_service,
            'get_open_disputes_for_dashboard',
            lambda party_id, tournament_ids: [],
        )
        without_group = count()
    _dispute(setup, *reported[0])
    with_one = count()
    for match_id, user in reported[1:]:
        _dispute(setup, match_id, user)
    with_three = count()

    assert without_dispute == (without_group[0] + 1, 0)
    assert with_one[1] == 1
    assert with_three == (with_one[0], 3)


# --------------------------------------------------------------- navigation


def _dashboard_links(html):
    """Return the text of each link to the orga dashboard."""
    return [
        _text(body)
        for body in re.findall(
            r'<a [^>]*href="[^"]*/orga-dashboard"[^>]*>(.*?)</a>', html, re.S
        )
    ]


def _dashboard_tabs(html):
    """Return the text of each admin tab that leads to the dashboard."""
    return [
        _text(body)
        for body in re.findall(
            r'<a href="[^"]*/dashboard" class="main-tab[^"]*">(.*?)</a>',
            html,
            re.S,
        )
    ]


@pytest.fixture
def disputes_for_both(make_tournament, orga_a, orga_b):
    """One dispute for orga A, two for orga B, one in another party."""
    a = make_tournament(orga_a)
    b = make_tournament(orga_b)
    elsewhere = make_tournament(orga_a, party_id=OTHER_PARTY_ID)
    _disputed(a)
    _disputed(b, 0)
    _disputed(b, 1)
    _disputed(elsewhere)
    return a


@pytest.fixture
def spy(monkeypatch, site_apps):
    """Record who the site templates count disputes for."""
    calls = []

    for app, _ in site_apps.values():
        real = app.jinja_env.globals[GLOBAL_NAME]

        def counting(real=real):
            calls.append(True)
            return real()

        monkeypatch.setitem(app.jinja_env.globals, GLOBAL_NAME, counting)

    return calls


@pytest.mark.parametrize('theme', ['generic', 'genial-verplant'])
@pytest.mark.parametrize('path', ['/', '/mine', '/supervised?assignment=mine'])
def test_count_in_navigation_of_the_site(
    theme, path, site_apps, disputes_for_both, orga_a, orga_b, users, spy
):
    app, base = site_apps[theme]
    url = f'{base}{path}'

    for orga, count in ((orga_a, 1), (orga_b, 2)):
        html = _page(app, orga, url)

        assert _dashboard_links(html) == [f'Orga-Dashboard {count}']
    assert len(spy) == 2

    spy.clear()
    visitors = [users[0]]
    if path == '/':
        visitors.append(None)
    for visitor in visitors:
        with _statements() as executed:
            html = _page(app, visitor, url)

        assert _dashboard_links(html) == []
        assert not [s for s in executed if COUNT_QUERY.search(s)]
    assert spy == []


def test_count_in_navigation_without_disputes(
    site_apps, admin_app, make_tournament, admin, orga_a
):
    make_tournament(orga_a)
    app, base = site_apps['generic']

    assert _dashboard_links(_page(app, orga_a, f'{base}/')) == [
        'Orga-Dashboard'
    ]
    assert _dashboard_tabs(
        _page(admin_app, admin, f'{ADMIN}/for_party/{PARTY_ID}')
    ) == ['Match-Dashboard']


def test_count_in_navigation_of_the_admin(
    admin_app, disputes_for_both, admin, viewer
):
    url = f'{ADMIN}/for_party/{PARTY_ID}'

    with _statements() as executed:
        html = _page(admin_app, admin, url)

    # Every dispute of the party, none of the other one.
    assert _dashboard_tabs(html) == ['Match-Dashboard 3']
    assert len([s for s in executed if PARTY_COUNT_QUERY.search(s)]) == 1

    with _statements() as executed:
        html = _page(admin_app, viewer, url)

    assert _dashboard_tabs(html) == []
    assert not [s for s in executed if COUNT_QUERY.search(s)]
