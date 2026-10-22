"""
tests.integration.blueprints.site.genial_verplant.test_coin_box
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from byceps.services.lan_tournament import tournament_coin_service
from byceps.services.lan_tournament.models.coin import CoinBalance

from .conftest import BASE
from .test_pages import assert_page


@pytest.fixture
def coin_box(lan, monkeypatch):
    """Return the coin box of a page for the given coins."""

    def render(path, total, bound=0):
        balance = CoinBalance(
            user_id=lan.captain.id,
            total=total,
            bound=bound,
            free=total - bound,
        )
        service = tournament_coin_service
        monkeypatch.setattr(service, 'is_enabled', lambda party_id: True)
        monkeypatch.setattr(service, 'get_balance', lambda *args: balance)
        url = f'{BASE}{path}'
        html = assert_page(lan.clients['player'].get(url), url)
        return re.search(
            r'<section class="gv-coins" data-coin-standing>.*?</section>',
            html,
            re.DOTALL,
        ).group()

    return render


def test_coin_box_on_a_tournament_page(lan, coin_box):
    box = coin_box(f'/{lan.highscore.id}', 5, 2)

    assert '<h2>Deine Coins</h2>' in box
    assert '<b>3</b> von 5 frei' in box
    assert '2 gebunden' in box
    assert box.count('<i') == 5
    assert box.count('class="is-bound"') == 2
    assert 'Dieses Turnier ist kostenlos.' in box


def test_coin_box_on_the_personal_page(coin_box):
    box = coin_box('/mine', 3)

    assert '<b>3</b> von 3 frei' in box
    assert 'Damit meldest du dich zu Turnieren an.' in box
    assert 'gebunden' not in box


def test_coin_box_uses_a_bar_for_many_coins(coin_box):
    box = coin_box('/mine', 20, 5)

    assert 'gv-coins-pips' not in box
    assert 'style="width: 75%"' in box


def test_coin_box_explains_too_many_bound_coins(coin_box):
    box = coin_box('/mine', 1, 3)

    assert '<b class="gv-coins-over">-2</b> von 1 frei' in box
    assert 'Du hast mehr Coins gebunden, als du besitzt.' in box
