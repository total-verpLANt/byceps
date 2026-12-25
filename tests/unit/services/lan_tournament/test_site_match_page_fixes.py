"""
tests.unit.services.lan_tournament.test_site_match_page_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl

from flask import Flask, session
from flask_babel import Babel
from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest

from byceps.services.lan_tournament.blueprints.site import views
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    find_outdated_confirmation_ids,
)
from byceps.services.lan_tournament.models.tournament_details import CheckinMode

from tests.helpers import generate_uuid


REPO_ROOT = Path(__file__).resolve().parents[4]
_V = 'byceps.services.lan_tournament.blueprints.site.views'
NOW = datetime(2026, 12, 25, 12)


@pytest.fixture(scope='module')
def app():
    app = Flask(__name__)
    app.config.update(SECRET_KEY='unit-test-only', LOCALE='en')
    Babel(app)
    return app


@pytest.mark.parametrize('raw', [None, ''])
def test_no_return_value_is_carried_without_one(app, raw):
    query = {} if raw is None else {'return': raw}
    with app.test_request_context('/', query_string=query):
        assert views._return_args() == {}


@pytest.mark.parametrize(
    'raw', ['https://evil.example/', '//evil.example', 'next=/x', 'view=<b>']
)
def test_a_hostile_return_value_is_never_echoed(app, raw):
    with app.test_request_context('/', query_string={'return': raw}):
        value = views._return_args()['return']

    assert 'evil' not in value
    assert '<' not in value
    assert dict(parse_qsl(value))['view'] == 'due'


def test_a_valid_return_value_is_rebuilt_and_redirected_with(app):
    with (
        app.test_request_context('/', query_string={'return': 'page=2'}),
        patch(f'{_V}.redirect_to') as redirect_to,
    ):
        views._redirect_to_match('m1')

    assert redirect_to.call_args.kwargs['match_id'] == 'm1'
    assert (
        dict(parse_qsl(redirect_to.call_args.kwargs['return']))['page'] == '2'
    )


def test_orga_input_is_kept_once_and_only_for_its_match(app):
    form = {'score_a': '1', 'comment': 'x' * 2000, 'csrf_token': 'secret'}
    with app.test_request_context('/', method='POST', data=form):
        views._keep_orga_input('m1')
        kept = dict(session)

        fields = views._take_orga_input('m1')
        assert fields == {'score_a': '1', 'comment': 'x' * 1000}
        assert views._take_orga_input('m1') == {}

        session.update(kept)
        assert views._take_orga_input('m2') == {}


def _confirmation(minutes):
    return SimpleNamespace(
        id=generate_uuid(), created_at=NOW + timedelta(minutes=minutes)
    )


def test_outdated_confirmations():
    old, new = _confirmation(0), _confirmation(10)
    later = [(NOW + timedelta(minutes=20)).replace(tzinfo=UTC)]
    between = [NOW + timedelta(minutes=5)]

    def outdated(confirmed, retracted_at):
        return find_outdated_confirmation_ids(
            [old, new], match_confirmed=confirmed, retracted_at=retracted_at
        )

    assert outdated(True, []) == {old.id}
    assert outdated(True, between) == {old.id}
    assert outdated(True, later) == {old.id, new.id}
    assert outdated(False, []) == {old.id, new.id}


def _participant(team_id, *, substitute=False, checked=False):
    return SimpleNamespace(
        id=generate_uuid(),
        user_id=generate_uuid(),
        team_id=team_id,
        substitute_player=substitute,
        checked_in_at=NOW if checked else None,
    )


def test_lineup_rosters_separate_substitutes_and_mark_the_captain():
    team_id = generate_uuid()
    first = _participant(team_id)
    second = _participant(team_id)
    reserve = _participant(team_id, substitute=True)
    team = SimpleNamespace(id=team_id, captain_user_id=first.user_id)
    users = {
        p.user_id: SimpleNamespace(screen_name=name)
        for p, name in [(first, 'One'), (second, 'Two'), (reserve, 'Three')]
    }
    contestant = SimpleNamespace(id='c1', team_id=team_id)

    with patch(
        f'{_V}.user_service.get_users_indexed_by_id', return_value=users
    ):
        rosters = views._lineup_rosters(
            SimpleNamespace(max_players_in_team=2),
            [contestant],
            {team_id: team},
            [first, second, reserve],
            {second.user_id: 'A-2'},
        )

    assert rosters['c1'] == {
        'active': [('One', None, True), ('Two', 'A-2', False)],
        'substitutes': [('Three', None, False)],
        'size': 2,
    }


@pytest.mark.parametrize(
    ('checkin_mode', 'complete'),
    [(CheckinMode.EVERYONE, False), (CheckinMode.CAPTAIN, True)],
)
def test_checkin_rows_tell_if_the_line_up_is_complete(checkin_mode, complete):
    team = SimpleNamespace(id=generate_uuid(), name='North')
    members = [
        _participant(team.id, checked=True),
        _participant(team.id, checked=False),
    ]
    tournament = SimpleNamespace(
        tournament_status=views._CHECKIN_PANEL_STATUSES[0],
        min_players_in_team=2,
        details=SimpleNamespace(checkin_mode=checkin_mode),
    )
    service = f'{_V}.tournament_schedule_domain_service'

    with (
        patch(f'{service}.has_checkin', return_value=True),
        patch(f'{service}.is_team_checked_in', return_value=True),
    ):
        (row,) = views._get_orga_checkin_panel(tournament, [team], members, {})

    assert row.complete is complete


def test_match_line_ups_show_active_and_substitutes():
    env = Environment(
        loader=FileSystemLoader(
            REPO_ROOT / 'sites/genial-verplant/template_overrides'
        ),
        undefined=StrictUndefined,
        autoescape=True,
    )
    env.globals['_'] = lambda msg, **kw: msg % kw if kw else msg
    team = SimpleNamespace(name='North')
    contestant = SimpleNamespace(id='c1', team_id='t1', participant_id=None)

    html = env.get_template('site/lan_tournament/_match_extras.html').render(
        is_ffa=False,
        contestants=[contestant],
        teams_by_id={'t1': team},
        participants_by_id={},
        lineups={'c1': [('One', None), ('Three', None)]},
        lineup_rosters={
            'c1': {
                'active': [('One', 'A-1', True)],
                'substitutes': [('Three', None, False)],
                'size': 2,
            }
        },
    )

    assert 'Active 1/2' in html
    assert 'Substitutes 1' in html
    assert 'One · Captain' in html
    assert html.index('Substitutes 1') < html.index('Three')
