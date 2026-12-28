"""
tests.integration.blueprints.site.genial_verplant.test_pizza_wording
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from pathlib import Path
import re

from babel.messages.extract import DEFAULT_KEYWORDS, extract_from_file
from babel.messages.pofile import read_po


ROOT = Path(__file__).resolve().parents[5]
PO_PATH = ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po'
TEMPLATES_DIR = (
    ROOT / 'sites/genial-verplant/template_overrides/site/pizza_delivery'
)
VIEWS_PATH = ROOT / 'byceps/services/pizza_delivery/blueprints/site/views.py'

OLD_WORDS = re.compile(
    'aufgerufen|essensausgabe|kantine|abholschein', re.IGNORECASE
)


def _msgids(path: Path) -> set[str]:
    method = 'python' if path.suffix == '.py' else 'jinja2.ext:babel_extract'
    keywords = {**DEFAULT_KEYWORDS, 'lazy_gettext': None}
    messages = extract_from_file(
        method, path, keywords=keywords, options={'silent': 'false'}
    )
    return {
        message[0] if isinstance(message, tuple) else message
        for _, message, _, _ in messages
    }


def test_german_pizza_texts_use_new_words():
    with PO_PATH.open('rb') as f:
        catalog = read_po(f, locale='de')

    templates = sorted(TEMPLATES_DIR.glob('*.html'))
    msgids = set().union(*map(_msgids, [*templates, VIEWS_PATH]))

    # Guard against an extraction that silently finds nothing.
    assert {
        'My pickup slip',
        '%(count)s number called',
        '%(number)s has already been called. Go to the food counter now.',
    } <= msgids

    offending = []

    for msgid in sorted(msgids):
        message = catalog.get(msgid)
        assert message is not None and message.string, msgid

        strings = message.string
        if isinstance(strings, str):
            strings = (strings,)
        offending += [s for s in strings if OLD_WORDS.search(s)]

    for path in templates:
        offending += [
            f'{path.name}: {line.strip()}'
            for line in path.read_text().splitlines()
            if OLD_WORDS.search(line)
        ]

    assert offending == []
