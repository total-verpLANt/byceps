"""The one place that says how a ruled, disputed or locked match is shown."""

from dataclasses import replace
from datetime import timedelta
import pathlib
import re
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from jinja2 import StrictUndefined
import pytest

from byceps.services import lan_tournament
from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
)
from byceps.services.lan_tournament import ruling_view_helpers as rvh
from byceps.services.lan_tournament.blueprints.site import views as site_views
from byceps.services.lan_tournament.models.match_ruling import (
    PublicMatchRulings,
    PublicRuling,
    RulingKind,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from .test_readiness_surface_policy import _project, _row, _tournament, NOW


ROOT = pathlib.Path(__file__).resolve().parents[4]
ADMIN_TEMPLATES = sorted(
    (ROOT / 'byceps/services').glob('*/blueprints/admin/templates')
)
COMMON_TEMPLATES = ROOT / 'byceps/services/core/blueprints/common/templates'


def _translate(text, **values):
    return text % values if values else text


@pytest.fixture(autouse=True)
def plain_gettext(monkeypatch):
    monkeypatch.setattr(rvh, 'gettext', _translate)
    monkeypatch.setattr(helpers, 'gettext', _translate)


@pytest.fixture
def stored(monkeypatch):
    """Serve these rulings instead of the database."""
    rulings = {}
    query = Mock(side_effect=lambda tournament_id: rulings)
    monkeypatch.setattr(
        rvh.tournament_ruling_repository,
        'get_public_rulings_for_tournament',
        query,
    )
    locks = Mock(return_value={})
    monkeypatch.setattr(rvh, 'get_locks', locks)
    return SimpleNamespace(rulings=rulings, query=query, locks=locks)


def _match(tournament, *, confirmed=True, count=2, scores=(None, None)):
    match, contestants, _ = _row(tournament, count=count)
    if confirmed:
        match = replace(match, confirmed_by=uuid4(), confirmed_at=NOW)
    contestants = [
        replace(c, score=score)
        for c, score in zip(contestants, scores, strict=False)
    ]
    return match, contestants


def _ruling(match, kind, subject, *, name='Pixelhans', **changes):
    values = dict(
        match_id=match.id,
        kind=kind,
        subject_name=name,
        created_at=NOW,
        created_by=uuid4(),
        subject_participant_id=subject.participant_id if subject else None,
    )
    values.update(changes)
    return PublicRuling(**values)


def _build(tournament, rows, **kwargs):
    return rvh.build_result_displays(
        tournament,
        [match for match, _ in rows],
        {match.id: contestants for match, contestants in rows},
        **kwargs,
    )


def _resolve_names(monkeypatch, names):
    lookup = Mock(return_value=({}, {}))
    monkeypatch.setattr(helpers, 'build_contestant_name_lookups', lookup)
    monkeypatch.setattr(
        helpers,
        '_resolve_contestant_name',
        lambda contestant, teams, users: names[contestant.participant_id],
    )
    return lookup


# fmt: off
@pytest.mark.parametrize(
    'case,kind,word,long_word,status,winner',
    [
        ('open',             'none',             None,           None,             None,                        None),
        ('reported',         'score',            None,           None,             None,                        None),
        ('confirmed',        'score',            None,           None,             None,                        None),
        ('bye',              'bye',              'Bye',          'Bye',            None,                        0),
        ('defwin',           'defwin',           'Defwin',       'Defwin',         'Pixelhans wins',            0),
        ('random_defwin',    'random_defwin',    'Defwin',       'Random defwin',  'Frostbyte wins by draw',    1),
        ('disqualification', 'disqualification', 'Disqualified', 'Disqualified',   'Frostbyte wins',            1),
    ],
)
# fmt: on
def test_display_for_each_kind(
    monkeypatch, stored, case, kind, word, long_word, status, winner
):
    tournament = _tournament()
    match, contestants = _match(
        tournament,
        confirmed=case not in ('open', 'reported'),
        count=1 if case == 'bye' else 2,
        scores={
            'reported': (13, 9),
            'confirmed': (13, 9),
            'defwin': (1, 0),
            'random_defwin': (0, 1),
            'disqualification': (0, 1),
        }.get(case, (None, None)),
    )
    if case == 'defwin':
        stored.rulings[match.id] = PublicMatchRulings(
            decision=_ruling(match, RulingKind.DEFWIN, contestants[0])
        )
    elif case == 'random_defwin':
        stored.rulings[match.id] = PublicMatchRulings(
            decision=_ruling(
                match,
                RulingKind.RANDOM_DEFWIN,
                contestants[1],
                name='Frostbyte',
            )
        )
    elif case == 'disqualification':
        # The subject is the side that was thrown out: the other one wins.
        stored.rulings[match.id] = PublicMatchRulings(
            decision=_ruling(
                match, RulingKind.DISQUALIFICATION, contestants[0]
            )
        )
        _resolve_names(
            monkeypatch, {contestants[1].participant_id: 'Frostbyte'}
        )

    display = _build(tournament, [(match, contestants)])[match.id]

    assert (display.kind, display.word, display.long_word) == (
        kind,
        word,
        long_word,
    )
    assert display.status == status
    assert display.winner_side == (
        None if winner is None else str(contestants[winner].participant_id)
    )
    assert display.is_ruled is (kind in rvh.RULED_KINDS)
    assert (display.disputed, display.locked_by) == (False, None)


def test_the_display_has_no_field_for_the_internal_note():
    assert 'internal_note' not in rvh.ResultDisplay.__dataclass_fields__


# fmt: off
@pytest.mark.parametrize(
    'confirmed,sent,closed,disputed',
    [
        (True,  timedelta(minutes=5),  None, True),
        (True,  timedelta(0),          None, True),
        # About an earlier result.
        (True,  timedelta(minutes=-5), None, False),
        (True,  timedelta(minutes=5),  NOW,  False),
        (False, timedelta(minutes=5),  None, False),
    ],
)
# fmt: on
def test_only_an_open_dispute_about_this_result_counts(
    stored, confirmed, sent, closed, disputed
):
    tournament = _tournament()
    match, contestants = _match(tournament, confirmed=confirmed, scores=(13, 9))
    stored.rulings[match.id] = PublicMatchRulings(
        dispute=_ruling(
            match,
            RulingKind.DISPUTE,
            contestants[0],
            created_at=NOW + sent,
            closed_at=closed,
        )
    )

    display = _build(tournament, [(match, contestants)])[match.id]

    assert display.disputed is disputed
    assert display.status == ('Review required' if disputed else None)
    assert display.kind == 'score'


def test_a_locked_match_names_the_disputed_one(stored):
    tournament = _tournament()
    disputed = _match(tournament, scores=(13, 9))
    waiting = _match(tournament, confirmed=False)
    finished = _match(tournament, scores=(2, 0))
    stored.rulings[disputed[0].id] = PublicMatchRulings(
        dispute=_ruling(disputed[0], RulingKind.DISPUTE, disputed[1][0])
    )
    stored.locks.return_value = {
        waiting[0].id: disputed[0].id,
        finished[0].id: disputed[0].id,
    }

    displays = _build(tournament, [disputed, waiting, finished])

    locked = displays[waiting[0].id]
    assert locked.status == 'Locked'
    assert locked.locked_by == rvh.MatchRef(
        id=disputed[0].id,
        label=helpers.build_site_match_list_label(
            disputed[0], tournament=tournament
        ),
    )
    # A confirmed match has nothing to wait for.
    assert displays[finished[0].id].locked_by is None
    assert displays[disputed[0].id].disputed
    stored.locks.assert_called_once_with(tournament.id)


def test_the_disputed_match_may_lie_outside_the_given_ones(
    monkeypatch, stored
):
    tournament = _tournament()
    disputed = _match(tournament)
    waiting = _match(tournament, confirmed=False)
    find = Mock(return_value=disputed[0])
    monkeypatch.setattr(rvh.tournament_repository, 'find_match', find)

    display = _build(
        tournament,
        [waiting],
        locked_by_match_id={waiting[0].id: disputed[0].id},
    )[waiting[0].id]

    assert display.locked_by.id == disputed[0].id
    find.assert_called_once_with(disputed[0].id)
    stored.locks.assert_not_called()


def test_one_query_and_no_lock_lookup_without_an_open_dispute(stored):
    tournament = _tournament()
    rows = [_match(tournament), _match(tournament, confirmed=False)]

    displays = _build(tournament, rows)

    assert set(displays) == {match.id for match, _ in rows}
    stored.query.assert_called_once_with(tournament.id)
    stored.locks.assert_not_called()


def test_no_matches_need_no_query(stored):
    assert rvh.build_result_displays(_tournament(), [], {}) == {}

    stored.query.assert_not_called()


def test_the_locks_come_from_the_dispute_service(monkeypatch):
    locks = {uuid4(): uuid4()}
    service = SimpleNamespace(
        get_locks_for_tournament=Mock(return_value=locks)
    )
    monkeypatch.setattr(
        lan_tournament, 'tournament_dispute_service', service, raising=False
    )
    tournament_id = uuid4()

    assert rvh.get_locks(tournament_id) == locks
    service.get_locks_for_tournament.assert_called_once_with(tournament_id)


# -------------------------------------------------------------------- #
# users of the display


def _decided(stored, tournament, kind=RulingKind.DEFWIN):
    match, contestants = _match(tournament, scores=(1, 0))
    stored.rulings[match.id] = PublicMatchRulings(
        decision=_ruling(match, kind, contestants[0])
    )
    return match, contestants


def _entry(match, contestants, result):
    return {'match': match, 'contestants': contestants, 'result': result}


def _bracket_json(tournament, entries, **kwargs):
    return helpers.serialize_bracket_json(
        tournament, entries, {}, {}, {}, {}, **kwargs
    )


def test_bracket_json_has_no_score_for_a_ruled_match(stored):
    tournament = _tournament()
    ruled = _decided(stored, tournament, RulingKind.RANDOM_DEFWIN)
    played = _match(tournament, scores=(13, 9))
    displays = _build(tournament, [ruled, played])
    entries = [
        _entry(match, contestants, displays[match.id])
        for match, contestants in (ruled, played)
    ]

    payload = _bracket_json(tournament, entries)

    first, second = payload['matches']
    assert [c['score'] for c in first['contestants']] == [None, None]
    assert first['ruling'] == 'random_defwin'
    assert first['winner_id'] == str(ruled[1][0].participant_id)
    assert (first['disputed'], first['locked']) == (False, False)
    assert [c['score'] for c in second['contestants']] == [13, 9]
    assert (second['ruling'], second['winner_id']) == (None, None)
    strings = payload['strings']
    assert [
        strings[key]
        for key in (
            'statusBye',
            'statusDefwin',
            'statusRandomDefwin',
            'statusDisqualified',
            'statusDisputed',
            'statusLocked',
        )
    ] == [
        'Bye',
        'Defwin',
        'Random defwin',
        'Disqualified',
        'Review required',
        'Locked',
    ]


def test_bracket_json_flags_dispute_and_lock(stored):
    tournament = _tournament()
    disputed = _match(tournament, scores=(13, 9))
    waiting = _match(tournament, confirmed=False)
    stored.rulings[disputed[0].id] = PublicMatchRulings(
        dispute=_ruling(disputed[0], RulingKind.DISPUTE, disputed[1][0])
    )
    stored.locks.return_value = {waiting[0].id: disputed[0].id}
    displays = _build(tournament, [disputed, waiting])
    projections = _project(tournament, [(*disputed, None), (*waiting, None)])

    payload = _bracket_json(
        tournament,
        [
            _entry(match, contestants, displays[match.id])
            for match, contestants in (disputed, waiting)
        ],
        readiness_by_match_id=projections,
    )

    first, second = payload['matches']
    assert (first['disputed'], first['locked']) == (True, False)
    assert [c['score'] for c in first['contestants']] == [13, 9]
    assert first['readiness']['label'] == 'Review required'
    assert (second['disputed'], second['locked']) == (False, True)
    assert second['readiness']['label'] == 'Locked'
    assert second['readiness']['status'] == 'open'


def test_readiness_label_of_a_ruled_match_is_the_long_word(stored):
    tournament = _tournament()
    match, contestants = _decided(
        stored, tournament, RulingKind.RANDOM_DEFWIN
    )
    projection = _project(tournament, [(match, contestants, None)])[match.id]
    display = _build(tournament, [(match, contestants)])[match.id]

    facts = helpers.serialize_public_match_readiness(projection, display)

    assert facts['label'] == 'Random defwin'
    assert (facts['status'], facts['ruling']) == ('confirmed', 'random_defwin')
    assert (facts['disputed'], facts['locked']) == (False, False)
    assert 'ruling' not in helpers.serialize_public_match_readiness(projection)


@pytest.mark.parametrize('kind', [RulingKind.DEFWIN, None])
def test_downstream_impact_names_the_ruling_and_drops_its_scores(
    stored, kind
):
    tournament = _tournament()
    if kind:
        match, contestants = _decided(stored, tournament, kind)
    else:
        match, contestants = _match(tournament, scores=(13, 9))

    (row,) = helpers.build_downstream_impact(
        [match], {match.id: contestants}, None, tournament=tournament
    )

    assert row.status == 'confirmed'
    assert row.status_label == ('Defwin' if kind else 'Confirmed')
    assert [c.score for c in row.contestants] == (
        [None, None] if kind else [13, 9]
    )
    # The caller keeps its own rows.
    assert [c.score for c in contestants] == ([1, 0] if kind else [13, 9])


def test_a_one_sided_confirmed_match_is_a_bye(stored):
    tournament = _tournament(tournament_status=TournamentStatus.ONGOING)
    match, contestants = _match(tournament, count=1)

    assert helpers._classify_match_state(match, contestants) == (
        'defwin',
        'Bye',
    )


def test_playoff_rows_name_the_ruling_instead_of_the_score(stored):
    tournament = _tournament()
    ruled = _decided(stored, tournament, RulingKind.DISQUALIFICATION)
    played = _match(tournament, scores=(13, 9))
    displays = {
        ruled[0].id: rvh.ResultDisplay(
            kind='disqualification', word='Disqualified'
        ),
        played[0].id: rvh.ResultDisplay(kind='score'),
    }

    rows = site_views._playoff_match_rows(
        [
            _entry(match, contestants, displays[match.id])
            for match, contestants in (ruled, played)
        ],
        {},
        {},
        {},
    )

    assert [row['score'] for row in rows] == ['Disqualified', '13:9']


# -------------------------------------------------------------------- #
# server-rendered templates


def _environment(loaders):
    env = Environment(
        loader=ChoiceLoader(loaders),
        undefined=StrictUndefined,
        autoescape=True,
    )
    env.globals.update(
        _=_translate,
        url_for=lambda endpoint, **values: '#',
        g=SimpleNamespace(
            user=SimpleNamespace(has_permission=lambda permission: False)
        ),
    )
    env.filters['dateformat'] = lambda value: value
    env.filters['timeformat'] = lambda value, *args: value
    return env


def _render_macro(name, entry):
    env = _environment([FileSystemLoader(COMMON_TEMPLATES)])
    call = (
        f'{name}(match_data, tournament)'
        if name in ('render_bracket', 'render_de_bracket')
        else f'{name}(match_data)'
    )
    source = (
        f'{{% from "macros/lan_tournament.html" import {name} %}}'
        f'{{{{ {call} }}}}'
    )
    return env.from_string(source).render(
        match_data=[entry], tournament=None
    )


def _scores(html):
    return [
        re.sub(r'<[^>]+>|\s', '', found)
        for found in re.findall(
            r"(?:<div class='bracket-contestant-score'>|<strong>)"
            r'\s*((?:<span class=\'lt-check\'>✓</span>|[^<])*?)\s*</(?:div|strong)>',
            html.split('bracket-contestant-name', 1)[-1]
            if 'bracket-contestant-name' in html
            else html.split("bracket-list-matchup'", 1)[-1],
        )
    ]


MACROS = [
    'render_bracket',
    'render_simple_bracket_list',
    'render_de_bracket',
    'render_simple_de_bracket_list',
]


@pytest.mark.parametrize('name', MACROS)
def test_bracket_macros_show_a_mark_and_no_score_for_a_ruling(stored, name):
    tournament = _tournament()
    match, contestants = _decided(
        stored, tournament, RulingKind.RANDOM_DEFWIN
    )
    display = _build(tournament, [(match, contestants)])[match.id]

    html = _render_macro(name, _entry(match, contestants, display))

    assert _scores(html) == ['✓', '']
    assert "<span class='lt-stamp'>Random defwin</span>" in html
    assert 'lt-match--ruled' in html
    assert "badge-defwin' title" not in html


@pytest.mark.parametrize('name', MACROS)
def test_bracket_macros_keep_the_scores_of_a_disputed_match(stored, name):
    tournament = _tournament()
    match, contestants = _match(tournament, scores=(13, 9))
    stored.rulings[match.id] = PublicMatchRulings(
        dispute=_ruling(match, RulingKind.DISPUTE, contestants[0])
    )
    display = _build(tournament, [(match, contestants)])[match.id]

    html = _render_macro(name, _entry(match, contestants, display))

    assert _scores(html) == ['13', '9']
    assert "<span class='lt-stamp err'>Review required</span>" in html
    assert 'lt-match--disputed' in html


@pytest.mark.parametrize('name', MACROS)
def test_bracket_macros_call_a_walkover_a_bye(stored, name):
    tournament = _tournament()
    match, contestants = _match(tournament, count=1)
    display = _build(tournament, [(match, contestants)])[match.id]

    html = _render_macro(name, _entry(match, contestants, display))

    assert re.search(r"badge-defwin'\s+title='[^']*'>\s*Bye\s*</span>", html)
    assert 'DEFWIN' not in html


def _render_admin_list(tournament, entries):
    env = _environment(
        [
            DictLoader(
                {
                    'layout/admin/lan_tournament.html': (
                        '{% block head %}{% endblock %}'
                        '{% block before_body %}{% endblock %}'
                        '{% block body %}{% endblock %}'
                    )
                }
            ),
            FileSystemLoader([*ADMIN_TEMPLATES, COMMON_TEMPLATES]),
        ]
    )
    env.globals['Navigation'] = Mock()
    return env.get_template(
        'admin/lan_tournament/matches_for_tournament.html'
    ).render(
        party=SimpleNamespace(id='p', title='Party'),
        tournament=tournament,
        match_data=entries,
        match_labels={},
        match_filter_options=[],
        only='all',
        teams_by_id={},
        participants_by_id={},
        seats_by_user_id={},
        team_members_by_team_id={},
    )


def _cells(html):
    return [
        ' '.join(re.sub(r'<[^>]+>', ' ', cell).split())
        for cell in re.findall(r'<td[^>]*>(.*?)</td>', html, re.DOTALL)
    ]


# fmt: off
@pytest.mark.parametrize(
    'case,score,status',
    [
        ('defwin',   'Defwin', 'Pixelhans wins'),
        ('disputed', '13 : 9', 'Review required'),
        ('locked',   '– : –',  'Locked'),
        ('played',   '13 : 9', 'Confirmed'),
    ],
)
# fmt: on
def test_admin_match_list_shows_the_display(stored, case, score, status):
    tournament = _tournament()
    other = _match(tournament, scores=(13, 9))
    if case == 'defwin':
        match, contestants = _decided(stored, tournament)
    else:
        match, contestants = _match(
            tournament,
            confirmed=case != 'locked',
            scores=(None, None) if case == 'locked' else (13, 9),
        )
    if case == 'disputed':
        stored.rulings[match.id] = PublicMatchRulings(
            dispute=_ruling(match, RulingKind.DISPUTE, contestants[0])
        )
    if case == 'locked':
        stored.rulings[other[0].id] = PublicMatchRulings(
            dispute=_ruling(other[0], RulingKind.DISPUTE, other[1][0])
        )
        stored.locks.return_value = {match.id: other[0].id}
    display = _build(tournament, [(match, contestants), other])[match.id]
    entry = _entry(match, contestants, display)
    entry['readiness'] = SimpleNamespace(
        outcome=None,
        filter_bucket='not_ready' if case == 'locked' else 'finished',
    )
    entry['readiness_display'] = {
        'status': 'open' if case == 'locked' else 'confirmed',
        'label': 'Confirmed',
    }

    cells = _cells(_render_admin_list(tournament, [entry]))

    assert cells[2] == score
    assert cells[3] == status
