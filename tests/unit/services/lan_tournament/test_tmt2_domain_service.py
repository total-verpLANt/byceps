"""
tests.unit.services.lan_tournament.test_tmt2_domain_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import timedelta
import hashlib
import json
from pathlib import Path
from random import Random
import shutil
import subprocess
from types import SimpleNamespace
import unicodedata

import pytest

from byceps.services.lan_tournament import (
    tournament_tmt2_domain_service as tmt2,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Problem,
    Tmt2SessionID,
    VetoKind,
    VetoStep,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SeriesScore,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestantID,
)

from tests.helpers import generate_uuid


A, B = MatchSide.A, MatchSide.B

SCHEDULE_JS = (
    Path(__file__).parents[4]
    / 'byceps/static/behavior/lan_tournament_schedule.js'
)


def _pool(size):
    return tuple(f'map_{i}' for i in range(size))


def _shape(steps):
    return [
        f'{step.kind.value}:{step.side.name if step.side else "-"}'
        for step in steps
    ]


def _play(steps, pool, *, drawn=False):
    """Choose the first free map until the veto is done."""
    while tmt2.current_step(steps) is not None:
        name = tmt2.free_maps(steps, pool)[0]
        steps = tmt2.apply_step(steps, name, pool=pool, drawn=drawn).unwrap()
    return steps


# -------------------------------------------------------------------- #
# text rules
# -------------------------------------------------------------------- #


# fmt: off
@pytest.mark.parametrize(
    'raw, expected',
    [
        ('a"b',        'ab'),
        ('a;b',        'ab'),
        ('a\\b',       'ab'),
        ('a\nb',       'a b'),
        ('a\x00b',     'ab'),
        ('a\x1bb',     'ab'),
        ('a\u202eb',   'ab'),
        ('a\u200bb',   'ab'),
        ('x"; quit',   'x quit'),
    ],
)
# fmt: on
def test_sanitize_rcon_text_strips_injection_characters(raw, expected):
    result = tmt2.sanitize_rcon_text(raw, 50)

    assert result == expected
    assert not any(unicodedata.category(c) in {'Cc', 'Cf'} for c in result)


def test_sanitize_rcon_text_truncates_and_collapses_whitespace():
    assert tmt2.sanitize_rcon_text('  a \t\t b \u00a0 c  ', 50) == 'a b c'
    assert tmt2.sanitize_rcon_text('ab cdef', 3) == 'ab'
    assert tmt2.sanitize_rcon_text('abc', 0) == ''


def test_parse_map_pool_accepts_names_workshop_ids_and_suffix():
    raw = ' de_Ancient, de_anubis/Anubis\n3070923343/fy_pool_day\r\n123456\n,'

    assert tmt2.parse_map_pool(raw).unwrap() == (
        'de_ancient',
        'de_anubis/anubis',
        '3070923343/fy_pool_day',
        '123456',
    )


@pytest.mark.parametrize('raw', [None, '', ' , \n '])
def test_parse_map_pool_treats_blank_input_as_empty(raw):
    assert tmt2.parse_map_pool(raw).unwrap() == ()


# fmt: off
@pytest.mark.parametrize(
    'raw, error',
    [
        ('de dust2',               tmt2.MAP_POOL_INVALID_ERROR),
        ('de_dust2;quit',          tmt2.MAP_POOL_INVALID_ERROR),
        ('de_dust2"',              tmt2.MAP_POOL_INVALID_ERROR),
        ('../de_dust2',            tmt2.MAP_POOL_INVALID_ERROR),
        ('a' * 49,                 tmt2.MAP_POOL_INVALID_ERROR),
        ('de_dust2, DE_DUST2',     tmt2.MAP_POOL_DUPLICATE_ERROR),
        ('de_anubis,de_anubis/a',  tmt2.MAP_POOL_DUPLICATE_ERROR),
        (
            ','.join(f'map_{i}' for i in range(17)),
            tmt2.MAP_POOL_TOO_LARGE_ERROR,
        ),
    ],
)
# fmt: on
def test_parse_map_pool_rejects_invalid_duplicate_and_oversize(raw, error):
    assert tmt2.parse_map_pool(raw).unwrap_err() == error


def test_build_hostname_sanitises_caps_and_falls_back():
    assert (
        tmt2.build_hostname('TV36', 'CS2 Cup', 'A', 'B')
        == 'TV36 - CS2 Cup | A vs B'
    )
    assert tmt2.build_hostname('P' * 50, 'T' * 50, 'A' * 50, 'B' * 50) == (
        f'{"P" * 20} - {"T" * 24} | {"A" * 20} vs {"B" * 20}'
    )
    assert tmt2.build_hostname('', '', '"', ';') == 'Team A vs Team B'


def test_token_is_stored_hashed_and_compared_in_constant_time(monkeypatch):
    stored = tmt2.hash_webhook_token('right')
    calls = []
    real_compare = tmt2.hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real_compare(a, b)

    monkeypatch.setattr(tmt2.hmac, 'compare_digest', spy)

    assert stored == hashlib.sha256(b'right').hexdigest()
    assert tmt2.token_matches('right', stored) is True
    assert len(calls) == 1
    assert tmt2.token_matches('wrong', stored) is False
    assert tmt2.token_matches(None, stored) is False
    assert tmt2.token_matches('', tmt2.hash_webhook_token('')) is False


# fmt: off
@pytest.mark.parametrize(
    'response, expected',
    [
        ('sv_password = s3cret',                's3cret'),
        ('noise\r\nsv_password = abc\r\nmore',  'abc'),
        ('sv_password = ',                      None),
        ('my_sv_password = x',                  None),
    ],
)
# fmt: on
def test_parse_server_password(response, expected):
    assert tmt2.parse_server_password(response) == expected


# fmt: off
@pytest.mark.parametrize(
    'text, expected',
    [
        ('s3cret',     True),
        ('two words',  True),
        ('a";quit',    False),
        ('a  b',       False),
        ('',           False),
        ('p' * 129,    False),
    ],
)
# fmt: on
def test_is_console_safe(text, expected):
    assert tmt2._is_console_safe(text) is expected


# -------------------------------------------------------------------- #
# veto
# -------------------------------------------------------------------- #


_PICKS_2 = ['PICK:A', 'PICK:B']

# fmt: off
@pytest.mark.parametrize(
    'best_of, pool_size, expected',
    [
        (1, 3, ['BAN:A', 'BAN:B', 'DECIDER:-']),
        (1, 5, ['BAN:A', 'BAN:B', 'BAN:A', 'BAN:B', 'DECIDER:-']),
        (3, 4, ['BAN:A', 'PICK:B', 'PICK:A', 'DECIDER:-']),
        (3, 5, ['BAN:A', 'BAN:B', *_PICKS_2, 'DECIDER:-']),
        (3, 7, ['BAN:A', 'BAN:B', *_PICKS_2, 'BAN:A', 'BAN:B', 'DECIDER:-']),
        (5, 7, ['BAN:A', 'BAN:B', *_PICKS_2, *_PICKS_2, 'DECIDER:-']),
        (
            5, 9,
            ['BAN:A', 'BAN:B', *_PICKS_2, *_PICKS_2,
             'BAN:A', 'BAN:B', 'DECIDER:-'],
        ),
    ],
)
# fmt: on
def test_plan_veto_shapes(best_of, pool_size, expected):
    steps = tmt2.plan_veto(best_of, _pool(pool_size), A)

    assert _shape(steps) == expected


def test_plan_veto_starts_with_the_drawn_side():
    steps = tmt2.plan_veto(3, _pool(7), B)

    assert [step.side for step in steps] == [B, A, B, A, B, A, None]


@pytest.mark.parametrize('best_of', [1, 3, 5])
def test_plan_veto_uses_every_map_once(best_of):
    for size in range(best_of, tmt2.MAX_MAP_POOL + 1):
        pool = _pool(size)

        steps = _play(tmt2.plan_veto(best_of, pool, A), pool)

        assert len(steps) == size
        assert sorted(step.map_name for step in steps) == sorted(pool)
        assert len(tmt2.series_maps(steps)) == best_of


# fmt: off
@pytest.mark.parametrize(
    'best_of, pool_size, bans',
    [(1, 1, 0), (1, 2, 1), (3, 3, 0), (3, 4, 1), (5, 5, 0), (5, 6, 1)],
)
# fmt: on
def test_small_pool_drops_bans_only(best_of, pool_size, bans):
    steps = tmt2.plan_veto(best_of, _pool(pool_size), A)
    kinds = [step.kind for step in steps]

    assert kinds.count(VetoKind.BAN) == bans
    assert kinds.count(VetoKind.PICK) == best_of - 1
    assert kinds.count(VetoKind.DECIDER) == 1


def test_single_map_pool_needs_no_choice():
    steps = tmt2.plan_veto(1, ('de_nuke',), A)

    assert tmt2.current_step(steps) is None
    assert tmt2.series_maps(steps) == ('de_nuke',)


@pytest.mark.parametrize(
    'best_of, pool_size', [(1, 0), (3, 2), (5, 4), (2, 7), (7, 9)]
)
def test_plan_and_draw_refuse_an_impossible_series(best_of, pool_size):
    with pytest.raises(ValueError):
        tmt2.plan_veto(best_of, _pool(pool_size), A)
    with pytest.raises(ValueError):
        tmt2.draw_maps(best_of, _pool(pool_size), Random(1))  # noqa: S311


def test_draw_maps_takes_distinct_maps_of_the_pool():
    pool = _pool(7)

    drawn = tmt2.draw_maps(5, pool, Random(1))  # noqa: S311

    assert len(set(drawn)) == 5
    assert set(drawn) <= set(pool)
    assert drawn != tmt2.draw_maps(5, pool, Random(2))  # noqa: S311


def test_apply_step_fills_the_current_step_and_then_the_decider():
    pool = _pool(3)
    steps = tmt2.plan_veto(1, pool, A)

    first = tmt2.apply_step(steps, 'map_1', pool=pool, drawn=False).unwrap()

    assert [s.map_name for s in first] == ['map_1', None, None]
    assert tmt2.free_maps(first, pool) == ('map_0', 'map_2')
    assert tmt2.current_step(first) == first[1]

    done = tmt2.apply_step(first, 'map_0', pool=pool, drawn=True).unwrap()

    assert [s.map_name for s in done] == ['map_1', 'map_0', 'map_2']
    assert [s.drawn for s in done] == [False, True, False]
    assert tmt2.current_step(done) is None


def test_apply_step_refuses_a_taken_or_foreign_map_and_a_finished_veto():
    pool = _pool(3)
    steps = tmt2.apply_step(
        tmt2.plan_veto(1, pool, A), 'map_1', pool=pool, drawn=False
    ).unwrap()

    for name in ('map_1', 'de_foreign'):
        result = tmt2.apply_step(steps, name, pool=pool, drawn=False)
        assert result.unwrap_err() == tmt2.MAP_NOT_FREE_ERROR

    result = tmt2.apply_step(
        _play(steps, pool), 'map_0', pool=pool, drawn=False
    )
    assert result.unwrap_err() == tmt2.VETO_FINISHED_ERROR


def test_series_maps_lists_picks_in_order_then_the_decider():
    steps = (
        VetoStep(kind=VetoKind.BAN, side=A, map_name='banned'),
        VetoStep(kind=VetoKind.PICK, side=B, map_name='first'),
        VetoStep(kind=VetoKind.PICK, side=A, map_name='second'),
        VetoStep(kind=VetoKind.DECIDER, side=None, map_name='last'),
    )

    assert tmt2.series_maps(steps) == ('first', 'second', 'last')


@pytest.mark.parametrize(
    'details, first, later',
    [
        (TournamentDetails(), timedelta(minutes=5), timedelta(seconds=60)),
        (
            SimpleNamespace(tmt2_first_step_minutes=2, tmt2_step_seconds=30),
            timedelta(minutes=2),
            timedelta(seconds=30),
        ),
    ],
)
def test_first_step_of_each_side_gets_the_long_limit(details, first, later):
    pool = _pool(7)
    steps = tmt2.plan_veto(3, pool, B)
    limits = []
    while tmt2.current_step(steps) is not None:
        limits.append(tmt2.step_limit(details, steps))
        steps = tmt2.apply_step(
            steps, tmt2.free_maps(steps, pool)[0], pool=pool, drawn=False
        ).unwrap()

    assert limits == [first, first, later, later, later, later]
    with pytest.raises(ValueError):
        tmt2.step_limit(details, steps)


# -------------------------------------------------------------------- #
# best of
# -------------------------------------------------------------------- #


def _tournament(mode, **best_of):
    return SimpleNamespace(
        elimination_mode=mode,
        playoff_elimination_mode=None,
        details=TournamentDetails(**best_of),
    )


def _match(bracket, round_, phase=1):
    return SimpleNamespace(bracket=bracket, round=round_, phase=phase)


def _scheduled_matches(mode, count):
    """One match per round of the schedule, numbered as the engine does."""
    depth = (count - 1).bit_length()
    if mode == EliminationMode.DOUBLE_ELIMINATION:
        matches = [_match(Bracket.WINNERS, r) for r in range(depth)]
        matches.append(_match(Bracket.LOSERS, 1))
        matches.append(_match(Bracket.GRAND_FINAL, 0))
    else:
        matches = [_match(None, r) for r in range(depth)]
        if count >= 3:
            matches.append(_match(Bracket.THIRD_PLACE, depth - 1))
    return matches, depth - 1


def _plan_slots(settings_list, count):
    """Return the time slots the schedule script plans for each setting."""
    script = (
        'const {plan} = require(process.argv[1]);'
        'const [list, count] = JSON.parse(process.argv[2]);'
        'console.log(JSON.stringify(list.map(s => {'
        'const r = plan(s, count);'
        'return {slots: r.slots, rounds: r.rounds.length};})));'
    )
    output = subprocess.run(  # noqa: S603
        [
            shutil.which('node'),
            '-e',
            script,
            str(SCHEDULE_JS),
            json.dumps([settings_list, count]),
        ],
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    return json.loads(output)


_BEST_OF_SETTINGS = [
    {'best_of': 3},
    {'best_of_semifinal': 3},
    {'best_of_final': 3},
    {'best_of_third_place': 3},
    {
        'best_of': 1,
        'best_of_semifinal': 3,
        'best_of_final': 5,
        'best_of_third_place': 7,
    },
    {'best_of': 3, 'best_of_final': 5},
    {},
]


@pytest.mark.skipif(shutil.which('node') is None, reason='node is missing')
@pytest.mark.parametrize(
    'mode, count',
    [
        (EliminationMode.SINGLE_ELIMINATION, 2),
        (EliminationMode.SINGLE_ELIMINATION, 3),
        (EliminationMode.SINGLE_ELIMINATION, 4),
        (EliminationMode.SINGLE_ELIMINATION, 16),
        (EliminationMode.DOUBLE_ELIMINATION, 4),
        (EliminationMode.DOUBLE_ELIMINATION, 16),
    ],
)
def test_best_of_follows_the_schedule_estimate(mode, count):
    settings = [
        {
            'game_format': 'ONE_V_ONE',
            'elimination_mode': mode.value,
            # One lobby of courts, so each round takes one series of slots.
            'parallel_matches': 1024,
            **best_of,
        }
        for best_of in _BEST_OF_SETTINGS
    ]
    matches, last_round = _scheduled_matches(mode, count)

    planned = _plan_slots(settings, count)

    for best_of, plan in zip(_BEST_OF_SETTINGS, planned, strict=True):
        tournament = _tournament(mode, **best_of)
        lengths = [
            tmt2.best_of_for_match(m, tournament, last_round) for m in matches
        ]
        assert plan['rounds'] == len(matches), best_of
        assert plan['slots'] == sum(lengths), best_of


@pytest.mark.skipif(shutil.which('node') is None, reason='node is missing')
def test_best_of_of_a_group_stage_follows_the_schedule_estimate():
    mode = EliminationMode.ROUND_ROBIN
    best_of = {'best_of': 3, 'best_of_semifinal': 5, 'best_of_final': 5}
    settings = {'game_format': 'ONE_V_ONE', 'elimination_mode': mode.value}

    single, series = _plan_slots([settings, {**settings, **best_of}], 4)

    lengths = {
        tmt2.best_of_for_match(
            _match(None, r), _tournament(mode, **best_of), 2
        )
        for r in range(3)
    }
    assert lengths == {3}
    assert series['slots'] == 3 * single['slots']


# fmt: off
@pytest.mark.parametrize(
    'bracket, round_, expected',
    [
        (Bracket.WINNERS,     3, 5),
        (Bracket.WINNERS,     2, 3),
        (Bracket.WINNERS,     1, 1),
        (None,                3, 5),
        (Bracket.LOSERS,      3, 1),
        (Bracket.GRAND_FINAL, 0, 5),
        (Bracket.THIRD_PLACE, 3, 7),
    ],
)
# fmt: on
def test_best_of_by_bracket_and_round(bracket, round_, expected):
    tournament = _tournament(
        EliminationMode.DOUBLE_ELIMINATION,
        best_of_semifinal=3,
        best_of_final=5,
        best_of_third_place=7,
    )

    assert (
        tmt2.best_of_for_match(_match(bracket, round_), tournament, 3)
        == expected
    )


def test_best_of_uses_the_playoff_mode_in_phase_two():
    tournament = _tournament(EliminationMode.ROUND_ROBIN, best_of_final=5)
    tournament.playoff_elimination_mode = EliminationMode.SINGLE_ELIMINATION

    assert tmt2.best_of_for_match(_match(None, 1, phase=2), tournament, 1) == 5
    assert tmt2.best_of_for_match(_match(None, 1), tournament, 1) == 1


# -------------------------------------------------------------------- #
# score
# -------------------------------------------------------------------- #


def _maps(*scores, state='FINISHED'):
    return tuple(
        SeriesMap(map_name=f'map_{i}', score_a=a, score_b=b, state=state)
        for i, (a, b) in enumerate(scores)
    )


def test_rounds_score_against_maps_winner_is_unclear():
    maps = _maps((13, 11), (3, 13), (13, 11))

    assert tmt2.maps_score(maps) == (2, 1)
    assert tmt2.final_score(maps, 3, SeriesScore.MAPS).unwrap() == (2, 1)
    assert tmt2.final_score(maps, 3, None).unwrap() == (2, 1)
    result = tmt2.final_score(maps, 3, SeriesScore.ROUNDS)
    assert result.unwrap_err() == Tmt2Problem.UNCLEAR_RESULT


def test_best_of_one_counts_rounds_and_series_can_count_rounds():
    assert tmt2.final_score(_maps((13, 7)), 1, None).unwrap() == (13, 7)
    assert tmt2.final_score(
        _maps((13, 7), (13, 9)), 3, SeriesScore.ROUNDS
    ).unwrap() == (26, 16)


def test_final_score_ignores_maps_that_were_not_finished():
    maps = (
        *_maps((13, 7), (13, 9)),
        *_maps((0, 0), state='NEXT'),
        *_maps((2, 9), state='LIVE'),
    )

    assert tmt2.final_score(maps, 3, SeriesScore.ROUNDS).unwrap() == (26, 16)
    assert tmt2.maps_score(maps) == (2, 0)


# fmt: off
@pytest.mark.parametrize(
    'maps, best_of, series_score',
    [
        ((),                              1, None),
        (_maps((15, 15)),                 1, None),
        (_maps((13, 7), (7, 13)),         3, SeriesScore.MAPS),
        (_maps((13, 7), (7, 13)),         3, SeriesScore.ROUNDS),
        (_maps((13, 11), (12, 14)),       3, SeriesScore.ROUNDS),
        (_maps((13, 11), state='LIVE'),   1, None),
    ],
)
# fmt: on
def test_final_score_without_a_clear_winner(maps, best_of, series_score):
    result = tmt2.final_score(maps, best_of, series_score)

    assert result.unwrap_err() == Tmt2Problem.UNCLEAR_RESULT


# -------------------------------------------------------------------- #
# create payload
# -------------------------------------------------------------------- #


def _payload(**overrides):
    kwargs = {
        'session_id': Tmt2SessionID(generate_uuid()),
        'hostname': 'TV36 - CS2 Cup | Alpha vs Bravo',
        'team_a_name': 'Alpha',
        'team_a_contestant_id': TournamentMatchToContestantID(generate_uuid()),
        'team_b_name': 'Bravo',
        'team_b_contestant_id': TournamentMatchToContestantID(generate_uuid()),
        'maps': ('de_nuke', 'de_anubis/anubis'),
        'server_password': 'k7mwp3xqd2',
        'closing_password': 'zzr8h4nbtu',
        'webhook_base_url': 'https://lan.example/',
        'webhook_token': 'tok-123',
        'log_address': None,
    }
    kwargs.update(overrides)
    return tmt2.build_create_payload(**kwargs)


def test_payload_has_fixed_maps_with_knife():
    payload = _payload()

    assert payload['mapPool'] == ['de_nuke', 'de_anubis/anubis']
    assert payload['electionSteps'] == [
        {
            'map': {'mode': 'FIXED', 'fixed': 'de_nuke'},
            'side': {'mode': 'KNIFE'},
        },
        {
            'map': {'mode': 'FIXED', 'fixed': 'de_anubis/anubis'},
            'side': {'mode': 'KNIFE'},
        },
    ]
    assert payload['gameServer'] is None
    assert payload['mode'] == 'SINGLE'
    assert payload['matchEndAction'] == 'KICK_ALL'
    assert payload['canClinch'] is True


def test_payload_identifies_the_session_and_its_webhook():
    session_id = Tmt2SessionID(generate_uuid())

    payload = _payload(session_id=session_id)

    assert payload['passthrough'] == f'lt:{session_id}'
    assert tmt2.passthrough_for(session_id) == f'lt:{session_id}'
    assert payload['webhookUrl'] == (
        'https://lan.example/lan-tournaments/integrations/tmt2/sessions/'
        f'{session_id}/webhook'
    )
    assert payload['webhookHeaders'] == {'X-LT-TMT2-Token': 'tok-123'}


def test_payload_without_webhook_address_has_no_webhook_keys():
    payload = _payload(webhook_base_url=None)

    assert 'webhookUrl' not in payload
    assert 'webhookHeaders' not in payload
    assert 'tmtLogAddress' not in payload
    assert _payload(log_address='203.0.113.9:27500')['tmtLogAddress'] == (
        '203.0.113.9:27500'
    )


def test_payload_sets_the_password_and_locks_the_server_at_the_end():
    commands = _payload()['rconCommands']

    assert commands['init'][1:] == ['sv_password "k7mwp3xqd2"']
    assert commands['end'] == ['sv_password "zzr8h4nbtu"']


def test_generated_passwords_are_typeable_and_differ():
    passwords = {tmt2.generate_server_password() for _ in range(200)}

    assert len(passwords) == 200
    for password in passwords:
        assert len(password) == 10
        assert tmt2._is_console_safe(password)
        assert not set(password) & set('0O1lI')


def test_payload_sanitises_names_and_rejects_bad_input():
    payload = _payload(
        team_a_name='A"; quit; "',
        team_b_name='\u202e\x00',
        hostname='H"; rcon_password x',
    )

    assert payload['teamA']['name'] == 'A quit'
    assert payload['teamB']['name'] == 'Team B'
    assert payload['rconCommands']['init'][0] == 'hostname "H rcon_password x"'

    for overrides in (
        {'maps': ()},
        {'maps': ('de_nuke; quit',)},
        {'webhook_token': None},
    ):
        with pytest.raises(ValueError):
            _payload(**overrides)
