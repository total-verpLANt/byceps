"""
byceps.services.lan_tournament.text_validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

SINGLE_LINE_TEAM_NAME_ERROR = (
    'Name and tag must not contain line breaks or control characters.'
)


def has_unstorable_character(value: str) -> bool:
    """Return `True` if the text holds NUL or an unpaired surrogate."""
    return '\x00' in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
