import ast
import collections
import pathlib
import re
from types import SimpleNamespace

from babel.messages.extract import extract_from_file
from babel.messages.pofile import read_po
import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    tournament_details_domain_service as details_service,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


_ROOT = pathlib.Path(__file__).resolve().parents[4]
_PO_PATH = _ROOT / 'byceps/translations/de/LC_MESSAGES/messages.po'
_MODULE = _ROOT / 'byceps/services/lan_tournament'
_ADMIN = _MODULE / 'blueprints/admin'
_ADMIN_TEMPLATES = _ADMIN / 'templates/admin/lan_tournament'
_SITE = _MODULE / 'blueprints/site'
_SITE_TEMPLATES = _SITE / 'templates/site/lan_tournament'
_OVERRIDES = (
    _ROOT / 'sites/genial-verplant/template_overrides/site/lan_tournament'
)
_BEHAVIOR = _ROOT / 'byceps/static/behavior'

_TEMPLATES = (
    _ADMIN_TEMPLATES / '_list_head.html',
    _ADMIN_TEMPLATES / '_list_pane.html',
    _ADMIN_TEMPLATES / '_participant_preview.html',
    _ADMIN_TEMPLATES / 'create_form.html',
    _ADMIN_TEMPLATES / 'drafts_for_party.html',
    _ADMIN_TEMPLATES / 'index.html',
    _ADMIN_TEMPLATES / 'templates_for_party.html',
    _SITE_TEMPLATES / '_tournament_details.html',
    _SITE_TEMPLATES / '_tournament_facts.html',
    _OVERRIDES / '_tournament_facts.html',
)

# Services and domain services: their msgids sit in `Err`, in
# `ValidationMessage` and in module constants, where no extractor looks.
_SERVICE_FILES = tuple(
    _MODULE / f'{name}.py'
    for name in (
        'editor_values',
        'text_validation',
        'tournament_config_document',
        'tournament_config_domain_service',
        'tournament_config_service',
        'tournament_details_domain_service',
        'tournament_domain_service',
        'tournament_draft_service',
        'tournament_image_repository',
        'tournament_service',
        'tournament_template_service',
    )
)

_PYTHON_FILES = (
    _ADMIN / 'forms.py',
    _ADMIN / 'views.py',
    _SITE / 'views.py',
    _MODULE / 'lan_tournament_view_helpers.py',
    *_SERVICE_FILES,
)

_KEYWORDS = {
    '_': None,
    'gettext': None,
    'lazy_gettext': None,
    'ngettext': (1, 2),
}

_PLACEHOLDER = re.compile(r'%\((\w+)\)[#0 +-]*\d*(?:\.\d+)?[a-zA-Z]')
_JS_LITERAL = r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_JS_CONCAT = rf'{_JS_LITERAL}(?:\s*\+\s*{_JS_LITERAL})*'

# Duplicate entries the catalogue had before the editor.
_OLD_DUPLICATES = frozenset(
    {'Finished', 'No ready matches.', 'Setup email templates', 'complete'}
)


def _extracted_msgids():
    """Return `{msgid: plural or None}` as Babel sees the files."""
    found = {}
    for path in (*_TEMPLATES, *_PYTHON_FILES):
        is_python = path.suffix == '.py'
        method = 'python' if is_python else 'jinja2.ext:babel_extract'
        options = (
            {}
            if is_python
            else {'extensions': 'jinja2.ext.i18n', 'silent': 'false'}
        )
        for _, message, _, _ in extract_from_file(
            method, path, keywords=_KEYWORDS, options=options
        ):
            if isinstance(message, tuple):
                singular, plural = message[0], message[1]
            else:
                singular, plural = message, None
            if singular:
                found[singular] = plural or found.get(singular)
    return found


def _string_constants(tree):
    constants = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value.value
    return constants


def _service_msgids():
    found = set()
    for path in _SERVICE_FILES:
        tree = ast.parse(path.read_text(encoding='utf-8'))
        constants = _string_constants(tree)
        found |= {
            value
            for name, value in constants.items()
            if name.endswith(('_ERROR', '_MSGID'))
        }
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ('Err', 'ValidationMessage')
                and node.args
            ):
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.add(arg.value)
            elif isinstance(arg, ast.Name) and arg.id in constants:
                found.add(constants[arg.id])
    return found


def _list_row_msgids():
    """Return the `*_msgid` values `build_list_row` can hand to a template."""
    found = set()
    for status in TournamentStatus:
        for contestant_type in ContestantType:
            for game_format in GameFormat:
                tournament = SimpleNamespace(
                    id=None,
                    contestant_type=contestant_type,
                    game_format=game_format,
                    elimination_mode=None,
                    tournament_status=status,
                    min_players_in_team=None,
                    max_players_in_team=None,
                    max_players=None,
                    max_teams=None,
                    start_time=None,
                )
                row = view_helpers.build_list_row(
                    tournament,
                    participant_counts={},
                    team_counts={},
                    mode_labels={},
                )
                found |= {
                    value
                    for key, value in row.items()
                    if key.endswith('msgid') and value
                }
    return found


