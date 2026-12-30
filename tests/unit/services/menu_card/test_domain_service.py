"""
tests.unit.services.menu_card.test_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import pytest

from byceps.services.menu_card.menu_card_domain_service import (
    clean_text,
    copy_card,
    FORBIDDEN_CHARACTER_ERROR,
    format_price,
    INVALID_PRICE_ERROR,
    make_slug,
    parse_price,
    REQUIRED_TEXT_ERROR,
    TEXT_TOO_LONG_ERROR,
)
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok


# fmt: off
@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        ('1,5',     '1.50'),
        ('1,50',    '1.50'),
        ('1.50',    '1.50'),
        (' 2 ',     '2.00'),
        ('0',       '0.00'),
        ('999,99',  '999.99'),
        ('',        None),
        ('-1',      None),
        ('+1',      None),
        ('1e2',     None),
        ('1,505',   None),
        ('1,',      None),
        (',5',      None),
        ('1,5,0',   None),
        ('1 000',   None),
        ('1_0',     None),
        ('1000',    None),
        ('9999,99', None),
        ('NaN',     None),
        ('Infinity', None),
        ('\u0661',  None),
        ('\uff11',  None),
        ('9' * 5000, None),
    ],
)
# fmt: on
def test_parse_price(text, expected):
    if expected is None:
        assert parse_price(text) == Err(INVALID_PRICE_ERROR)
    else:
        price = parse_price(text).unwrap()
        assert str(price) == expected
        assert format_price(price) == expected.replace('.', ',')


# fmt: off
@pytest.mark.parametrize(
    'char',
    ['\x00', '\x07', '\n', '\t', '\x7f', '\x85', '\ud800', '\udfff',
     '\u202a', '\u202e', '\u2066', '\u2069'],
)
# fmt: on
def test_clean_text_rejects_control_characters(char):
    assert clean_text(f'Cola{char}', 40) == Err(FORBIDDEN_CHARACTER_ERROR)


def test_clean_text_normalizes_and_limits():
    assert clean_text('  Coca \u00a0  Cola ', 9) == Ok('Coca Cola')
    assert clean_text('Coca Cola', 8) == Err(TEXT_TOO_LONG_ERROR)
    assert clean_text('a\u0308', 1) == Ok('\u00e4')
    assert clean_text('   ', 5) == Ok('')
    assert clean_text('   ', 5, required=True) == Err(REQUIRED_TEXT_ERROR)


# fmt: off
@pytest.mark.parametrize(
    ('title', 'taken', 'expected'),
    [
        ('Catering',           set(),                        'catering'),
        ('Cocktails & Drinks', set(),                        'cocktails-drinks'),
        ('Süßes Öl',           set(),                        'suesses-oel'),
        ('../<script>',        set(),                        'script'),
        ('!!!',                set(),                        'karte'),
        ('Pizza',              {'pizza'},                    'pizza-2'),
        ('Pizza',              {'pizza', 'pizza-2'},         'pizza-3'),
        ('',                   {'karte'},                    'karte-2'),
        ('a' * 50,             set(),                        'a' * 40),
        ('a' * 50,             {'a' * 40},                   'a' * 40 + '-2'),
        ('a' * 39 + ' b',      set(),                        'a' * 39),
    ],
)
# fmt: on
def test_make_slug_avoids_taken_slugs(title, taken, expected):
    assert make_slug(title, taken) == expected


def test_copy_card_is_a_draft_without_sold_out_items():
    created = datetime(2026, 1, 1)
    now = datetime(2026, 12, 29)
    source = create_card_from_template(
        'pizza', PartyID('old'), 'old-slug', created
    )
    section = source.sections[0]
    item = replace(section.items[0], sold_out_at=created, hidden=True)
    section = replace(section, items=(item, *section.items[1:]))
    source = replace(
        source,
        published=True,
        revision=7,
        sections=(section, *source.sections[1:]),
    )

    copy = copy_card(source, PartyID('new'), {'pizza'}, now)

    assert (copy.party_id, copy.slug) == ('new', 'pizza-2')
    assert (copy.published, copy.revision) == (False, 1)
    assert (copy.created_at, copy.updated_at) == (now, now)
    assert copy.codes == source.codes
    assert all(i.sold_out_at is None for s in copy.sections for i in s.items)
    assert copy.sections[0].items[0].hidden
    assert copy.sections[0].items[0].price == Decimal('7.50')

    def ids(card):
        return (
            {card.id}
            | {s.id for s in card.sections}
            | {i.id for s in card.sections for i in s.items}
        )

    assert len(ids(copy)) == len(ids(source))
    assert not ids(copy) & ids(source)
