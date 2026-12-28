"""
tests.integration.services.lan_tournament.test_admin_view_only_controls
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

No admin page offers a link or a form that ends in a 403.
"""

# ruff: noqa: F811 -- the fixtures are imported

import ast
from datetime import datetime, UTC
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from babel import Locale
import pytest
from werkzeug.exceptions import HTTPException

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_score_service,
    tournament_service,
    tournament_substitute_repository,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.party.models import PartyID

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_admin_people_pages import (
    _participant,
    _team,
)


HOST = 'admin.acmecon.test'
EN = {'Accept-Language': 'en'}
BLUEPRINT = 'lan_tournament_admin.'
USER_PROFILE = re.compile(r'/users/[0-9a-f-]{36}')
ADMIN_VIEWS = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/blueprints/admin'
)


def _route_permissions():
    """Map each admin view function to the permission of its decorator."""
    permissions = {}
    for path in ADMIN_VIEWS.glob('*.py'):
        for node in ast.parse(path.read_text()).body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and getattr(decorator.func, 'id', None)
                    == 'permission_required'
                ):
                    permissions[node.name] = decorator.args[0].value
    return permissions


PERMISSIONS = {**_route_permissions(), 'user profile': 'user.view'}


class _Targets(HTMLParser):
    """Collect every link and form action of a page with its method."""

    def __init__(self):
        super().__init__()
        self.targets = set()
        self.method = 'GET'
        self.action = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and attrs.get('href'):
            self.targets.add(('GET', attrs['href']))
        elif tag == 'form':
            self.method = (attrs.get('method') or 'get').upper()
            self.action = attrs.get('action')
            if self.action:
                self.targets.add((self.method, self.action))
        elif attrs.get('formaction'):
            self.targets.add((self.method, attrs['formaction']))
        for name in ('data-pane-url', 'data-fragment-url'):
            if attrs.get(name):
                self.targets.add(('GET', attrs[name]))

    def handle_endtag(self, tag):
        if tag == 'form':
            self.method = 'GET'


def _endpoints(app, html, user):
    """Return the admin views of the module which the page leads to."""
    parser = _Targets()
    parser.feed(html)
    adapter = app.url_map.bind(HOST)
    found = set()
    for method, url in parser.targets:
        path = urlsplit(url).path
        # The core header links the user list and the own profile.
        if USER_PROFILE.fullmatch(path) and str(user.id) not in path:
            found.add('user profile')
        if not path.startswith('/lan-tournaments/'):
            continue
        try:
            endpoint, _ = adapter.match(path, method=method)
        except HTTPException:
            pytest.fail(f'no route for {method} {url}')
        assert endpoint.startswith(BLUEPRINT), endpoint
        found.add(endpoint.removeprefix(BLUEPRINT))
    return found


@pytest.fixture(scope='module')
def party(make_party, brand):
    token = uuid4().hex[:8]
    return make_party(brand, PartyID(f'viewonly-{token}'), f'View Only {token}')


@pytest.fixture(scope='module')
def people(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'ViewOnly{i}x{token}') for i in range(8)]


def _admin_with(make_admin, permissions, name):
    user = make_admin(
        {'admin.access'} | permissions,
        screen_name=f'{name}{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _admin_with(make_admin, {'lan_tournament.view'}, 'ViewOnly')


@pytest.fixture(scope='module')
def superuser(make_admin):
    return _admin_with(make_admin, set(PERMISSIONS.values()), 'ViewAll')


@pytest.fixture
def created(admin_app):
    ids = []
    yield ids
    db.session.rollback()
    for tournament_id in ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


def _tournament(party, created, status, **settings):
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'View only {uuid4().hex[:8]}',
        tournament_status=status,
        **settings,
    ).unwrap()
    created.append(tournament.id)
    return tournament


def _set_status(tournament_id, status):
    tournament_repository.set_tournament_status_flush(
        tournament_id, status
    ).unwrap()
    db.session.commit()


