from pathlib import Path
import re

from jinja2 import Environment, FileSystemLoader, nodes
import pytest

from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


REPO_ROOT = Path(__file__).parents[4]
SITE_PATH = REPO_ROOT / 'sites' / 'genial-verplant'
STATIC_PATH = SITE_PATH / 'static'
TEMPLATE_PATH = SITE_PATH / 'template_overrides'
STYLE_PATH = STATIC_PATH / 'style'
DASHBOARD_CSS_PATH = (
    REPO_ROOT / 'byceps' / 'static' / 'style' / 'lan_tournament_dashboard.css'
)

# Lengths, weights, keywords and aliases of another dashboard token; every
# other value is taken to be a colour.
NOT_AN_OWN_COLOUR = re.compile(
    r'-?(\d*\.)?\d+(px|em|rem|%)?|none|var\(--ltd-[\w-]+\)'
)


# Templates that build a site file name at render time, with the number of
# such calls; `_find_computed_files` covers the names they can produce.
COMPUTED_FILE_CALLS = {
    'layout/base.html': 5,
    'site/homepage/index.html': 7,
}

# A load from another host: absolute or protocol-relative.
FOREIGN = r'(?:https?:)?//'
TEMPLATE_LOADS = [
    r'(?:\bsrc|\bsrcset|\bposter)\s*=\s*(?:"[^"]*?|\'[^\']*?)' + FOREIGN,
    r'<link\b[^>]*?\bhref\s*=\s*["\']?' + FOREIGN,
    r'url\(\s*["\']?' + FOREIGN,
    r'@import\s+["\']?' + FOREIGN,
]
STATIC_LOADS = [
    r'https?://(?!www\.w3\.org/)',
    r'(?:url\(|@import|["\'`])\s*//[\w-]',
]


PAGE_OVERRIDE_LIMIT = 27

# Templates and scripts that only run inside an area.
AREA_SOURCES = re.compile(
    r'site/(lan_tournament|menu_card|pizza_delivery)/|layout/_gv_tournament\.html'
    r'|gv-(tournament|bracket|pizza[\w-]*)\.js'
)
# The layout prints these only for a tournament or in its own blueprint.
AREA_ONLY_NAMES = {'gv-bp-', 'gv-tour', 'gv-tour-state'}
# Used outside the areas only on pages that load this sheet of their own.
PAGE_SHEET_NAMES = {
    'gv-fill': 'settings',
    'gv-post': 'topic',
    'gv-side': 'home',
}


def _read_templates() -> dict[str, str]:
    return {
        path.relative_to(TEMPLATE_PATH).as_posix(): path.read_text(
            encoding='utf-8'
        )
        for path in TEMPLATE_PATH.rglob('*.html')
    }


def _read_shell_sheets(env: Environment) -> list[str]:
    shell = env.parse(_read_templates()['layout/base.html'])
    return [
        item.value
        for loop in shell.find_all(nodes.For)
        if loop.target.name == 'gv_sheet'
        for item in loop.iter.items
    ]


def _find_computed_files(env: Environment) -> set[str]:
    data = env.get_template('layout/_gv_data.html').module.gv_data
    sheets = _read_shell_sheets(env)
    assert sheets and data['partners'] and data['hero'] and data['album']
    assert data['subpage_sheets']

    return {
        *(f'style/gv-{sheet}.css' for sheet in sheets),
        *(
            f'style/gv-{sheet}.css'
            for names in data['subpage_sheets'].values()
            for sheet in names
        ),
        *(
            f'images/band-{name}-{width}.webp'
            for name in data['band_photos'].values()
            for width in (960, 1600)
        ),
        *(
            f'images/{photo["base"]}-{variant}.webp'
            for photo in data['hero']
            for variant in ('mobile', '1280', '1920')
        ),
        *(shot['file'] for shot in data['album']),
        *(
            f'partners/{partner["base"]}_{width}.webp'
            for partner in data['partners']
            for width in (167, 334)
        ),
    }


def _read_tokens() -> dict[str, str]:
    css = (STYLE_PATH / 'gv-base.css').read_text(encoding='utf-8')
    root = re.search(r'^:root \{(.*?)^\}', css, re.DOTALL | re.MULTILINE)
    return dict(re.findall(r'(--[\w-]+):\s*([^;]+);', root.group(1)))


