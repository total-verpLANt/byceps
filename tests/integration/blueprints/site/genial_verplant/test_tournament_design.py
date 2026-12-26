"""
tests.integration.blueprints.site.genial_verplant.test_tournament_design
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest
from sqlalchemy import Engine, event

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_participant_service,
    tournament_personal_service,
    tournament_service,
)
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)

from .conftest import _create, _status, BASE

from tests.helpers import log_in_user


def _get(lan, who, path):
    response = lan.clients[who].get(f'{BASE}{path}')
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _banner(html):
    match = re.search(r'<aside class="gv-own".*?</aside>', html, re.DOTALL)
    return match[0] if match else None


@pytest.mark.parametrize(
    ('attr', 'page', 'fill'),
    [
        ('double', 'bracket', '50%'),
        ('groups_one', 'bracket', '100%'),
        ('teams', 'teams', '25%'),
        ('highscore', 'highscore', None),
    ],
)
def test_list_card_shows_progress_and_main_action(lan, attr, page, fill):
    tournament = getattr(lan, attr)
    cards = re.findall(
        r'<article class="tournament-card.*?</article>',
        _get(lan, 'anonymous', '/'),
        re.DOTALL,
    )
    card = next(c for c in cards if f'{BASE}/{tournament.id}"' in c)

    main = re.search(r'<a class="gv-event-main" href="([^"]+)"', card)[1]
    widths = re.findall(r'<i style="width: (\d+%)">', card)

    assert main == f'{BASE}/{tournament.id}/{page}'
    assert widths == ([fill] if fill else [])


def test_own_match_banner_only_for_players(lan):
    banner = _banner(_get(lan, 'player', '/'))

    assert f'href="{BASE}/matches/' in banner
    assert 'GvMatrix0' in banner
    assert '<gv-x>' not in banner
    # The orga plays in no tournament.
    assert _banner(_get(lan, 'orga', '/')) is None
    assert _banner(_get(lan, 'anonymous', '/')) is None


def test_own_match_banner_on_overview_is_limited_to_tournament(lan):
    banner = _banner(_get(lan, 'player', f'/{lan.double.id}'))

    assert 'Matrix Double' in banner
    assert f'{BASE}/{lan.double.id}/bracket#verfolgen' in banner
    assert _banner(_get(lan, 'player', f'/{lan.closed.id}')) is None


def test_bracket_marks_own_entrant(lan):
    path = f'/{lan.double.id}/bracket'
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            lan.double.id
        )
    )
    player_html = _get(lan, 'player', path)

    marked = re.search(r"data-own-entrant='([^']+)'", player_html)[1]
    own = next(p for p in participants if str(p.id) == marked)

    assert own.user_id == lan.captain.id
    assert 'data-own-entrant' not in _get(lan, 'anonymous', path)


@pytest.mark.parametrize(
    ('attr', 'state', 'score'),
    [('waiting', 'Offen', '– : –'), ('played', 'Bestätigt', '3 : 1')],
)
def test_match_page_shows_duel_for_open_and_confirmed(lan, attr, state, score):
    html = _get(lan, 'anonymous', f'/matches/{getattr(lan, attr).id}')

    shown_state = re.search(
        r'class="gv-duel-state">\s*(.*?)\s*</p>', html, re.DOTALL
    )[1]
    shown_score = re.search(
        r'class="gv-duel-score">\s*(.*?)\s*</p>', html, re.DOTALL
    )[1]

    assert shown_state == state
    assert shown_score == score
    assert html.count('class="gv-badge"') == 2


def test_confirmed_match_labels_own_side_for_its_player(
    lan, gv_app, make_client
):
    participants = {
        p.id: p
        for p in tournament_participant_service.get_participants_for_tournament(
            lan.single.id
        )
    }
    contestant = tournament_match_service.get_contestants_for_match(
        lan.played.id
    )[0]
    user_id = participants[contestant.participant_id].user_id
    client = make_client(gv_app, user_id=user_id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    path = f'/matches/{lan.played.id}'

    response = client.get(f'{BASE}{path}')

    assert response.status_code == 200
    label = 'class="gv-duel-own">Du<'
    assert response.get_data(as_text=True).count(label) == 1
    # The orga plays in no tournament.
    assert 'gv-duel-own' not in _get(lan, 'orga', path)
    assert 'gv-duel-own' not in _get(lan, 'anonymous', path)


@pytest.mark.parametrize('limited', [False, True])
def test_own_match_loads_no_contact_data(lan, gv_app, limited):
    party_id = lan.double.party_id
    tournament_id = str(lan.double.id) if limited else None
    seen = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, str(parameters)))

    def run(load, *args):
        seen.clear()
        event.listen(Engine, 'before_cursor_execute', record)
        try:
            return load(party_id, lan.captain.id, *args), list(seen)
        finally:
            event.remove(Engine, 'before_cursor_execute', record)

    def match_queries(statements):
        return [
            parameters
            for statement, parameters in statements
            if 'WHERE lan_tournament_matches.tournament_id IN' in statement
        ]

    def loads_contact_data(statements):
        sql = ' '.join(statement for statement, _ in statements)
        return ('lan_tournament_orgas' in sql, 'seats' in sql)

    with gv_app.app_context():
        _, full = run(tournament_personal_service.get_personal_overview)
        found, own = run(
            tournament_personal_service.get_own_match,
            lan.captain.screen_name,
            tournament_id,
        )

    assert loads_contact_data(full) == (True, True)
    assert loads_contact_data(own) == (False, False)
    # Only a running tournament can have an own open match.
    assert str(lan.closed.id) in match_queries(full)[0]
    [parameters] = match_queries(own)
    assert str(lan.closed.id) not in parameters
    assert str(lan.double.id) in parameters
    assert (str(lan.single.id) in parameters) is not limited
    assert found.opponent_name.startswith('GvMatrix')
    if limited:
        assert found.tournament.id == lan.double.id


def test_team_cards_escape_names(lan):
    html = _get(lan, 'anonymous', f'/{lan.teams.id}/teams')

    assert 'class="gv-team-card"' in html
    assert 'Team &lt;gv-x&gt;' in html
    assert '<gv-x>' not in html


def _participation_forms(html):
    return re.findall(
        r'<form class="gv-panel-actions" action="([^"]+)" method="post">', html
    )


@pytest.fixture
def ticket_holder(lan, gv_app, make_user, make_client, make_ticket_category):
    """A logged-in user with a ticket who has not signed up."""
    user = make_user()
    category = make_ticket_category(
        lan.teams.party_id, f'Entry GV Holder {user.screen_name}'
    )
    ticket = ticket_creation_service.create_ticket(category, user, user=user)
    log_in_user(user.id)
    client = make_client(gv_app, user_id=user.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    yield client
    ticket_revocation_service.revoke_ticket(ticket.id, user)


def test_participation_form_keeps_leave_action(lan):
    html = _get(lan, 'player', f'/{lan.teams.id}')

    assert _participation_forms(html) == [f'{BASE}/{lan.teams.id}/leave']


@pytest.fixture
def open_solo(lan, gv_party):
    tournament = _create(gv_party, 'Design Open Solo', max_players=8)
    _status(tournament, TournamentStatus.REGISTRATION_OPEN)
    yield tournament
    tournament_service.delete_tournament(tournament.id)


def test_participation_form_keeps_join_action(open_solo, ticket_holder):
    response = ticket_holder.get(f'{BASE}/{open_solo.id}')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _participation_forms(html) == [f'{BASE}/{open_solo.id}/join']
    assert 'Ticket erforderlich' not in html


def test_team_tournament_offers_a_team_instead_of_a_join_form(
    lan, ticket_holder
):
    response = ticket_holder.get(f'{BASE}/{lan.teams.id}')

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _participation_forms(html) == []
    assert f'{BASE}/{lan.teams.id}/join' not in html
    assert f'href="{BASE}/{lan.teams.id}/teams/create"' in html
    assert 'Ticket erforderlich' not in html


def test_without_ticket_hint_replaces_join_form(lan):
    # The orga owns no ticket.
    html = _get(lan, 'orga', f'/{lan.teams.id}')

    assert 'Ticket erforderlich' in html
    assert _participation_forms(html) == []
    assert f'{BASE}/{lan.teams.id}/join' not in html
