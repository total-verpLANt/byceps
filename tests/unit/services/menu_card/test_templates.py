"""
tests.unit.services.menu_card.test_templates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime

import pytest

from byceps.services.menu_card.menu_card_domain_service import format_price
from byceps.services.menu_card.menu_card_templates import (
    create_card_from_template,
    TEMPLATES,
)
from byceps.services.menu_card.models import (
    MenuCardTheme,
    MenuSectionIcon,
    MenuSectionKind,
)
from byceps.services.party.models import PartyID


NOW = datetime(2026, 12, 29, 12, 0)


# title, ribbon, theme, compact header, notice
EXPECTED_HEADS = {
    'catering': (
        'Catering',
        'Snacks, Drinks & gute Laune!',
        MenuCardTheme.blue,
        False,
        '',
    ),
    'cocktails': (
        'Cocktails & Drinks',
        'Fresh, tasty & owltastic',
        MenuCardTheme.green,
        False,
        'Allergene können auf Wunsch eingesehen werden!',
    ),
    'pizza': (
        'Pizza',
        'Hot, tasty & owltastic',
        MenuCardTheme.red,
        True,
        '',
    ),
}

LIST, EXTRAS = MenuSectionKind.list, MenuSectionKind.extras

# title, kind, icon, size note, deposit note, deposit mark
# fmt: off
EXPECTED_SECTIONS = {
    'catering': [
        ('Drinks', LIST, None, '', '** zuzüglich / 0,50 € Pfand', False),
        ('Snacks', LIST, None, '', '', False),
    ],
    'cocktails': [
        ('Cocktails', LIST, MenuSectionIcon.cocktail, '', 'Alle Preise / zzgl. 2 EUR Pfand', False),
        ('Shots', LIST, MenuSectionIcon.shot, '', 'ohne Pfand', False),
        ('Softdrinks', LIST, MenuSectionIcon.softdrink, '', 'zzgl. 2 EUR Pfand', False),
    ],
    'pizza': [
        ('Pizza', LIST, None, '24 cm', '** zzgl. 0,50 € / Karton-Pfand', True),
        ('Extras', EXTRAS, None, '', '', False),
    ],
}

ADDITIVES = [
    'Konservierungsstoffe', 'Geschmackverstärker', 'Farbstoffe', 'Phosphat',
    'Süßungsmittel', 'Koffeinhaltig', 'Spuren von Sesam', 'Enthält Alkohol',
    'Molkeerzeugnis', 'Spuren von Senf', 'Abführend',
]
ALLERGENS = [
    'Enthält Ei', 'Enthält Fisch', 'Enthält Gluten', 'Enthält Sellerie',
    'Spuren von Soja', 'Farbstoffe', 'Spuren von Sesam', 'Spuren von Senf',
    'Molkeerzeugnis', 'Antioxidationsmittel', 'Konservierungsstoffe',
]
EXPECTED_LEGENDS = {'catering': ADDITIVES, 'cocktails': [], 'pizza': ALLERGENS}

# section, name, price, badges, codes, deposit mark, description, remark
EXPECTED_ITEMS = {
    'catering': [
        ('Drinks', 'Becher Kaffee / Tee', '0,50', '', (6, 11), False, '', ''),
        ('Drinks', 'Kaffee & Tee Flat', '5,00', '', (6, 11), False, '', ''),
        ('Drinks', 'Wasser 0,5l', '1,00', '', (), True, 'Siehe Flaschenetikett', ''),
        ('Drinks', 'Coca Cola 0,5l', '1,50', '', (), True, 'Siehe Flaschenetikett', ''),
        ('Drinks', 'Volt-Cola / Monster Energy 0,5l', '2,00', '', (), True, 'Siehe Dosenetikett', ''),
        ('Drinks', 'Bier / Alster / Radler 0,33l', '1,50', '', (), True, 'Siehe Flaschenetikett', ''),
        ('Snacks', 'Sweets / Obst', '1,00', '', (), False, 'Siehe Verpackung / Frag das Catering', ''),
        ('Snacks', 'Bockwurst', '1,00', '', (1, 2, 3, 4), False, '', 'Normal oder vegan'),
        ('Snacks', 'Hot Dog', '1,50', '', (1, 2, 3, 4), False, '', 'Normal oder vegan'),
        ('Snacks', 'Chips', '1,50', '', (), False, 'Siehe Verpackung', ''),
        ('Snacks', 'Snack-Terrine', '1,50', '', (), False, 'Siehe Verpackung', ''),
    ],
    'cocktails': [
        ('Cocktails', 'Tom Collins', '5,00', 'virgin vegan', (), False, 'Gin, Zitronensaft, Zuckersirup, Soda', ''),
        ('Cocktails', 'Spülwasser', '5,00', 'virgin vegan', (), False, 'Vodka, Blue Caraçao, Limettensaft, Sprite', ''),
        ('Cocktails', 'Piña Colada', '5,00', 'virgin', (), False, 'Rum, Kokosrum, Milch, Sahne, Kokossirup, Ananassaft', ''),
        ('Cocktails', 'Vegaña Colada', '5,00', 'virgin vegan', (), False, 'Rum, Kokosrum, Kokosmilch, Ananassaft', ''),
        ('Cocktails', 'Maracuja Sunset', '5,00', 'virgin vegan', (), False, 'Vodka, Limettensaft, Maracujasirup, Mandelsirup, Orangensaft', ''),
        ('Cocktails', 'Cuba Libre', '5,00', 'vegan', (), False, 'Rum, Limettensaft, Cola', ''),
        ('Cocktails', 'Long Island Iced Tea', '7,00', 'vegan', (), False, 'Rum, Vodka, Gin, Tequila, Triple Sec, Zitronensaft, Zuckersirup, Cola', ''),
        ('Cocktails', 'Tequila Sunrise', '5,00', 'virgin vegan', (), False, 'Tequila, Grenadine, Orangensaft', ''),
        ('Cocktails', 'Moscow Mule', '5,00', 'virgin vegan', (), False, 'Vodka, Limettensaft, Ginger Beer', ''),
        ('Cocktails', 'Woo Woo', '5,00', 'vegan', (), False, 'Vodka, Pfirsichlikör, Cranberrysaft', ''),
        ('Shots', 'Eulenschiss', '1,50', '', (), False, 'Geheimes Eulenrezept', ''),
        ('Shots', 'Klopfer / Kümmerling / St. Hubertus', '1,50', 'vegan', (), False, 'Verschiedene Sorten', ''),
        ('Softdrinks', 'Cola / Sprite / Wasser', '1,50', 'vegan', (), False, 'Erfrischend und eisgekühlt', ''),
    ],
    'pizza': [
        ('Pizza', 'Pizza Margherita', '7,50', '', (3, 4, 9, 11), False, 'Tomatensauce, Käse', 'Auch erhältlich in vegan'),
        ('Pizza', 'Pizza Salami', '9,00', '', (3, 4, 6, 9, 10, 11), False, 'Tomatensauce, Käse, Salami', ''),
        ('Pizza', 'Pizza Schinken', '9,00', '', (3, 4, 9, 10, 11), False, 'Tomatensauce, Käse, Schinken', ''),
        ('Pizza', 'Pizza Hawaii', '10,00', '', (3, 4, 9, 10, 11), False, 'Tomatensauce, Käse, Schinken, Ananas', ''),
        ('Pizza', 'Pizza Thunfisch', '10,00', '', (2, 3, 4, 5, 9), False, 'Tomatensauce, Käse, Thunfisch, Zwiebeln, Peperoni', ''),
        ('Pizza', 'Pizza Vegetarisch', '9,50', '', (3, 4, 9, 11), False, 'Tomatensauce, Käse, Zwiebeln, Paprika, Champignons, Mais', ''),
        ('Pizza', 'Pizza Gyros', '11,00', '', (3, 4, 9, 10, 11), False, 'Tomatensauce, Käse, Zwiebeln, Gyrosfleisch', ''),
        ('Pizza', 'Pizza America', '10,50', '', (3, 4, 6, 9, 10, 11), False, 'Tomatensauce, Käse, Salami, Schinken, Champignon', ''),
        ('Pizza', 'Pizza Teufel', '10,50', '', (3, 4, 6, 9, 10, 11), False, 'Tomatensauce, Käse, Salami, Paprika, Zwiebeln, Jalapeños', ''),
        ('Extras', 'Salami/Schinken', '1,50', '', (), False, '', ''),
        ('Extras', 'Doppelt Käse', '1,50', '', (), False, '', ''),
        ('Extras', 'Zutat extra', '1,00', '', (), False, '', ''),
        ('Extras', 'Dressing', '2,50', '', (), False, 'French oder Curry', ''),
        ('Extras', 'Frisches Knoblauchöl', '1,00', '', (), False, '', ''),
    ],
}
# fmt: on


def _create(key):
    return create_card_from_template(key, PartyID('party'), key, NOW)


def _badges(item):
    pairs = ('virgin', item.is_virgin), ('vegan', item.is_vegan)
    return ' '.join(name for name, is_set in pairs if is_set)


def test_templates_hold_the_approved_menus():
    assert list(TEMPLATES) == ['catering', 'cocktails', 'pizza']
    cards = {key: _create(key) for key in TEMPLATES}

    for key, card in cards.items():
        assert (
            card.title,
            card.ribbon_text,
            card.theme,
            card.compact_header,
            card.notice,
        ) == EXPECTED_HEADS[key]
        assert (card.slug, card.published, card.revision) == (key, False, 1)
        assert [
            (
                s.title,
                s.kind,
                s.icon,
                s.size_note,
                s.deposit_note,
                s.has_deposit,
            )
            for s in card.sections
        ] == EXPECTED_SECTIONS[key]
        assert [(c.code, c.text) for c in card.codes] == list(
            enumerate(EXPECTED_LEGENDS[key], start=1)
        )
        assert [
            (
                s.title,
                i.name,
                format_price(i.price),
                _badges(i),
                i.codes,
                i.has_deposit,
                i.description,
                i.remark,
            )
            for s in card.sections
            for i in s.items
        ] == EXPECTED_ITEMS[key]
        assert not any(s.hidden for s in card.sections)
        assert not any(
            i.hidden or i.sold_out_at for s in card.sections for i in s.items
        )

    sections = [s for card in cards.values() for s in card.sections]
    extras = [s for s in sections if s.kind == MenuSectionKind.extras]
    assert sum(len(s.items) for s in sections if s not in extras) == 33
    assert sum(len(s.items) for s in extras) == 5


@pytest.mark.parametrize('key', ['catering', 'cocktails', 'pizza'])
def test_each_code_of_an_item_is_in_the_legend(key):
    card = _create(key)
    legend = {c.code for c in card.codes}

    for section in card.sections:
        for item in section.items:
            assert set(item.codes) <= legend, item.name