def _resolve(tokens: dict[str, str], value: str) -> tuple[float, ...]:
    """Turn a hex, `var()` or two-colour sRGB `color-mix()` value into RGB."""
    if match := re.fullmatch(r'var\((--[\w-]+)\)', value):
        return _resolve(tokens, tokens[match.group(1)])

    if match := re.fullmatch(
        r'color-mix\(in srgb, (var\(--[\w-]+\)) (\d+)%, (var\(--[\w-]+\))\)',
        value,
    ):
        share = int(match.group(2)) / 100
        first = _resolve(tokens, match.group(1))
        second = _resolve(tokens, match.group(3))
        return tuple(
            a * share + b * (1 - share)
            for a, b in zip(first, second, strict=True)
        )

    assert re.fullmatch(r'#[0-9a-f]{6}', value), value
    return tuple(int(value[i : i + 2], 16) for i in (1, 3, 5))


def _luminance(rgb: tuple[float, ...]) -> float:
    def linear(channel: float) -> float:
        c = channel / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    high, low = sorted([_luminance(a), _luminance(b)], reverse=True)
    return (high + 0.05) / (low + 0.05)


SURFACES = ['base', 'paper', 'panel', 'raise']
STATES = {'ok': 'success', 'warn': 'warning', 'err': 'danger', 'info': 'info'}

# fmt: off
FIXED_TEXT_PAIRS = [
    ('--gv-ink',          '--gv-header'),
    ('--gv-sub',          '--gv-header'),
    ('--gv-lead',         '--gv-base'),
    ('--gv-on-orange',    '--gv-orange'),
    ('--gv-on-orange',    '--gv-orange-hi'),
    ('--gv-cream-ink',    '--gv-cream'),
    ('--gv-cream-accent', '--gv-cream'),
]
# fmt: on

TEXT_PAIRS = [
    *[
        (f'--gv-{colour}', f'--gv-{surface}')
        for colour in ['ink', 'sub', 'orange', *STATES]
        for surface in SURFACES
    ],
    *FIXED_TEXT_PAIRS,
    *[
        (f'--gv-{colour}', f'--color-{name}-light')
        for colour, name in STATES.items()
    ],
    *[('--gv-ink', f'--color-{name}-light') for name in STATES.values()],
    ('--gv-ink', '--color-disabled-light'),
]

UI_PAIRS = [
    *[
        (f'--gv-{colour}', f'--gv-{surface}')
        for colour in ['line-ui', 'focus', 'orange']
        for surface in SURFACES
    ],
    ('--gv-focus', '--gv-header'),
    ('--gv-cream-focus', '--gv-cream'),
]


@pytest.mark.parametrize(
    ('foreground', 'background', 'minimum'),
    [(fg, bg, 4.5) for fg, bg in TEXT_PAIRS]
    + [(fg, bg, 3.0) for fg, bg in UI_PAIRS],
)
def test_token_contrast(foreground, background, minimum):
    tokens = _read_tokens()

    ratio = _contrast(
        _resolve(tokens, f'var({foreground})'),
        _resolve(tokens, f'var({background})'),
    )

    assert ratio >= minimum, f'{foreground} on {background}: {ratio:.2f}:1'


def test_only_the_head_stamp_is_hidden():
    css = (STYLE_PATH / 'gv-lan-tournament.css').read_text(encoding='utf-8')
    hidden = re.findall(r'([^{}]+)\{\s*display: none;', css)
    selectors = [
        selector.strip()
        for group in hidden
        for selector in group.split(',')
        if '.ov-stamp' in selector
    ]

    assert selectors == ['.gv-tour .gv-copy .ov-head .ov-stamp']


