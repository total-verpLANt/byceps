"""
tests.unit.services.announcement.test_catalogue
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import ast
import io
from pathlib import Path
import re

from babel.messages.extract import extract
from babel.messages.pofile import read_po


ROOT = Path(__file__).resolve().parents[4]
PO = ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po'
PACKAGES = ['announcement', 'onsite', 'projector']
OVERRIDES = ROOT / 'sites/genial-verplant/template_overrides'
SOURCES = [
    *(ROOT / 'byceps/services' / name for name in PACKAGES),
    *(OVERRIDES / 'site' / name for name in PACKAGES),
    OVERRIDES / 'layout/_gv_strip.html',
    OVERRIDES / 'layout/_header.html',
]

# `Err` catches literal codes; named `*_ERROR` constants are read separately.
KEYWORDS = {
    '_': None,
    'gettext': None,
    'lazy_gettext': None,
    'ngettext': (1, 2),
    'Err': None,
}
PLACEHOLDER = re.compile(r'%\(\w+\)[sd]')


def _error_constants(source: str) -> list[str]:
    return [
        node.value.value
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and any(target.id.endswith('_ERROR') for target in node.targets)
    ]


def _files() -> list[Path]:
    return [
        path
        for source in SOURCES
        for path in ([source] if source.is_file() else source.rglob('*'))
    ]


def _extract_msgids() -> dict[str, str | None]:
    """Return each msgid with its plural msgid, if it has one."""
    found: dict[str, str | None] = {}
    for path in _files():
        if path.suffix == '.py':
            method, options = 'python', {}
        elif path.suffix == '.html':
            method, options = 'jinja2', {'trimmed': 'true'}
        else:
            continue

        content = path.read_bytes()
        messages = [
            message
            for _, message, _, _ in extract(
                method,
                io.BytesIO(content),
                keywords=KEYWORDS,
                options=options,
            )
        ]
        if method == 'python':
            messages += _error_constants(content.decode('utf-8'))

        for message in messages:
            # `ngettext` yields a tuple; keyword arguments appear as `None`.
            strings = message if isinstance(message, tuple) else (message,)
            strings = [string for string in strings if string]
            if not strings:
                continue

            plural = strings[1] if len(strings) > 1 else None
            found[strings[0]] = plural or found.get(strings[0])

    return found


def _load_catalogue():
    with PO.open('rb') as f:
        return read_po(f, locale='de')


def _german_strings(message) -> list[str]:
    if isinstance(message.string, str):
        return [message.string]

    return list(message.string)


def test_every_msgid_has_a_german_text():
    msgids = _extract_msgids()
    catalogue = _load_catalogue()

    # One msgid per kind of source, so that extraction cannot silently stop.
    assert {
        'Guest page',
        'Manage projector shows',
        'The address does not exist.',
        'Go to the page “%(name)s”',
        'Valid until %(time)s',
        '%(num)s screen',
    } <= msgids.keys()

    missing = [
        msgid
        for msgid, plural in msgids.items()
        if (message := catalogue.get(msgid)) is None
        or message.fuzzy
        or not all(_german_strings(message))
        # A plural call needs a plural entry.
        or (plural is not None and not message.pluralizable)
    ]

    assert missing == []


def test_placeholders_match():
    catalogue = _load_catalogue()

    wrong = {}
    for msgid, plural in _extract_msgids().items():
        message = catalogue.get(msgid)
        if message is None:
            continue

        expected = sorted(PLACEHOLDER.findall(plural or msgid))
        for string in _german_strings(message):
            if sorted(PLACEHOLDER.findall(string)) != expected:
                wrong[msgid] = string

    assert wrong == {}
