"""
byceps.services.lan_tournament.text_validation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""


def has_unstorable_character(value: str) -> bool:
    """Return `True` if the text holds NUL or an unpaired surrogate."""
    return '\x00' in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value)
