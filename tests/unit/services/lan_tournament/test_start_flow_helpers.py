"""
tests.unit.services.lan_tournament.test_start_flow_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as view_helpers,
    start_flow_view_helpers as helpers,
    tournament_seeding_service as svc,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    StartGate,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


OPEN = TournamentStatus.REGISTRATION_OPEN
CLOSED = TournamentStatus.REGISTRATION_CLOSED
DRAFT = TournamentStatus.DRAFT
ONE_V_ONE = GameFormat.ONE_V_ONE
FFA = GameFormat.FREE_FOR_ALL
HIGHSCORE = GameFormat.HIGHSCORE


@pytest.fixture(autouse=True)
def plain_texts(monkeypatch):
    monkeypatch.setattr(helpers, 'gettext', lambda msgid, **kw: msgid % kw)
    monkeypatch.setattr(
        helpers,
        'ngettext',
        lambda one, many, num, **kw: (
            (one if num == 1 else many) % {'num': num, **kw}
        ),
    )


@pytest.fixture
def make_tournament():
    def _make(**kwargs):
        defaults = {
            'tournament_status': CLOSED,
            'game_format': ONE_V_ONE,
            'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
            'contestant_type': ContestantType.SOLO,
            'min_players': None,
            'min_teams': None,
            'min_players_in_team': None,
            'max_players_in_team': None,
        }
        return SimpleNamespace(**(defaults | kwargs))

    return _make


def _states(flow):
    return {step.key: step.state for step in flow.steps}


# fmt: off
@pytest.mark.parametrize(
    ('status', 'game_format', 'reason', 'on_board', 'current', 'states'),
    [
        (DRAFT, ONE_V_ONE, None, False, 'draft', ['todo', 'todo', 'todo', 'todo']),
        (OPEN, ONE_V_ONE, None, False, 'registration', ['current', 'todo', 'todo', 'todo']),
        (OPEN, FFA, 'x', False, 'registration', ['current', 'todo', 'todo', 'todo']),
        (CLOSED, ONE_V_ONE, 'x', False, 'seeding', ['done', 'current', 'todo', 'todo']),
        (CLOSED, FFA, 'x', False, 'seeding', ['done', 'current', 'todo', 'todo']),
        (CLOSED, ONE_V_ONE, None, False, 'check', ['done', 'done', 'current', 'todo']),
        (CLOSED, ONE_V_ONE, None, True, 'seeding', ['done', 'current', 'todo', 'todo']),
    ],
)
# fmt: on
def test_step_per_status_and_seeding_state(
    make_tournament, status, game_format, reason, on_board, current, states
):
    tournament = make_tournament(
        tournament_status=status, game_format=game_format
    )

    flow = helpers.build_start_flow(tournament, reason, on_board=on_board)

    assert flow.current == current
    assert flow.has_seeding
    assert [s.key for s in flow.steps] == [
        'registration',
        'seeding',
        'check',
        'running',
    ]
    assert [s.state for s in flow.steps] == states


def test_highscore_has_no_seeding_step(make_tournament):
    tournament = make_tournament(game_format=HIGHSCORE)

    flow = helpers.build_start_flow(tournament, 'x')

    assert flow.current == 'check'
    assert not flow.has_seeding
    assert _states(flow) == {
        'registration': 'done',
        'check': 'current',
        'running': 'todo',
    }


@pytest.mark.parametrize(
    'status',
    [
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    ],
)
def test_no_flow_after_the_start(make_tournament, status):
    tournament = make_tournament(tournament_status=status)

    assert helpers.build_start_flow(tournament, on_board=True) is None


def _checklist(tournament, gate=None, **kwargs):
    params = {
        'contestant_count': 8,
        'layout_changed': False,
        'coins_enabled': False,
    } | kwargs
    items = helpers.build_start_checklist(
        tournament, gate or StartGate('open'), **params
    )
    return [(item.state, item.text) for item in items]


def test_checklist_leaves_out_what_does_not_apply(make_tournament):
    tournament = make_tournament(game_format=HIGHSCORE)

    assert _checklist(tournament, layout_changed=True) == [
        ('ok', '8 participants'),
        ('ok', 'Everybody is here'),
    ]


def test_checklist_names_each_problem(make_tournament):
    tournament = make_tournament(
        contestant_type=ContestantType.TEAM, min_players_in_team=2
    )
    gate = StartGate(
        'confirm',
        missing=SimpleNamespace(missing=('a', 'b'), total=9),
        coin_conflicts=('x',),
        incomplete_teams=('Team (1/2)',),
    )

    assert _checklist(
        tournament, gate, layout_changed=True, coins_enabled=True
    ) == [
        ('ok', '8 teams'),
        ('warn', '2 of 9 are not here yet'),
        ('warn', 'The seeding was changed after the generation'),
        ('warn', 'Participants have more coins bound than they own'),
        ('err', 'Some teams are too small'),
    ]
    assert _checklist(tournament, coins_enabled=True)[2:] == [
        ('ok', 'Seeding and generated matches agree'),
        ('ok', 'No coin conflicts'),
        ('ok', 'All teams are complete'),
    ]


def test_checklist_of_a_blocked_gate_judges_no_coins(make_tournament):
    tournament = make_tournament(
        contestant_type=ContestantType.TEAM, min_players_in_team=2
    )
    gate = StartGate('blocked', incomplete_teams=('Team (1/2)',))

    assert _checklist(
        tournament, gate, layout_changed=True, coins_enabled=True
    )[2:] == [
        ('warn', 'The seeding was changed after the generation'),
        ('err', 'Some teams are too small'),
    ]


@pytest.mark.parametrize(
    ('contestant_type', 'field', 'noun'),
    [
        (ContestantType.SOLO, 'min_players', 'participants'),
        (ContestantType.TEAM, 'min_teams', 'teams'),
    ],
)
def test_count_below_the_minimum_only_warns(
    make_tournament, contestant_type, field, noun
):
    tournament = make_tournament(
        contestant_type=contestant_type, **{field: 8}
    )

    assert _checklist(tournament, contestant_count=3)[0] == (
        'warn',
        f'3 {noun}, fewer than the planned minimum of 8',
    )
    assert _checklist(tournament, contestant_count=8)[0] == ('ok', f'8 {noun}')


def _entry(*names, round=0, bracket=None, phase=1, group=None, order=0):
    match = SimpleNamespace(
        round=round,
        bracket=bracket,
        phase=phase,
        group_order=group,
        match_order=order,
    )
    contestants = [
        SimpleNamespace(team_id=None, participant_id=name) for name in names
    ]
    return {'match': match, 'contestants': contestants}


def _cards(tournament, match_data):
    users = {
        name: SimpleNamespace(screen_name=name)
        for data in match_data
        for name in (c.participant_id for c in data['contestants'])
        if name != 'ghost'
    }
    return helpers.build_round_one(tournament, match_data, {}, users)


def test_round_one_of_a_knockout_marks_byes(make_tournament):
    match_data = [
        _entry('c', 'ghost', order=1, bracket=Bracket.WINNERS),
        _entry('a', order=0),
        _entry('lb', 'lb2', bracket=Bracket.LOSERS),
        _entry('later', 'later2', round=1),
        _entry('po', 'po2', phase=2),
    ]

    cards = _cards(make_tournament(), match_data)

    assert [card.entries for card in cards] == [('a', None), ('c', 'Unknown')]
    assert [card.match for card in cards] == [
        match_data[1]['match'],
        match_data[0]['match'],
    ]
    assert all(card.label is None for card in cards)


def test_round_one_of_groups_lists_each_name_once(make_tournament):
    tournament = make_tournament(elimination_mode=EliminationMode.ROUND_ROBIN)
    group_a = [_entry('a', 'b', group=0), _entry('c', 'a', group=0, round=1)]
    group_b = [_entry('d', 'e', group=1)]

    cards = _cards(tournament, group_b + group_a)

    assert [(card.label, card.entries) for card in cards] == [
        ('Group A', ('a', 'b', 'c')),
        ('Group B', ('d', 'e')),
    ]
    assert [card.label for card in _cards(tournament, group_a)] == [
        'Everyone plays everyone'
    ]


def test_round_one_of_ffa_lists_lobbies(make_tournament):
    match_data = [
        _entry('c', 'd', group=1, order=1),
        _entry('a', 'b', group=0),
        _entry('a', 'c', round=1, group=0),
    ]

    cards = _cards(make_tournament(game_format=FFA), match_data)

    assert [(card.label, card.entries) for card in cards] == [
        ('Lobby 1', ('a', 'b')),
        ('Lobby 2', ('c', 'd')),
    ]
    assert _cards(make_tournament(game_format=HIGHSCORE), match_data) == ()


DE_SHORTAGE = ('Double elimination needs at least four contestants.', {})
REOPEN = 'Reopen the registration and add participants.'
NOT_GENERATED = 'Cannot start tournament without generated brackets.'


# fmt: off
@pytest.mark.parametrize(
    ('stale', 'outdated', 'shortage', 'kind', 'text'),
    [
        (True, True, DE_SHORTAGE, 'players', f'{DE_SHORTAGE[0]} {REOPEN}'),
        (True, True, None, 'reseed', 'The seeding is out of date. Re-seed, then generate.'),
        (True, False, None, 'reseed', 'The seeding is out of date. Re-seed, then generate.'),
        (False, True, None, 'generate', 'The seeding is up to date. Now generate the matches again.'),
        (False, False, None, 'generate', NOT_GENERATED),
    ],
)
# fmt: on
def test_seeding_step_names_what_solves_it(
    stale, outdated, shortage, kind, text
):
    peek = svc.InitialDraftPeek(
        stale=stale, outdated=outdated, shortage=shortage
    )

    step = helpers.build_seeding_step(NOT_GENERATED, peek)

    assert (step.kind, step.text) == (kind, text)


def test_seeding_step_fills_in_the_shortage_params():
    peek = svc.InitialDraftPeek(
        shortage=('%(n)s players are too few for groups.', {'n': 3})
    )

    step = helpers.build_seeding_step(NOT_GENERATED, peek)

    assert step.text == f'3 players are too few for groups. {REOPEN}'


@pytest.mark.parametrize('contestant_type', list(ContestantType))
def test_nobody_is_a_warning_and_nobody_is_here(
    make_tournament, contestant_type
):
    tournament = make_tournament(
        game_format=HIGHSCORE, contestant_type=contestant_type
    )
    noun = 'teams' if contestant_type is ContestantType.TEAM else 'participants'

    assert _checklist(tournament, contestant_count=0) == [
        ('warn', f'0 {noun}')
    ]


NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
KINDS = ScheduledActionKind


def _action(kind, minutes, *, done=False):
    return SimpleNamespace(
        kind=kind,
        due_at=NOW + timedelta(minutes=minutes),
        done_at=NOW if done else None,
        outcome=None,
    )


# fmt: off
@pytest.mark.parametrize(
    ('status', 'actions', 'expected'),
    [
        (DRAFT, [(KINDS.CLOSE_REGISTRATION, 60), (KINDS.OPEN_REGISTRATION, 30)], KINDS.OPEN_REGISTRATION),
        (OPEN, [(KINDS.OPEN_REGISTRATION, 30), (KINDS.CLOSE_REGISTRATION, 60)], KINDS.CLOSE_REGISTRATION),
        (CLOSED, [(KINDS.OPEN_REGISTRATION, 10), (KINDS.CLOSE_REGISTRATION, 30), (KINDS.REMIND_CHECKIN, 90), (KINDS.REMIND_START, 60)], KINDS.REMIND_START),
        (CLOSED, [(KINDS.CLOSE_REGISTRATION, 30)], None),
        (DRAFT, [], None),
    ],
)
# fmt: on
def test_next_planned_action_per_status(
    make_tournament, monkeypatch, status, actions, expected
):
    monkeypatch.setattr(
        view_helpers,
        '_SCHEDULED_KIND_LABELS',
        {kind: (lambda kind=kind: kind.name) for kind in KINDS},
    )
    tournament = make_tournament(tournament_status=status)

    action = helpers.build_next_planned_action(
        tournament, [_action(kind, m) for kind, m in actions], NOW
    )

    if expected is None:
        assert action is None
    else:
        assert action['kind_label'] == expected.name
        assert action['due_at'] == NOW + timedelta(minutes=dict(actions)[expected])


def test_next_planned_action_skips_done_and_late_ones(
    make_tournament, monkeypatch
):
    monkeypatch.setattr(
        view_helpers,
        '_SCHEDULED_KIND_LABELS',
        {kind: (lambda kind=kind: kind.name) for kind in KINDS},
    )
    tournament = make_tournament()

    action = helpers.build_next_planned_action(
        tournament,
        [
            _action(KINDS.REMIND_CHECKIN, -600),
            _action(KINDS.CLOSE_CHECKIN, 5, done=True),
            _action(KINDS.REMIND_START, 20),
        ],
        NOW,
    )

    assert action['kind_label'] == 'REMIND_START'