@pytest.mark.parametrize('status', TournamentStatus)
def test_state_badge_contrast(status):
    css = (STYLE_PATH / 'gv-lan-tournament.css').read_text(encoding='utf-8')
    tokens = _read_tokens() | dict(
        re.findall(r'(--gv-state-[\w-]+):\s*(#[0-9a-f]{6});', css)
    )
    slug = re.search(
        rf"'{status.name}': \(_\('[^']+'\), '(\w+)'\)",
        (TEMPLATE_PATH / 'layout/_gv_tournament.html').read_text(
            encoding='utf-8'
        ),
    ).group(1)

    ratio = _contrast(
        _resolve(tokens, 'var(--gv-state-ink)'),
        _resolve(tokens, f'var(--gv-state-{slug})'),
    )

    assert f'--gv-state: var(--gv-state-{slug});' in css
    assert ratio >= 4.5, f'{slug}: {ratio:.2f}:1'


@pytest.mark.parametrize('surface', SURFACES)
@pytest.mark.parametrize('tone', range(8))
def test_badge_tone_contrast(tone, surface):
    css = (STYLE_PATH / 'gv-lan-tournament.css').read_text(encoding='utf-8')
    tokens = _read_tokens() | dict(
        re.findall(r'(--gv-tone-\d):\s*([^;]+);', css)
    )
    share = re.search(
        r'color-mix\(in srgb, var\(--gv-tone\) (\d+)%, transparent\)', css
    ).group(1)
    name = f'var(--gv-tone-{tone})'

    ratio = _contrast(
        _resolve(tokens, name),
        _resolve(
            tokens,
            f'color-mix(in srgb, {name} {share}%, var(--gv-{surface}))',
        ),
    )

    assert f'.lt-badge[data-tone="{tone}"]' in css
    assert ratio >= 3.0, f'tone {tone} on {surface}: {ratio:.2f}:1'


def test_all_dashboard_colour_tokens_are_repointed():
    module_css = DASHBOARD_CSS_PATH.read_text(encoding='utf-8')
    site_css = (STYLE_PATH / 'gv-lan-orga.css').read_text(encoding='utf-8')
    block = re.search(
        r'^\.lt-dashboard\.is-site \{(.*?)^\}',
        site_css,
        re.DOTALL | re.MULTILINE,
    )

    colour_tokens = {
        name
        for name, value in re.findall(r'(--ltd-[\w-]+):\s*([^;]+);', module_css)
        if not NOT_AN_OWN_COLOUR.fullmatch(value.strip())
    }
    repointed = set(re.findall(r'(--ltd-[\w-]+):', block.group(1)))

    assert {'--ltd-bg', '--ltd-ink', '--ltd-ready'} <= colour_tokens
    assert not colour_tokens - repointed


def test_referenced_site_files_exist():
    env = Environment(loader=FileSystemLoader(TEMPLATE_PATH), autoescape=True)
    literal = set()
    computed_calls = {}
    for name, source in _read_templates().items():
        for call in env.parse(source).find_all(nodes.Call):
            if getattr(call.node, 'name', None) != 'url_for_site_file':
                continue
            if isinstance(call.args[0], nodes.Const):
                literal.add(call.args[0].value)
            else:
                computed_calls[name] = computed_calls.get(name, 0) + 1

    referenced = {STATIC_PATH / file for file in literal}
    referenced |= {STATIC_PATH / file for file in _find_computed_files(env)}
    stylesheet_urls = {
        sheet.parent / url.split('?')[0].split('#')[0]
        for sheet in STATIC_PATH.rglob('*.css')
        for url in re.findall(
            r'url\(\s*["\']?([^"\')]+)', sheet.read_text(encoding='utf-8')
        )
        if not url.startswith(('data:', '#'))
    }

    assert computed_calls == COMPUTED_FILE_CALLS
    assert literal and stylesheet_urls
    assert not {
        str(path) for path in referenced | stylesheet_urls if not path.is_file()
    }


def test_no_foreign_hosts_in_static_and_no_party_number_in_templates():
    templates = _read_templates()
    static = {
        path.relative_to(STATIC_PATH).as_posix(): path.read_text(
            encoding='utf-8'
        )
        for pattern in ('*.css', '*.js')
        for path in STATIC_PATH.rglob(pattern)
    }

    assert templates and static
    assert not [
        (name, match.group())
        for sources, patterns in [
            (templates, TEMPLATE_LOADS),
            (static, STATIC_LOADS),
        ]
        for name, source in sources.items()
        for pattern in patterns
        for match in re.finditer(pattern, source, re.IGNORECASE)
    ]
    assert not [
        (name, match.group())
        for name, source in templates.items()
        for match in re.finditer(r'\b37\b|\bgv-?37\b', source, re.IGNORECASE)
    ]


