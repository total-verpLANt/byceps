"""
byceps.services.menu_card.menu_card_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Set as AbstractSet
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from itertools import count
import re
import unicodedata

from byceps.services.party.models import PartyID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from .models import (
    MenuCard,
    MenuCardID,
    MenuCode,
    MenuItem,
    MenuItemID,
    MenuSection,
    MenuSectionID,
)


MAX_TITLE_LENGTH = 40
MAX_RIBBON_TEXT_LENGTH = 40
MAX_NOTICE_LENGTH = 80
MAX_SECTION_TITLE_LENGTH = 30
MAX_SIZE_NOTE_LENGTH = 20
MAX_DEPOSIT_NOTE_LENGTH = 60
MAX_ITEM_NAME_LENGTH = 60
MAX_DESCRIPTION_LENGTH = 100
MAX_REMARK_LENGTH = 30
MAX_CODE_TEXT_LENGTH = 40
MAX_SLUG_LENGTH = 40

MAX_CARDS_PER_PARTY = 20
MAX_SECTIONS_PER_CARD = 12
MAX_ITEMS_PER_CARD = 60

PRICE_LIMIT = Decimal(1000)

INVALID_PRICE_ERROR = 'Enter a price from 0 to 999.99, for example 1.50.'
REQUIRED_TEXT_ERROR = 'This field is required.'
FORBIDDEN_CHARACTER_ERROR = 'The text contains characters that are not allowed.'
TEXT_TOO_LONG_ERROR = 'The text is too long.'

_PRICE_PATTERN = re.compile(r'[0-9]{1,4}(?:[.,][0-9]{1,2})?')

# Embeddings, overrides and isolates can reorder the text around them.
_BIDI_CONTROLS = frozenset(
    '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
)


# What the forms of the editor edit, and nothing else.
_FORM_FIELDS: dict[type, tuple[str, ...]] = {
    MenuCard: (
        'title',
        'ribbon_text',
        'theme',
        'compact_header',
        'legend_for_extras',
        'notice',
    ),
    MenuSection: (
        'title',
        'kind',
        'icon',
        'size_note',
        'deposit_note',
        'has_deposit',
        'hidden',
    ),
    MenuItem: (
        'name',
        'description',
        'price',
        'remark',
        'is_virgin',
        'is_vegan',
        'has_deposit',
        'codes',
        'hidden',
    ),
}


def fingerprint_form(obj: MenuCard | MenuSection | MenuItem) -> str:
    """Identify the values an editor form is loaded with."""
    return _fingerprint(
        tuple(getattr(obj, name) for name in _FORM_FIELDS[type(obj)])
    )


def fingerprint_codes(codes: tuple[MenuCode, ...]) -> str:
    """Identify the legend the code form is loaded with."""
    return _fingerprint(tuple((entry.code, entry.text) for entry in codes))


def _fingerprint(values: tuple) -> str:
    return sha256(repr(values).encode()).hexdigest()


def parse_price(text: str) -> Result[Decimal, str]:
    """Parse a price with a decimal comma or point."""
    value = text.strip()
    if not _PRICE_PATTERN.fullmatch(value):
        return Err(INVALID_PRICE_ERROR)

    price = Decimal(value.replace(',', '.'))
    if price >= PRICE_LIMIT:
        return Err(INVALID_PRICE_ERROR)

    return Ok(price.quantize(Decimal('0.01')))


def format_price(price: Decimal) -> str:
    """Return the price with two decimals and a decimal comma."""
    return f'{price:.2f}'.replace('.', ',')


def clean_text(
    text: str, max_length: int, *, required: bool = False
) -> Result[str, str]:
    """Trim the text, join whitespace and check characters and length."""
    if any(
        unicodedata.category(c) in ('Cc', 'Cs') or c in _BIDI_CONTROLS
        for c in text
    ):
        return Err(FORBIDDEN_CHARACTER_ERROR)

    cleaned = ' '.join(unicodedata.normalize('NFC', text).split())

    if required and not cleaned:
        return Err(REQUIRED_TEXT_ERROR)

    if len(cleaned) > max_length:
        return Err(TEXT_TOO_LONG_ERROR)

    return Ok(cleaned)


def make_slug(title: str, taken: AbstractSet[str]) -> str:
    """Return a URL slug for the title that is not taken yet."""
    text = title.lower()
    for char, replacement in ('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss'):
        text = text.replace(char, replacement)
    slug = re.sub('[^a-z0-9]+', '-', text).strip('-')
    base = slug[:MAX_SLUG_LENGTH].rstrip('-') or 'karte'

    if base not in taken:
        return base
    return next(s for n in count(2) if (s := f'{base}-{n}') not in taken)


def copy_card(
    card: MenuCard,
    party_id: PartyID,
    taken_slugs: AbstractSet[str],
    now: datetime,
) -> MenuCard:
    """Return an unpublished copy of the menu for the party."""
    sections = tuple(
        replace(
            section,
            id=MenuSectionID(generate_uuid7()),
            items=tuple(
                replace(item, id=MenuItemID(generate_uuid7()), sold_out_at=None)
                for item in section.items
            ),
        )
        for section in card.sections
    )

    return replace(
        card,
        id=MenuCardID(generate_uuid7()),
        party_id=party_id,
        slug=make_slug(card.title, taken_slugs),
        published=False,
        revision=1,
        created_at=now,
        updated_at=now,
        sections=sections,
    )
