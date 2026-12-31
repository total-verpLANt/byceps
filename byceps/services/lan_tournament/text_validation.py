"""
byceps.services.lan_tournament.text_validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import unicodedata


SINGLE_LINE_TEAM_NAME_ERROR = (
    'Name and tag must not contain line breaks or control characters.'
)


def has_unstorable_character(value: str) -> bool:
    """Return `True` if the text holds NUL or an unpaired surrogate."""
    return '\x00' in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value)


# Default_Ignorable_Code_Point (DerivedCoreProperties.txt) and the blank
# Braille pattern U+2800.
_INVISIBLE_RANGES = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x2800, 0x2800),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _is_invisible(char: str) -> bool:
    code_point = ord(char)
    return unicodedata.category(char) == 'Cf' or any(
        first <= code_point <= last for first, last in _INVISIBLE_RANGES
    )


def name_key(value: str) -> str:
    """Return the form in which look-alike names and tags are equal."""
    visible = ''.join(c for c in value if not _is_invisible(c))
    folded = unicodedata.normalize('NFKC', visible).casefold()
    return ' '.join(unicodedata.normalize('NFKC', folded).split())
