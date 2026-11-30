"""
tests.unit.sites.genial_verplant.test_lt_pages_contract
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re

import pytest

from tests.unit.sites.genial_verplant._tokens import (
    contrast,
    find_block,
    hex_to_rgb,
    load_token_sets,
    parse_blocks,
    SITE_DIR,
    split_selectors,
    strip_comments,
    STYLE_DIR,
)


OVERRIDES_DIR = SITE_DIR / 'template_overrides'
LAYOUT_TEMPLATE = OVERRIDES_DIR / 'layout' / 'site' / 'lan_tournament.html'
HOMEPAGE_TEMPLATE = OVERRIDES_DIR / 'site' / 'homepage' / 'index.html'

ACTIONS_CSS = STYLE_DIR / 'gv-lt-actions.css'
MATCH_CSS = STYLE_DIR / 'gv-lt-match.css'
LAYOUT_CSS = STYLE_DIR / 'gv-lt-layout.css'
NEW_SHEETS = (ACTIONS_CSS, MATCH_CSS, LAYOUT_CSS)
BRIDGE_CSS = STYLE_DIR / 'gv-lan-tournament.css'
CHROME_CSS = STYLE_DIR / 'gv-chrome.css'
CONTENT_CSS = STYLE_DIR / 'gv-content.css'
EVENT_CSS = STYLE_DIR / 'gv-services-event.css'
HOME_CSS = STYLE_DIR / 'gv-home.css'

BRIDGE = ':root[data-era] body.lt-dark'
BRIDGE_PREFIX = re.compile(r':root\[data-era\] body\.lt-dark(?![\w-])')
TOUCH_MEDIA = '@media (pointer: coarse), (max-width: 48rem)'
TOUCH_SIZES = {'2.75rem', '44px'}

TOKEN_SETS = load_token_sets()
HEX_COLOUR = re.compile(
    r'#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b'
)
STYLE_SHEET_LINK = re.compile(r'<link[^>]+href="[^"]*?style/([\w.-]+\.css)')
TRAILING_IS = re.compile(r'(?P<head>.*\S)\s+:is\((?P<members>.*)\)')


def _rel(path):
    return path.relative_to(SITE_DIR).as_posix()


def _stripped(path):
    return strip_comments(path.read_text(encoding='utf-8'))


def _media_ranges(css):
    """Return `(start, end, condition)` for every `@media` block in `css`."""
    ranges = []
    open_blocks = []
    start = 0
    for match in re.finditer(r'[{};]', css):
        char = match.group()
        if char == '{':
            prelude = ' '.join(css[start : match.start()].split())
            open_blocks.append((prelude, match.end()))
        elif char == '}' and open_blocks:
            prelude, opened = open_blocks.pop()
            if prelude.startswith('@media'):
                ranges.append((opened, match.start(), prelude))
        start = match.end()
    assert not open_blocks, 'unbalanced braces'
    return ranges


def _expand_is(selector):
    """Split a selector that ends in `:is(a, b)` into one per member."""
    match = TRAILING_IS.fullmatch(selector)
    if not match:
        return [selector]
    return [
        f'{match["head"]} {member}'
        for member in split_selectors(match['members'])
    ]


def _blocks(path, media=()):
    """Return the rule blocks of `path` inside exactly the `media` blocks.

    `parse_blocks` hands back the innermost block of an `@media` rule, so
    the condition is read from the text around the block. A trailing
    `:is(...)` is expanded: a grouped selector is found by its members.
    """
    css = _stripped(path)
    ranges = _media_ranges(css)
    blocks = []
    for selector, declarations, offset in parse_blocks(css):
        conditions = tuple(
            condition for lo, hi, condition in ranges if lo <= offset < hi
        )
        if conditions != media:
            continue
        alternatives = [
            expanded
            for part in split_selectors(selector)
            for expanded in _expand_is(part)
        ]
        blocks.append((', '.join(alternatives), declarations, offset))
    return blocks


def _check(declarations, expected):
    """Assert that `declarations` carries every `expected` value."""
    actual = {name: declarations.get(name) for name in expected}
    assert actual == expected


def _mix(first, second, first_share):
    """Mix two hex colours in sRGB, as `color-mix(in srgb, ...)` does."""
    channels = (
        round(a * first_share + b * (1 - first_share))
        for a, b in zip(hex_to_rgb(first), hex_to_rgb(second), strict=True)
    )
    return '#' + ''.join(f'{channel:02x}' for channel in channels)


# ---- scaffold -------------------------------------------------------------


def test_layout_links_new_sheets_after_bridge_in_order():
    linked = STYLE_SHEET_LINK.findall(LAYOUT_TEMPLATE.read_text('utf-8'))

    assert linked[-4:] == [
        'gv-lan-tournament.css',
        'gv-lt-actions.css',
        'gv-lt-match.css',
        'gv-lt-layout.css',
    ]
    assert linked.index('lan_tournament.css') < linked.index(
        'gv-lan-tournament.css'
    )
    assert linked.index('lan_tournament_bracket.css') < linked.index(
        'gv-lan-tournament.css'
    )


@pytest.mark.parametrize('path', NEW_SHEETS, ids=_rel)
def test_new_sheets_exist_and_are_brace_balanced(path):
    assert path.is_file()
    css = _stripped(path)
    depth = 0
    for char in re.findall(r'[{}]', css):
        depth += 1 if char == '{' else -1
        assert depth >= 0, 'closing brace without an opening one'

    assert depth == 0
    assert css.count('{') >= 3


@pytest.mark.parametrize('path', NEW_SHEETS, ids=_rel)
def test_new_sheets_use_no_hex_literals(path):
    hits = HEX_COLOUR.findall(_stripped(path))

    assert not hits


@pytest.mark.parametrize('path', NEW_SHEETS, ids=_rel)
def test_every_new_tournament_selector_has_bridge_prefix(path):
    blocks = parse_blocks(_stripped(path))
    stray = [
        alternative
        for selector, _, _ in blocks
        for alternative in split_selectors(selector)
        if not BRIDGE_PREFIX.match(alternative)
    ]

    assert len(blocks) >= 3
    assert not stray, '\n'.join(stray)


# ---- actions --------------------------------------------------------------

ENABLED_ONLY = ':not(:disabled):not(.is-disabled)'
PRIMARY_KEYS = [
    pytest.param(f'{BRIDGE} .button.color-primary{ENABLED_ONLY}', id='primary'),
    pytest.param(f'{BRIDGE} .subnav .button--current', id='current-tab'),
    pytest.param(
        f'{BRIDGE} .personal-tournaments .personal-match-actions'
        f' .button.color-primary{ENABLED_ONLY}',
        id='personal-open-match',
    ),
]


@pytest.mark.parametrize('selector', PRIMARY_KEYS)
def test_primary_button_uses_accent_tokens(selector):
    declarations = find_block(_blocks(ACTIONS_CSS), selector)

    _check(
        declarations,
        {
            'background-color': 'var(--accent)',
            'border-color': 'var(--accent)',
            'color': 'var(--on-accent)',
        },
    )


@pytest.mark.parametrize('state', [':hover', ':focus-visible'])
@pytest.mark.parametrize('selector', PRIMARY_KEYS)
def test_primary_button_hover_drops_the_module_filter(selector, state):
    declarations = find_block(_blocks(ACTIONS_CSS), selector + state)

    assert declarations['filter'] == 'none'
    assert declarations['background-color'].startswith(
        'color-mix(in srgb, var(--accent)'
    )


def test_primary_button_rules_exclude_the_disabled_state():
    primary_rules = [
        (alternative, declarations)
        for selector, declarations, _ in _blocks(ACTIONS_CSS)
        for alternative in split_selectors(selector)
        if '.color-primary' in alternative
    ]
    accent_pair = [
        selector
        for selector, declarations in primary_rules
        if declarations.get('background-color') == 'var(--accent)'
    ]
    hover_and_focus = [
        selector
        for selector, declarations in primary_rules
        if declarations.get('filter') == 'none'
    ]

    assert len(accent_pair) == 2
    assert any('.personal-match-actions' in s for s in accent_pair)
    assert len(hover_and_focus) == 4
    assert len(primary_rules) == 6
    for selector, _ in primary_rules:
        assert f'.color-primary{ENABLED_ONLY}' in selector, selector


@pytest.mark.parametrize('look', sorted(TOKEN_SETS))
def test_primary_button_pair_has_text_contrast(look):
    tokens = TOKEN_SETS[look]

    assert contrast(tokens['--on-accent'], tokens['--accent']) >= 4.5


@pytest.mark.parametrize('look', sorted(TOKEN_SETS))
def test_primary_button_hover_keeps_text_contrast(look):
    tokens = TOKEN_SETS[look]
    hover = find_block(
        _blocks(ACTIONS_CSS),
        f'{BRIDGE} .button.color-primary{ENABLED_ONLY}:hover',
    )
    mix = re.fullmatch(
        r'color-mix\(in srgb, var\(--accent\) (\d+)%, var\(--fg\)\)',
        hover['background-color'],
    )

    assert mix
    mixed = _mix(tokens['--accent'], tokens['--fg'], int(mix[1]) / 100)
    assert contrast(tokens['--on-accent'], mixed) >= 4.5


def test_personal_open_is_not_danger():
    values = [
        declarations['--personal-open']
        for _, declarations, _ in parse_blocks(_stripped(BRIDGE_CSS))
        if '--personal-open' in declarations
    ]

    assert values
    for value in values:
        assert '--lt-brand-danger' not in value
        assert '--bad' not in value
        assert value.startswith('var(--accent')


def test_tags_are_square_outlines():
    declarations = find_block(_blocks(ACTIONS_CSS), f'{BRIDGE} .tag')

    _check(
        declarations,
        {
            'background-color': 'transparent',
            'border': '1px solid currentColor',
            'border-radius': 'var(--radius-sm)',
            'font-family': 'var(--font-mono)',
        },
    )


# fmt: off
TAG_COLOURS = [
    ('color-success',  'var(--ok)'),
    ('color-warning',  'var(--warn)'),
    ('color-info',     'var(--info)'),
    ('color-danger',   'var(--bad)'),
    ('color-disabled', 'var(--muted)'),
]
# fmt: on


@pytest.mark.parametrize(('variant', 'colour'), TAG_COLOURS)
def test_tag_variants_only_set_the_text_colour(variant, colour):
    declarations = find_block(_blocks(ACTIONS_CSS), f'{BRIDGE} .tag.{variant}')

    assert declarations['color'] == colour
    assert not {'background', 'background-color'} & declarations.keys()


def test_withdrawn_tag_keeps_its_dashed_border():
    declarations = find_block(
        _blocks(ACTIONS_CSS), f'{BRIDGE} .tag.color-neutral'
    )

    assert declarations['border-style'] == 'dashed'


def test_icon_buttons_have_gap():
    declarations = find_block(
        _blocks(ACTIONS_CSS), f'{BRIDGE} .button:has(> .icon)'
    )

    _check(declarations, {'align-items': 'center', 'gap': '.5rem'})


# ---- match page and seeding board -----------------------------------------


def test_comment_form_overrides():
    blocks = _blocks(MATCH_CSS)

    _check(
        find_block(blocks, f'{BRIDGE} .comment-form textarea'),
        {
            'height': 'auto',
            'min-height': '6rem',
            'max-height': '14rem',
            'background': 'var(--s1)',
            'border-color': 'var(--line)',
        },
    )
    _check(
        find_block(
            blocks,
            f'{BRIDGE} .comment-form button[type="submit"]'
            ':not(.lt-default-submit)',
        ),
        {'margin-block': '.75rem 1.5rem'},
    )
    _check(
        find_block(blocks, f'{BRIDGE} .lt-orga-panel'),
        {'margin-top': '1.5rem'},
    )


def test_readiness_card_uses_the_site_line():
    declarations = find_block(_blocks(MATCH_CSS), f'{BRIDGE} .readiness-card')

    _check(
        declarations,
        {
            'border': '1px solid var(--line)',
            'border-radius': 'var(--radius)',
            'background': 'var(--s1)',
        },
    )


def test_score_submit_card_drops_gradient_and_shadow():
    blocks = _blocks(MATCH_CSS)
    card = find_block(blocks, f'{BRIDGE} .score-submit-card')

    _check(
        card,
        {
            'background': 'var(--s1)',
            'border': '1px solid var(--line)',
            'box-shadow': 'none',
        },
    )
    assert 'rgba(' not in card['background']
    assert 'gradient' not in card['background']
    _check(
        find_block(blocks, f'{BRIDGE} .score-submit-card::before'),
        {'display': 'none'},
    )
    _check(
        find_block(blocks, f'{BRIDGE} .score-submit-side'),
        {'border-color': 'var(--line)'},
    )
    _check(
        find_block(blocks, f'{BRIDGE} .score-submit-input'),
        {'background': 'var(--bg)', 'border-color': 'var(--ctl)'},
    )
    _check(
        find_block(blocks, f'{BRIDGE} .score-submit-input:focus-visible'),
        {'outline': '2px solid var(--accent-text)'},
    )


def test_match_sheet_has_no_rgba_or_gradient():
    css = _stripped(MATCH_CSS)

    assert 'rgba(' not in css
    assert 'rgb(' not in css
    assert 'gradient' not in css


def test_seeding_inverse_tokens_are_dark():
    declarations = find_block(_blocks(MATCH_CSS), f'{BRIDGE} .lt-seed-site')

    _check(
        declarations,
        {
            '--ls-inv-bg': 'var(--s2)',
            '--ls-inv-fg': 'var(--accent-text)',
            '--ls-soft': 'var(--muted)',
            '--ls-fill': 'var(--s1)',
            '--ls-info': 'var(--info)',
        },
    )
    for value in declarations.values():
        assert '--ls-ink' not in value
        assert '--lt-text' not in value
    # The status colours keep the bridge values.
    assert not {'--ls-ok', '--ls-warn', '--ls-err'} & declarations.keys()


# fmt: off
SEEDING_FLAT = [
    f'{BRIDGE} .lt-seed-site .lt-seed-panel',
    f'{BRIDGE} .lt-seed-site .lt-seed-chip.is-sel',
    f'{BRIDGE} .lt-seed-site .lt-seed-tchip.is-sel',
    f'{BRIDGE} .lt-seed-site .lt-seed-dlg',
]
# fmt: on


@pytest.mark.parametrize('selector', SEEDING_FLAT)
def test_seeding_board_drops_the_offset_shadows(selector):
    declarations = find_block(_blocks(MATCH_CSS), selector)

    assert declarations['box-shadow'] == 'none'


def test_seeding_panel_is_a_hairline_frame_with_a_mono_header():
    blocks = _blocks(MATCH_CSS)

    _check(
        find_block(blocks, f'{BRIDGE} .lt-seed-site .lt-seed-panel'),
        {'border': '1px solid var(--line)', 'border-radius': 'var(--radius)'},
    )
    _check(
        find_block(blocks, f'{BRIDGE} .lt-seed-site .lt-seed-ph'),
        {
            'font-family': 'var(--font-mono)',
            'text-transform': 'uppercase',
            'letter-spacing': '.08em',
        },
    )


# ---- layout ---------------------------------------------------------------


def test_tournament_body_fills_the_viewport():
    blocks = _blocks(LAYOUT_CSS)
    body = find_block(blocks, BRIDGE)

    _check(
        body,
        {
            'display': 'flex',
            'flex-direction': 'column',
            'min-height': '100dvh',
        },
    )
    # The vh line first is the fallback for browsers without dvh.
    assert re.search(
        r'min-height:\s*100vh;\s*min-height:\s*100dvh', _stripped(LAYOUT_CSS)
    )
    # The module clips overflow-x on this element; the seam must not replace it.
    assert not {'overflow', 'overflow-x', 'overflow-y'} & body.keys()
    _check(
        find_block(blocks, f'{BRIDGE} > main.main-content'),
        {'flex': '1 0 auto'},
    )


# fmt: off
SHRINKABLE = [
    '.table-scroll-wrap',
    '.content-wrapper .grid > .column',
    '.team-detail-shell',
    '.team-detail-shell > *',
    '.box',
]
# fmt: on


@pytest.mark.parametrize('selector', SHRINKABLE)
def test_grid_items_and_boxes_can_shrink_below_their_content(selector):
    declarations = find_block(_blocks(LAYOUT_CSS), f'{BRIDGE} {selector}')

    _check(declarations, {'min-width': '0', 'max-width': '100%'})


def test_table_wrappers_scroll_inside_and_do_not_widen_the_page():
    blocks = _blocks(LAYOUT_CSS)

    _check(
        find_block(blocks, f'{BRIDGE} .table-scroll-wrap'),
        {'overflow-x': 'auto', 'min-width': '0'},
    )
    for selector in ('.data-label', '.data-value'):
        _check(
            find_block(blocks, f'{BRIDGE} {selector}'),
            {'overflow-wrap': 'anywhere'},
        )


def test_unwrapped_tables_scroll_themselves_on_narrow_screens():
    narrow = _blocks(LAYOUT_CSS, ('@media (max-width: 40rem)',))
    declarations = find_block(
        narrow,
        f'{BRIDGE} table:is(.rr-standings, .hs-leaderboard)'
        ':not(.table-scroll-wrap *)',
    )

    _check(
        declarations,
        {'display': 'block', 'max-width': '100%', 'overflow-x': 'auto'},
    )


def test_head_subtitle_reads_as_body_text():
    declarations = find_block(
        _blocks(LAYOUT_CSS), f'{BRIDGE} header.head .dimmed'
    )

    _check(
        declarations,
        {
            'font-family': 'var(--font-body)',
            'font-size': '1rem',
            'text-transform': 'none',
            'letter-spacing': '0',
        },
    )


# ---- headings -------------------------------------------------------------

# Every selector needs a base rule that anchors the bar (position: relative)
# and an ::after rule that draws it.
TOURNAMENT_H1 = [
    pytest.param(f'{BRIDGE} .content-wrapper h1.title', id='content-title'),
    pytest.param(
        f'{BRIDGE} .content-wrapper header.head > h1.title', id='head-title'
    ),
    pytest.param(f'{BRIDGE} .gv-pagehead h1', id='pagehead'),
    pytest.param(f'{BRIDGE} .match-header h1', id='match-header'),
]
PAGE_TITLE = 'body[class*="page-"] .content-wrapper > h1.title'
# Core pages that set no current_page (the stock tourney index) have no
# page- class; tournament pages (lt-dark) get their title from LAYOUT_CSS.
STOCK_TITLE = (
    'body:not([class*="page-"]):not(.lt-dark) .content-wrapper > h1.title'
)
CORE_H1 = [
    pytest.param(PAGE_TITLE, id='page-title'),
    pytest.param(STOCK_TITLE, id='stock-page-title'),
    pytest.param(
        'body[class*="page-"] .content-wrapper > .login-component > h1.title',
        id='login',
    ),
    pytest.param(
        'body[class*="page-"] .content-wrapper'
        ' > .row.row--space-between > div > h1.title',
        id='user-groups-and-guest-servers',
    ),
    pytest.param(
        'body[class*="page-"] .content-wrapper'
        ' > nav.breadcrumbs + .news-item > h1.title',
        id='news-view',
    ),
    pytest.param(
        'body[class*="page-"] .user-profile .screenname > h1.title',
        id='user-profile',
    ),
]


def _assert_amber_rule(path, selector):
    blocks = _blocks(path)
    base = find_block(blocks, selector)
    bar = find_block(blocks, f'{selector}::after')

    assert base['border-bottom'].endswith('var(--line)')
    assert base['position'] == 'relative'
    _check(
        bar,
        {
            'background': 'var(--accent)',
            'content': '""',
            'height': '3px',
            'position': 'absolute',
            'width': '3.5rem',
        },
    )


@pytest.mark.parametrize('selector', TOURNAMENT_H1)
def test_h1_rule_selectors_cover_tournament_pages(selector):
    _assert_amber_rule(LAYOUT_CSS, selector)


@pytest.mark.parametrize('selector', CORE_H1)
def test_h1_rule_selectors_cover_login_profile_news_and_groups(selector):
    _assert_amber_rule(CONTENT_CSS, selector)


def test_stock_title_is_in_the_title_bar_and_hyphens_lists():
    blocks = _blocks(CONTENT_CSS)

    title = find_block(blocks, STOCK_TITLE)
    page_title = find_block(blocks, PAGE_TITLE)
    assert title == page_title
    _check(
        title,
        {
            'hyphens': 'auto',
            'overflow-wrap': 'anywhere',
            'position': 'relative',
            'text-shadow': 'var(--glow)',
        },
    )
    assert find_block(blocks, f'{STOCK_TITLE}::after') == find_block(
        blocks, f'{PAGE_TITLE}::after'
    )


def test_stock_title_rule_stays_off_tournament_pages():
    stock_selectors = [
        selector
        for block_selector, _, _ in _blocks(CONTENT_CSS)
        for selector in split_selectors(block_selector)
        if selector.startswith('body:not([class*="page-"])')
    ]

    # The title rule, its ::after bar and the hyphens rule.
    assert len(stock_selectors) == 3
    assert all(':not(.lt-dark)' in selector for selector in stock_selectors)


def test_match_title_runs_up_to_the_status_tag():
    declarations = find_block(_blocks(LAYOUT_CSS), f'{BRIDGE} .match-header h1')

    assert declarations['flex'] == '1 1 auto'


# ---- non-tournament pages -------------------------------------------------


def test_guest_server_row_wraps():
    blocks = _blocks(EVENT_CSS)

    _check(
        find_block(
            blocks,
            'body.page-guest_server .content-wrapper'
            ' > .row.row--space-between.block',
        ),
        {'flex-wrap': 'wrap', 'row-gap': '0.75rem'},
    )
    _check(
        find_block(
            blocks,
            'body.page-guest_server .row.row--space-between.block'
            ' .button-row.is-right-aligned .button',
        ),
        {'white-space': 'normal'},
    )


# fmt: off
TOUCH_RULES = [
    pytest.param(ACTIONS_CSS, f'{BRIDGE} .button', {}, id='module-buttons'),
    pytest.param(
        ACTIONS_CSS, f'{BRIDGE} .score-submit-actions .button', {},
        id='score-submit-buttons',
    ),
    pytest.param(
        ACTIONS_CSS, f'{BRIDGE} .comment-form button[type="submit"]', {},
        id='comment-submit',
    ),
    pytest.param(
        ACTIONS_CSS, f'{BRIDGE} .tournament-overview-toolbar .button', {},
        id='overview-toolbar',
    ),
    pytest.param(CHROME_CSS, '.head-row .btn', {}, id='header-keys'),
    pytest.param(CHROME_CSS, '.acct > summary', {}, id='account-menu'),
    pytest.param(
        CHROME_CSS, '.look-btn', {'width': '2.75rem'}, id='look-picker'
    ),
    pytest.param(
        CHROME_CSS, '.site-foot li a', {'display': 'inline-flex'},
        id='footer-links',
    ),
    pytest.param(
        CHROME_CSS, '.more', {'display': 'inline-flex'}, id='footer-more'
    ),
    pytest.param(
        EVENT_CSS, 'body .dashboard-item .continuative-link a',
        {'display': 'inline-flex'}, id='dashboard-card-link',
    ),
]
# fmt: on


@pytest.mark.parametrize(('path', 'selector', 'extra'), TOUCH_RULES)
def test_touch_target_rules_cover_header_footer_and_module_buttons(
    path, selector, extra
):
    declarations = find_block(_blocks(path, (TOUCH_MEDIA,)), selector)

    assert declarations['min-height'] in TOUCH_SIZES
    _check(declarations, extra)


@pytest.mark.parametrize('path', [ACTIONS_CSS, CHROME_CSS, EVENT_CSS], ids=_rel)
def test_touch_media_query_reaches_a_narrow_window_without_a_coarse_pointer(
    path,
):
    # A 360 px desktop window has no coarse pointer, so the width half of
    # the condition is what lifts the targets there.
    conditions = {
        condition for _, _, condition in _media_ranges(_stripped(path))
    }

    assert TOUCH_MEDIA in conditions
    assert 'pointer: coarse' in TOUCH_MEDIA
    assert 'max-width: 48rem' in TOUCH_MEDIA


# ---- sponsors -------------------------------------------------------------

MONO_SPONSORS = {'Inter-tech'}
SPONSOR_DARK_TILE = ':root:not([data-era="3"]) .sponsor'
SPONSOR_ENTRY = re.compile(r"'base':\s*'([^']+)'")


def test_mono_sponsors_are_flagged_and_no_tile_is_flagged_dark():
    template = HOMEPAGE_TEMPLATE.read_text(encoding='utf-8')
    entries = [
        line for line in template.splitlines() if SPONSOR_ENTRY.search(line)
    ]
    flagged = {
        SPONSOR_ENTRY.search(line)[1]
        for line in entries
        if re.search(r"'mono':\s*True", line)
    }

    assert len(entries) >= 12
    assert flagged == MONO_SPONSORS
    assert 'is-on-dark' not in template
    # StrictUndefined: the flag is optional, so it is read with .get().
    assert re.search(
        r"class=\"sponsor\{\{ ' is-mono' if s\.get\('mono'\)", template
    )
    assert not re.search(r'\bs\.mono\b', template)


def test_light_scheme_sponsor_flags_are_set_on_the_right_logos():
    template = HOMEPAGE_TEMPLATE.read_text(encoding='utf-8')
    entries = [
        line for line in template.splitlines() if SPONSOR_ENTRY.search(line)
    ]

    def flagged(flag):
        return {
            SPONSOR_ENTRY.search(line)[1]
            for line in entries
            if re.search(rf"'{flag}':\s*True", line)
        }

    assert flagged('ink') == {'hiscore', 'senchii', 'noctua'}
    assert flagged('dark') == {'voltcola', 'thermalgrizzly'}
    assert re.search(r"' is-ink' if s\.get\('ink'\)", template)
    assert re.search(r"' is-dark-tile' if s\.get\('dark'\)", template)
    assert not re.search(r'\bs\.(ink|dark)\b', template)


def test_home_css_defines_the_dark_sponsor_tile_outside_lan_99():
    blocks = _blocks(HOME_CSS)

    declarations = find_block(blocks, SPONSOR_DARK_TILE)
    assert declarations['color'] == 'white'
    assert 'background' in declarations
    # The caption in the tile follows the dark ground, not the light default.
    assert find_block(blocks, SPONSOR_DARK_TILE + ' span')['color']


def test_mono_sponsor_logos_are_drawn_as_white_silhouettes():
    declarations = find_block(_blocks(HOME_CSS), '.sponsor.is-mono img')

    assert declarations['filter'] == 'brightness(0) invert(1)'


SPONSOR_LIGHT = ':root[data-era="1"][data-theme="light"] .sponsor'


def test_owly_light_sponsor_tile_is_light_with_ink_silhouettes():
    blocks = _blocks(HOME_CSS)

    tile = find_block(blocks, SPONSOR_LIGHT)
    assert tile['color'] == 'black'
    assert 'white 92%' in tile['background']
    assert find_block(blocks, SPONSOR_LIGHT + ' span')['color']
    # White-on-white would hide Inter-Tech, so its silhouette is off here.
    assert (
        find_block(blocks, SPONSOR_LIGHT + '.is-mono img')['filter'] == 'none'
    )
    assert (
        find_block(blocks, SPONSOR_LIGHT + '.is-ink img')['filter']
        == 'brightness(0)'
    )


def test_owly_light_keeps_a_dark_tile_for_the_colour_logos():
    blocks = _blocks(HOME_CSS)

    tile = find_block(blocks, SPONSOR_LIGHT + '.is-dark-tile')
    assert tile['color'] == 'white'
    mix = re.fullmatch(
        r'color-mix\(in srgb, black (\d+)%, var\(--accent\)\)',
        tile['background'],
    )
    assert mix
    ground = _mix(
        '#000000', TOKEN_SETS['owly-light']['--accent'], int(mix[1]) / 100
    )
    assert contrast('#ffffff', ground) >= 4.5
    # The rule outranks the plain light tile by selector length.
    assert find_block(blocks, SPONSOR_LIGHT + '.is-dark-tile span')['color']


@pytest.mark.parametrize('look', ['owly-dark', 'owly-light', 'clan-2003'])
def test_dark_sponsor_tile_is_dark_in_every_look_but_lan_99(look):
    # The tile must not follow a surface token: --s2 is light grey in Owly
    # light, which would hide the light logos.
    background = find_block(_blocks(HOME_CSS), SPONSOR_DARK_TILE)['background']
    mix = re.fullmatch(
        r'color-mix\(in srgb, black (\d+)%, var\(--accent\)\)', background
    )

    assert mix
    tile = _mix('#000000', TOKEN_SETS[look]['--accent'], int(mix[1]) / 100)
    assert contrast('#ffffff', tile) >= 4.5


# ---- content --------------------------------------------------------------


def test_blockquote_rule_exists():
    declarations = find_block(
        _blocks(CONTENT_CSS), '.content-wrapper blockquote'
    )

    assert declarations['border-left'] == '3px solid var(--accent)'
    assert declarations['color'] == 'var(--muted)'
    assert declarations['margin-inline'] == '0'


def test_pull_quote_comes_after_the_blockquote_rule():
    # Equal specificity, so source order keeps the pull quote its own box.
    offsets = {
        selector: offset
        for block_selector, _, offset in parse_blocks(_stripped(CONTENT_CSS))
        for selector in split_selectors(block_selector)
    }

    assert (
        offsets['.content-wrapper blockquote'] < offsets['blockquote.pullquote']
    )


# ---- tokens ---------------------------------------------------------------


def test_tournament_pages_follow_the_colour_scheme():
    # The light scheme no longer remaps the site tokens back to dark for
    # tournament pages: they follow the scheme like every other page.
    blocks = parse_blocks(_stripped(BRIDGE_CSS))
    selectors = [selector for selector, _, _ in blocks]

    assert not any(':has(body.lt-dark)' in selector for selector in selectors)
    assert any(
        selector == ':root[data-era="1"][data-theme="light"] body.lt-dark'
        for selector in selectors
    )


def test_tournament_pages_share_the_ground_of_every_other_page():
    # The module paints .lt-dark with glows over a gradient. The bridge puts
    # the flat page colour and the look's optional image there instead.
    background = [
        declarations
        for selector, declarations, _ in parse_blocks(_stripped(BRIDGE_CSS))
        if selector == BRIDGE and 'background-color' in declarations
    ]

    assert len(background) == 1
    assert background[0]['background-color'] == 'var(--bg)'
    assert background[0]['background-image'] == 'var(--body-image, none)'
    assert background[0]['background-size'] == 'var(--body-image-size, auto)'
