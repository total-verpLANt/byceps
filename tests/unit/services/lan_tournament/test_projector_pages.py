from datetime import datetime, timedelta, UTC
from itertools import combinations

import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers,
    match_feeder_labels,
    projector_pages as pages,
    ruling_view_helpers,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.contestant_type import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.projector_screen import (
    ScreenMode,
    ScreenSettings,
    ScreenView,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


NOW = datetime(2026, 12, 28, 20, 0, tzinfo=UTC)
NAIVE = NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def plain_gettext(monkeypatch):
    def fake(msgid, **values):
        return msgid % values if values else msgid

    for module in (
        pages,
        lan_tournament_view_helpers,
        match_feeder_labels,
        ruling_view_helpers,
    ):
        monkeypatch.setattr(module, 'gettext', fake)


def _tournament(name='Cup', **kwargs):
    values = {
        'id': name,
        'party_id': 'party',
        'name': name,
        'game': None,
        'description': None,
        'image_url': None,
        'ruleset': None,
        'start_time': None,
        'created_at': NAIVE,
        'min_players': None,
        'max_players': None,
        'min_teams': None,
        'max_teams': None,
        'min_players_in_team': None,
        'max_players_in_team': None,
        'contestant_type': ContestantType.SOLO,
        'tournament_status': TournamentStatus.ONGOING,
        'game_format': GameFormat.ONE_V_ONE,
        'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
    }
    return Tournament(**{**values, **kwargs})


def _match(match_id, *, round=0, order=0, bracket=None, **kwargs):
    values = {
        'id': match_id,
        'tournament_id': 'Cup',
        'group_order': None,
        'match_order': order,
        'round': round,
        'next_match_id': None,
        'confirmed_by': None,
        'created_at': NAIVE,
        'bracket': bracket,
    }
    return TournamentMatch(**{**values, **kwargs})


def _contestant(match_id, name, index=0, score=None, placement=None):
    return TournamentMatchToContestant(
        id=f'{match_id}-{name}',
        tournament_match_id=match_id,
        team_id=None,
        participant_id=name,
        score=score,
        created_at=NAIVE + timedelta(seconds=index),
        placement=placement,
    )


def _sides(*names, match_id, scores=None):
    scores = scores or [None] * len(names)
    return [
        _contestant(match_id, name, i, scores[i])
        for i, name in enumerate(names)
    ]


def _data(tournament=None, matches=(), contestants=None, **kwargs):
    contestants = contestants or {}
    values = {
        'tournament': tournament or _tournament(),
        'matches': tuple(matches),
        'contestants_by_match': contestants,
        'names': {
            c.participant_id: c.participant_id.upper()
            for cs in contestants.values()
            for c in cs
        },
        'results': {},
        'ready_match_ids': frozenset(),
        'entrant_count': 0,
        'check_in_open': False,
        'ended_at': None,
        'podium': (None, None, None),
        'tables': (),
    }
    return pages.TournamentData(**{**values, **kwargs})


def _display(kind='score', **kwargs):
    return ruling_view_helpers.ResultDisplay(kind=kind, **kwargs)


def _starting(name, hours, **kwargs):
    return _tournament(
        name,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
        start_time=NAIVE + timedelta(hours=hours),
        **kwargs,
    )


def _start_pages(*tournaments):
    groups = pages.build_start_groups([_data(t) for t in tournaments], NOW)
    return pages.build_start_pages(groups)


def _names(page):
    return [[e.name for e in group.entries] for group in page.body]


def _tree(data, mode=EliminationMode.SINGLE_ELIMINATION):
    return pages.build_bracket_pages(
        data, game_format=GameFormat.ONE_V_ONE, elimination_mode=mode
    )


def _single_elimination(entrants, *, played_rounds=0, third=False):
    """Build a bracket as the engine wires it, byes confirmed."""
    size = 1
    while size < entrants:
        size *= 2
    rounds = size.bit_length() - 1
    names = [f'p{i:02}' for i in range(entrants)]
    matches, contestants = [], {}
    if third:
        matches.append(
            _match('p3', round=rounds - 1, bracket=Bracket.THIRD_PLACE)
        )
    byes = size - entrants
    for r in range(rounds):
        for m in range(size >> (r + 1)):
            match_id = f'r{r}m{m:02}'
            bye = r == 0 and m < byes
            matches.append(
                _match(
                    match_id,
                    round=r,
                    order=m,
                    next_match_id=f'r{r + 1}m{m // 2:02}'
                    if r + 1 < rounds
                    else None,
                    loser_next_match_id='p3'
                    if third and r == rounds - 2
                    else None,
                    confirmed_by='orga' if bye or r < played_rounds else None,
                )
            )
    queue = list(names)
    for m in range(size // 2):
        match_id = f'r0m{m:02}'
        contestants[match_id] = _sides(
            *[queue.pop(0) for _ in range(1 if m < byes else 2)],
            match_id=match_id,
        )
        if m < byes:
            target = f'r1m{m // 2:02}'
            sole = contestants[match_id][0].participant_id
            contestants.setdefault(target, []).append(
                _contestant(target, sole, m % 2)
            )
    return matches, contestants


def _double_elimination_of_eight():
    def wb(r, m, next_id, loser_id, done=False):
        return _match(
            f'w{r}{m}',
            round=r,
            order=m,
            bracket=Bracket.WINNERS,
            next_match_id=next_id,
            loser_next_match_id=loser_id,
        )

    def lb(r, m, next_id):
        return _match(
            f'l{r}{m}',
            round=r,
            order=m,
            bracket=Bracket.LOSERS,
            next_match_id=next_id,
        )

    matches = [
        *[wb(0, m, f'w1{m // 2}', f'l1{m // 2}') for m in range(4)],
        *[wb(1, m, 'w20', f'l2{m}') for m in range(2)],
        wb(2, 0, 'gf', 'l40'),
        lb(1, 0, 'l20'),
        lb(1, 1, 'l21'),
        lb(2, 0, 'l30'),
        lb(2, 1, 'l30'),
        lb(3, 0, 'l40'),
        lb(4, 0, 'gf'),
        _match('gf', bracket=Bracket.GRAND_FINAL),
    ]
    contestants = {
        f'w0{m}': _sides(f'a{m}', f'b{m}', match_id=f'w0{m}') for m in range(4)
    }
    return matches, contestants


def _losers_bracket_of_twelve():
    """Build the first rounds as the engine wires 12 entrants."""
    byes = (0, 1, 4, 5)
    matches = [
        _match(
            f'w0{m}',
            order=m,
            bracket=Bracket.WINNERS,
            next_match_id=f'w1{m // 2}',
            loser_next_match_id=f'l1{m // 2}',
            confirmed_by='orga' if m in byes else None,
        )
        for m in range(8)
    ]
    matches += [
        _match(
            f'w1{m}',
            round=1,
            order=m,
            bracket=Bracket.WINNERS,
            loser_next_match_id=f'l2{m}',
        )
        for m in range(4)
    ]
    for r, size in ((1, 4), (2, 4), (3, 2)):
        matches += [
            _match(
                f'l{r}{m}',
                round=r,
                order=m,
                bracket=Bracket.LOSERS,
                # A match between two byes is linked to nothing.
                next_match_id=None
                if r == 3 or (r == 1 and m in (0, 2))
                else f'l{r + 1}{m if r == 1 else m // 2}',
            )
            for m in range(size)
        ]
    contestants = {
        f'w0{m}': _sides(
            *[f'a{m}', f'b{m}'][: 1 if m in byes else 2], match_id=f'w0{m}'
        )
        for m in range(8)
    }
    for m in (0, 2):
        contestants[f'w1{m}'] = _sides(
            f'a{2 * m}', f'a{2 * m + 1}', match_id=f'w1{m}'
        )
    return matches, contestants


# -------------------------------------------------------------------- #
# starts and idle


def test_same_start_time_is_never_cut():
    early = [_starting(f'a{i}', 1) for i in range(3)]
    late = [_starting(f'b{i}', 2) for i in range(4)]

    page1, page2 = _start_pages(*early, *late)

    assert _names(page1) == [['a0', 'a1', 'a2']]
    assert _names(page2) == [['b0', 'b1', 'b2', 'b3']]


def test_whole_start_times_until_four_tournaments():
    tournaments = [_starting(f't{i}', i + 1) for i in range(6)]

    groups = pages.select_upcoming(tournaments, NOW)

    assert [g[0].name for g in groups] == ['t0', 't1', 't2', 't3']


def test_more_than_six_at_one_time_repeat_the_time():
    crowd = [_starting(f'a{i}', 1) for i in range(8)]

    page1, page2 = _start_pages(*crowd)

    assert [len(g) for g in _names(page1)] == [6]
    assert [len(g) for g in _names(page2)] == [2]
    assert page1.body[0].at == page2.body[0].at == NOW + timedelta(hours=1)
    assert (page1.subtitle, page2.subtitle) == ('Page 1 of 2', 'Page 2 of 2')
    assert (page1.key, page2.key) == ('starts:1', 'starts:2')


def test_started_late_tournament_stays_two_hours():
    tournaments = [
        _starting('gone', -2),
        _starting('late', -1.99),
        _starting('soon', 1),
        _tournament('running', start_time=NAIVE + timedelta(hours=1)),
        _tournament(
            'unscheduled',
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
        ),
    ]

    groups = pages.select_upcoming(tournaments, NOW)

    assert [t.name for g in groups for t in g] == ['late', 'soon']


@pytest.mark.parametrize(
    ('tournament_kwargs', 'data_kwargs', 'expected'),
    # fmt: off
    [
        (
            {'max_players': 16},
            {'entrant_count': 3},
            ('Open for registration', 'ok'),
        ),
        ({'max_players': 16}, {'entrant_count': 11}, ('5 places left', 'warn')),
        ({'max_players': 16}, {'entrant_count': 15}, ('1 place left', 'warn')),
        ({'max_players': 16}, {'entrant_count': 16}, ('Full', None)),
        (
            {'max_players': 16},
            {'check_in_open': True, 'entrant_count': 16},
            ('Check-in open', 'hot'),
        ),
        (
            {'tournament_status': TournamentStatus.REGISTRATION_CLOSED},
            {},
            ('Registration closed', None),
        ),
    ],
    # fmt: on
)
def test_start_entry_states(tournament_kwargs, data_kwargs, expected):
    tournament = _starting('t', 1)
    tournament = _tournament(
        't',
        **{
            'tournament_status': tournament.tournament_status,
            'start_time': tournament.start_time,
            **tournament_kwargs,
        },
    )

    [group] = pages.build_start_groups([_data(tournament, **data_kwargs)], NOW)

    assert (group.entries[0].state, group.entries[0].tone) == expected


def test_start_entry_names_the_mode():
    team = _starting(
        't',
        1,
        contestant_type=ContestantType.TEAM,
        max_players_in_team=5,
        max_teams=8,
    )

    [group] = pages.build_start_groups([_data(team)], NOW)

    assert group.entries[0].mode == '5 vs 5, up to 8 teams'


def test_idle_names_all_tournaments_of_the_next_start_time():
    tournaments = [_starting(f'a{i}', 1) for i in range(7)]
    tournaments.append(_starting('later', 2))

    page = pages.build_idle_page(tournaments, NOW)

    assert page.kind == 'idle'
    assert page.body.starts_at == NOW + timedelta(hours=1)
    assert page.body.names == tuple(f'a{i}' for i in range(7))


def test_idle_without_a_next_start():
    body = pages.build_idle_page([], NOW).body

    assert (body.starts_at, body.names) == (None, ())


# -------------------------------------------------------------------- #
# current matches


def test_round_robin_lists_only_the_next_match_of_each_side():
    pairs = list(combinations('abcd', 2))
    order = [pairs[0], pairs[5], pairs[1], pairs[4], pairs[2], pairs[3]]
    matches, contestants = [], {}
    for i, pair in enumerate(order):
        match_id = f'm{i}'
        matches.append(
            _match(match_id, round=i // 2, order=i % 2, group_order=0)
        )
        contestants[match_id] = _sides(*pair, match_id=match_id)
    tournament = _tournament(elimination_mode=EliminationMode.ROUND_ROBIN)

    current = pages.select_current_matches(
        matches, contestants, tournament=tournament
    )

    assert [m.id for m in current] == ['m0', 'm1']


def test_match_waits_for_the_earlier_match_of_one_side():
    matches = [_match(f'm{i}', round=i) for i in range(2)]
    contestants = {
        'm0': _sides('a', 'b', match_id='m0'),
        'm1': _sides('a', 'c', match_id='m1'),
    }

    current = pages.select_current_matches(
        matches, contestants, tournament=_tournament()
    )

    assert [m.id for m in current] == ['m0']


def test_unconfirmed_bye_does_not_block_the_next_match():
    matches = [_match('bye', next_match_id='f'), _match('f', round=1)]
    contestants = {
        'bye': _sides('a', match_id='bye'),
        'f': _sides('a', 'b', match_id='f'),
    }

    current = pages.select_current_matches(
        matches, contestants, tournament=_tournament()
    )

    assert [m.id for m in current] == ['f']


def test_locked_match_is_not_due():
    matches = [_match(f'm{i}', round=i) for i in range(3)]
    contestants = {
        'm0': _sides('a', 'b', match_id='m0'),
        'm1': _sides('a', 'c', match_id='m1'),
        'm2': _sides('d', 'e', match_id='m2'),
    }
    locked = frozenset({'m0'})

    current = pages.select_current_matches(
        matches,
        contestants,
        tournament=_tournament(),
        locked_match_ids=locked,
    )
    data = _data(None, matches, contestants, locked_match_ids=locked)
    [now] = pages.build_now_pages([data])
    [tree] = _tree(data)

    # `m1` does not take the place of the locked `m0`.
    assert [m.id for m in current] == ['m2']
    assert [e.sides for e in now.body] == [('D', 'E')]
    assert [c.matches[0].live for c in tree.body] == [False, False, True]


def test_now_pages_hold_eight_matches():
    matches, contestants = [], {}
    for i in range(9):
        matches.append(_match(f'm{i}', order=i))
        contestants[f'm{i}'] = _sides(f'a{i}', f'b{i}', match_id=f'm{i}')
    data = _data(
        matches=matches,
        contestants=contestants,
        ready_match_ids=frozenset({'m0'}),
    )

    page1, page2 = pages.build_now_pages([data])

    assert [len(page1.body), len(page2.body)] == [8, 1]
    assert (page1.key, page2.subtitle) == ('now:1', 'Page 2 of 2')
    assert page1.body[0].sides == ('A0', 'B0')
    assert page1.body[0].label == 'Round 1, match 1'
    assert [m.both_ready for m in page1.body[:2]] == [True, False]


def test_single_now_page_has_no_page_number():
    data = _data(
        matches=[_match('m')],
        contestants={'m': _sides('a', 'b', match_id='m')},
    )

    [page] = pages.build_now_pages([data])

    assert page.subtitle is None


def test_now_pages_order_by_position_and_skip_paused():
    def data(name, position, status=TournamentStatus.ONGOING):
        return _data(
            _tournament(name, position=position, tournament_status=status),
            [_match(name)],
            {name: _sides(f'{name}1', f'{name}2', match_id=name)},
        )

    [page] = pages.build_now_pages(
        [
            data('second', 2),
            data('first', 1),
            data('paused', 0, TournamentStatus.PAUSED),
        ]
    )

    assert [m.tournament for m in page.body] == ['first', 'second']


def test_lobby_shows_a_player_count():
    tournament = _tournament(game_format=GameFormat.FREE_FOR_ALL)
    data = _data(
        tournament,
        [_match('m')],
        {'m': _sides('a', 'b', 'c', match_id='m')},
    )

    [page] = pages.build_now_pages([data])

    assert (page.body[0].sides, page.body[0].player_count) == ((), 3)


def test_missing_name_never_shows_an_id():
    data = _data(
        matches=[_match('m')],
        contestants={'m': _sides('a', 'b', match_id='m')},
        names={},
    )

    [page] = pages.build_now_pages([data])

    assert page.body[0].sides == ('Deleted participant',) * 2


def test_third_place_label_needs_no_database():
    matches, contestants = _single_elimination(4, played_rounds=1, third=True)
    contestants['p3'] = _sides('a', 'b', match_id='p3')

    [page] = pages.build_now_pages([_data(None, matches, contestants)])

    assert 'Third-place match' in [m.label for m in page.body]


# -------------------------------------------------------------------- #
# results


def _result(match_id, minutes, *names, scores=None, **kwargs):
    match = _match(
        match_id,
        confirmed_by='orga',
        confirmed_at=NAIVE + timedelta(minutes=minutes),
        **kwargs,
    )
    return match, _sides(*names, match_id=match_id, scores=scores)


def _results_data(*results, displays=None, **kwargs):
    return _data(
        matches=[m for m, _ in results],
        contestants={m.id: c for m, c in results},
        results=displays or {m.id: _display() for m, _ in results},
        **kwargs,
    )


def test_latest_six_results_newest_first():
    results = [
        _result(f'm{i}', i, f'a{i}', f'b{i}', scores=[2, 0]) for i in range(7)
    ]

    page = pages.build_results_page([_results_data(*results)])

    assert [r.left for r in page.body] == [f'A{i}' for i in range(6, 0, -1)]
    row = page.body[0]
    assert (row.left_score, row.right_score, row.winner) == (2, 0, 'left')
    assert row.at == NOW + timedelta(minutes=6)


def test_draw_has_no_winner():
    data = _results_data(_result('m', 0, 'a', 'b', scores=[1, 1]))

    [row] = pages.build_results_page([data]).body

    assert row.winner is None


def test_ruled_match_shows_no_score():
    result = _result('m', 0, 'a', 'b', scores=[2, 0])
    data = _results_data(
        result,
        displays={'m': _display('defwin', word='Defwin', winner_side='b')},
    )

    [row] = pages.build_results_page([data]).body

    assert (row.left_score, row.right_score) == (None, None)
    assert (row.word, row.winner) == ('Defwin', 'right')


def test_disputed_result_is_under_review():
    data = _results_data(
        _result('m', 0, 'a', 'b', scores=[2, 0]),
        displays={'m': _display(disputed=True)},
    )

    [row] = pages.build_results_page([data]).body

    assert (row.disputed, row.word, row.winner) == (True, 'Under review', None)
    assert (row.left_score, row.right_score) == (None, None)


def test_byes_are_no_results():
    data = _results_data(
        _result('m', 0, 'a'), displays={'m': _display('bye', word='Bye')}
    )

    assert pages.build_results_page([data]) is None


def test_lobby_result_names_the_winner_and_the_number_of_players():
    match = _match(
        'm', confirmed_by='orga', confirmed_at=NAIVE, group_order=None
    )
    sides = [
        _contestant('m', 'a', 0, placement=2),
        _contestant('m', 'b', 1, placement=1),
    ]
    data = _data(
        _tournament(game_format=GameFormat.FREE_FOR_ALL),
        [match],
        {'m': sides},
        results={'m': _display()},
    )

    [row] = pages.build_results_page([data]).body

    assert (row.left, row.right, row.winner) == ('B', '2 players', 'left')


# -------------------------------------------------------------------- #
# winners


def _ended(name, hours_ago, podium=('x', 'y', None)):
    return _data(
        _tournament(name, tournament_status=TournamentStatus.COMPLETED),
        ended_at=NOW - timedelta(hours=hours_ago),
        podium=podium,
        entrant_count=24,
    )


def test_winners_show_for_twelve_hours():
    result = pages.build_winner_pages(
        [
            _ended('old', 12),
            _ended('new', 1),
            _ended('unknown', 1, (None, None, None)),
        ],
        NOW,
    )

    assert [p.key for p in result] == ['winners:new']
    assert (result[0].body.first, result[0].body.entrants) == ('x', 24)


# -------------------------------------------------------------------- #
# brackets


def _headings(page):
    return [c.heading for c in page.body]


def _shape(page):
    return [len(c.matches) for c in page.body]


@pytest.mark.parametrize(
    ('entrants', 'shape'),
    # fmt: off
    [
        (4, [2, 1]),
        (5, [4, 2, 1]),
        (8, [4, 2, 1]),
        (11, [8, 4, 2]),
        (16, [8, 4, 2]),
    ],
    # fmt: on
)
def test_first_open_round_starts_the_window(entrants, shape):
    matches, contestants = _single_elimination(entrants)

    [page] = _tree(_data(None, matches, contestants))

    assert _shape(page) == shape


def test_round_window_leaves_out_finished_rounds():
    matches, contestants = _single_elimination(16, played_rounds=1)

    [page] = _tree(_data(None, matches, contestants))

    assert _headings(page) == ['Quarterfinal', 'Semifinal', 'Final']


@pytest.mark.parametrize('played', [3, 4])
def test_finished_bracket_shows_the_last_three_rounds(played):
    matches, contestants = _single_elimination(16, played_rounds=played)

    [page] = _tree(_data(None, matches, contestants))

    assert _headings(page) == ['Quarterfinal', 'Semifinal', 'Final']


def test_large_first_round_is_split_by_subtree():
    matches, contestants = _single_elimination(32)

    page1, page2 = _tree(_data(None, matches, contestants, entrant_count=32))

    assert _shape(page1) == _shape(page2) == [8, 4, 2]
    assert _headings(page1) == ['Round 1', 'Round 2', 'Quarterfinal']
    assert [s.name for s in page2.body[0].matches[0].sides] == ['P16', 'P17']
    assert page1.subtitle == '32 players, Page 1 of 2'
    assert [p.key for p in (page1, page2)] == [
        'bracket:Cup:WB:1',
        'bracket:Cup:WB:2',
    ]
    assert all(m.joins_next for m in page1.body[0].matches)
    assert not any(m.joins_next for m in page1.body[-1].matches)


def test_open_sides_name_the_feeding_match():
    matches, contestants = _single_elimination(8)

    [page] = _tree(_data(None, matches, contestants))

    semifinal = page.body[1].matches[1]
    assert [s.name for s in semifinal.sides] == [
        'Winner Quarterfinal 3',
        'Winner Quarterfinal 4',
    ]
    assert page.body[0].matches[0].live


def test_bye_match_shows_the_bye():
    matches, contestants = _single_elimination(5)

    [page] = _tree(_data(None, matches, contestants))

    bye = page.body[0].matches[0]
    assert [s.name for s in bye.sides] == ['P00', 'Bye']
    assert not bye.live


def test_third_place_match_stands_under_the_final():
    matches, contestants = _single_elimination(8, third=True)

    [page] = _tree(_data(None, matches, contestants))

    final, third = page.body[-1].matches
    assert final.word is None
    assert not final.is_third_place
    assert third.word == 'Third place match'
    assert third.is_third_place
    assert [s.name for s in third.sides] == [
        'Loser Semifinal 1',
        'Loser Semifinal 2',
    ]


def test_decided_and_ruled_matches_in_the_tree():
    matches, contestants = _single_elimination(4, played_rounds=1)
    contestants['r0m00'] = _sides('a', 'b', match_id='r0m00', scores=[2, 1])
    contestants['r0m01'] = _sides('c', 'd', match_id='r0m01', scores=[2, 1])
    results = {
        'r0m00': _display(),
        'r0m01': _display('defwin', word='Defwin', winner_side='d'),
    }

    [page] = _tree(_data(None, matches, contestants, results=results))

    played, ruled = page.body[0].matches
    assert [(s.score, s.state) for s in played.sides] == [
        (2, 'win'),
        (1, 'lose'),
    ]
    assert [(s.score, s.state) for s in ruled.sides] == [
        (None, 'lose'),
        (None, 'win'),
    ]
    assert ruled.word == 'Defwin'


def test_double_elimination_has_two_kinds_of_pages():
    matches, contestants = _double_elimination_of_eight()

    winners, losers = _tree(
        _data(None, matches, contestants),
        EliminationMode.DOUBLE_ELIMINATION,
    )

    assert (winners.title, winners.subtitle) == ('Cup', 'Winners bracket')
    assert losers.subtitle == 'Losers bracket'
    assert _headings(winners) == ['Round 1', 'Round 2', 'Round 3']
    assert _shape(losers) == [2, 2, 1]
    assert (winners.key, losers.key) == (
        'bracket:Cup:WB:1',
        'bracket:Cup:LB:1',
    )
    assert (
        losers.body[0]
        .matches[0]
        .sides[0]
        .name.startswith('Loser Winners bracket, round 1')
    )


def test_dead_match_of_the_losers_bracket_is_flagged():
    matches, contestants = _losers_bracket_of_twelve()

    _, losers = _tree(
        _data(None, matches, contestants),
        EliminationMode.DOUBLE_ELIMINATION,
    )

    first, second, third = (c.matches for c in losers.body)
    assert [m.is_dead for m in first] == [True, False, True, False]
    assert not any(m.is_dead for m in (*second, *third))
    assert [m.is_unfed for m in second] == [True, False, True, False]
    assert not any(m.is_unfed for m in (*first, *third))
    # One entrant and a bye: the match stays.
    assert second[0].sides[1].name == 'Bye'


def test_grand_final_is_the_last_winners_column():
    matches, contestants = _double_elimination_of_eight()
    matches = [
        _match(
            m.id,
            round=m.round,
            order=m.match_order,
            bracket=m.bracket,
            next_match_id=m.next_match_id,
            loser_next_match_id=m.loser_next_match_id,
            confirmed_by=None if m.id == 'gf' else 'orga',
        )
        for m in matches
    ]

    winners, _ = _tree(
        _data(None, matches, contestants),
        EliminationMode.DOUBLE_ELIMINATION,
    )

    assert _headings(winners) == ['Round 2', 'Round 3', 'Grand Final']


@pytest.mark.parametrize(
    ('game_format', 'mode'),
    [
        (GameFormat.FREE_FOR_ALL, EliminationMode.SINGLE_ELIMINATION),
        (GameFormat.ONE_V_ONE, EliminationMode.ROUND_ROBIN),
    ],
)
def test_only_elimination_of_duels_has_a_tree(game_format, mode):
    matches, contestants = _single_elimination(4)

    result = pages.build_bracket_pages(
        _data(None, matches, contestants),
        game_format=game_format,
        elimination_mode=mode,
    )

    assert result == []


# -------------------------------------------------------------------- #
# tables


def _table(rows, qualified=0, heading=None):
    return pages.StandingsTable(
        heading=heading,
        columns=('#', 'Name'),
        rows=tuple((str(i + 1), f'n{i}') for i in range(rows)),
        qualified_count=qualified,
    )


def test_table_has_two_pages_at_most():
    data = _data(tables=(_table(57, qualified=12),))

    page1, page2 = pages.build_table_pages(data)

    assert [len(p.body[0].rows) for p in (page1, page2)] == [10, 10]
    assert page2.body[0].rows[0] == ('11', 'n10')
    assert [p.body[0].qualified_count for p in (page1, page2)] == [10, 2]
    assert page1.subtitle == ('The top 12 advance, 57 players, Page 1 of 2')
    assert page2.key == 'table:Cup:2'


def test_four_groups_to_a_page():
    groups = tuple(_table(4, 2, f'Group {i}') for i in range(5))

    page1, page2 = pages.build_table_pages(_data(tables=groups))

    assert [len(page1.body), len(page2.body)] == [4, 1]
    assert page1.subtitle == 'The top 2 advance, Page 1 of 2'


def test_no_table_no_page():
    assert pages.build_table_pages(_data()) == []
    assert pages.build_table_pages(_data(tables=(_table(0),))) == []


# -------------------------------------------------------------------- #
# assembly


def _page(key):
    return pages.ScreenPage(
        key=key, kind=key, title=key, subtitle=None, body=None
    )


IDLE = _page('idle')
PARTS = {
    ScreenView.STANDINGS: [_page('table')],
    ScreenView.RESULTS: [],
    ScreenView.NOW: [_page('now1'), _page('now2')],
    ScreenView.WINNERS: [_page('winners')],
}


@pytest.mark.parametrize(
    ('settings', 'expected'),
    # fmt: off
    [
        (ScreenSettings(), ['now1', 'now2', 'winners', 'table']),
        (
            ScreenSettings(views=(ScreenView.STANDINGS, ScreenView.NOW)),
            ['now1', 'now2', 'table'],
        ),
        (ScreenSettings(mode=ScreenMode.MATCHES, views=()), ['now1', 'now2']),
        (ScreenSettings(mode=ScreenMode.BRACKET), ['table']),
    ],
    # fmt: on
)
def test_pages_follow_the_order_of_the_show(settings, expected):
    result = pages.assemble_pages(settings, PARTS, IDLE)

    assert [p.key for p in result] == expected


def test_empty_views_are_skipped():
    only_results = ScreenSettings(views=(ScreenView.RESULTS,))

    assert pages.assemble_pages(only_results, PARTS, IDLE) == [IDLE]
    assert pages.assemble_pages(ScreenSettings(), {}, IDLE) == [IDLE]


@pytest.mark.parametrize(
    ('status', 'third_place_open', 'due'),
    [
        (TournamentStatus.ONGOING, False, ['final', 'p3']),
        (TournamentStatus.COMPLETED, True, ['p3']),
        (TournamentStatus.COMPLETED, False, []),
        (TournamentStatus.PAUSED, False, []),
    ],
)
def test_only_the_third_place_match_outlives_the_end(
    status, third_place_open, due
):
    matches = [
        _match('final', round=1),
        _match('p3', round=1, bracket=Bracket.THIRD_PLACE),
    ]
    contestants = {
        'final': _sides('a', 'b', match_id='final'),
        'p3': _sides('c', 'd', match_id='p3'),
    }
    data = _data(
        _tournament(tournament_status=status),
        matches,
        contestants,
        third_place_open=third_place_open,
    )

    assert [m.id for m in pages.select_live_matches(data)] == due