def _js_strings(source):
    return ''.join(
        re.sub(r'\\(.)', r'\1', literal[1:-1])
        for literal in re.findall(_JS_LITERAL, source)
    )


def _js_msgids():
    schedule = (_BEHAVIOR / 'lan_tournament_schedule.js').read_text(
        encoding='utf-8'
    )
    admin_list = (_BEHAVIOR / 'lan_tournament_admin_list.js').read_text(
        encoding='utf-8'
    )
    found = {
        _js_strings(concat)
        for concat in re.findall(
            rf'\bvar (?:ESTIMATE|OVERRUN)_MSGID\s*=\s*({_JS_CONCAT})', schedule
        )
    }
    assert len(found) == 2
    found |= {
        _js_strings(concat)
        for concat in re.findall(rf'\bt\(\s*({_JS_CONCAT})', admin_list)
    }
    return found


@pytest.fixture(scope='module')
def wizard_msgids():
    """Return the msgids of the wizard strings, which need `gettext`."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(view_helpers, 'gettext', lambda msgid, **kwargs: msgid)
        return set(view_helpers.build_create_wizard_strings())


@pytest.fixture(scope='module')
def msgids(wizard_msgids):
    """Return every msgid of the editor, the list page and the public page."""
    found = _extracted_msgids()
    others = (
        _service_msgids()
        | set(details_service.PUBLIC_DETAIL_LABELS.values())
        | set(details_service.PUBLIC_DETAIL_CHOICE_LABELS.values())
        | {details_service.PUBLIC_DETAIL_FLAG_LABEL}
        | wizard_msgids
        | set(view_helpers._SIMULATION_MSGIDS)
        | _list_row_msgids()
        | _js_msgids()
    )
    for msgid in others:
        found.setdefault(msgid, None)
    return found


@pytest.fixture(scope='module')
def catalog():
    with _PO_PATH.open('rb') as f:
        return read_po(f, locale='de', abort_invalid=True)


def _placeholders(text):
    return set(_PLACEHOLDER.findall(text))


def _problem(catalog, msgid, plural):
    message = catalog.get(msgid)
    if message is None:
        # The wizard strings serve a plural form under its own key.
        message = next(
            (
                entry
                for entry in catalog
                if isinstance(entry.id, tuple) and entry.id[1] == msgid
            ),
            None,
        )
    if message is None:
        return 'missing'
    if message.fuzzy:
        return 'fuzzy'

    sources = message.id if isinstance(message.id, tuple) else (message.id,)
    if plural is not None and len(sources) == 1:
        return 'not plural'
    forms = message.string
    if isinstance(forms, str):
        forms = (forms,)
    if not all(forms):
        return 'empty'
    for source, form in zip(sources, forms, strict=True):
        if _placeholders(source) != _placeholders(form):
            return 'placeholders differ'
    return None


def _duplicate_msgids():
    text = _PO_PATH.read_text(encoding='utf-8')
    counts = collections.Counter()
    for block in re.split(r'\n\s*\n', text):
        msgid = re.search(r'^msgid ((?:".*"\n?)+)', block, re.MULTILINE)
        if msgid is None:
            continue
        context = re.search(r'^msgctxt (.*)$', block, re.MULTILINE)
        key = ''.join(re.findall(r'^"(.*)"$', msgid.group(1), re.MULTILINE))
        counts[context and context.group(1), key] += 1
    return {key for (_, key), count in counts.items() if count > 1}


def test_editor_msgids_have_german(msgids, catalog):
    problems = {
        msgid: problem
        for msgid, plural in msgids.items()
        if (problem := _problem(catalog, msgid, plural))
    }

    assert problems == {}
    assert _duplicate_msgids() <= _OLD_DUPLICATES


@pytest.mark.parametrize(
    'msgid',
    [
        # fmt: off
        'Grand-final reset',  # forms.py, lazy_gettext
        'The draft has been saved.',  # views.py
        'The draft does not exist anymore.',  # `Err` of a service
        'Best of must be 1, 3, 5 or 7.',  # error constant
        'Substitutes per team',  # public label
        'By skill rating',  # public choice
        'Registration closed',  # list row
        'Quick tournament set.',  # wizard strings
        'Up to %(minutes)s minutes past the planned end.',  # schedule JS
        'Matches per entrant',  # list page JS
        # fmt: on
    ],
)
def test_extraction_finds_known_msgids(msgids, msgid):
    assert msgid in msgids
