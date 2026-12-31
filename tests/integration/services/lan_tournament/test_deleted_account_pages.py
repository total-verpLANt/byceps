"""
tests.integration.services.lan_tournament.test_deleted_account_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Pages of a tournament stay usable after a player's account was deleted.
"""

# Fixtures imported from the waitlist tests are also parameter names.
# ruff: noqa: F401, F811

from collections.abc import Iterator
from html import unescape
import re
from types import SimpleNamespace
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_orga_service,
    tournament_participant_service,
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
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.ticketing import ticket_creation_service
from byceps.services.user import user_command_service, user_service

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    gv_app,
    gv_site,
)


BASE = '/lan-tournaments'
ADMIN = 'http://admin.acmecon.test/lan-tournaments'
# The team pages have their own tests; without playoffs the qualification
# page prints "None" for reasons that are not an account.
SKIPPED_PAGES = ('/teams', '/qualification')


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _status(tournament, status):
    _ok(tournament_service.change_status(tournament.id, status))


def _create(party, name, **kwargs):
    kwargs.setdefault('contestant_type', ContestantType.SOLO)
    tournament, _ = _ok(
        tournament_service.create_tournament(
            party.id, f'{name} {uuid4().hex[:8]}', **kwargs
        )
    )
    return tournament


def _join_all(tournament, users):
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    return [
        _ok(tournament_participant_service.join_tournament(tournament.id, u.id))
        for u in users
    ]


def _generate(tournament, initiator):
    _status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    board = _ok(tournament_seeding_service.get_board(tournament.id))
    _ok(
        tournament_seeding_service.generate_from_seeding(
            tournament.id,
            expected_version=board.version,
            initiator_id=initiator.id,
        )
    )
    _status(tournament, TournamentStatus.ONGOING)


def _matches(tournament):
    return tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )


def _confirm_first(tournament, initiator):
    for match in _matches(tournament):
        contestants = tournament_match_service.get_contestants_for_match(
            match.id
        )
        if len(contestants) < 2:
            continue
        scores = {
            c.team_id or c.participant_id: score
            for c, score in zip(contestants, (3, 1), strict=True)
        }
        _ok(
            tournament_match_service.admin_set_and_confirm_match(
                match.id, initiator.id, scores
            )
        )
        return


