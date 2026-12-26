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


def name_key(value: str) -> str:
    """Return the form in which look-alike names and tags are equal."""
    visible = ''.join(c for c in value if unicodedata.category(c) != 'Cf')
    folded = unicodedata.normalize('NFKC', visible).casefold()
    return ' '.join(unicodedata.normalize('NFKC', folded).split())
