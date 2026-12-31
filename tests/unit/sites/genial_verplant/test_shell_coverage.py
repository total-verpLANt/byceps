"""
tests.unit.sites.genial_verplant.test_shell_coverage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from pathlib import Path
import re
from types import SimpleNamespace

from jinja2 import (
    ChoiceLoader,
    DictLoader,
    Environment,
    FileSystemLoader,
    StrictUndefined,
    nodes,
)
import pytest

from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


ROOT = Path(__file__).parents[4]
SITE_TEMPLATES = ROOT / 'sites' / 'genial-verplant' / 'template_overrides'
SHELL = 'layout/base.html'
ICONS = SITE_TEMPLATES / 'layout' / '_gv_icons.html'

STATE_SLUGS = {
    TournamentStatus.DRAFT: 'draft',
    TournamentStatus.REGISTRATION_OPEN: 'open',
    TournamentStatus.REGISTRATION_CLOSED: 'closed',
    TournamentStatus.ONGOING: 'ongoing',
    TournamentStatus.PAUSED: 'paused',
    TournamentStatus.COMPLETED: 'completed',
    TournamentStatus.CANCELLED: 'cancelled',
}

# The only `extends` with a computed name; a site renders the second branch.
DYNAMIC_EXTENDS = {'layout/base_auto.html': SHELL}

STANDALONE_DOCUMENTS = {
    'common/guest_server/view_printable_card.html',
    'site/lan_tournament/projector/screen.html',
    'site/menu_card/screen.html',
    'site/pizza_delivery/beamershow.html',
    'site/projector/message.html',
    'site/projector/show.html',
    'site/ticketing/view_printable_html.html',
}


def find_blueprint_template_dirs() -> list[Path]:
    return sorted(
        path
        for scope in ('site', 'common')
        for path in ROOT.glob(
            f'byceps/services/**/blueprints/{scope}/templates'
        )
    )


def create_loader(pages: dict[str, str] | None = None) -> ChoiceLoader:
    """Resolve templates like the site does: overrides before blueprints."""
    return ChoiceLoader(
        [
            DictLoader(pages or {}),
            FileSystemLoader(SITE_TEMPLATES),
            FileSystemLoader(find_blueprint_template_dirs()),
        ]
    )


def create_request_globals(**overrides) -> SimpleNamespace:
    values = {
        'party': None,
        'user': SimpleNamespace(authenticated=False),
        'site': SimpleNamespace(is_intranet=False),
        'app_mode': SimpleNamespace(is_admin=lambda: False),
    }
    return SimpleNamespace(**(values | overrides))


def render(name: str, pages: dict[str, str] | None = None, **context) -> str:
    env = Environment(
        loader=create_loader(pages),
        autoescape=True,
        undefined=StrictUndefined,
    )
    env.filters['dateformat'] = lambda value, pattern: (
        f'{value:%d.%m.%Y}[{pattern}]'
    )
    env.filters['timeformat'] = lambda value, pattern: (
        f'{value:%H:%M}[{pattern}]'
    )
    env.globals.update(
        {
            '_': lambda msgid: msgid,
            'g': create_request_globals(),
            'get_flashed_messages': lambda: [],
            'get_nav_menu_items': lambda menu_name: [],
            'url_for': lambda endpoint, **kwargs: (
                f'/{endpoint}/{kwargs.get("filename", "")}'
            ),
            'url_for_site_file': lambda filename: f'/site/{filename}',
        }
    )
    return env.get_template(name).render(**context)


def page(body: str, head: str = '') -> dict[str, str]:
    return {
        'page.html': (
            "{% extends 'layout/base.html' %}"
            + head
            + '{% block body %}'
            + body
            + '{% endblock %}'
        )
    }


def find_parents(env: Environment, name: str) -> list[str]:
    """Return the names of the templates `name` extends, as written."""
    source, _, _ = env.loader.get_source(env, name)
    parents = []
    for node in env.parse(source).find_all(nodes.Extends):
        if isinstance(node.template, nodes.Const):
            parents.append(node.template.value)
        else:
            assert name in DYNAMIC_EXTENDS, f'{name}: dynamic extends'
            parents.append(DYNAMIC_EXTENDS[name])
    return parents


def reaches_shell(env: Environment, name: str) -> bool:
    if name == SHELL:
        return True

    parents = find_parents(env, name)
    return bool(parents) and all(reaches_shell(env, p) for p in parents)


CLUB_KICKER = (
    '<p class="gv-kicker"><a href="/verein">total verpLANt e.V.</a></p>'
)


def find_kickers(html: str) -> list[str]:
    return re.findall(r'<p class="gv-kicker">.*?</p>', html, re.DOTALL)


def find_headings(html: str) -> list[str]:
    return re.findall(r'<h1[\s>].*?</h1>', html, re.DOTALL)


@pytest.mark.parametrize('quote', ['"', "'"])
def test_shell_lifts_title_once(quote):
    calls = []
    pages = page(
        f'<div><h1 class={quote}title{quote}>Board {{{{ count() }}}}</h1></div>'
        '<p>content</p>'
    )

    html = render('page.html', pages, count=lambda: calls.append(1) or '')

    assert calls == [1]
    assert find_headings(html) == ['<h1 class="gv-band-title">Board </h1>']
    assert '<div></div><p>content</p>' in html


def test_shell_keeps_untitled_heading():
    pages = page(
        '<h1>A vs. B</h1>', head="{% set page_title = ['Match', 'Cup'] %}"
    )

    html = render('page.html', pages)

    assert '<p class="gv-band-title">Match</p>' in html
    assert find_headings(html) == ['<h1>A vs. B</h1>']


def test_shell_escapes_hostile_title():
    pages = page(
        '<h1 class="title">{{ topic }}</h1>',
        head='{% set page_title = topic %}',
    )

    html = render('page.html', pages, topic='x</h1><script>alert(1)</script>')

    assert '<script>alert' not in html
    escaped = 'x&lt;/h1&gt;&lt;script&gt;alert(1)&lt;/script&gt;'
    assert find_headings(html) == [f'<h1 class="gv-band-title">{escaped}</h1>']


def test_shell_renders_without_party_and_stats():
    html = render('error/not_found.html')

    assert find_headings(html) == [
        '<h1 class="gv-band-title">Page Not Found</h1>'
    ]
    assert 'gv-layout--wide' in html
    assert find_kickers(html) == [CLUB_KICKER]
    assert 'data-starts' not in html
    assert 'aria-controls="gv-community"' not in html
    assert 'href="/authn_login.log_in_form/"' in html
    assert 'data-action="log-out"' not in html


def test_shell_renders_party_rail_and_account_menu():
    party = SimpleNamespace(
        title='genial <verpLANt>',
        starts_at=datetime(2027, 4, 2, 15, 0),
        ends_at=datetime(2027, 4, 4, 8, 0),
    )
    user = SimpleNamespace(
        authenticated=True,
        id='u1',
        as_user=lambda: SimpleNamespace(
            deleted=False, screen_name='<b>Eule</b>'
        ),
    )
    item = SimpleNamespace(
        target='/board', label='<Forum>', current_page_id='board'
    )
    pages = page(
        '<h1 class="title">Board</h1>',
        head=(
            "{% set current_page = 'board' %}"
            '{% block subnav %}<nav>rail</nav>{% endblock %}'
        ),
    )

    html = render(
        'page.html',
        pages,
        g=create_request_globals(party=party, user=user),
        get_nav_menu_items=lambda menu_name: [item],
    )

    assert '<div class="gv-rail"><nav>rail</nav></div>' in html
    assert 'data-starts="2027-04-02T15:00:00Z"' in html
    assert find_kickers(html) == [CLUB_KICKER]
    assert '&lt;b&gt;Eule&lt;/b&gt;' in html
    assert '<b>Eule' not in html
    assert '<a href="/board" aria-current="page">&lt;Forum&gt;</a>' in html
    assert 'aria-controls="gv-community"' in html
    assert 'data-action="log-out"' in html


@pytest.mark.parametrize(
    ('current_page', 'blueprint', 'expected'),
    [
        ('page_faq', 'page', 'faq'),
        ('page_impressum', 'page', 'publikum'),
        ('', 'lan_tournament', 'turniere'),
        ('tournaments', 'lan_tournament', 'turniere'),
        ('', None, 'halle'),
    ],
)
def test_shell_picks_band_photo(current_page, blueprint, expected):
    pages = page(
        '<h1 class="title">x</h1>',
        head=f"{{% set current_page = '{current_page}' %}}",
    )

    html = render(
        'page.html', pages, request=SimpleNamespace(blueprint=blueprint)
    )

    band = re.search(r'<div class="gv-band">\s*<img [^>]*>', html).group()
    assert set(re.findall(r'images/band-([\w-]+)-\d+\.webp', band)) == {
        expected
    }


def test_shell_leaves_homepage_without_band():
    pages = page(
        '<h1 class="title">Start</h1>',
        head="{% set current_page = 'homepage' %}",
    )

    html = render('page.html', pages)

    assert 'gv-band' not in html
    assert 'gv-layout' not in html
    assert find_headings(html) == ['<h1 class="title">Start</h1>']
    assert 'gv-home.css' in html
    assert 'gv-home.js' in html


@pytest.mark.parametrize(
    ('current_page', 'context', 'marked'),
    [
        ('page_lan', {'has_seating_plan': lambda: False}, True),
        ('page_lan', {'has_seating_plan': lambda: True}, False),
        ('page_lan', {}, False),
        ('page_faq', {'has_seating_plan': lambda: False}, False),
    ],
)
def test_shell_marks_missing_seating_plan_on_lan_page(
    current_page, context, marked
):
    pages = page(
        '<h1 class="title">x</h1>',
        head=f"{{% set current_page = '{current_page}' %}}",
    )

    html = render('page.html', pages, **context)

    body = re.search(r'<body [^>]*>', html).group()
    assert ('data-gv-seating="none"' in body) == marked
    assert ('data-gv-seating' in body) == marked


def create_tournament(**overrides) -> SimpleNamespace:
    values = {
        'name': 'Rocket Cup',
        'game': 'Rocket League',
        'category': SimpleNamespace(label='Fun tournaments'),
        'start_time': datetime(2027, 4, 2, 20, 0),
        'tournament_status': SimpleNamespace(name='ONGOING'),
    }
    return SimpleNamespace(**(values | overrides))


def render_tournament_page(
    body: str, tournament, blueprint: str = 'lan_tournament', head: str = ''
) -> str:
    return render(
        'page.html',
        page(body, head=head),
        tournament=tournament,
        request=SimpleNamespace(blueprint=blueprint),
    )


def test_shell_shows_tournament_name_in_band():
    html = render_tournament_page(
        '<h1 class="title">Teams</h1><p>list</p>', create_tournament()
    )

    assert find_headings(html) == ['<h1 class="gv-band-title">Rocket Cup</h1>']
    assert '<h2 class="gv-page-title">Teams</h2><p>list</p>' in html
    kicker = re.search(r'<p class="gv-kicker">.*?</p>', html).group()
    assert 'href="/lan_tournament.index/"' in kicker
    assert 'href="#gv-i-back"' in kicker
    assert kicker.endswith('<span>/</span>Rocket League</p>')
    state = re.search(
        r'<div class="gv-copy">\s*<div class="gv-tour-state">.*?</div>',
        html,
        re.DOTALL,
    ).group()
    assert '02.04.2027[EE] · 20:00[short]' in state
    assert '<span class="gv-state gv-state--ongoing">' in state
    assert '<b>Ongoing</b></span>' in state
    assert '<body class="page- gv-bp-lan_tournament gv-tour">' in html


def test_shell_drops_page_title_that_repeats_the_tournament_name():
    html = render_tournament_page(
        '<h1 class="title">{{ tournament.name }}</h1>',
        create_tournament(name="Owl's <Cup>", game=None, start_time=None),
    )

    assert find_headings(html) == [
        '<h1 class="gv-band-title">Owl&#39;s &lt;Cup&gt;</h1>'
    ]
    assert 'gv-page-title' not in html
    assert '<span>/</span>Fun tournaments</p>' in html
    state = re.search(r'<div class="gv-tour-state">.*?</div>', html, re.DOTALL)
    assert 'gv-state' in state.group()
    assert '·' not in state.group()


@pytest.mark.parametrize(
    ('status', 'slug'),
    [
        (None, 'draft'),
        *[(status.name, STATE_SLUGS[status]) for status in TournamentStatus],
    ],
)
def test_every_tournament_status_has_a_badge_with_icon(status, slug):
    tournament_status = SimpleNamespace(name=status) if status else None

    html = render_tournament_page(
        '<h1 class="title">x</h1>',
        create_tournament(tournament_status=tournament_status),
    )

    badge = re.search(
        rf'<span class="gv-state gv-state--{slug}">.*?</span>', html
    ).group()
    assert f'href="#gv-i-state-{slug}"' in badge
    assert re.search(r'<b>[^<]+</b>', badge)
    assert f'<symbol id="gv-i-state-{slug}"' in ICONS.read_text(
        encoding='utf-8'
    )


def test_shell_keeps_plain_heading_of_a_match_page():
    html = render_tournament_page('<h1>A vs. B</h1>', create_tournament())

    assert '<p class="gv-band-title">Rocket Cup</p>' in html
    assert find_headings(html) == ['<h1>A vs. B</h1>']


def test_shell_escapes_hostile_tournament_name():
    hostile = 'x</h1><script>alert(1)</script>'

    html = render_tournament_page(
        '<h1 class="title">{{ tournament.name }}</h1>',
        create_tournament(name=hostile, game=hostile),
    )
    html_with_title = render(
        'page.html',
        page('<h1 class="title">{{ topic }}</h1>'),
        tournament=create_tournament(name=hostile),
        topic=hostile,
        request=SimpleNamespace(blueprint='lan_tournament'),
    )

    escaped = 'x&lt;/h1&gt;&lt;script&gt;alert(1)&lt;/script&gt;'
    for output in (html, html_with_title):
        assert '<script>alert' not in output
        assert find_headings(output) == [
            f'<h1 class="gv-band-title">{escaped}</h1>'
        ]
    assert f'<span>/</span>{escaped}</p>' in html


def test_shell_ignores_tournament_of_other_blueprints():
    html = render_tournament_page(
        '<h1 class="title">News</h1>', create_tournament(), blueprint='news'
    )

    assert find_headings(html) == ['<h1 class="gv-band-title">News</h1>']
    assert '<body class="page- gv-bp-news">' in html
    assert 'gv-tour-state' not in html
    assert 'gv-page-title' not in html
    assert 'Rocket Cup' not in html


def create_party() -> SimpleNamespace:
    return SimpleNamespace(
        title='genial <verpLANt>',
        starts_at=datetime(2027, 4, 2, 15, 0),
        ends_at=datetime(2027, 4, 4, 8, 0),
    )


def render_kind_page(current_page: str, blueprint: str, **context) -> str:
    return render(
        'page.html',
        page(
            '<h1 class="title">x</h1>',
            head=f"{{% set current_page = '{current_page}' %}}",
        ),
        g=create_request_globals(party=create_party()),
        request=SimpleNamespace(blueprint=blueprint),
        **context,
    )


@pytest.mark.parametrize(
    ('current_page', 'blueprint'),
    [
        ('page_event infos', 'page'),
        ('page_tickets', 'page'),
        ('page_zeitplan', 'page'),
        ('page_anfahrt', 'page'),
        ('page_ausstattung', 'page'),
        ('page_packliste', 'page'),
        ('page_faq', 'page'),
        ('page_lan', 'page'),
        ('page_erste-lan', 'page'),
        ('seating', 'seating'),
        ('', 'lan_tournament'),
        ('shop_order', 'shop_order'),
        ('pizza_delivery', 'pizza_delivery'),
        ('menu_card', 'menu_card'),
    ],
)
def test_event_page_shows_party_and_date(current_page, blueprint):
    [kicker] = find_kickers(render_kind_page(current_page, blueprint))

    assert 'genial &lt;verpLANt&gt;</a>' in kicker
    assert '2027' in kicker


@pytest.mark.parametrize(
    ('current_page', 'blueprint'),
    [
        ('news', 'news'),
        ('page_impressum', 'page'),
        ('ticket', 'ticketing'),
        ('', 'shop_orders'),
        ('dashboard', 'dashboard'),
        ('', 'user_settings'),
        ('', 'user_creation'),
        ('', 'authn_login'),
        ('', 'authn_password'),
        ('', 'user_email_address'),
        ('', None),
    ],
)
def test_neutral_page_names_the_club(current_page, blueprint):
    html = render_kind_page(current_page, blueprint)

    assert find_kickers(html) == [CLUB_KICKER]


def test_youth_page_has_no_party_date():
    html = render_kind_page('page_gaming night', 'page')

    assert find_kickers(html) == [
        '<p class="gv-kicker">Jugendveranstaltung von total verpLANt e.V.</p>'
    ]


@pytest.mark.parametrize(
    'body', ['<p>content</p>', '<h1 class="title">In the page</h1>']
)
def test_shell_uses_and_escapes_the_page_title(body):
    pages = page(
        body, head='{% set page_title = "Tab" %}{% set gv_page_title = topic %}'
    )

    html = render('page.html', pages, topic='x</h1><script>alert(1)</script>')

    escaped = 'x&lt;/h1&gt;&lt;script&gt;alert(1)&lt;/script&gt;'
    tag = 'p' if '<h1' in body else 'h1'
    assert '<script>alert' not in html
    assert f'<{tag} class="gv-band-title">{escaped}</{tag}>' in html
    assert body in html
    assert len(find_headings(html)) == 1


ACCOUNT_LABELS = [
    'Übersicht',
    'Meine Tickets',
    'Bestellungen',
    'Meine Turniere',
    'Profil',
    'Einstellungen',
]


def render_account_page(
    blueprint: str,
    endpoint: str,
    *,
    authenticated: bool = True,
    head: str = '',
    party=None,
    **context,
) -> str:
    user = SimpleNamespace(
        authenticated=authenticated,
        id='u1',
        as_user=lambda: SimpleNamespace(deleted=False, screen_name='Eule'),
    )
    return render(
        'page.html',
        page('<h1 class="title">x</h1>', head=head),
        g=create_request_globals(
            user=user, party=create_party() if party is None else party
        ),
        request=SimpleNamespace(blueprint=blueprint, endpoint=endpoint),
        **context,
    )


def find_tabs(html: str) -> list[str]:
    return re.findall(
        r'<nav class="gv-account-tabs"[^>]*>.*?</nav>', html, re.DOTALL
    )


def find_labels(html: str) -> list[str]:
    return re.findall(r'<a [^>]*>([^<]*)</a>', html)


def find_current_labels(html: str) -> list[str]:
    return re.findall(r'<a [^>]*aria-current="page">([^<]*)</a>', html)


@pytest.mark.parametrize(
    ('blueprint', 'endpoint', 'current'),
    [
        ('dashboard', 'dashboard.index', 'Übersicht'),
        ('ticketing', 'ticketing.index_mine', 'Meine Tickets'),
        ('ticketing', 'ticketing.appoint_user_form', 'Meine Tickets'),
        ('shop_orders', 'shop_orders.view', 'Bestellungen'),
        ('lan_tournament', 'lan_tournament.my_tournaments', 'Meine Turniere'),
        ('user_profile', 'user_profile.view', 'Profil'),
        ('user_settings', 'user_settings.view', 'Einstellungen'),
        ('user_avatar', 'user_avatar.update_form', 'Einstellungen'),
        (
            'user_email_address',
            'user_email_address.request_confirmation_email_form',
            'Einstellungen',
        ),
        ('authn_password', 'authn_password.update_form', 'Einstellungen'),
    ],
)
def test_account_rail_marks_the_current_section(blueprint, endpoint, current):
    html = render_account_page(
        blueprint, endpoint, user=SimpleNamespace(id='u1')
    )

    if current == 'Meine Turniere':
        # tournament pages keep the rail
        [rail] = re.findall(r'<div class="gv-rail">.*?</div>', html, re.DOTALL)
        assert '<ol class="tabs">' in rail
        assert find_labels(rail) == ACCOUNT_LABELS
        assert find_current_labels(rail) == [current]
        assert rail.count('tabs-tab--current') == 1
        assert 'gv-layout--wide' not in html
        assert not find_tabs(html)
        return

    [tabs] = find_tabs(html)
    assert find_labels(tabs) == ACCOUNT_LABELS
    assert find_current_labels(tabs) == [current]
    assert 'gv-layout--wide' in html
    assert 'class="gv-rail"' not in html
    assert 'data-gv-subpage="account"' in html
    assert re.findall(r'<option value="[^"]*" selected>([^<]*)<', html) == [
        current
    ]


def test_account_rail_without_party_drops_party_pages():
    html = render_account_page('dashboard', 'dashboard.index', party=False)

    [tabs] = find_tabs(html)
    assert find_labels(tabs) == [
        'Übersicht',
        'Bestellungen',
        'Profil',
        'Einstellungen',
    ]


def test_account_rail_only_for_own_pages():
    foreign = render_account_page(
        'user_profile',
        'user_profile.view',
        user=SimpleNamespace(id='u2'),
    )
    logged_out = render_account_page(
        'user_profile',
        'user_profile.view',
        authenticated=False,
        user=SimpleNamespace(id='u1'),
    )
    others = [
        render_account_page('lan_tournament', 'lan_tournament.index'),
        render_account_page('shop_order', 'shop_order.order_form'),
        render_account_page('authn_password', 'authn_password.reset_form'),
        render_account_page('news', 'news.index'),
    ]

    for html in (foreign, logged_out, *others):
        assert 'Mein Bereich</a>' in html or 'gv-login' in html
        assert 'aria-label="Mein Bereich"' not in html
        assert 'class="gv-rail"' not in html


def test_account_rail_yields_to_a_page_rail():
    html = render_account_page(
        'ticketing',
        'ticketing.index_mine',
        head='{% block subnav %}<nav>own</nav>{% endblock %}',
    )

    assert '<div class="gv-rail"><nav>own</nav></div>' in html
    assert 'aria-label="Mein Bereich"' not in html


@pytest.mark.parametrize(
    ('blueprint', 'endpoint', 'party', 'kicker'),
    [
        ('dashboard', 'dashboard.index', None, 'party'),
        ('shop_orders', 'shop_orders.index', None, 'party'),
        ('dashboard', 'dashboard.index', False, 'club'),
        ('user_profile', 'user_profile.view', None, 'community'),
    ],
)
def test_subpage_kicker(blueprint, endpoint, party, kicker):
    html = render_account_page(
        blueprint,
        endpoint,
        party=party,
        user=SimpleNamespace(id='u2' if kicker == 'community' else 'u1'),
    )

    found = find_kickers(html)
    if kicker == 'party':
        assert 'genial &lt;verpLANt&gt;</a>' in found[0]
    elif kicker == 'community':
        assert found == ['<p class="gv-kicker">Community</p>']
    else:
        assert found == [CLUB_KICKER]


@pytest.mark.parametrize(
    ('action', 'wrapped'),
    [('<a class="gv-btn" href="/x">Neu</a>', True), ('   ', False)],
)
def test_band_action_sits_beside_the_title(action, wrapped):
    pages = page(
        '<h1 class="title">x</h1>',
        head=(
            "{% set current_page = 'board' %}"
            '{% set gv_band_action %}' + action + '{% endset %}'
        ),
    )

    html = render('page.html', pages)

    assert ('<div class="gv-band-head">' in html) == wrapped
    assert ('href="/x"' in html) == wrapped


def test_every_page_template_reaches_the_shell():
    env = Environment(
        loader=create_loader(),
        autoescape=True,
        extensions=['jinja2.ext.do', 'jinja2.ext.loopcontrols'],
    )
    names = {
        path.relative_to(directory).as_posix()
        for directory in [*find_blueprint_template_dirs(), SITE_TEMPLATES]
        for path in directory.rglob('*.html')
    }

    pages = set()
    standalone = set()
    for name in names - {SHELL}:
        if find_parents(env, name):
            pages.add(name)
        elif '<!doctype' in env.loader.get_source(env, name)[0].lower():
            standalone.add(name)
    overrides = {
        name
        for name in pages
        if name.startswith(('site/', 'error/'))
        and (SITE_TEMPLATES / name).is_file()
    }

    _, shell_path, _ = env.loader.get_source(env, SHELL)
    assert Path(shell_path) == SITE_TEMPLATES / SHELL
    assert len(pages) >= 90
    assert not {name for name in pages if not reaches_shell(env, name)}
    assert standalone == STANDALONE_DOCUMENTS
    assert len(overrides) <= 27