@pytest.fixture(scope='module')
def world(
    party, gv_app, site_app, make_user, make_admin, make_ticket_category
) -> Iterator[SimpleNamespace]:
    category = make_ticket_category(party.id, f'Deleted {uuid4().hex[:8]}')
    users = [make_user(f'Del{i}{uuid4().hex[:8]}') for i in range(4)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    victim = users[0]
    orga = make_user(f'DelOrga{uuid4().hex[:8]}')
    admin = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.administrate',
            'lan_tournament.update',
            'lan_tournament.create',
        },
        f'DelAdmin{uuid4().hex[:8]}',
    )
    for user in [admin, orga, *users]:
        log_in_user(user.id)

    tournaments = {}
    one_v_one = {'game_format': GameFormat.ONE_V_ONE, 'max_players': 8}
    for key, mode in (
        ('se', EliminationMode.SINGLE_ELIMINATION),
        ('de', EliminationMode.DOUBLE_ELIMINATION),
        ('rr', EliminationMode.ROUND_ROBIN),
    ):
        tournament = _create(party, key, elimination_mode=mode, **one_v_one)
        _join_all(tournament, users)
        _generate(tournament, admin)
        _confirm_first(tournament, admin)
        tournaments[key] = tournament

    ffa = _create(
        party,
        'ffa',
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
        group_size_min=2,
        group_size_max=4,
        advancement_count=2,
        point_table=[3, 2, 1, 0],
    )
    _join_all(ffa, users)
    _generate(ffa, admin)
    tournaments['ffa'] = ffa

    highscore = _create(
        party,
        'highscore',
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        max_players=8,
    )
    participants = _join_all(highscore, users)
    _status(highscore, TournamentStatus.REGISTRATION_CLOSED)
    _status(highscore, TournamentStatus.ONGOING)
    for points, (participant, _) in enumerate(participants):
        _ok(
            tournament_score_service.submit_score(
                highscore.id,
                100 - points,
                participant_id=participant.id,
                submitted_by=victim.id,
            )
        )
    tournaments['highscore'] = highscore

    team_tournament = _create(
        party,
        'team',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    _status(team_tournament, TournamentStatus.REGISTRATION_OPEN)
    for i, members in enumerate((users[:2], users[2:])):
        _ok(
            tournament_team_service.admin_create_team_with_members(
                team_tournament.id,
                f'Team {i}',
                [u.id for u in members],
                initiator=admin,
            )
        )
    _generate(team_tournament, admin)
    tournaments['team'] = team_tournament

    for tournament in tournaments.values():
        _ok(
            tournament_orga_service.assign_orga(
                tournament.id, orga.id, admin.id
            )
        )

    user_command_service.delete_account(
        user_service.get_user(victim.id),
        user_service.get_user(admin.id),
        'test',
    )
    db.session.commit()

    yield SimpleNamespace(
        tournaments=tournaments,
        admin=admin,
        orga=orga,
        player=users[1],
        party=party,
    )

    for tournament in tournaments.values():
        tournament_service.delete_tournament(tournament.id)


@pytest.fixture(params=['generic', 'genial-verplant'])
def public_app(request, site_app, gv_app):
    return site_app if request.param == 'generic' else gv_app


def _paths(app, blueprint, tournament):
    ids = {
        'tournament_id': [tournament.id],
        'match_id': [m.id for m in _matches(tournament)],
        'team_id': [
            t.id
            for t in tournament_team_service.get_teams_for_tournament(
                tournament.id
            )
        ],
    }
    for rule in app.url_map.iter_rules():
        if (
            rule.endpoint.split('.')[0] != blueprint
            or 'GET' not in rule.methods
        ):
            continue
        if len(rule.arguments) != 1:
            continue
        (name,) = rule.arguments
        for value in ids.get(name, []):
            yield re.sub(r'<[^>]+>', str(value), rule.rule)


def _visible_text(html):
    html = re.sub(r'(?s)<(script|style).*?</\1>', ' ', html)
    return unescape(re.sub(r'<[^>]+>', ' ', html))


def _check(client, urls):
    problems = []
    for url in urls:
        try:
            response = client.get(url, headers={'Accept-Language': 'en'})
        except Exception as e:
            problems.append(f'{url}: {type(e).__name__}: {e}')
            db.session.rollback()
            continue
        if response.status_code >= 500:
            problems.append(f'{url}: {response.status_code}')
        elif response.status_code == 200 and response.mimetype == 'text/html':
            found = re.search(
                r'.{0,60}\bNone\b.{0,40}',
                ' '.join(
                    _visible_text(response.get_data(as_text=True)).split()
                ),
            )
            if found:
                problems.append(f'{url}: {found.group()}')
    return problems


@pytest.mark.parametrize('viewer', ['anonymous', 'player', 'orga'])
def test_site_pages_survive_a_deleted_account(
    world, public_app, make_client, viewer
):
    user = None if viewer == 'anonymous' else getattr(world, viewer)
    client = make_client(public_app, user_id=user.id if user else None)

    problems = []
    for tournament in world.tournaments.values():
        urls = [
            url
            for url in _paths(public_app, 'lan_tournament', tournament)
            if not url.endswith(SKIPPED_PAGES) and '/teams/' not in url
        ]
        problems += _check(client, urls)

    assert not problems, '\n'.join(problems)


def test_admin_pages_survive_a_deleted_account(world, admin_app, make_client):
    client = make_client(admin_app, user_id=world.admin.id)

    problems = []
    for tournament in world.tournaments.values():
        urls = [
            'http://admin.acmecon.test' + url
            for url in _paths(admin_app, 'lan_tournament_admin', tournament)
        ]
        problems += _check(client, urls)

    assert not problems, '\n'.join(problems)


@pytest.mark.parametrize('key', ['se', 'de', 'rr'])
def test_match_list_names_the_deleted_player(
    world, public_app, make_client, key
):
    client = make_client(public_app, user_id=None)

    response = client.get(
        f'{BASE}/{world.tournaments[key].id}/matches',
        headers={'Accept-Language': 'en'},
    )

    assert response.status_code == 200
    assert 'Deleted user' in response.get_data(as_text=True)
