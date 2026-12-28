"""
tests.integration.blueprints.site.genial_verplant.test_tournament_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import pytest

from byceps.services.lan_tournament import tournament_projector_service

from .conftest import BASE
from .test_pages import assert_page, assert_rule


def _tournament(attr, suffix=''):
    return lambda lan: f'{BASE}/{getattr(lan, attr).id}{suffix}'


def _match(attr):
    return lambda lan: f'{BASE}/matches/{getattr(lan, attr).id}'


def _orga(attr, page):
    return lambda lan: f'{BASE}/orga/tournaments/{getattr(lan, attr).id}/{page}'


def _static(path):
    return lambda lan: f'{BASE}{path}'


ELIMINATION = ('single', 'double', 'ffa', 'groups_one', 'groups_two')

# (id, URL rule, client, path)
TOURNAMENT_PAGES = [
    # fmt: off
    ('index', '/lan-tournaments/', 'anonymous', _static('/')),
    ('index-orga', '/lan-tournaments/', 'orga', _static('/')),
    ('mine', '/lan-tournaments/mine', 'player', _static('/mine')),
    (
        'supervised',
        '/lan-tournaments/supervised',
        'orga',
        _static('/supervised'),
    ),
    (
        'orga-dashboard',
        '/lan-tournaments/orga-dashboard',
        'orga',
        _static('/orga-dashboard'),
    ),
    (
        'orga-screens',
        '/lan-tournaments/orga/screens',
        'orga',
        _static('/orga/screens'),
    ),
    (
        'orga-screen',
        '/lan-tournaments/orga/screens/<slug>',
        'orga',
        lambda lan: f'{BASE}/orga/screens/{lan.screen.slug}',
    ),
    ('requests', '/lan-tournaments/requests', 'player', _static('/requests')),
    (
        'request-propose',
        '/lan-tournaments/requests/propose',
        'player',
        _static('/requests/propose'),
    ),
    (
        'request-update',
        '/lan-tournaments/requests/<request_id>/update',
        'player',
        lambda lan: f'{BASE}/requests/{lan.request.id}/update',
    ),
    (
        'highscore',
        '/lan-tournaments/<tournament_id>/highscore',
        'anonymous',
        _tournament('highscore', '/highscore'),
    ),
    (
        'highscore-view',
        '/lan-tournaments/<tournament_id>',
        'player',
        _tournament('highscore'),
    ),
    (
        'teams-view',
        '/lan-tournaments/<tournament_id>',
        'player',
        _tournament('teams'),
    ),
    (
        'teams-list',
        '/lan-tournaments/<tournament_id>/teams',
        'player',
        _tournament('teams', '/teams'),
    ),
    (
        'team-create',
        '/lan-tournaments/<tournament_id>/teams/create',
        'teamless',
        _tournament('teams', '/teams/create'),
    ),
    (
        'team-update',
        '/lan-tournaments/<tournament_id>/teams/<team_id>/update',
        'player',
        lambda lan: f'{BASE}/{lan.teams.id}/teams/{lan.team.id}/update',
    ),
    (
        'team-view',
        '/lan-tournaments/teams/<team_id>',
        'anonymous',
        lambda lan: f'{BASE}/teams/{lan.team.id}',
    ),
    (
        'team-search',
        '/lan-tournaments/<tournament_id>/team-search',
        'player',
        _tournament('teams', '/team-search'),
    ),
    *[
        (
            f'{state}-{page or "view"}-{who}',
            '/lan-tournaments/<tournament_id>' + (f'/{page}' if page else ''),
            who,
            _tournament(state, f'/{page}' if page else ''),
        )
        for state in ELIMINATION
        for page in ('', 'matches', 'bracket', 'teams')
        for who in ('anonymous', 'orga')
        # solo tournaments have no team list
        if page != 'teams'
    ],
    *[
        (
            f'match-{attr.replace("_", "-")}-{who}',
            '/lan-tournaments/matches/<match_id>',
            who,
            _match(attr),
        )
        for attr in (
            'played',
            'waiting',
            'ffa_done',
            'ffa_open',
            'groups_match',
            'playoff_match',
        )
        for who in ('anonymous', 'player', 'orga')
    ],
    *[
        (
            f'{state}-{page}',
            f'/lan-tournaments/orga/tournaments/<tournament_id>/{page}',
            'orga',
            _orga(state, page),
        )
        for state, page in (
            ('single', 'seeding'),
            ('double', 'seeding'),
            ('ffa', 'seeding'),
            ('closed', 'seeding'),
            ('groups_one', 'seeding'),
            ('groups_two', 'seeding'),
            ('groups_one', 'qualification'),
            ('groups_two', 'qualification'),
        )
    ],
    # fmt: on
]


@pytest.fixture(scope='module', autouse=True)
def projector_screen(lan, gv_party):
    lan.screen = tournament_projector_service.create_screen(
        gv_party.id, 'Stage GV', initiator_id=lan.orga.id
    ).unwrap()

    yield

    tournament_projector_service.delete_screen(
        gv_party.id, lan.screen.id, initiator_id=lan.orga.id
    ).unwrap()


@pytest.mark.parametrize(
    ('rule', 'who', 'path'),
    [pytest.param(*page[1:], id=page[0]) for page in TOURNAMENT_PAGES],
)
def test_tournament_pages(gv_app, lan, rule, who, path):
    url = path(lan)
    assert_rule(gv_app, url, rule)

    assert_page(lan.clients[who].get(url), url)


def test_playoff_seeding_target(lan):
    url = _orga('groups_two', 'seeding')(lan) + '?target=playoff'

    assert_page(lan.clients['orga'].get(url), url)


def test_orga_dashboard_shows_pinned_conflicting_and_open_matches(lan):
    url = f'{BASE}/orga-dashboard'

    html = assert_page(lan.clients['orga'].get(url), url)

    assert f'/matches/{lan.waiting.id}' in html
    assert 'class="ltd-sig s-pin"' in html
    assert 'class="ltd-conf' in html
    assert '<gv-x>' not in html


@pytest.mark.parametrize(
    ('attr', 'field'), [('waiting', 'score_'), ('ffa_open', 'placement_')]
)
def test_orga_match_page_offers_the_result_form(lan, attr, field):
    url = _match(attr)(lan)

    orga_html = assert_page(lan.clients['orga'].get(url), url)
    anonymous_html = assert_page(lan.clients['anonymous'].get(url), url)

    assert f'name="{field}' in orga_html
    assert f'name="{field}' not in anonymous_html


@pytest.mark.parametrize(
    'path',
    [_orga('closed', 'seeding'), _orga('groups_two', 'qualification')],
    ids=['seeding', 'qualification'],
)
def test_orga_boards_load_their_dialog_script(lan, path):
    """The confirm dialogs are built by this script, not by the server."""
    url = path(lan)

    html = assert_page(lan.clients['orga'].get(url), url)

    assert 'behavior/lan_tournament_seeding.js' in html
