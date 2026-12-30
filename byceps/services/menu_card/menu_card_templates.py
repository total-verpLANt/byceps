"""
byceps.services.menu_card.menu_card_templates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from .models import (
    MenuCard,
    MenuCardID,
    MenuCardTheme,
    MenuCode,
    MenuItem,
    MenuItemID,
    MenuSection,
    MenuSectionIcon,
    MenuSectionID,
    MenuSectionKind,
)


@dataclass(frozen=True, kw_only=True)
class TemplateItem:
    name: str
    price: str
    description: str = ''
    remark: str = ''
    codes: tuple[int, ...] = ()
    is_virgin: bool = False
    is_vegan: bool = False
    has_deposit: bool = False


@dataclass(frozen=True, kw_only=True)
class TemplateSection:
    title: str
    items: tuple[TemplateItem, ...]
    kind: MenuSectionKind = MenuSectionKind.list
    icon: MenuSectionIcon | None = None
    size_note: str = ''
    deposit_note: str = ''
    has_deposit: bool = False


@dataclass(frozen=True, kw_only=True)
class CardTemplate:
    title: str
    ribbon_text: str
    theme: MenuCardTheme
    sections: tuple[TemplateSection, ...]
    compact_header: bool = False
    notice: str = ''
    codes: tuple[tuple[int, str], ...] = ()


_CATERING = CardTemplate(
    title='Catering',
    ribbon_text='Snacks, Drinks & gute Laune!',
    theme=MenuCardTheme.blue,
    sections=(
        TemplateSection(
            title='Drinks',
            deposit_note='** zuzüglich / 0,50 € Pfand',
            items=(
                TemplateItem(
                    name='Becher Kaffee / Tee', price='0.50', codes=(6, 11)
                ),
                TemplateItem(
                    name='Kaffee & Tee Flat', price='5.00', codes=(6, 11)
                ),
                TemplateItem(
                    name='Wasser 0,5l',
                    price='1.00',
                    description='Siehe Flaschenetikett',
                    has_deposit=True,
                ),
                TemplateItem(
                    name='Coca Cola 0,5l',
                    price='1.50',
                    description='Siehe Flaschenetikett',
                    has_deposit=True,
                ),
                TemplateItem(
                    name='Volt-Cola / Monster Energy 0,5l',
                    price='2.00',
                    description='Siehe Dosenetikett',
                    has_deposit=True,
                ),
                TemplateItem(
                    name='Bier / Alster / Radler 0,33l',
                    price='1.50',
                    description='Siehe Flaschenetikett',
                    has_deposit=True,
                ),
            ),
        ),
        TemplateSection(
            title='Snacks',
            items=(
                TemplateItem(
                    name='Sweets / Obst',
                    price='1.00',
                    description='Siehe Verpackung / Frag das Catering',
                ),
                TemplateItem(
                    name='Bockwurst',
                    price='1.00',
                    remark='Normal oder vegan',
                    codes=(1, 2, 3, 4),
                ),
                TemplateItem(
                    name='Hot Dog',
                    price='1.50',
                    remark='Normal oder vegan',
                    codes=(1, 2, 3, 4),
                ),
                TemplateItem(
                    name='Chips',
                    price='1.50',
                    description='Siehe Verpackung',
                ),
                TemplateItem(
                    name='Snack-Terrine',
                    price='1.50',
                    description='Siehe Verpackung',
                ),
            ),
        ),
    ),
    codes=(
        (1, 'Konservierungsstoffe'),
        (2, 'Geschmackverstärker'),
        (3, 'Farbstoffe'),
        (4, 'Phosphat'),
        (5, 'Süßungsmittel'),
        (6, 'Koffeinhaltig'),
        (7, 'Spuren von Sesam'),
        (8, 'Enthält Alkohol'),
        (9, 'Molkeerzeugnis'),
        (10, 'Spuren von Senf'),
        (11, 'Abführend'),
    ),
)


_COCKTAILS = CardTemplate(
    title='Cocktails & Drinks',
    ribbon_text='Fresh, tasty & owltastic',
    theme=MenuCardTheme.green,
    notice='Allergene können auf Wunsch eingesehen werden!',
    sections=(
        TemplateSection(
            title='Cocktails',
            icon=MenuSectionIcon.cocktail,
            deposit_note='Alle Preise / zzgl. 2 EUR Pfand',
            items=(
                TemplateItem(
                    name='Tom Collins',
                    price='5.00',
                    description='Gin, Zitronensaft, Zuckersirup, Soda',
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Spülwasser',
                    price='5.00',
                    description='Vodka, Blue Caraçao, Limettensaft, Sprite',
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Piña Colada',
                    price='5.00',
                    description=(
                        'Rum, Kokosrum, Milch, Sahne, Kokossirup, Ananassaft'
                    ),
                    is_virgin=True,
                ),
                TemplateItem(
                    name='Vegaña Colada',
                    price='5.00',
                    description='Rum, Kokosrum, Kokosmilch, Ananassaft',
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Maracuja Sunset',
                    price='5.00',
                    description=(
                        'Vodka, Limettensaft, Maracujasirup, Mandelsirup,'
                        ' Orangensaft'
                    ),
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Cuba Libre',
                    price='5.00',
                    description='Rum, Limettensaft, Cola',
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Long Island Iced Tea',
                    price='7.00',
                    description=(
                        'Rum, Vodka, Gin, Tequila, Triple Sec, Zitronensaft,'
                        ' Zuckersirup, Cola'
                    ),
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Tequila Sunrise',
                    price='5.00',
                    description='Tequila, Grenadine, Orangensaft',
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Moscow Mule',
                    price='5.00',
                    description='Vodka, Limettensaft, Ginger Beer',
                    is_virgin=True,
                    is_vegan=True,
                ),
                TemplateItem(
                    name='Woo Woo',
                    price='5.00',
                    description='Vodka, Pfirsichlikör, Cranberrysaft',
                    is_vegan=True,
                ),
            ),
        ),
        TemplateSection(
            title='Shots',
            icon=MenuSectionIcon.shot,
            deposit_note='ohne Pfand',
            items=(
                TemplateItem(
                    name='Eulenschiss',
                    price='1.50',
                    description='Geheimes Eulenrezept',
                ),
                TemplateItem(
                    name='Klopfer / Kümmerling / St. Hubertus',
                    price='1.50',
                    description='Verschiedene Sorten',
                    is_vegan=True,
                ),
            ),
        ),
        TemplateSection(
            title='Softdrinks',
            icon=MenuSectionIcon.softdrink,
            deposit_note='zzgl. 2 EUR Pfand',
            items=(
                TemplateItem(
                    name='Cola / Sprite / Wasser',
                    price='1.50',
                    description='Erfrischend und eisgekühlt',
                    is_vegan=True,
                ),
            ),
        ),
    ),
)


_PIZZA = CardTemplate(
    title='Pizza',
    ribbon_text='Hot, tasty & owltastic',
    theme=MenuCardTheme.red,
    compact_header=True,
    sections=(
        TemplateSection(
            title='Pizza',
            size_note='24 cm',
            deposit_note='** zzgl. 0,50 € / Karton-Pfand',
            has_deposit=True,
            items=(
                TemplateItem(
                    name='Pizza Margherita',
                    price='7.50',
                    description='Tomatensauce, Käse',
                    remark='Auch erhältlich in vegan',
                    codes=(3, 4, 9, 11),
                ),
                TemplateItem(
                    name='Pizza Salami',
                    price='9.00',
                    description='Tomatensauce, Käse, Salami',
                    codes=(3, 4, 6, 9, 10, 11),
                ),
                TemplateItem(
                    name='Pizza Schinken',
                    price='9.00',
                    description='Tomatensauce, Käse, Schinken',
                    codes=(3, 4, 9, 10, 11),
                ),
                TemplateItem(
                    name='Pizza Hawaii',
                    price='10.00',
                    description='Tomatensauce, Käse, Schinken, Ananas',
                    codes=(3, 4, 9, 10, 11),
                ),
                TemplateItem(
                    name='Pizza Thunfisch',
                    price='10.00',
                    description=(
                        'Tomatensauce, Käse, Thunfisch, Zwiebeln, Peperoni'
                    ),
                    codes=(2, 3, 4, 5, 9),
                ),
                TemplateItem(
                    name='Pizza Vegetarisch',
                    price='9.50',
                    description=(
                        'Tomatensauce, Käse, Zwiebeln, Paprika, Champignons,'
                        ' Mais'
                    ),
                    codes=(3, 4, 9, 11),
                ),
                TemplateItem(
                    name='Pizza Gyros',
                    price='11.00',
                    description='Tomatensauce, Käse, Zwiebeln, Gyrosfleisch',
                    codes=(3, 4, 9, 10, 11),
                ),
                TemplateItem(
                    name='Pizza America',
                    price='10.50',
                    description=(
                        'Tomatensauce, Käse, Salami, Schinken, Champignon'
                    ),
                    codes=(3, 4, 6, 9, 10, 11),
                ),
                TemplateItem(
                    name='Pizza Teufel',
                    price='10.50',
                    description=(
                        'Tomatensauce, Käse, Salami, Paprika, Zwiebeln,'
                        ' Jalapeños'
                    ),
                    codes=(3, 4, 6, 9, 10, 11),
                ),
            ),
        ),
        TemplateSection(
            title='Extras',
            kind=MenuSectionKind.extras,
            items=(
                TemplateItem(name='Salami/Schinken', price='1.50'),
                TemplateItem(name='Doppelt Käse', price='1.50'),
                TemplateItem(name='Zutat extra', price='1.00'),
                TemplateItem(
                    name='Dressing',
                    price='2.50',
                    description='French oder Curry',
                ),
                TemplateItem(name='Frisches Knoblauchöl', price='1.00'),
            ),
        ),
    ),
    codes=(
        (1, 'Enthält Ei'),
        (2, 'Enthält Fisch'),
        (3, 'Enthält Gluten'),
        (4, 'Enthält Sellerie'),
        (5, 'Spuren von Soja'),
        (6, 'Farbstoffe'),
        (7, 'Spuren von Sesam'),
        (8, 'Spuren von Senf'),
        (9, 'Molkeerzeugnis'),
        (10, 'Antioxidationsmittel'),
        (11, 'Konservierungsstoffe'),
    ),
)


TEMPLATES: dict[str, CardTemplate] = {
    'catering': _CATERING,
    'cocktails': _COCKTAILS,
    'pizza': _PIZZA,
}


def create_card_from_template(
    key: str, party_id: PartyID, slug: str, now: datetime
) -> MenuCard:
    """Return a new, unpublished menu filled from the template."""
    template = TEMPLATES[key]

    return MenuCard(
        id=MenuCardID(generate_uuid7()),
        party_id=party_id,
        slug=slug,
        title=template.title,
        ribbon_text=template.ribbon_text,
        theme=template.theme,
        compact_header=template.compact_header,
        legend_for_extras=False,
        notice=template.notice,
        published=False,
        revision=1,
        created_at=now,
        updated_at=now,
        codes=tuple(
            MenuCode(code=code, text=text) for code, text in template.codes
        ),
        sections=tuple(map(_create_section, template.sections)),
    )


def _create_section(section: TemplateSection) -> MenuSection:
    return MenuSection(
        id=MenuSectionID(generate_uuid7()),
        title=section.title,
        kind=section.kind,
        icon=section.icon,
        size_note=section.size_note,
        deposit_note=section.deposit_note,
        has_deposit=section.has_deposit,
        hidden=False,
        items=tuple(map(_create_item, section.items)),
    )


def _create_item(item: TemplateItem) -> MenuItem:
    return MenuItem(
        id=MenuItemID(generate_uuid7()),
        name=item.name,
        description=item.description,
        price=Decimal(item.price),
        remark=item.remark,
        is_virgin=item.is_virgin,
        is_vegan=item.is_vegan,
        has_deposit=item.has_deposit,
        codes=item.codes,
        hidden=False,
        sold_out_at=None,
    )