@pytest.fixture
def world(party, people, superuser, created):
    """Make one tournament of each kind with something to act on."""
    solo = _tournament(
        party,
        created,
        TournamentStatus.REGISTRATION_OPEN,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=2,
    )
    _participant(solo, people[0])
    _participant(solo, people[1])
    tournament_waitlist_repository.create_entry_flush(
        solo.id, people[2].id, datetime.now(UTC)
    )
    db.session.commit()

    teams = _tournament(
        party,
        created,
        TournamentStatus.REGISTRATION_OPEN,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players_in_team=2,
    )
    team = _team(teams, f'Alpha {uuid4().hex[:6]}', people[0], people[1])
    _team(teams, f'Beta {uuid4().hex[:6]}', people[2], people[3])
    original = _participant(teams, people[4], team.id)
    substitute = _participant(teams, people[5], team.id)
    original_row = tournament_repository.find_participant_fresh(original.id)
    tournament_repository.soft_delete_participants_by_ids(
        {original_row.id}, datetime.now(UTC).replace(tzinfo=None)
    )
    substitution = tournament_substitute_repository.create_substitution_flush(
        tournament_id=teams.id,
        team_id=team.id,
        outgoing_participant_id=original.id,
        outgoing_user_id=original.user_id,
        outgoing_was_captain=False,
        candidate_user_id=people[5].id,
        candidate_previous_team_id=None,
        source=SubstitutionSource.ADMIN_DIRECT,
        note='Krank',
        requested_by=superuser.id,
        requested_at=datetime.now(UTC),
    )
    tournament_substitute_repository.transition_status_flush(
        substitution.id,
        expected=SubstitutionStatus.REQUESTED,
        new=SubstitutionStatus.ACTIVE,
        substitute_participant_id=substitute.id,
    )
    tournament_ruling_repository.create_disqualification_flush(
        teams.id,
        people[6].id,
        'Regelbruch',
        superuser.id,
        team_name=None,
        match_id=None,
        internal_note=None,
        created_at=None,
    )
    db.session.commit()
    tournament_match_service.generate_single_elimination_bracket(
        teams.id, initiator_id=superuser.id
    ).unwrap()
    _set_status(teams.id, TournamentStatus.ONGOING)
    (match, *_) = tournament_repository.get_matches_for_tournament(teams.id)

    ffa = _tournament(
        party,
        created,
        TournamentStatus.ONGOING,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.FREE_FOR_ALL,
        point_table=[10, 6, 3, 1],
        advancement_count=2,
        group_size_min=2,
        group_size_max=4,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    highscore = _tournament(
        party,
        created,
        TournamentStatus.ONGOING,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    scorer = _participant(highscore, people[0])
    tournament_score_service.submit_score(
        highscore.id, 100, participant_id=scorer.id
    ).unwrap()

    league = _tournament(
        party,
        created,
        TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    _participant(league, people[0])
    _participant(league, people[1])
    db.session.commit()
    tournament_match_service.generate_round_robin_bracket(
        league.id, initiator_id=superuser.id
    ).unwrap()
    _set_status(league.id, TournamentStatus.ONGOING)

    duel = _tournament(
        party,
        created,
        TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    _participant(duel, people[0])
    _participant(duel, people[1])
    db.session.commit()
    tournament_match_service.generate_single_elimination_bracket(
        duel.id, initiator_id=superuser.id
    ).unwrap()
    _set_status(duel.id, TournamentStatus.ONGOING)

    open_teams = _tournament(
        party,
        created,
        TournamentStatus.REGISTRATION_OPEN,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=2,
    )
    _team(open_teams, f'Gamma {uuid4().hex[:6]}', people[7])

    base = '/lan-tournaments'
    pages = [
        f'{base}/for_party/{party.id}/overview',
        f'{base}/for_party/{party.id}',
        f'{base}/for_party/{party.id}/coins',
        f'{base}/for_party/{party.id}/load',
        f'{base}/tournaments/{teams.id}/teams',
        f'{base}/tournaments/{open_teams.id}/teams',
        f'{base}/tournaments/{open_teams.id}/participation',
        f'{base}/teams/{team.id}',
        f'{base}/matches/{match.id}',
        f'{base}/tournaments/{ffa.id}/ffa_standings',
        f'{base}/tournaments/{highscore.id}/highscore',
    ]
    for tournament in (solo, teams, ffa, highscore, league, duel):
        prefix = f'{base}/tournaments/{tournament.id}'
        pages += [
            prefix,
            f'{prefix}/pane',
            f'{prefix}/participation',
            f'{prefix}/participants',
            f'{prefix}/orgas',
            f'{prefix}/matches',
            f'{prefix}/bracket',
        ]
    return pages


def _crawl(app, user, pages):
    """Return the views each page leads to, keyed by page."""
    found = {}
    adapter = app.url_map.bind(HOST)
    with http_client(app, user_id=user.id) as client:
        for path in pages:
            response = client.get(f'http://{HOST}{path}', headers=EN)
            if response.status_code == 404:
                # A page this kind of tournament does not have.
                continue
            assert response.status_code == 200, (path, response.status_code)
            html = response.get_data(as_text=True)
            endpoint, _ = adapter.match(path, method='GET')
            found[(endpoint.removeprefix(BLUEPRINT), path)] = _endpoints(
                app, html, user
            )
    assert len(found) > 25
    return found


def test_view_only_admin_is_offered_no_forbidden_control(
    admin_app, viewer, world
):
    forbidden = {}
    for (page, path), targets in _crawl(admin_app, viewer, world).items():
        for target in targets:
            permission = PERMISSIONS.get(target)
            if permission not in (None, 'lan_tournament.view'):
                forbidden.setdefault((page, target, permission), path)

    assert forbidden == {}


def test_full_admin_still_sees_the_controls(admin_app, superuser, world):
    crawled = _crawl(admin_app, superuser, world)
    offered = {}
    for (page, _), targets in crawled.items():
        offered.setdefault(page, set()).update(targets)

    assert {
        'add_participant_form',
        'remove_participant',
        'remove_participants_without_tickets',
        'admin_prioritize_waitlist_entry',
        'admin_remove_waitlist_entry',
        'lift_disqualification',
        'seeding',
        'qualification',
        'audit_log',
    } <= offered['participants_for_tournament'] | offered['view']
    assert {
        'create_team_form',
        'update_team_form',
        'delete_team',
    } <= offered['teams_for_tournament']
    assert {
        'update_team_form',
        'admin_remove_team_member',
        'admin_add_team_member',
        'admin_return_original',
        'participants_for_tournament',
    } <= offered['view_team']
    assert {'delete', 'update_form'} <= offered['view']
    for page in ('bracket', 'highscore'):
        assert 'user profile' in offered[page]


@pytest.mark.parametrize(
    ('contestant_type', 'limits', 'tile', 'per_team', 'facts'),
    [
        (
            ContestantType.SOLO,
            {'max_players': 16},
            'max. 16',
            None,
            '0 of 16 players',
        ),
        (ContestantType.SOLO, {'min_players': 4}, 'min. 4', None, '0'),
        (
            ContestantType.SOLO,
            {'min_players': 4, 'max_players': 16},
            '4 – 16',
            None,
            '0 of 16 players',
        ),
        (ContestantType.SOLO, {}, '–', None, '0'),
        (
            ContestantType.TEAM,
            {'max_teams': 8, 'min_players_in_team': 2},
            'max. 8',
            'min. 2',
            '0 of 8 teams',
        ),
        (
            ContestantType.TEAM,
            {'min_teams': 2, 'max_players_in_team': 5},
            'min. 2',
            'max. 5',
            '0',
        ),
    ],
)
def test_counts_name_only_the_limits_that_are_set(
    admin_app,
    superuser,
    party,
    created,
    contestant_type,
    limits,
    tile,
    per_team,
    facts,
):
    tournament = _tournament(
        party,
        created,
        TournamentStatus.DRAFT,
        contestant_type=contestant_type,
        **limits,
    )
    with http_client(admin_app, user_id=superuser.id) as client:
        html = client.get(
            f'http://{HOST}/lan-tournaments/tournaments/{tournament.id}',
            headers=EN,
        ).get_data(as_text=True)

    def values(label):
        # The counts of registered teams and players use the same labels.
        parts = html.split(f'<div class="data-label">{label}</div>')[1:]
        texts = [part.split('</div>', 1)[0].split('>', 1)[1] for part in parts]
        return [' '.join(text.split()) for text in texts]

    tile_label = (
        'Players' if contestant_type == ContestantType.SOLO else 'Teams'
    )
    assert tile in values(tile_label)
    if per_team is not None:
        assert values('Players per team') == [per_team]
    # The facts bar stands first; the count tile has the same label.
    facts_label = 'Participants'
    if contestant_type == ContestantType.TEAM:
        facts_label = (
            f'<a href="/lan-tournaments/tournaments/{tournament.id}/teams">'
            'Teams</a>'
        )
    assert values(facts_label)[0] == facts
    shown = values(tile_label) + values(facts_label)
    assert not [text for text in shown if 'None' in text or '– –' in text]
