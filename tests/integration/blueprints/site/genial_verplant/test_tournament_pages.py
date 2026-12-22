"""
tests.integration.blueprints.site.genial_verplant.test_tournament_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_qualification_service,
    tournament_request_service,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)

from tests.helpers import log_in_user

from .test_pages import assert_page, assert_rule


SEC_FETCH_SITE = {'Sec-Fetch-Site': 'same-origin'}
BASE = '/lan-tournaments'


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _status(tournament, status):
    _ok(tournament_service.change_status(tournament.id, status))


def _matches(tournament):
    return tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )


def _contestants(match):
    return tournament_match_service.get_contestants_for_match(match.id)


def _playable(tournament):
    """Return the matches that already have two contestants."""
    return [m for m in _matches(tournament) if len(_contestants(m)) >= 2]


def _confirm(match, initiator, scores=(3, 1)):
    contestants = _contestants(match)
    _ok(
        tournament_match_service.admin_set_and_confirm_match(
            match.id,
            initiator.id,
            {
                c.participant_id: score
                for c, score in zip(contestants, scores, strict=True)
            },
        )
    )


def _create(party, name, **kwargs):
    kwargs.setdefault('contestant_type', ContestantType.SOLO)
    tournament, _ = _ok(
        tournament_service.create_tournament(party.id, name, **kwargs)
    )
    return tournament


def _fill(tournament, users):
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    for user in users:
        _ok(
            tournament_participant_service.join_tournament(
                tournament.id, user.id
            )
        )
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)


def _generate(tournament, initiator):
    """Generate from the seeding board, which keeps its draft viewable."""
    board = _ok(tournament_seeding_service.get_board(tournament.id))
    _ok(
        tournament_seeding_service.generate_from_seeding(
            tournament.id,
            expected_version=board.version,
            initiator_id=initiator.id,
        )
    )


def _elimination(party, name, users, mode):
    tournament = _create(
        party,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=mode,
        max_players=8,
    )
    _fill(tournament, users)
    _generate(tournament, users[0])
    _status(tournament, TournamentStatus.ONGOING)
    return tournament


def _groups(party, name, users):
    tournament = _create(
        party,
        name,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        max_players=8,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    _fill(tournament, users)
    _generate(tournament, users[0])
    _status(tournament, TournamentStatus.ONGOING)
    return tournament


def _release_playoffs(tournament, initiator):
    """Play the groups (the lower ID wins), then release phase 2."""
    for match in _matches(tournament):
        first, second = (str(c.participant_id) for c in _contestants(match))
        margin = match.group_order + 1
        _confirm(
            match,
            initiator,
            (margin, 0) if first < second else (0, margin),
        )
    db.session.rollback()
    state = _ok(
        tournament_qualification_service.get_qualification(tournament.id)
    )
    for block in state.blockers:
        _ok(
            tournament_qualification_service.save_decision(
                tournament.id,
                block.scope,
                list(block.contestant_ids),
                reason='Coin toss.',
                initiator_id=initiator.id,
            )
        )
    board = _ok(tournament_seeding_service.ensure_playoff_draft(tournament.id))
    _ok(
        tournament_qualification_service.release_playoffs(
            tournament.id,
            expected_version=board.version,
            initiator_id=initiator.id,
        )
    )


@pytest.fixture(scope='module')
def lan(
    gv_app,
    gv_party,
    make_user,
    make_ticket_category,
    make_client,
):
    category = make_ticket_category(gv_party.id, 'Entry GV Matrix')
    players = [make_user(f'GvMatrix{i}') for i in range(8)]
    orga = make_user('GvMatrixOrga')
    tickets = [
        ticket_creation_service.create_ticket(category, user, user=user)
        for user in players
    ]
    for user in [orga, *players]:
        log_in_user(user.id)
    captain = players[0]

    tournaments = []

    def keep(tournament):
        tournaments.append(tournament)
        return tournament

    single = keep(
        _elimination(
            gv_party,
            'Matrix Single <gv-x>',
            players[:4],
            EliminationMode.SINGLE_ELIMINATION,
        )
    )
    double = keep(
        _elimination(
            gv_party,
            'Matrix Double',
            players[:4],
            EliminationMode.DOUBLE_ELIMINATION,
        )
    )
    played, waiting = _playable(single)
    _confirm(played, captain)

    ffa = keep(
        _create(
            gv_party,
            'Matrix FFA',
            game_format=GameFormat.FREE_FOR_ALL,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            max_players=8,
            group_size_min=2,
            group_size_max=4,
            advancement_count=2,
            point_table=[10, 6, 3, 1],
        )
    )
    _fill(ffa, players)
    _generate(ffa, captain)
    _status(ffa, TournamentStatus.ONGOING)
    ffa_done, ffa_open = _matches(ffa)[:2]
    _ok(
        tournament_match_service.set_ffa_placements(
            ffa_done.id,
            {
                str(c.participant_id): place
                for place, c in enumerate(_contestants(ffa_done), start=1)
            },
        )
    )
    _ok(tournament_match_service.confirm_ffa_match(ffa_done.id, captain.id))

    groups_one = keep(_groups(gv_party, 'Matrix Groups Phase 1', players))
    groups_two = keep(_groups(gv_party, 'Matrix Groups Phase 2', players))
    _release_playoffs(groups_two, captain)

    closed = keep(
        _create(
            gv_party,
            'Matrix Closed',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            max_players=8,
        )
    )
    _fill(closed, players[:4])

    teams = keep(
        _create(
            gv_party,
            'Matrix Teams',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            contestant_type=ContestantType.TEAM,
            max_teams=4,
            min_players_in_team=1,
            max_players_in_team=3,
        )
    )
    _status(teams, TournamentStatus.REGISTRATION_OPEN)
    _ok(tournament_participant_service.join_tournament(teams.id, captain.id))
    team, _ = _ok(
        tournament_team_service.create_team(teams.id, 'Team <gv-x>', captain.id)
    )

    highscore = keep(
        _create(
            gv_party,
            'Matrix Highscore',
            game_format=GameFormat.HIGHSCORE,
            elimination_mode=EliminationMode.NONE,
            score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        )
    )
    _fill(highscore, players[:2])
    _status(highscore, TournamentStatus.ONGOING)
    participant = next(
        p
        for p in tournament_participant_service.get_participants_for_tournament(
            highscore.id
        )
        if p.user_id == captain.id
    )
    _ok(
        tournament_score_service.submit_score(
            highscore.id, 4711, participant_id=participant.id
        )
    )

    for tournament in tournaments:
        _ok(
            tournament_orga_service.assign_orga(tournament.id, orga.id, orga.id)
        )

    now = datetime.now(UTC)
    request, _ = _ok(
        tournament_request_service.submit_request(
            gv_party.id,
            captain.id,
            party_capacity=None,
            name='Matrix Request <gv-x>',
            game='Some Game',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            team_size=1,
            participant_limit=8,
            preferred_start_time=now + timedelta(days=1),
            preferred_end_time=now + timedelta(days=1, hours=4),
            description='A friendly cup.',
        )
    )

    orga_client = make_client(gv_app, user_id=orga.id)
    orga_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    response = orga_client.get(f'{BASE}/orga-dashboard')
    assert response.status_code == 200
    with orga_client.session_transaction() as session:
        token = next(
            value['token']
            for value in session.values()
            if isinstance(value, dict) and 'token' in value
        )
    response = orga_client.post(
        f'{BASE}/orga-dashboard/matches/{waiting.id}/pin',
        data={'csrf_token': token, 'revision': '0', 'pinned': 'true'},
        headers=SEC_FETCH_SITE | {'Accept': 'application/json'},
    )
    assert response.status_code == 200, response.get_data(as_text=True)

    player_client = make_client(gv_app, user_id=captain.id)
    player_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    anonymous_client = make_client(gv_app)
    anonymous_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'

    yield SimpleNamespace(
        clients={
            'anonymous': anonymous_client,
            'player': player_client,
            'orga': orga_client,
        },
        single=single,
        double=double,
        ffa=ffa,
        groups_one=groups_one,
        groups_two=groups_two,
        closed=closed,
        teams=teams,
        highscore=highscore,
        team=team,
        request=request,
        played=played,
        waiting=waiting,
        ffa_done=ffa_done,
        ffa_open=ffa_open,
        groups_match=_matches(groups_one)[0],
        playoff_match=next(m for m in _playable(groups_two) if m.phase == 2),
    )

    db.session.rollback()
    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)
    for ticket in tickets:
        ticket_revocation_service.revoke_ticket(ticket.id, orga)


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
        'player',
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
