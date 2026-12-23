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


ROOT = Path(__file__).parents[4]
SITE_TEMPLATES = ROOT / 'sites' / 'genial-verplant' / 'template_overrides'
SHELL = 'layout/base.html'

# The only `extends` with a computed name; a site renders the second branch.
DYNAMIC_EXTENDS = {'layout/base_auto.html': SHELL}

STANDALONE_DOCUMENTS = {
    'common/guest_server/view_printable_card.html',
    'site/pizza_delivery/beamershow.html',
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
    assert 'gv-kicker' not in html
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
    assert 'genial &lt;verpLANt&gt;</a>' in html
    assert '&lt;b&gt;Eule&lt;/b&gt;' in html
    assert '<b>Eule' not in html
    assert '<a href="/board" aria-current="page">&lt;Forum&gt;</a>' in html
    assert 'aria-controls="gv-community"' in html
    assert 'data-action="log-out"' in html


@pytest.mark.parametrize(
    ('current_page', 'blueprint', 'expected'),
    [
        ('page_faq', 'page', 'faq'),
        ('page_impressum', 'page', 'halle'),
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
    assert '<span class="gv-stamp gv-stamp--ok">Ongoing</span>' in state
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
    assert 'gv-stamp' in state.group()
    assert '·' not in state.group()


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
    assert len(overrides) <= 9
