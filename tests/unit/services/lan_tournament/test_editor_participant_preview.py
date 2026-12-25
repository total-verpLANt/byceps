"""
tests.unit.services.lan_tournament.test_editor_participant_preview
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
from types import SimpleNamespace

from jinja2 import DictLoader, Environment, StrictUndefined
import pytest

from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)


_TEMPLATE = Path(__file__).resolve().parents[4] / (
    'byceps/services/lan_tournament/blueprints/admin/templates/admin/'
    'lan_tournament/_participant_preview.html'
)


def _render(*, coins_enabled, coin_cost, details=None, outside=False, ruleset=None):
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {
                'preview.html': _TEMPLATE.read_text(),
                'admin/lan_tournament/_icons.html': _TEMPLATE.with_name(
                    '_icons.html'
                ).read_text(),
            }
        ),
    )
    env.globals['url_for'] = lambda endpoint, **kw: f"/{kw.get('filename')}"
    env.globals['_'] = lambda s, **kw: s % kw if kw else s
    env.globals['ngettext'] = lambda s, p, num: (s if num == 1 else p) % {
        'num': num
    }
    env.globals['lan_tournament_is_outside_party'] = lambda moment, party: (
        outside
    )
    env.filters['dateformat'] = lambda value, style: f'{style}:{value:%d.%m.}'
    env.filters['timeformat'] = lambda value, style: f'{value:%H:%M}'
    tournament = SimpleNamespace(
        coin_cost=coin_cost,
        image_url=None,
        name='Cup',
        start_time=None,
        description=None,
        ruleset=ruleset,
        tournament_status=None,
        party_id='party',
        details=details or TournamentDetails(),
    )
    row = SimpleNamespace(
        status_msgid=None,
        status_class='',
        size_label='1v1',
        size_msgid=None,
        mode_label=None,
        unit_msgid='Players',
        count=0,
        maximum=None,
    )
    pane = SimpleNamespace(
        tournament=tournament,
        row=row,
        coins_enabled=coins_enabled,
        public_details=[],
        orga_names=[],
    )
    return env.get_template('preview.html').render(pane=pane)


@pytest.mark.parametrize(
    ('coin_cost', 'price'),
    [(1, '1 Coin'), (6, '6 Coins'), (0, 'Free of charge')],
)
def test_preview_names_the_price_per_person(coin_cost, price):
    out = _render(coins_enabled=True, coin_cost=coin_cost)

    assert '<dt>Per person</dt>' in out
    assert f'<dd>{price}</dd>' in out


def test_preview_has_no_price_without_coins():
    assert 'Per person' not in _render(coins_enabled=False, coin_cost=6)
