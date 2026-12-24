"""
tests.integration.blueprints.site.genial_verplant.test_tournament_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_service,
)

from .conftest import BASE
from .test_pages import assert_page


def _page(lan, path):
    url = f'{BASE}{path}'
    return assert_page(lan.clients['player'].get(url), url)


@pytest.mark.parametrize(
    ('tournament', 'page'),
    [
        ('highscore', '/highscore'),
        ('groups_one', '/bracket?phase=1'),
        ('ffa', '/bracket'),
    ],
)
def test_status_stamp_shows_once(lan, tournament, page):
    html = _page(lan, f'/{getattr(lan, tournament).id}{page}')

    assert len(re.findall(r'class="gv-state gv-state--', html)) == 1


def test_missing_seat_shows_no_dash(lan):
    html = _page(lan, f'/{lan.ffa.id}')

    assert f'Angemeldet als {lan.captain.screen_name}</p>' in html


def test_ffa_head_card_names_the_format(lan):
    html = _page(lan, f'/{lan.ffa.id}')

    assert '<p>Free-for-all · Einfaches K.-o. · Solo</p>' in html


def test_draft_is_badged_as_draft(lan, gv_party):
    tournament, _ = tournament_service.create_tournament(
        gv_party.id, 'Fixes Draft'
    ).unwrap()
    orga = lan.clients['orga']
    orga_id = lan.orga.id
    try:
        tournament_orga_service.assign_orga(
            tournament.id, orga_id, orga_id
        ).unwrap()
        url = f'{BASE}/{tournament.id}'
        html = assert_page(orga.get(url), url)
    finally:
        tournament_service.delete_tournament(tournament.id)

    assert '<b>Entwurf</b>' in html
    assert 'In Vorbereitung' not in html
