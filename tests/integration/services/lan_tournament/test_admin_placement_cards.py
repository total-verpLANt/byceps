"""
tests.integration.services.lan_tournament.test_admin_placement_cards
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The placement cards take every text of their script from the page.
"""

from html.parser import HTMLParser
import json
from pathlib import Path

import pytest

from byceps.services.lan_tournament import (
    tournament_match_service,
    tournament_repository,
)

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament import (
    test_ffa_cut_tie_routes as base,
)


german = base.german
german_translations = base.german_translations
make_ffa = base.make_ffa

SCRIPT = (
    Path(__file__).resolve().parents[4]
    / 'byceps/static/behavior/lan_tournament_ffa.js'
)


@pytest.fixture(scope='module')
def players(make_user):
    return [make_user(f'PlacementCardPlayer{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.administrate', 'lan_tournament.view'}
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user('PlacementCardOrga')


class _RankingList(HTMLParser):
    attrs = None

    def handle_starttag(self, tag, attrs):
        if dict(attrs).get('id') == 'ffa-ranking-list':
            self.attrs = dict(attrs)


def _ranking_list(admin_app, admin, tournament):
    match = tournament_repository.get_matches_for_round(tournament.id, 0)[0]
    tournament_match_service.unconfirm_match(match.id, admin.id).unwrap()
    response = base._get(
        admin_app, admin, f'{base.ADMIN_URL}/matches/{match.id}'
    )
    assert response.status_code == 200
    parser = _RankingList()
    parser.feed(response.get_data(as_text=True))
    return parser.attrs


def test_cards_carry_the_german_texts(admin_app, admin, make_ffa, german):
    attrs = _ranking_list(admin_app, admin, make_ffa(point_table=[10, 6]))

    assert json.loads(attrs['data-ordinals']) == ['.', '.', '.', '.']
    assert attrs['data-label-points'] == 'Pkt.'
    assert attrs['data-label-up'] == 'Nach oben verschieben'
    assert attrs['data-label-down'] == 'Nach unten verschieben'
    assert attrs['data-label-mismatch'] == (
        'Die Punktetabelle hat 2 Plätze, die Partie aber 4 Teilnehmer. '
        'Nach Platz 2 gibt es 0 Punkte.'
    )


def test_a_long_enough_point_table_gives_no_warning(admin_app, admin, make_ffa):
    attrs = _ranking_list(
        admin_app, admin, make_ffa(point_table=[10, 6, 3, 2, 1, 0])
    )

    assert 'data-label-mismatch' not in attrs


def test_script_reads_every_text_it_is_given():
    script = SCRIPT.read_text()

    for name in (
        'data-ordinals',
        'data-label-points',
        'data-label-up',
        'data-label-down',
        'data-label-mismatch',
    ):
        assert f"container.getAttribute('{name}')" in script
