"""
tests.unit.sites.genial_verplant.test_draft_ticket_card
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest


ROOT = Path(__file__).parents[4]
SITE_TEMPLATES = ROOT / 'sites' / 'genial-verplant' / 'template_overrides'
SEATING_TEMPLATES = ROOT / 'byceps/services/seating/blueprints/site/templates'


def _macro(name: str):
    env = Environment(
        loader=FileSystemLoader([SITE_TEMPLATES, SEATING_TEMPLATES]),
        autoescape=True,
        undefined=StrictUndefined,
    )
    env.filters['fallback'] = lambda value, fallback: value or fallback
    env.globals.update(
        {
            '_': lambda msgid: msgid,
            'url_for': lambda endpoint, **kwargs: f'/{endpoint}',
            'url_for_site_file': lambda filename: f'/site/{filename}',
        }
    )
    return getattr(env.get_template('layout/_gv_ticket.html').module, name)


def _text(html) -> str:
    text = re.sub(r'<[^>]+>', ' ', str(html)).replace('&nbsp;', ' ')
    return ' '.join(text.split())


def _ticket(*, order_number=None, checked_in=False, seat=None):
    return SimpleNamespace(
        order_number=order_number,
        user_checked_in=checked_in,
        occupied_seat=seat,
    )


def test_card_splits_party_number():
    party = SimpleNamespace(title='genial verpLANt #99')

    html = str(_macro('card')(party, '2. – 4. April 2027'))

    assert 'genial verpLANt&nbsp;<span>#99</span>' in html
    assert _text(html) == (
        'Wochenendticket genial verpLANt #99 2. – 4. April 2027 '
        'Großsporthalle Brake'
    )
    assert '<div class="gv-admit-stub" aria-hidden="true">' in html


def test_card_without_number():
    party = SimpleNamespace(title='Winter <LAN>')

    html = str(_macro('card')(party, 'bald', label='Tageskarte'))

    assert '<div class="gv-admit-title">Winter &lt;LAN&gt;</div>' in html
    assert '#' not in _text(html)
    assert 'Tageskarte' in html


# fmt: off
@pytest.mark.parametrize(
    ('ticket', 'status'),
    [
        (_ticket(),                                        'Gültig'),
        (_ticket(order_number='AB-1'),                     'Bezahlt'),
        (_ticket(order_number='AB-1', checked_in=True),    'Eingecheckt'),
        (_ticket(checked_in=True),                         'Eingecheckt'),
    ],
)
# fmt: on
def test_status_paid_checked_in_valid(ticket, status):
    html = _macro('facts')(ticket, 'Ada')

    assert _text(html) == (
        f'Teilnehmer Ada Sitzplatz Noch kein Platz Ticketstatus {status}'
    )


def test_facts_link_the_seat_and_name_a_missing_user():
    seat = SimpleNamespace(
        id='s1', label='B12', area=SimpleNamespace(slug='halle')
    )

    html = str(_macro('facts')(_ticket(seat=seat), None))

    assert '<a href="/seating.view_area">B12</a>' in html
    assert 'Noch niemand' in html


# fmt: off
@pytest.mark.parametrize(
    ('is_orga', 'party_title', 'expected'),
    [
        (True,  'genial verpLANt #99', 'Orga Ticket #99'),
        (False, 'Winter-LAN',          'Ticket Winter-LAN'),
        (True,  None,                  'Orga'),
        (False, None,                  ''),
    ],
)
# fmt: on
def test_marks_short_title(is_orga, party_title, expected):
    assert _text(_macro('marks')(is_orga, party_title)) == expected
