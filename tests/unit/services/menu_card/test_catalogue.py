"""
tests.unit.services.menu_card.test_catalogue
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import ast
import io
from pathlib import Path
import re

from babel.messages.extract import extract
from babel.messages.pofile import read_po


ROOT = Path(__file__).resolve().parents[4]
PO = ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po'
MODULE = ROOT / 'byceps/services/menu_card'
OVERRIDE = ROOT / 'sites/genial-verplant/template_overrides/site/menu_card'

# `Err` catches literal codes; named `*_ERROR` constants are read separately.
KEYWORDS = {'_': None, 'gettext': None, 'lazy_gettext': None, 'Err': None}
PLACEHOLDER = re.compile(r'%\(\w+\)[sd]')


def _error_constants(source: str) -> list[str]:
    return [
        node.value.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and any(target.id.endswith('_ERROR') for target in node.targets)
    ]


def _extract_msgids() -> dict[str, str]:
    """Return each msgid of the module with one file that uses it."""
    found = {}
    for path in [*MODULE.rglob('*'), *OVERRIDE.rglob('*')]:
        if path.suffix == '.py':
            method, options = 'python', {}
        elif path.suffix == '.html':
            method, options = 'jinja2', {'trimmed': 'true'}
        else:
            continue

        content = path.read_bytes()
        msgids = [
            message
            for _, message, _, _ in extract(
                method,
                io.BytesIO(content),
                keywords=KEYWORDS,
                options=options,
            )
            if message
        ]
        if method == 'python':
            msgids += _error_constants(content.decode('utf-8'))

        for msgid in msgids:
            found[msgid] = str(path.relative_to(ROOT))

    return found


def _load_catalogue():
    with PO.open('rb') as f:
        return read_po(f, locale='de')


def test_each_msgid_has_a_german_text():
    msgids = _extract_msgids()
    catalogue = _load_catalogue()

    # One msgid per kind of source, so that extraction cannot silently stop.
    assert {
        'Menu cards',
        'Administrate menus',
        'The menu does not exist.',
        'Choose a value from the list.',
        'Legend:',
        'Allergens %(codes)s',
    } <= msgids.keys()

    missing = {
        msgid: path
        for msgid, path in msgids.items()
        if (message := catalogue.get(msgid)) is None
        or not message.string
        or message.fuzzy
    }

    assert missing == {}


def test_translations_keep_the_placeholders():
    catalogue = _load_catalogue()

    wrong = {}
    for msgid in _extract_msgids():
        message = catalogue.get(msgid)
        if message is None:
            continue

        # A plural entry of the core catalogue holds one string per form.
        strings = message.string
        if isinstance(strings, str):
            strings = [strings]

        expected = sorted(PLACEHOLDER.findall(msgid))
        for string in strings:
            if sorted(PLACEHOLDER.findall(string)) != expected:
                wrong[msgid] = string

    assert wrong == {}
