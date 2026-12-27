"""
tests.unit.services.lan_tournament.test_site_match_list_labels
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
import pathlib
from dataclasses import replace
import re
from types import SimpleNamespace
from uuid import uuid4

from jinja2 import DictLoader, Environment, StrictUndefined
import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    tournament_ruling_repository,
)
from byceps.services.lan_tournament.blueprints.site import views
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
)
from byceps.services.lan_tournament.ruling_view_helpers import (
    MatchRef,
    ResultDisplay,
)
from tests.unit.services.lan_tournament.test_readiness_surface_policy import (
    _tournament,
)


_TEMPLATE = pathlib.Path(
    'byceps/services/lan_tournament/blueprints/site/templates'
    '/site/lan_tournament/matches.html'
)

_MACROS = '''
{% macro render_hover_name(name) %}{{ name }}{% endmacro %}
{% macro render_tournament_subnav(tournament, active_tab) %}{% endmacro %}
{% macro render_match_ref(match) -%}
{{ match.bracket.value }} R{{ match.round + 1 }} M{{ match.match_order + 1 }}
{%- endmacro %}
'''


@pytest.fixture(autouse=True)
def _no_rulings(monkeypatch):
    monkeypatch.setattr(
        tournament_ruling_repository,
        'get_public_rulings_for_tournament',
        lambda tournament_id: {},
    )


def _make_match(
    *, bracket, round_number, match_order, phase=1, group_order=None
):
    return TournamentMatch(
        id=uuid4(),
        tournament_id=uuid4(),
        group_order=group_order,
        match_order=match_order,
        round=round_number,
        next_match_id=None,
        confirmed_by=None,
        created_at=datetime(2026, 10, 11, 12, 0),
        bracket=bracket,
        phase=phase,
    )


@pytest.fixture(autouse=True)
def _no_bracket_of_three(monkeypatch):
    monkeypatch.setattr(
        view_helpers.tournament_match_service,
        'decides_second_place',
        lambda match: False,
    )


@pytest.fixture
def render_list(monkeypatch):
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {
                'matches': _TEMPLATE.read_text(),
                'layout/site/lan_tournament.html': (
                    '{% block body %}{% endblock %}'
                ),
                'macros/lan_tournament.html': _MACROS,
                'site/lan_tournament/_match_row.html': (
                    _TEMPLATE.with_name('_match_row.html').read_text()
                ),
                'site/lan_tournament/_match_filters.html': (
                    _TEMPLATE.with_name('_match_filters.html').read_text()
                ),
            }
        ),
    )
    env.globals['_'] = lambda s, **kw: s
    env.globals['url_for'] = lambda endpoint, **kw: endpoint

    def render(matches, *, repository_order=False, tournament=None):
        if tournament is None:
            tournament = _tournament(
                name='Test Cup',
                party_id='test-party',
                elimination_mode=EliminationMode.ROUND_ROBIN,
            )
        match_data = [
            {
                'match': match,
                'contestants': [],
                'readiness': SimpleNamespace(
                    match_id=match.id,
                    filter_bucket='waiting',
                    outcome=None,
                    ready_sides=(),
                ),
            }
            for match in matches
        ]
        readiness_by_match_id = {
            entry['match'].id: entry['readiness'] for entry in match_data
        }

        monkeypatch.setattr(
            views, '_get_tournament_or_404', lambda tournament_id: tournament
        )
        if repository_order:
            # Run the real projection over rows in repository order.
            monkeypatch.setattr(
                views.tournament_match_service,
                'get_matches_for_tournament_ordered',
                lambda tournament_id: list(matches),
            )
            monkeypatch.setattr(
                views.tournament_match_service,
                'get_contestants_for_tournament',
                lambda tournament_id: {},
            )
            monkeypatch.setattr(
                views,
                'build_match_readiness_projections',
                lambda t, ms, cs: readiness_by_match_id,
            )
        else:
            monkeypatch.setattr(
                views,
                '_site_match_projections',
                lambda t: (match_data, readiness_by_match_id),
            )
        monkeypatch.setattr(
            views.tournament_participant_service,
            'get_participants_for_tournament',
            lambda tournament_id: [],
        )
        monkeypatch.setattr(
            views, 'build_contestant_name_lookups', lambda *a, **kw: ({}, {})
        )
        monkeypatch.setattr(
            views, 'build_hover_lookups', lambda *a, **kw: ({}, {})
        )
        monkeypatch.setattr(
            views,
            'g',
            SimpleNamespace(user=SimpleNamespace(authenticated=False)),
        )
        monkeypatch.setattr(views, 'request', SimpleNamespace(args={}))

        context = views.matches.__wrapped__(str(tournament.id))
        return env.get_template('matches').render(**context)

    return render


def test_match_list_spells_out_the_bracket_position(render_list):
    winners = _make_match(
        bracket=Bracket.WINNERS, round_number=1, match_order=2
    )
    final = _make_match(
        bracket=Bracket.GRAND_FINAL, round_number=0, match_order=0
    )

    html = render_list([winners, final])

    assert "<span class='match-group__kicker'>Winners bracket</span> Round 2" in html
    assert 'Match 3' in html
    assert "<span class='match-group__kicker'>Grand final</span>" not in html
    assert 'Grand final' in html


def test_match_list_no_longer_shows_only_the_short_code(render_list):
    winners = _make_match(
        bracket=Bracket.WINNERS, round_number=1, match_order=2
    )

    html = render_list([winners])

    assert 'WB R2 M3' not in html
    assert 'Winners bracket' in html
    assert 'Match 3' in html


def test_match_list_groups_consecutive_matches_under_one_heading(render_list):
    matches = [
        _make_match(bracket=Bracket.WINNERS, round_number=0, match_order=0),
        _make_match(bracket=Bracket.WINNERS, round_number=0, match_order=1),
        _make_match(bracket=Bracket.WINNERS, round_number=1, match_order=0),
    ]

    html = render_list(matches)

    assert html.count("<section class='match-group'") == 2
    assert html.count('</section>') == 2
    assert html.count('match-group__title') == 2


def test_bracket_filter_lists_each_bracket_once(render_list):
    matches = [
        _make_match(bracket=Bracket.WINNERS, round_number=0, match_order=0),
        _make_match(bracket=Bracket.WINNERS, round_number=1, match_order=0),
        _make_match(bracket=Bracket.LOSERS, round_number=0, match_order=0),
    ]

    html = render_list(matches)

    assert "id='match-bracket-bar'" in html
    assert html.count("data-bracket='Winners bracket' aria-pressed") == 1
    assert html.count("data-bracket='Losers bracket' aria-pressed") == 1


def test_bracket_filter_is_hidden_for_a_single_bracket(render_list):
    matches = [
        _make_match(bracket=Bracket.WINNERS, round_number=0, match_order=0),
        _make_match(bracket=Bracket.WINNERS, round_number=0, match_order=1),
    ]

    html = render_list(matches)

    assert 'match-bracket-bar' not in html


def _group_titles(html):
    titles = re.findall(
        r"<h3 class='match-group__title'>(.*?)</h3>", html, flags=re.DOTALL
    )
    return [' '.join(re.sub(r'<[^>]+>', ' ', t).split()) for t in titles]


def _row_labels(html):
    labels = re.findall(
        r"<div class='match-number'>(.*?)</div>", html, flags=re.DOTALL
    )
    return [' '.join(label.split()) for label in labels]


def test_double_elimination_list_has_each_heading_once(render_list):
    def make(bracket, round_number, match_order):
        return _make_match(
            bracket=bracket, round_number=round_number, match_order=match_order
        )

    # The grand final sits between winners bracket round 1 matches and
    # the two brackets interleave, as `(round, match_order)` returns them.
    repository_order = [
        make(Bracket.WINNERS, 0, 0),
        make(Bracket.GRAND_FINAL, 0, 0),
        make(Bracket.WINNERS, 0, 1),
        make(Bracket.LOSERS, 1, 0),
        make(Bracket.WINNERS, 1, 0),
        make(Bracket.LOSERS, 1, 1),
        make(Bracket.LOSERS, 2, 0),
        make(Bracket.WINNERS, 2, 0),
        make(Bracket.LOSERS, 3, 0),
        make(Bracket.LOSERS, 4, 0),
    ]

    html = render_list(repository_order, repository_order=True)

    assert _group_titles(html) == [
        'Winners bracket Round 1',
        'Winners bracket Round 2',
        'Winners bracket Round 3',
        'Losers bracket Round 2',
        'Losers bracket Round 3',
        'Losers bracket Round 4',
        'Losers bracket Round 5',
        'Grand final',
    ]


def test_third_place_row_keeps_its_capitals(render_list, monkeypatch):
    monkeypatch.setattr(
        view_helpers,
        'gettext',
        lambda msgid, **kw: (
            'Spiel um Platz 3' if msgid == 'Third-place match' else msgid % kw
        ),
    )
    third_place = _make_match(
        bracket=Bracket.THIRD_PLACE, round_number=2, match_order=0
    )

    html = render_list([third_place])

    assert 'Spiel um Platz 3' in html
    assert 'Spiel um platz 3' not in html


def test_single_elimination_third_place_comes_after_the_final(render_list):
    final = _make_match(bracket=None, round_number=2, match_order=0)
    third_place = _make_match(
        bracket=Bracket.THIRD_PLACE, round_number=2, match_order=0
    )
    repository_order = [
        _make_match(bracket=None, round_number=0, match_order=0),
        _make_match(bracket=None, round_number=0, match_order=1),
        _make_match(bracket=None, round_number=1, match_order=0),
        third_place,
        final,
    ]

    html = render_list(repository_order, repository_order=True)

    assert _row_labels(html)[-2:] == ['Match 1', 'Third-place match']


def test_phased_list_separates_groups_and_playoffs(render_list):
    def group(group_order, round_number, match_order):
        return _make_match(
            bracket=None,
            round_number=round_number,
            match_order=match_order,
            group_order=group_order,
        )

    def playoff(round_number, match_order):
        return _make_match(
            bracket=None,
            round_number=round_number,
            match_order=match_order,
            phase=2,
        )

    # The playoff rows interleave with the group rows, as `(round,
    # match_order)` returns them: both phases start at round 0.
    repository_order = [
        group(0, 0, 0),
        playoff(0, 0),
        group(1, 0, 0),
        group(0, 0, 1),
        playoff(0, 1),
        group(1, 1, 0),
        group(0, 1, 0),
        playoff(1, 0),
    ]

    tournament = _tournament(
        name='Test Cup',
        party_id='test-party',
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    html = render_list(
        repository_order, repository_order=True, tournament=tournament
    )

    titles = _group_titles(html)
    assert titles == [
        'Group A Round 1',
        'Group A Round 2',
        'Group B Round 1',
        'Group B Round 2',
        'Playoffs · Round 1',
        'Playoffs · Round 2',
    ]
    assert len(set(titles)) == len(titles)
    assert all(t.startswith('Group') for t in titles[:4])
    assert all(t.startswith('Playoffs') for t in titles[4:])
    assert html.count("data-bracket='Group A' aria-pressed") == 1
    assert html.count("data-bracket='Group B' aria-pressed") == 1


def test_group_rows_are_labelled_with_their_group(render_list):
    group_b = _make_match(
        bracket=None, round_number=0, match_order=0, group_order=1
    )

    html = render_list([group_b])

    assert "<span class='match-group__kicker'>Group B</span> Round 1" in html
    assert _row_labels(html) == ['Match 1']
    assert 'Group A' not in html


def test_plain_list_labels_are_unchanged(render_list):
    matches = [
        _make_match(bracket=None, round_number=0, match_order=0),
        _make_match(bracket=Bracket.WINNERS, round_number=1, match_order=2),
        _make_match(bracket=Bracket.LOSERS, round_number=1, match_order=0),
        _make_match(bracket=Bracket.GRAND_FINAL, round_number=0, match_order=0),
        _make_match(bracket=Bracket.THIRD_PLACE, round_number=2, match_order=0),
    ]

    for match in matches:
        assert view_helpers.build_site_match_list_label(
            match, tournament=_tournament()
        ) == view_helpers.build_match_label(match)

    html = render_list(matches, repository_order=True)

    assert 'Group' not in html
    assert 'Playoffs' not in html
    assert _group_titles(html) == [
        'Round 1',
        'Winners bracket Round 2',
        'Losers bracket Round 2',
        'Grand final',
    ]


def test_ffa_lobbies_are_listed_round_by_round_without_groups(render_list):
    def lobby(round_number, lobby_index):
        # Lobby `n` of a round is stored as `group_order=n, match_order=n`.
        return _make_match(
            bracket=None,
            round_number=round_number,
            match_order=lobby_index,
            group_order=lobby_index,
        )

    repository_order = [
        lobby(0, 0),
        lobby(0, 1),
        lobby(1, 0),
        lobby(1, 1),
        lobby(2, 0),
    ]
    tournament = _tournament(
        name='Test Cup',
        party_id='test-party',
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    html = render_list(
        repository_order, repository_order=True, tournament=tournament
    )

    assert 'Group' not in html
    assert "data-bracket='Group" not in html
    assert _group_titles(html) == ['Round 1', 'Round 2', 'Round 3']
    assert _row_labels(html) == [
        'Match 1',
        'Match 2',
        'Match 1',
        'Match 2',
        'Match 1',
    ]


# -------------------------------------------------------------------- #
# ruled, disputed and locked matches


_SITE_TEMPLATES = _TEMPLATE.parent
_GV_TEMPLATES = pathlib.Path(
    'sites/genial-verplant/template_overrides/site/lan_tournament'
)

# Technical scores that must not reach a page of a ruled match. They
# favour the loser, so a template that reads them names the wrong side.
_LOSER_SCORE, _WINNER_SCORE = 4242, 3131

_STUB_MACROS = (
    '{% macro render_hover_name(name) %}{{ name }}{{ "" if kwargs }}'
    '{% endmacro %}'
)


def _display(kind, **kwargs):
    return ResultDisplay(kind=kind, **kwargs)


def _defwin(winner):
    return _display(
        'defwin',
        word='Defwin',
        long_word='Defwin',
        status='Pixelhans wins',
        winner_side=str(winner.participant_id),
    )


def _sides(*, scores=(_LOSER_SCORE, _WINNER_SCORE)):
    return [
        SimpleNamespace(
            id=uuid4(), team_id=None, participant_id=uuid4(), score=score
        )
        for score in scores
    ]


def _names(contestants):
    return {
        c.participant_id: SimpleNamespace(
            id=uuid4(), screen_name=name, deleted=False
        )
        for c, name in zip(contestants, ('Zockbert', 'Pixelhans'), strict=True)
    }


def _render_partial(path, *, extra_templates=None, globals_=None, **context):
    env = Environment(
        undefined=StrictUndefined,
        autoescape=True,
        loader=DictLoader(
            {
                'partial': path.read_text(),
                'macros/lan_tournament.html': _STUB_MACROS,
                **(extra_templates or {}),
            }
        ),
    )
    env.globals['_'] = lambda s, **kw: s
    env.globals['url_for'] = lambda endpoint, **kw: endpoint
    env.globals.update(globals_ or {})
    return env.get_template('partial').render(**context)


def _row(path, contestants, display, *, bucket='finished', outcome='confirmed'):
    return _render_partial(
        path,
        data={
            'readiness': SimpleNamespace(
                filter_bucket=bucket,
                outcome=outcome,
                supports_readiness=True,
                ready_sides=(),
            ),
            'result': display,
        },
        match=SimpleNamespace(id=uuid4()),
        match_no='match 1',
        contestants=contestants,
        participants_by_id=_names(contestants),
        teams_by_id={},
        seats_by_user_id={},
        team_members_by_team_id={},
    )


def _text(html):
    return ' '.join(re.sub(r'<[^>]+>', ' ', html).split())


_ROWS = [
    _SITE_TEMPLATES / '_match_row.html',
    _GV_TEMPLATES / '_match_row.html',
]


@pytest.mark.parametrize('path', _ROWS, ids=['module', 'genial-verplant'])
def test_ruled_row_shows_the_word_and_winner_instead_of_the_score(path):
    contestants = _sides()

    html = _row(path, contestants, _defwin(contestants[1]))

    assert re.search(r"class='match-score word'>\s*Defwin\s*</div>", html)
    assert re.search(r"readiness-badge--done'>Pixelhans wins</span>", html)
    assert 'Confirmed' not in html
    assert str(_LOSER_SCORE) not in html
    assert str(_WINNER_SCORE) not in html


@pytest.mark.parametrize(
    ('word', 'css_class'),
    [('Defwin', 'word'), ('Disqualifiziert', 'word word--long')],
)
def test_genial_verplant_row_marks_a_long_word(word, css_class):
    contestants = _sides()
    display = replace(_defwin(contestants[1]), word=word)

    html = _row(_GV_TEMPLATES / '_match_row.html', contestants, display)

    assert f"class='match-score {css_class}'>" in html


def test_ruled_row_dims_only_the_loser():
    contestants = _sides()

    html = _row(
        _GV_TEMPLATES / '_match_row.html',
        contestants,
        _defwin(contestants[1]),
    )

    assert re.search(r"gv-fixture-a match-contestants--lost'>\s*Zockbert", html)
    assert re.search(r"gv-fixture-b'>\s*Pixelhans", html)


@pytest.mark.parametrize('path', _ROWS, ids=['module', 'genial-verplant'])
def test_disputed_row_keeps_the_score_and_asks_for_a_review(path):
    contestants = _sides(scores=(13, 9))
    display = _display('score', status='Review required', disputed=True)

    html = _row(path, contestants, display)

    assert re.search(r"--review'>Review required</span>", html)
    assert '13' in _text(html) and '9' in _text(html)
    assert 'Confirmed' not in html


@pytest.mark.parametrize('path', _ROWS, ids=['module', 'genial-verplant'])
def test_locked_row_says_locked_instead_of_its_readiness(path):
    contestants = _sides(scores=(None, None))
    display = _display(
        'none',
        status='Locked',
        locked_by=MatchRef(id=uuid4(), label='Round 1, match 1'),
    )

    html = _row(path, contestants, display, bucket='not_ready', outcome=None)

    assert re.search(r"--lock'>Locked</span>", html)
    assert 'Not ready' not in html


def _result_partial(contestants, display):
    wrapper = (
        '{% macro render_contestant_name(c) %}{{ names[c.participant_id]'
        '.screen_name }}{% endmacro %}{% include "result" %}'
    )
    return _render_partial(
        _SITE_TEMPLATES / '_match_result.html',
        extra_templates={
            'wrapper': wrapper,
            'result': (_SITE_TEMPLATES / '_match_result.html').read_text(),
            'site/lan_tournament/_seat_badge.html': (
                '{% macro render_seat_badge(link) %}{% endmacro %}'
            ),
            'partial': wrapper,
        },
        globals_={'lan_tournament_match_result': lambda *a: display},
        tournament=None,
        match=SimpleNamespace(confirmed_by=uuid4()),
        contestants=contestants,
        names=_names(contestants),
    )


def test_ruled_result_crowns_the_side_of_the_ruling_without_scores():
    contestants = _sides()

    html = _result_partial(contestants, _defwin(contestants[1]))

    winner = html.split('match-result-1v1__card--winner')[1]
    assert 'Pixelhans' in winner and 'Zockbert' not in winner
    assert 'podium__score' not in html
    assert str(_LOSER_SCORE) not in html
    assert str(_WINNER_SCORE) not in html
    assert re.search(r'match-result-1v1__vs">Defwin</span>', html)


def test_disputed_result_keeps_the_score_under_a_review_stamp():
    display = _display('score', status='Review required', disputed=True)

    html = _result_partial(_sides(scores=(13, 9)), display)

    assert re.search(r"lt-stamp err'>Review required</span>", html)
    assert html.count('podium__score') == 2


def _gv_page(template, contestants, display, **context):
    return _render_partial(
        _GV_TEMPLATES / template,
        extra_templates={
            'layout/_gv_tournament.html': (
                '{% macro badge(id, name) %}{% endmacro %}'
            ),
            'site/lan_tournament/_seat_badge.html': (
                '{% macro render_seat_badge(link) %}{% endmacro %}'
            ),
        },
        globals_={
            'lan_tournament_match_result': lambda *a: display,
            'lan_tournament_decides_second_place': lambda match: False,
        },
        tournament=SimpleNamespace(
            tournament_status=SimpleNamespace(name='ONGOING'),
            elimination_mode=None,
            playoff_elimination_mode=None,
        ),
        match=SimpleNamespace(
            id=uuid4(), confirmed_by=uuid4(), bracket=None, phase=1
        ),
        contestants=contestants,
        participants_by_id=_names(contestants),
        teams_by_id={},
        seat_links_by_user_id={},
        own_contestant=None,
        readiness=SimpleNamespace(outcome='confirmed'),
        **context,
    )


def _paragraph(html, css_class):
    pattern = rf'class="{css_class}">\s*(.*?)\s*</p>'
    return re.search(pattern, html, re.DOTALL)[1]


@pytest.mark.parametrize(
    'kind,long_word,score',
    [
        ('defwin', 'Defwin', 'Defwin'),
        ('random_defwin', 'Zufalls-Defwin', 'Zufalls-<br>Defwin'),
        ('disqualification', 'Disqualified', 'Defwin'),
    ],
)
def test_ruled_hero_names_the_ruling_and_the_loser(kind, long_word, score):
    contestants = _sides()
    display = _display(
        kind,
        long_word=long_word,
        winner_side=str(contestants[1].participant_id),
    )

    html = _gv_page('_gv_match_hero.html', contestants, display)

    assert _paragraph(html, 'gv-duel-state') == long_word
    assert _paragraph(html, 'gv-duel-score word') == score
    lost = html.split('gv-duel-side--lost')[1].split('gv-duel-score')[0]
    assert 'Zockbert' in lost
    assert html.count('gv-duel-side--lost') == 1
    assert str(_LOSER_SCORE) not in html
    assert str(_WINNER_SCORE) not in html


def test_disputed_hero_is_marked_for_review_and_keeps_the_score():
    display = _display('score', status='Review required', disputed=True)

    html = _gv_page('_gv_match_hero.html', _sides(scores=(13, 9)), display)

    assert 'class="gv-duel review"' in html
    assert _paragraph(html, 'gv-duel-state') == 'Review required'
    assert _paragraph(html, 'gv-duel-score') == '13 : 9'


@pytest.mark.parametrize(
    'display,shown',
    [
        (_display('score'), True),
        (_display('score', disputed=True), False),
        (_display('defwin'), False),
    ],
)
def test_result_section_leaves_rulings_and_disputes_to_their_card(
    display, shown
):
    html = _gv_page(
        '_match_result.html',
        _sides(),
        display,
        current_user_can_submit=False,
    )

    assert ('class="gv-result"' in html) is shown


@pytest.mark.parametrize(
    'score,result_status,shown',
    [
        ('Defwin', 'Pixelhans wins', 'Defwin · Pixelhans wins'),
        ('13:9', 'Review required', '13:9 · Review required'),
        (None, 'Locked', 'Locked'),
        ('13:9', None, '13:9 · Confirmed'),
    ],
)
def test_playoff_row_status_follows_the_ruling(score, result_status, shown):
    wrapper = (
        '{% from "standings" import render_phase_match_list %}'
        '{{ render_phase_match_list(rows) }}'
    )
    html = _render_partial(
        _SITE_TEMPLATES / '_standings.html',
        extra_templates={
            'partial': wrapper,
            'standings': (_SITE_TEMPLATES / '_standings.html').read_text(),
            'site/lan_tournament/_readiness_bracket.html': (
                '{% macro render_readiness_status(r) %}{% endmacro %}'
            ),
        },
        rows=[
            {
                'label': 'Final',
                'names': ['Pixelhans', 'Zockbert'],
                'score': score,
                'result_status': result_status,
                'status': 'confirmed',
                'match_id': uuid4(),
            }
        ],
    )

    status = re.search(
        r"class='lt-ml__status'>\s*(.*?)\s*</span>", html, re.DOTALL
    )[1]
    assert status == shown


@pytest.mark.parametrize(
    'locked,state',
    [(True, 'Gesperrt, Ergebnis wird geprüft'), (False, 'Offen')],
)
def test_own_match_names_the_lock(locked, state):
    match = SimpleNamespace(
        id=uuid4(), phase=1, bracket=None, round=0, match_order=0
    )
    own = SimpleNamespace(
        tournament=SimpleNamespace(
            id=uuid4(),
            name='Test Cup',
            game_format=None,
            elimination_mode=None,
        ),
        match=match,
        own_name='Nachteule',
        opponent_name='Kabelsalat',
        opponent_count=1,
    )

    html = _render_partial(
        _GV_TEMPLATES / '_own_match.html',
        globals_={
            'find_own_match': lambda tournament_id: own,
            'lan_tournament_match_locks': lambda tournament_id: (
                {match.id: uuid4()} if locked else {}
            ),
        },
    )

    assert f'· {state}</small>' in html
