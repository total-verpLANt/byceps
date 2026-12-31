"""
tests.unit.services.lan_tournament.test_tmt2_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from byceps.services.lan_tournament.models.tmt2 import (
    SeriesMap,
    Tmt2Mode,
    Tmt2Session,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.lan_tournament.tmt2_view_helpers import (
    build_hero,
    build_panel,
    determine_viewer,
)


NOW = datetime(2026, 12, 30, 20, 0)
A, B = MatchSide.A, MatchSide.B
NAMES = {'a': 'Rush B Rentner', 'b': 'Lag United'}
POOL = ('de_ancient', 'de_inferno', 'de_mirage', 'de_nuke', 'de_overpass')
PASSWORD = 'eule37'

# fmt: off
VETO = (
    VetoStep(kind=VetoKind.BAN, side=A, map_name='de_overpass'),
    VetoStep(kind=VetoKind.BAN, side=B, map_name='de_ancient'),
    VetoStep(kind=VetoKind.PICK, side=A),
    VetoStep(kind=VetoKind.PICK, side=B),
    VetoStep(kind=VetoKind.DECIDER, side=None),
)
DONE = (
    *VETO[:2],
    replace(VETO[2], map_name='de_nuke'),
    replace(VETO[3], map_name='de_inferno'),
    replace(VETO[4], map_name='de_mirage'),
)
# fmt: on


def _session(state, **changes):
    values = {
        'id': UUID(int=1),
        'party_id': 'party',
        'tournament_id': UUID(int=2),
        'match_id': UUID(int=3),
        'pairing_generation': 1,
        'contestant_a_id': UUID(int=4),
        'contestant_b_id': UUID(int=5),
        'mode': Tmt2Mode.TMT2,
        'state': state,
        'problem': None,
        'revision': 1,
        'best_of': 3,
        'map_pool': POOL,
        'start_side': A,
        'steps': DONE,
        'step_deadline': None,
        'confirmed_at_a': None,
        'confirmed_at_b': None,
        'ready_check_since': None,
        'alerted_at': None,
        'queued_at': None,
        'webhook_token_hash': None,
        'tmt_match_id': None,
        'server_ip': '10.37.0.21',
        'server_port': 27015,
        'server_password': PASSWORD,
        'assigned_at': None,
        'live_at': None,
        'polled_at': None,
        'maps': (),
        'attempts': 0,
        'next_attempt_at': None,
        'last_error': None,
        'release_pending': False,
        'created_at': NOW,
        'updated_at': NOW,
        'closed_reason': None,
    } | changes
    return Tmt2Session(**values)


def _panel(session, viewer, **kwargs):
    return build_panel(session, viewer, team_names=NAMES, now=NOW, **kwargs)


# fmt: off
@pytest.mark.parametrize(
    ('user', 'is_orga', 'expected'),
    [
        (1, False, 'captain_a'),
        (2, False, 'member_a'),
        (3, False, 'captain_b'),
        (2, True, 'member_a'),
        (9, True, 'orga'),
        (9, False, 'guest'),
        (None, False, 'guest'),
    ],
)
# fmt: on
def test_viewer_is_resolved_from_captain_and_members(user, is_orga, expected):
    sides = {'a': (1, {1, 2}), 'b': (3, {3})}

    assert determine_viewer(user, sides, is_orga=is_orga) == expected


@pytest.mark.parametrize(
    'viewer', ['captain_a', 'captain_b', 'member_a', 'member_b', 'orga']
)
@pytest.mark.parametrize('state', [Tmt2State.ASSIGNED, Tmt2State.LIVE])
def test_connect_line_for_those_who_may_join(state, viewer):
    panel = _panel(_session(state), viewer)

    assert panel.connect_line == (
        f'password "{PASSWORD}"; connect 10.37.0.21:27015'
    )
    assert PASSWORD not in repr(panel)


@pytest.mark.parametrize(
    'state', [s for s in Tmt2State if s != Tmt2State.CLOSED]
)
def test_guest_model_never_holds_connect_data(state):
    panel = _panel(_session(state), 'guest')

    assert panel.connect_line is None
    assert PASSWORD not in str(vars(panel))
    assert '10.37.0.21' not in str(vars(panel))


@pytest.mark.parametrize(
    'state',
    [Tmt2State.WAITING, Tmt2State.READY_CHECK, Tmt2State.NEEDS_ORGA],
)
def test_no_connect_line_outside_of_a_server(state):
    # The columns stay filled for a moment after a release.
    assert _panel(_session(state), 'captain_a').connect_line is None


# fmt: off
@pytest.mark.parametrize(
    ('password', 'ip', 'expected'),
    [
        (None, '10.0.0.1', 'connect 10.0.0.1:27015'),
        ('a"; quit', '10.0.0.1', 'connect 10.0.0.1:27015'),
        ('pw', '10.0.0.1;quit', None),
    ],
)
# fmt: on
def test_only_console_safe_values_reach_the_line(password, ip, expected):
    session = _session(
        Tmt2State.ASSIGNED, server_password=password, server_ip=ip
    )

    panel = _panel(session, 'captain_a')

    assert panel.connect_line == expected
    assert panel.password_missing


def test_veto_turn_and_clock():
    session = _session(
        Tmt2State.VETO,
        steps=VETO,
        step_deadline=NOW + timedelta(seconds=62),
    )

    mine = _panel(session, 'captain_a')
    other = _panel(session, 'captain_b')
    member = _panel(session, 'member_a')

    assert (mine.turn, mine.clock, mine.expected_step) == (True, '1:02', 2)
    assert (other.turn, other.hint) == (False, 'your_turn')
    assert (member.can_act, member.turn) == (False, False)
    assert mine.series == ()
    assert [(t.label, t.state) for t in mine.tiles] == [
        ('Ancient', 'ban'),
        ('Inferno', 'free'),
        ('Mirage', 'free'),
        ('Nuke', 'free'),
        ('Overpass', 'ban'),
    ]


def test_clock_does_not_count_below_zero():
    session = _session(
        Tmt2State.VETO,
        steps=VETO,
        step_deadline=NOW - timedelta(seconds=5),
    )

    assert _panel(session, 'guest').clock == '0:00'


def test_stopped_tournament_takes_the_buttons_away():
    panel = _panel(
        _session(Tmt2State.READY_CHECK), 'captain_a', ongoing=False
    )

    assert not panel.can_act


# fmt: off
@pytest.mark.parametrize(
    ('state', 'viewer', 'fast'),
    [
        (Tmt2State.VETO, 'captain_a', True),
        (Tmt2State.VETO, 'orga', True),
        (Tmt2State.VETO, 'guest', False),
        (Tmt2State.LIVE, 'captain_a', False),
        (Tmt2State.LIVE, 'guest', False),
        (Tmt2State.ASSIGNED, 'captain_a', False),
        (Tmt2State.READY_CHECK, 'orga', True),
        (Tmt2State.READY_CHECK, 'captain_a', True),
        (Tmt2State.READY_CHECK, 'guest', False),
        (Tmt2State.WAITING, 'member_b', True),
        (Tmt2State.FAILED, 'captain_a', False),
        (Tmt2State.NEEDS_ORGA, 'captain_a', False),
    ],
)
# fmt: on
def test_fast_only_while_a_change_is_expected(state, viewer, fast):
    assert _panel(_session(state), viewer).fast is fast


def test_closed_session_has_no_panel():
    assert _panel(_session(Tmt2State.CLOSED), 'captain_a') is None


def test_live_series_follows_the_order_of_the_page():
    session = _session(
        Tmt2State.LIVE,
        maps=(
            SeriesMap(
                map_name='de_nuke', score_a=13, score_b=9, state='FINISHED'
            ),
            SeriesMap(
                map_name='de_inferno', score_a=7, score_b=5, state='LIVE'
            ),
            SeriesMap(
                map_name='de_mirage', score_a=0, score_b=0, state='NEXT'
            ),
        ),
    )

    hero = build_hero(session, NAMES, confirmed=False, left_is_a=True)
    swapped = build_hero(session, NAMES, confirmed=False, left_is_a=False)

    assert hero.score == (1, 0)
    assert swapped.score == (0, 1)
    assert [t.score for t in swapped.series] == [(9, 13), (5, 7), None]
    assert hero.series[0].winner == swapped.series[0].winner == NAMES['a']
    assert hero.series[2].needed_at == 1
    assert hero.series[1].needed_at is None


# fmt: off
@pytest.mark.parametrize(
    ('reason', 'confirmed', 'shown'),
    [
        ('result_entered', True, True),
        ('confirmed', True, True),
        ('taken_over', True, False),
        ('result_entered', False, False),
    ],
)
# fmt: on
def test_hero_of_a_closed_session(reason, confirmed, shown):
    session = _session(Tmt2State.CLOSED, closed_reason=reason)

    hero = build_hero(session, NAMES, confirmed=confirmed, left_is_a=True)

    assert (hero is not None) is shown
    if shown:
        assert hero.automatic is (reason == 'result_entered')
