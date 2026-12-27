"""
tests.integration.services.lan_tournament.test_ruling_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Decide a match without a game on the match page of both surfaces: who may,
which input is refused, what the page shows and what stays hidden.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
import html as htmllib
import re
from uuid import uuid4

from flask import message_flashed
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_dispute_service,
    tournament_disqualification_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.match_ruling import RulingKind
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.result import Err, Ok
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.match_ops import build_ffa_round
from tests.integration.services.lan_tournament.test_ruling_service import (
    _join,
    Setup,
)
from tests.integration.services.lan_tournament.test_start_check_routes import (  # noqa: F401
    _bind_site,
    _text,
    german,
    german_translations,
)


PARTY_ID = PartyID('lan-party-ruling-routes')
OTHER_PARTY_ID = PartyID('lan-party-ruling-routes-b')
COIN_PARTY_ID = PartyID('lan-party-ruling-routes-coins')

ADMIN = 'http://admin.acmecon.test/lan-tournaments'

SITES = {
    'generic': (SiteID('rulingroutes-generic'), 'rulingroutes.acmecon.test'),
    'totalverplant-36': (
        SiteID('totalverplant-36'),
        'tv36-rulingroutes.acmecon.test',
    ),
    'genial-verplant': (
        SiteID('genial-verplant'),
        'gv-rulingroutes.acmecon.test',
    ),
}

THEMES = list(SITES)
SURFACES = ['admin', *THEMES]

NOTE = 'Anruf um 21:00, niemand erreichbar.'

FORM_PATTERN = re.compile(
    r'<details class="lt-rule"( open)?>(.*?)</details>', re.S
)


# -------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('rulingroutesbrand', 'Ruling Routes Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Ruling Routes')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party Ruling Routes B')


@pytest.fixture(scope='module')
def coin_party(make_party, brand, admin):
    party = make_party(brand, COIN_PARTY_ID, 'LAN Party Ruling Routes Coins')
    tournament_coin_service.set_party_coin_settings(
        COIN_PARTY_ID,
        enabled=True,
        default_coins=10,
        expected_revision=0,
        confirm_overbook=False,
        initiator=admin,
    ).unwrap()
    return party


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
            f'http://{site.server_name}',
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
def orga(make_user):
    return _user(make_user, 'RulingOrga')


@pytest.fixture(scope='module')
def other_orga(make_user):
    return _user(make_user, 'RulingOtherOrga')


@pytest.fixture(scope='module')
def users(make_user):
    return [_user(make_user, f'RulingSeite{i}x') for i in range(4)]


@pytest.fixture
def created():
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def make_tournament(party, users, admin, orga, created):
    """Make a running tournament with a bracket and its orga."""

    def _make(
        *,
        party_id=PARTY_ID,
        players=4,
        mode=EliminationMode.SINGLE_ELIMINATION,
        orga_user=None,
        ffa=False,
        teams=False,
        coins=0,
        playoffs=False,
    ):
        settings = {
            'contestant_type': ContestantType.SOLO,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': mode,
        }
        if ffa:
            settings |= {
                'game_format': GameFormat.FREE_FOR_ALL,
                'group_size_min': 2,
                'group_size_max': 2,
                'advancement_count': 1,
                'point_table': [10, 6],
            }
        if teams:
            settings |= {
                'contestant_type': ContestantType.TEAM,
                'max_teams': 4,
                'min_players_in_team': 1,
                'max_players_in_team': 2,
            }
        if playoffs:
            settings |= {
                'elimination_mode': EliminationMode.ROUND_ROBIN,
                'playoff_game_format': GameFormat.ONE_V_ONE,
                'playoff_elimination_mode': EliminationMode.SINGLE_ELIMINATION,
                'playoff_group_count': 2,
                'playoff_qualifiers_per_group': 1,
                'playoff_release_mode': PlayoffReleaseMode.MANUAL,
            }
        tournament, _ = tournament_service.create_tournament(
            party_id,
            f'Ruling routes {uuid4().hex[:8]}',
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            **settings,
        ).unwrap()
        created.append(tournament.id)

        for index, user in enumerate(users[:players]):
            team_id = None
            if teams:
                team_id = _create_team(tournament.id, index, user)
            _join(tournament.id, user, team_id=team_id, coins=coins)

        orga_user = orga_user or orga
        tournament_orga_service.assign_orga(
            tournament.id, orga_user.id, orga_user.id
        ).unwrap()

        if ffa:
            build_ffa_round(tournament.id, initiator_id=admin.id).unwrap()
        elif playoffs:
            tournament_match_service.generate_round_robin_bracket(
                tournament.id
            ).unwrap()
        elif mode is EliminationMode.DOUBLE_ELIMINATION:
            tournament_match_service.generate_double_elimination_bracket(
                tournament.id, initiator_id=admin.id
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


def _create_team(tournament_id, index, captain):
    team_id = TournamentTeamID(generate_uuid7())
    tournament_repository.create_team(
        TournamentTeam(
            id=team_id,
            tournament_id=tournament_id,
            name=f'Entscheider {index}',
            tag=None,
            description=None,
            image_url=None,
            captain_user_id=captain.id,
            join_code=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()
    return team_id


def _set_status(setup, status):
    tournament_repository.set_tournament_status_flush(setup.id, status).unwrap()
    db.session.commit()


def _side_names(setup, match_id):
    """Return side ID to name of the match, in the order of the page."""
    rows = tournament_repository.get_participants_for_tournament(setup.id)
    names = {u.id: u.screen_name for u in setup.users}
    by_side = {str(p.id): names[p.user_id] for p in rows}
    return {str(side): by_side[str(side)] for side in setup.sides(match_id)}


def _sides(setup, match_id):
    return [str(side) for side in setup.sides(match_id)]


def _cjk(length):
    """Return text that the session cookie could not compress away."""
    return ''.join(chr(0x4E00 + i * 37 % 20000) for i in range(length))


def _user_of(setup, side_id):
    (participant,) = [
        p
        for p in tournament_repository.get_participants_for_tournament(setup.id)
        if str(p.id) == side_id
    ]
    (user,) = [u for u in setup.users if u.id == participant.user_id]
    return user


# ------------------------------------------------------------------- http


class Browser:
    """One visitor of one surface, with its session kept between requests."""

    def __init__(self, client, base_url, surface):
        self.client = client
        self.base_url = base_url
        self.surface = surface
        self.flashes = []

    def get(self, path):
        return self.client.get(f'{self.base_url}{path}')

    def post(self, path, data):
        flashes = []

        def record(app, message, category):
            flashes.append((message.category, message.text))

        with message_flashed.connected_to(record, self.client.application):
            response = self.client.post(f'{self.base_url}{path}', data=data)
        # A redirect leaves the message for the next page; drop it.
        if response.status_code == 302:
            with self.client.session_transaction() as session:
                session.pop('_flashes', None)
        self.flashes = [(c, str(t)) for c, t in flashes]
        return response

    def page(self, match_id):
        response = self.get(f'/matches/{match_id}')
        assert response.status_code == 200, response.status_code
        return response.get_data(as_text=True)

    def decide(self, match_id, data):
        prefix = '' if self.surface == 'admin' else '/orga'
        return self.post(f'{prefix}/matches/{match_id}/decide', data)


@pytest.fixture
def browse(admin_app, site_apps):
    @contextmanager
    def _browse(surface, user):
        app, base_url = (
            (admin_app, ADMIN)
            if surface == 'admin'
            else (
                site_apps[surface][0],
                f'{site_apps[surface][1]}/lan-tournaments',
            )
        )
        with http_client(app, user_id=user.id if user else None) as client:
            yield Browser(client, base_url, surface)

    return _browse


def _actor(surface, admin, orga):
    return admin if surface == 'admin' else orga


def _form(html):
    """Return the decision form of the page, `None` if it has none."""
    return FORM_PATTERN.search(html)


def _card(html):
    """Return title and text of the decision card, `None` without one."""
    match = re.search(
        r'<div class="lt-note">\s*<h2>(.*?)</h2>(.*?)</div>', html, re.S
    )
    return (_text(match[1]), _text(match[2])) if match else None


def _checked(form_body, name):
    return re.findall(
        rf'<input type="(?:radio|checkbox)" name="{name}" value="([^"]*)"'
        r'[^>]*\bchecked\b',
        form_body,
    )


def _textarea(form_body, name):
    (value,) = re.findall(
        rf'<textarea[^>]*name="{name}"[^>]*>(.*?)</textarea>', form_body, re.S
    )
    return htmllib.unescape(value)


def _german(translations, msgid):
    translated = translations.gettext(msgid)
    assert translated != msgid, msgid
    return translated


# ----------------------------------------------------------------- guards


# fmt: off
@pytest.mark.parametrize(
    ('surface', 'who'),
    [
        ('admin',   'anonymous'),
        ('admin',   'player'),
        ('admin',   'other_orga'),
        ('admin',   'viewer'),
        ('admin',   'orga'),
        ('generic', 'anonymous'),
        ('generic', 'player'),
        ('generic', 'other_orga'),
        ('generic', 'viewer'),
    ],
)
# fmt: on
def test_who_may_not_decide(
    surface, who, browse, make_tournament, request, users
):
    setup = make_tournament()
    match = setup.semis[0]
    other_orga = request.getfixturevalue('other_orga')
    make_tournament(orga_user=other_orga)
    user = {
        'anonymous': lambda: None,
        'player': lambda: users[0],
        'other_orga': lambda: other_orga,
        'viewer': lambda: request.getfixturevalue('viewer'),
        'orga': lambda: request.getfixturevalue('orga'),
    }[who]()
    before = setup.snapshot()

    with browse(surface, user) as browser:
        response = browser.decide(
            match.id, {'kind': 'defwin', 'side': _sides(setup, match.id)[0]}
        )

    if (surface, who) == ('generic', 'anonymous'):
        assert response.status_code == 302
        assert '/authentication/log_in' in response.location
    else:
        assert response.status_code == 403
    assert setup.snapshot() == before


@pytest.mark.parametrize('surface', ['admin', 'generic'])
@pytest.mark.parametrize('match_id', ['not-a-uuid', str(uuid4())])
def test_decide_of_an_unknown_match_is_not_found(
    surface, match_id, browse, admin, orga
):
    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(match_id, {'kind': 'defwin'})

    assert response.status_code == 404


@pytest.mark.parametrize('user_name', ['orga', 'admin'])
def test_site_decide_of_another_party_is_not_found(
    user_name, browse, make_tournament, other_party, admin, orga
):
    setup = make_tournament(party_id=OTHER_PARTY_ID)
    match = setup.semis[0]
    before = setup.snapshot()

    with browse('generic', {'orga': orga, 'admin': admin}[user_name]) as b:
        response = b.decide(
            match.id, {'kind': 'defwin', 'side': _sides(setup, match.id)[0]}
        )

    assert response.status_code == 404
    assert setup.snapshot() == before


@pytest.mark.parametrize('surface', ['admin', 'generic'])
@pytest.mark.parametrize(
    'payload',
    [
        {},
        {'kind': 'nonsense'},
        {'kind': 'dispute'},
        {'kind': 'defwin', 'side': 'other match'},
        {'kind': 'defwin', 'side': 'other tournament'},
        {'kind': 'defwin', 'side': str(uuid4())},
        {'kind': 'defwin', 'side': 'not-a-uuid'},
        {'kind': 'defwin', 'side': 'own', 'reason': 'bored'},
        {'kind': 'disqualification', 'side': 'other match'},
        {'kind': 'disqualification', 'side': 'own', 'scope': 'everything'},
    ],
    ids=repr,
)
def test_values_the_page_does_not_offer_are_a_bad_request(
    surface, payload, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    foreign = make_tournament()
    match, other = setup.semis
    data = dict(payload)
    if 'side' in data:
        data['side'] = {
            'own': _sides(setup, match.id)[0],
            'other match': _sides(setup, other.id)[0],
            'other tournament': _sides(foreign, foreign.semis[0].id)[0],
        }.get(data['side'], data['side'])
    data['public_text'] = 'Kam nicht.'
    before = setup.snapshot(), foreign.snapshot()

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(match.id, data)

    assert response.status_code == 400
    assert (setup.snapshot(), foreign.snapshot()) == before


# --------------------------------------------------------------- decisions


@pytest.mark.parametrize('surface', SURFACES)
def test_default_win_lets_the_chosen_side_advance(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    winner = _sides(setup, match.id)[1]

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(
            match.id,
            {
                'kind': 'defwin',
                'side': winner,
                'reason': 'not_ready',
                'public_text': 'Kam nicht.',
                'internal_note': NOTE,
                # Ignored: it does not belong to a default win.
                'scope': 'tournament',
            },
        )

    assert response.status_code == 302
    assert response.location.endswith(f'/matches/{match.id}')
    assert browser.flashes == [('success', 'Die Partie wurde entschieden.')]
    assert setup.rulings(match.id) == [('defwin', None, None)]
    assert setup.match(match.id).confirmed_by is not None
    assert winner in _sides(setup, setup.final.id)
    assert tournament_ruling_repository.find_internal_note(match.id) == NOTE
    assert (
        tournament_ruling_repository.get_disqualified_user_ids(setup.id)
        == set()
    )


@pytest.mark.parametrize('surface', ['admin', 'genial-verplant'])
def test_random_default_win_draws_after_the_confirmation(
    surface, browse, make_tournament, admin, orga, monkeypatch
):
    setup = make_tournament()
    match = setup.semis[0]
    names = _side_names(setup, match.id)
    draws = []

    def draw(candidates):
        draws.append(candidates)
        return candidates[-1]

    monkeypatch.setattr(tournament_ruling_service.secrets, 'choice', draw)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.decide(match.id, {'kind': 'random_defwin'})
        assert browser.flashes == [
            ('danger', 'Bitte bestätige die Auslosung.')
        ]
        assert draws == []
        assert setup.rulings(match.id) == []

        browser.decide(
            match.id,
            {
                'kind': 'random_defwin',
                'confirm_draw': '1',
                # Ignored: a draw has no chosen side and no reason.
                'side': 'garbage',
                'reason': 'bored',
            },
        )

    assert len(draws) == 1
    assert setup.rulings(match.id) == [('random_defwin', None, None)]
    (winner,) = _sides(setup, setup.final.id)
    assert browser.flashes == [
        ('success', f'Ausgelost: {names[winner]} gewinnt.')
    ]


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_disqualification_for_the_match_lets_the_other_side_win(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    loser, winner = _sides(setup, match.id)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.decide(
            match.id,
            {
                'kind': 'disqualification',
                'side': loser,
                'public_text': 'Unsportlich.',
                # Ignored: a disqualification has no reason of a list.
                'reason': 'bored',
            },
        )

    assert browser.flashes == [('success', 'Die Partie wurde entschieden.')]
    assert setup.rulings(match.id) == [('disqualification', None, None)]
    assert _sides(setup, setup.final.id) == [winner]
    assert len(setup.participant_ids()) == 4


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_disqualification_from_the_tournament_removes_the_side(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    loser, winner = _sides(setup, match.id)
    loser_user = _user_of(setup, loser)
    name = loser_user.screen_name

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.decide(
            match.id,
            {
                'kind': 'disqualification',
                'side': loser,
                'scope': 'tournament',
                'public_text': 'Cheats.',
            },
        )

    assert browser.flashes == [
        ('success', f'{name} wurde vom Turnier disqualifiziert.')
    ]
    assert setup.rulings(match.id) == [('disqualification', None, None)]
    assert _sides(setup, setup.final.id) == [winner]
    assert loser_user.id in (
        tournament_ruling_repository.get_disqualified_user_ids(setup.id)
    )
    assert len(setup.participant_ids()) == 3


def test_disqualification_of_a_team_from_the_tournament(
    browse, make_tournament, admin, users
):
    setup = make_tournament(players=2, teams=True)
    (final,) = setup.matches
    loser = _sides(setup, final.id)[0]
    (team,) = [
        t
        for t in tournament_repository.get_teams_for_tournament(setup.id)
        if str(t.id) == loser
    ]

    with browse('admin', admin) as browser:
        browser.decide(
            final.id,
            {
                'kind': 'disqualification',
                'side': loser,
                'scope': 'tournament',
                'public_text': 'Cheats.',
            },
        )

    assert browser.flashes == [
        ('success', f'{team.name} wurde vom Turnier disqualifiziert.')
    ]
    assert tournament_ruling_repository.get_disqualified_user_ids(
        setup.id
    ) == {team.captain_user_id}


# ------------------------------------------------------------ form errors


@pytest.mark.parametrize('surface', SURFACES)
def test_refused_input_is_kept_and_the_form_opens_again(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match, other = setup.semis
    text = 'Kam <nicht>.'

    with browse(surface, _actor(surface, admin, orga)) as browser:
        opened, body = _form(browser.page(match.id)).groups()
        assert opened is None
        assert _checked(body, 'kind') == ['defwin']
        assert _checked(body, 'side') == []

        response = browser.decide(
            match.id,
            {
                'kind': 'defwin',
                'reason': 'gave_up',
                'public_text': text,
                'internal_note': NOTE,
            },
        )
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert html.count('Bitte wähle eine Seite.') == 1

        opened, body = _form(html).groups()
        assert opened == ' open'
        assert _checked(body, 'reason') == ['gave_up']
        assert _textarea(body, 'public_text') == text
        assert _textarea(body, 'internal_note') == NOTE

        # The input and the message last for that response only.
        for match_id in (other.id, match.id):
            page = browser.page(match_id)
            assert 'Bitte wähle eine Seite.' not in page
            opened, body = _form(page).groups()
            assert opened is None
            assert _textarea(body, 'public_text') == ''

    assert setup.rulings(match.id) == []


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_refusal_of_the_service_keeps_the_input(
    surface, browse, make_tournament, admin, orga, german_translations  # noqa: F811
):
    setup = make_tournament()
    match = setup.semis[0]
    side = _sides(setup, match.id)[0]
    refusal = _german(
        german_translations,
        tournament_ruling_service.PUBLIC_TEXT_REQUIRED_ERROR,
    )

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(
            match.id,
            {
                'kind': 'defwin',
                'side': side,
                'reason': 'other',
                'internal_note': NOTE,
            },
        )
        html = response.get_data(as_text=True)

    flash = f'Fehler beim Entscheiden der Partie: {refusal}'
    assert htmllib.unescape(html).count(flash) == 1
    opened, body = _form(html).groups()

    assert opened == ' open'
    assert _checked(body, 'side') == [side]
    assert _checked(body, 'reason') == ['other']
    assert _textarea(body, 'internal_note') == NOTE
    assert setup.rulings(match.id) == []


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_refused_long_input_stays_out_of_the_session_cookie(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    public_text = _cjk(501)
    note = _cjk(1000)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(
            match.id,
            {
                'kind': 'defwin',
                'side': _sides(setup, match.id)[0],
                'public_text': public_text,
                'internal_note': note,
            },
        )

    assert response.status_code == 200
    cookies = response.headers.getlist('Set-Cookie')
    assert all(len(cookie) < 600 for cookie in cookies), cookies
    opened, body = _form(response.get_data(as_text=True)).groups()
    assert opened == ' open'
    assert _textarea(body, 'public_text') == public_text
    assert _textarea(body, 'internal_note') == note
    assert setup.rulings(match.id) == []


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_refused_input_is_not_cut(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    # 500 characters for the browser and the service, 549 as sent.
    public_text = '\r\n'.join(['a' * 9] * 49 + ['a' * 10])

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.decide(
            match.id, {'kind': 'defwin', 'public_text': public_text}
        )

    _, body = _form(response.get_data(as_text=True)).groups()
    assert _textarea(body, 'public_text') == public_text


# -------------------------------------------------------------------- coins


@pytest.fixture
def disqualify_calls(monkeypatch):
    calls = []

    def fake(tournament_id, **kwargs):
        calls.append(kwargs)
        return Ok(None)

    monkeypatch.setattr(
        tournament_disqualification_service, 'disqualify', fake
    )
    return calls


def _expulsion(side, **extra):
    return {
        'kind': 'disqualification',
        'side': side,
        'scope': 'tournament',
        'public_text': 'Cheats.',
        **extra,
    }


def test_admin_passes_the_coin_confirmation_on(
    browse, make_tournament, coin_party, admin, disqualify_calls
):
    setup = make_tournament(party_id=COIN_PARTY_ID, coins=1)
    match = setup.semis[0]
    side = _sides(setup, match.id)[0]

    with browse('admin', admin) as browser:
        _, body = _form(browser.page(match.id)).groups()
        assert 'name="ack_coin_overbook"' in body
        assert 'id="coin-ack-decision-reason"' in body

        browser.decide(match.id, _expulsion(side))
        browser.decide(
            match.id,
            _expulsion(
                side,
                ack_coin_overbook='y',
                coin_overbook_reason='Mit Absicht.',
            ),
        )

    assert [
        (c['ack_coin_overbook'], c['coin_overbook_reason'], c['match_id'])
        for c in disqualify_calls
    ] == [(False, None, match.id), (True, 'Mit Absicht.', match.id)]


def test_site_orga_cannot_confirm_a_coin_overbooking(
    browse, make_tournament, orga, disqualify_calls
):
    setup = make_tournament()
    match = setup.semis[0]
    side = _sides(setup, match.id)[0]

    with browse('generic', orga) as browser:
        _, body = _form(browser.page(match.id)).groups()
        assert 'ack_coin_overbook' not in body

        browser.decide(
            match.id,
            _expulsion(
                side,
                ack_coin_overbook='y',
                coin_overbook_reason='Gefälscht.',
            ),
        )

    (call,) = disqualify_calls
    assert call['ack_coin_overbook'] is False
    assert call['coin_overbook_reason'] is None


def test_site_orga_is_sent_to_an_admin_for_a_coin_overbooking(
    browse, make_tournament, orga, monkeypatch, german_translations  # noqa: F811
):
    setup = make_tournament()
    match = setup.semis[0]
    monkeypatch.setattr(
        tournament_disqualification_service,
        'disqualify',
        lambda tournament_id, **kwargs: Err(
            tournament_coin_service.COIN_OVERBOOK_ACK_REQUIRED_ERROR
        ),
    )
    refusal = _german(
        german_translations,
        tournament_coin_service.COIN_OVERBOOK_ADMIN_REQUIRED_ERROR,
    )

    with browse('generic', orga) as browser:
        browser.decide(match.id, _expulsion(_sides(setup, match.id)[0]))

    assert browser.flashes == [
        ('danger', f'Fehler beim Entscheiden der Partie: {refusal}')
    ]


# ------------------------------------------------- when the form is offered


def _dispute_first_semi(setup):
    """Play both semifinals and dispute the first one as its loser."""
    first, second = setup.semis
    winner, loser = _sides(setup, first.id)
    tournament_match_service.admin_set_and_confirm_match(
        first.id,
        _user_of(setup, winner).id,
        {
            side: 3 if str(side) == winner else 1
            for side in setup.sides(first.id)
        },
    ).unwrap()
    setup.play(second.id)
    tournament_dispute_service.send_dispute(
        first.id, _user_of(setup, loser).id, 'Das stimmt nicht.'
    ).unwrap()


@pytest.mark.parametrize('surface', ['admin', 'generic'])
@pytest.mark.parametrize(
    'case',
    ['open', 'paused', 'confirmed', 'one side', 'ffa', 'locked', 'released'],
)
def test_form_is_only_there_for_a_match_that_takes_a_decision(
    surface, case, browse, make_tournament, admin, orga
):
    setup = make_tournament(ffa=case == 'ffa', playoffs=case == 'released')
    match = setup.matches[0]
    if case == 'paused':
        _set_status(setup, TournamentStatus.PAUSED)
    elif case == 'confirmed':
        setup.play(match.id)
    elif case == 'one side':
        match = setup.final
        setup.play(setup.semis[0].id)
    elif case == 'locked':
        _dispute_first_semi(setup)
        match = setup.final
    elif case == 'released':
        tournament_repository.set_playoff_release(
            setup.id,
            released_at=datetime.now(UTC).replace(tzinfo=None),
            released_by=admin.id,
        )
        tournament_repository.commit_session()
    # Each of these has two sides, so only the named reason keeps it shut.
    if case in ('ffa', 'locked', 'released'):
        assert len(setup.sides(match.id)) == 2
        assert match.confirmed_by is None

    with browse(surface, _actor(surface, admin, orga)) as browser:
        html = browser.page(match.id)

    assert (_form(html) is not None) == (case == 'open')
    assert ('/decide"' in html) == (case == 'open')


def test_an_ended_tournament_offers_no_disqualification_from_it(
    browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]

    with browse('admin', admin) as browser:
        _, running = _form(browser.page(match.id)).groups()
        _set_status(setup, TournamentStatus.COMPLETED)
        _, ended = _form(browser.page(match.id)).groups()

    assert 'value="tournament"' in running
    assert 'value="tournament"' not in ended
    assert 'value="match"' in ended

    # An orga changes results of a running tournament only.
    before = setup.snapshot()
    with browse('generic', orga) as browser:
        assert _form(browser.page(match.id)) is None
        browser.decide(
            match.id, {'kind': 'defwin', 'side': _sides(setup, match.id)[0]}
        )

    assert browser.flashes == [('danger', 'Das Turnier ist nicht in Gange.')]
    assert setup.snapshot() == before


def test_form_names_the_losers_bracket_in_a_double_elimination(
    browse, make_tournament, admin
):
    single = make_tournament()
    double = make_tournament(mode=EliminationMode.DOUBLE_ELIMINATION)
    sentence = 'in der Verliererrunde weiter'

    with browse('admin', admin) as browser:
        _, without = _form(browser.page(single.semis[0].id)).groups()
        _, with_it = _form(browser.page(double.semis[0].id)).groups()

    assert sentence not in without
    assert sentence in with_it


@pytest.mark.parametrize('who', ['anonymous', 'player', 'other_orga', 'viewer'])
def test_form_is_not_shown_to_others(
    who, browse, make_tournament, users, request
):
    setup = make_tournament()
    match = setup.semis[0]
    other_orga = request.getfixturevalue('other_orga')
    make_tournament(orga_user=other_orga)
    user = {
        'anonymous': None,
        'player': users[0],
        'other_orga': other_orga,
        'viewer': request.getfixturevalue('viewer'),
    }[who]
    surface = 'admin' if who == 'viewer' else 'generic'

    with browse(surface, user) as browser:
        html = browser.page(match.id)

    assert _form(html) is None
    assert '/decide"' not in html


# -------------------------------------------------------------------- cards


def _decide(setup, match_id, admin, **kwargs):
    kwargs.setdefault('kind', RulingKind.DEFWIN)
    tournament_ruling_service.decide_match(match_id, admin.id, **kwargs)


@pytest.mark.parametrize('surface', THEMES)
@pytest.mark.parametrize(
    'who', ['anonymous', 'player', 'other_orga', 'orga', 'admin']
)
def test_internal_note_is_only_for_admins_and_orgas_of_the_tournament(
    surface, who, browse, make_tournament, admin, orga, users, request
):
    setup = make_tournament()
    match = setup.semis[0]
    other_orga = request.getfixturevalue('other_orga')
    make_tournament(orga_user=other_orga)
    winner = setup.sides(match.id)[0]
    name = _side_names(setup, match.id)[str(winner)]
    _decide(
        setup,
        match.id,
        admin,
        subject_id=winner,
        public_text='Kam <nicht>.',
        internal_note=NOTE,
    )
    user = {
        'anonymous': None,
        'player': users[0],
        'other_orga': other_orga,
        'orga': orga,
        'admin': admin,
    }[who]

    with browse(surface, user) as browser:
        html = browser.page(match.id)

    title, body = _card(html)
    assert title == 'Defwin'
    assert f'{name} gewinnt.' in body
    assert 'Kam <nicht>.' in body
    assert 'Kam <nicht>.' not in html
    assert 'Entschieden von' in body
    if who in ('orga', 'admin'):
        assert f'Nur für Orgas: {NOTE}' in body
    else:
        assert NOTE not in html
        assert 'Nur für Orgas' not in html


@pytest.mark.parametrize('who', ['admin', 'viewer'])
def test_admin_surface_shows_the_note_only_to_administrators(
    who, browse, make_tournament, admin, request
):
    setup = make_tournament()
    match = setup.semis[0]
    _decide(
        setup,
        match.id,
        admin,
        subject_id=setup.sides(match.id)[0],
        internal_note=NOTE,
    )
    user = admin if who == 'admin' else request.getfixturevalue('viewer')

    with browse('admin', user) as browser:
        html = browser.page(match.id)

    assert _card(html)[0] == 'Defwin'
    assert (NOTE in html) == (who == 'admin')


@pytest.mark.parametrize('surface', ['admin', 'genial-verplant'])
def test_card_of_a_draw(surface, browse, make_tournament, admin, orga):
    setup = make_tournament()
    match = setup.semis[0]
    names = _side_names(setup, match.id)
    winner = str(
        tournament_ruling_service.draw_random_winner(match.id, orga.id).unwrap()
    )
    (loser,) = [side for side in names if side != winner]

    with browse(surface, _actor(surface, admin, orga)) as browser:
        title, body = _card(browser.page(match.id))

    assert title == 'Zufalls-Defwin'
    assert f'{names[winner]} gewinnt durch das Los.' in body
    assert (
        f'Der Server hat zwischen {names[winner]} und {names[loser]} gelost.'
        in body
    )
    assert f'Ausgelöst von {orga.screen_name}, ' in body


@pytest.mark.parametrize('surface', ['admin', 'genial-verplant'])
@pytest.mark.parametrize('scope', ['match', 'tournament'])
def test_card_of_a_disqualification(
    surface, scope, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    match = setup.semis[0]
    names = _side_names(setup, match.id)
    loser, winner = names

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.decide(
            match.id,
            {
                'kind': 'disqualification',
                'side': loser,
                'scope': scope,
                'public_text': 'Cheats.',
            },
        )
        title, body = _card(browser.page(match.id))

    reach = {
        'match': 'ist für diese Partie disqualifiziert.',
        'tournament': 'ist für das ganze Turnier disqualifiziert.',
    }[scope]
    assert title == 'Disqualifiziert'
    assert f'{names[loser]} {reach} {names[winner]} gewinnt.' in body
    assert 'Cheats.' in body


def test_card_names_the_reason(browse, make_tournament, admin, orga):
    setup = make_tournament()
    match = setup.semis[0]

    with browse('generic', orga) as browser:
        browser.decide(
            match.id,
            {
                'kind': 'defwin',
                'side': _sides(setup, match.id)[0],
                'reason': 'other_tournament',
            },
        )
        _, body = _card(browser.page(match.id))

    assert 'Grund: Spielt in einem anderen Turnier.' in body


# ------------------------------------------------------------- score fields


def _score_values(html, prefix):
    """Return the values of the score inputs whose names start like that."""
    return [
        re.search(r'''value=(["'])(.*?)\1''', tag)[2]
        for tag in re.findall(rf'''<input[^>]*name=["']{prefix}[^>]*>''', html)
    ]


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_correction_fields_of_a_ruled_match_are_empty(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    played, ruled = setup.semis
    setup.play(played.id)
    _decide(setup, ruled.id, admin, subject_id=setup.sides(ruled.id)[0])

    with browse(surface, _actor(surface, admin, orga)) as browser:
        played_html = browser.page(played.id)
        ruled_html = browser.page(ruled.id)

    assert sorted(_score_values(played_html, 'corrected_score_')) == ['1', '3']
    assert _score_values(ruled_html, 'corrected_score_') == ['', '']
    assert 'ohne Spiel entschieden, deshalb sind die Felder leer' in ruled_html
    assert 'deshalb sind die Felder leer' not in played_html


def test_admin_match_page_names_the_ruling_and_the_bye(
    browse, make_tournament, admin
):
    setup = make_tournament(players=3)
    (bye,) = [m for m in setup.semis if len(setup.sides(m.id)) == 1]
    (open_match,) = [m for m in setup.semis if len(setup.sides(m.id)) == 2]
    _decide(
        setup, open_match.id, admin, subject_id=setup.sides(open_match.id)[0]
    )

    with browse('admin', admin) as browser:
        ruled_html = browser.page(open_match.id)
        bye_html = browser.page(bye.id)

    assert 'DEFWIN' not in ruled_html + bye_html
    shown = re.findall(r'<strong>Ergebnis:</strong>\s*(\S+)', ruled_html)
    assert shown == ['–', '–']
    assert _card(bye_html) is None
    assert 'Freilos' in bye_html