def _rules(sheet: str) -> list[tuple[str, str]]:
    css = (STYLE_PATH / sheet).read_text(encoding='utf-8')
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    return [
        (' '.join(selector.split()), ' '.join(body.split()))
        for selector, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css)
    ]


def test_figure_pictures_keep_their_ratio():
    assert (
        ':where(.gv-bp-page .gv-copy) figure img',
        'max-width: 100%; height: auto;',
    ) in _rules('gv-content.css')


def test_live_blocks_follow_the_party_phase():
    rules = dict(_rules('gv-content.css'))

    assert rules['.gv-lan-off'].startswith('display: none;')
    assert (
        rules[
            "body[data-gv-phase='before'] .gv-live, "
            "body[data-gv-phase='over'] .gv-live"
        ]
        == 'display: none;'
    )
    assert rules[
        "body[data-gv-phase='before'] .gv-lan-off, "
        "body[data-gv-phase='over'] .gv-lan-off"
    ].startswith('display: block;')


def test_page_override_limit():
    overrides = [
        name
        for name, source in _read_templates().items()
        if re.search(r'extends\s+["\']layout/base(_auto)?\.html["\']', source)
    ]

    assert 'site/homepage/index.html' in overrides
    assert len(overrides) <= PAGE_OVERRIDE_LIMIT, sorted(overrides)


def _defined_classes(sheets: list[str]) -> set[str]:
    return {
        name
        for sheet in sheets
        for selector, _ in _rules(f'gv-{sheet}.css')
        for name in re.findall(r'\.(gv-[\w-]+)', selector)
    }


def test_shared_classes_live_in_common_sheets():
    env = Environment(loader=FileSystemLoader(TEMPLATE_PATH), autoescape=True)
    areas = env.get_template('layout/_gv_data.html').module.gv_data[
        'sheet_areas'
    ]
    sheets = _read_shell_sheets(env)
    area = _defined_classes([name for name in sheets if name in areas])
    common = _defined_classes([name for name in sheets if name not in areas])
    for name, sheet in PAGE_SHEET_NAMES.items():
        assert name in _defined_classes([sheet]), name
    sources = _read_templates() | {
        path.relative_to(SITE_PATH).as_posix(): path.read_text(encoding='utf-8')
        for folder, pattern in [(STATIC_PATH, '*.js'), ('content', '*.html')]
        for path in (SITE_PATH / folder).rglob(pattern)
    }

    used = {
        (match[1], bool(match[2]) or match[1].endswith('-'))
        for name, source in sources.items()
        if not AREA_SOURCES.search(name)
        for match in re.finditer(r'(?<![\w-])(gv-[\w-]+)(\{\{)?', source)
        if match[1] not in AREA_ONLY_NAMES
    }
    needed = {
        defined
        for name, is_prefix in used
        for defined in area
        if defined == name or (is_prefix and defined.startswith(name))
    }

    assert {'gv-stamp', 'gv-sr'} <= {name for name, _ in used}
    missing = needed - common - set(PAGE_SHEET_NAMES)
    assert area and not missing, sorted(missing)


def test_tournament_macros_stay_in_their_area():
    importers = {
        name
        for name, source in _read_templates().items()
        if '_gv_tournament.html' in source
        and not name.startswith('site/lan_tournament/')
    }

    # The layout calls them only for a tournament.
    assert importers == {'layout/base.html'}


def test_sheet_areas_name_known_sheets_and_blueprints():
    env = Environment(loader=FileSystemLoader(TEMPLATE_PATH), autoescape=True)
    areas = env.get_template('layout/_gv_data.html').module.gv_data[
        'sheet_areas'
    ]
    blueprints = {
        name
        for path in (REPO_ROOT / 'byceps/services').glob(
            '*/blueprints/site/views.py'
        )
        for name in re.findall(
            r"create_blueprint\(\s*'(\w+)'", path.read_text(encoding='utf-8')
        )
    }

    assert areas
    assert set(areas) <= set(_read_shell_sheets(env))
    assert set(areas.values()) <= blueprints
