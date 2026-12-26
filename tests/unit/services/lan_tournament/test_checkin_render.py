"""
tests.unit.services.lan_tournament.test_checkin_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The player's check-in box, the public details and the schedule step of
the editor, rendered under `StrictUndefined`.
"""

from datetime import datetime, timedelta, UTC
import pathlib
import re
from types import SimpleNamespace

from jinja2 import Environment, StrictUndefined
import pytest

from byceps.services.lan_tournament.blueprints.site import views
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from . import test_create_wizard_render as wizard


_TEMPLATE = pathlib.Path(
    'byceps/services/lan_tournament/blueprints/site/templates'
    '/site/lan_tournament/_checkin.html'
)
_DETAILS_TEMPLATE = _TEMPLATE.with_name('_tournament_details.html')
_NOTE = 'These details are for information only.'

# The fixtures of the editor render tests.
app, ctx, env = wizard.app, wizard.ctx, wizard.env
coins_disabled = wizard.coins_disabled

NOW = datetime.now(UTC).replace(tzinfo=None)
PAST, FUTURE = NOW - timedelta(days=1), NOW + timedelta(days=1)

CAPTAIN, EVERYONE = CheckinMode.CAPTAIN, CheckinMode.EVERYONE
REMOVAL = 'are removed from the tournament'
TEAM_CHANGE = 'Changing your team clears your check-in.'


def _translate(text, **kwargs):
    return text % kwargs if kwargs else text


def _render(box):
    env = Environment(undefined=StrictUndefined, autoescape=True)
    env.globals['_'] = env.globals['gettext'] = _translate
    env.globals['url_for'] = lambda endpoint, **kwargs: endpoint
    env.filters['dateformat'] = lambda value, *args: f'D{value:%d.%m.}'
    env.filters['timeformat'] = lambda value, *args: f'T{value:%H:%M}'
    return env.from_string(_TEMPLATE.read_text()).render(
        checkin_box=box, tournament=SimpleNamespace(id='t1')
    )


def _player(user_id, *, checked=False, team_id='team'):
    return SimpleNamespace(
        user_id=user_id,
        team_id=team_id,
        checked_in_at=NOW if checked else None,
    )


def _box(
    participants,
    *,
    own=0,
    mode=CAPTAIN,
    status=TournamentStatus.REGISTRATION_OPEN,
    team=True,
    captain='u0',
    minimum=None,
    **details,
):
    tournament = SimpleNamespace(
        details=TournamentDetails(checkin_mode=mode, **details),
        tournament_status=status,
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        min_players_in_team=minimum,
    )
    teams = [SimpleNamespace(id='team', captain_user_id=captain)]
    return views._checkin_box(
        tournament,
        participants,
        teams if team else [],
        None if own is None else participants[own],
    )


def _solo(checked=False):
    return [_player('u0', checked=checked, team_id=None)]


def _team(*checked):
    return [_player(f'u{i}', checked=c) for i, c in enumerate(checked)]


# fmt: off
@pytest.mark.parametrize(
    ('box_args', 'expected', 'absent'),
    [
        # no check-in in this tournament
        ((_solo(), {'mode': CheckinMode.OFF, 'team': False}), [], ['lt-checkin']),
        ((_solo(), {'mode': None, 'team': False}), [], ['lt-checkin']),
        # not a participant
        ((_solo(), {'own': None, 'team': False}), [], ['lt-checkin']),
        # before the window
        (
            (_solo(), {'team': False, 'checkin_opens_at': FUTURE, 'checkin_closes_at': FUTURE, 'no_show_rule': NoShowRule.REMOVE}),
            [f'Check-in starts on D{FUTURE:%d.%m.}', f'Check-in ends on D{FUTURE:%d.%m.}', f'T{FUTURE:%H:%M}', REMOVAL],
            ['<form'],
        ),
        # open, not checked in
        (
            (_solo(), {'team': False, 'checkin_closes_at': FUTURE}),
            ['You are not checked in yet.', f'Check-in is open until D{FUTURE:%d.%m.}', 'action=".check_in"', '>Check in<'],
            ['action=".check_in_undo"', REMOVAL, TEAM_CHANGE],
        ),
        # checked in, window open
        (
            (_solo(True), {'team': False}),
            ['You are checked in.', 'Check-in is open.', 'action=".check_in_undo"', 'Undo check-in'],
            ['action=".check_in"'],
        ),
        # team member in captain mode
        (
            (_team(False, False), {'own': 1}),
            ['Your captain checks in the team.', 'Your team is not checked in yet.', TEAM_CHANGE],
            ['<form'],
        ),
        # captain with a partly checked-in team
        (
            (_team(True, False, False), {}),
            ['Your team is checked in.', '1 of 3 team members are checked in.', 'Check in team', 'Undo team check-in'],
            ['needed'],
        ),
        # everyone mode in a team
        (
            (_team(False, True, True), {'mode': EVERYONE, 'minimum': 2}),
            ['2 of 3 team members are checked in, 2 are needed.', 'You are not checked in yet.', 'action=".check_in"', TEAM_CHANGE],
            ['action=".check_in_undo"', 'captain'],
        ),
        (
            (_team(True, False), {'mode': EVERYONE}),
            ['1 of 2 team members are checked in, 2 are needed.'],
            ['action=".check_in"'],
        ),
        # window over
        (
            (_solo(), {'team': False, 'checkin_closes_at': PAST, 'no_show_rule': NoShowRule.REMOVE}),
            ['Check-in has already ended.'],
            ['<form', REMOVAL],
        ),
        # tournament started
        (
            (_solo(True), {'team': False, 'status': TournamentStatus.ONGOING}),
            ['You are checked in.', 'Check-in is not possible in this tournament status.'],
            ['<form'],
        ),
        # removal is announced only with a rule and an end
        ((_solo(), {'team': False, 'no_show_rule': NoShowRule.REMOVE}), ['<form'], [REMOVAL]),
    ],
)
# fmt: on
def test_box_states(box_args, expected, absent):
    participants, kwargs = box_args

    html = _render(_box(participants, **kwargs))

    for text in expected:
        assert text in html
    for text in absent:
        assert text not in html


def _details_html(monkeypatch, **details):
    """Render the public details the way the site view builds them."""
    monkeypatch.setattr(views, 'gettext', lambda text: text)
    tournament = SimpleNamespace(
        details=TournamentDetails(**details), elimination_mode=None
    )
    env_ = Environment(undefined=StrictUndefined, autoescape=True)
    env_.globals['_'] = _translate
    env_.filters['dateformat'] = lambda value, *args: f'D{value:%d.%m.}'
    env_.filters['timeformat'] = lambda value, *args: f'T{value:%H:%M}'
    return env_.from_string(_DETAILS_TEMPLATE.read_text()).render(
        public_details=views._translate_public_details(tournament)
    )


def _groups(html):
    """Return the labels in the enforced group and in the other one."""
    enforced, _, other = html.partition('Further details')
    return (
        re.findall(r'<dt>(.*?)</dt>', enforced),
        re.findall(r'<dt>(.*?)</dt>', other),
    )


_ALL_ENFORCED = {
    'registration_opens_at': FUTURE,
    'registration_closes_at': FUTURE,
    'late_signup': True,
    'checkin_opens_at': FUTURE,
    'checkin_closes_at': FUTURE,
    'checkin_mode': EVERYONE,
    'no_show_rule': NoShowRule.REMOVE,
    'onsite_only': True,
    'reminders': True,
}


# fmt: off
@pytest.mark.parametrize(
    ('details', 'enforced', 'informative'),
    [
        (
            _ALL_ENFORCED,
            ['Registration opens', 'Registration closes', 'Check-in from', 'Check-in until', 'Check-in', 'Without check-in', 'Late sign-up', 'On-site guests only'],
            [],
        ),
        (
            {'late_signup': True, 'participation_prizes': True, 'planned_end': FUTURE},
            ['Late sign-up'],
            ['Participation prizes', 'Planned end'],
        ),
        ({'map_veto': True}, [], ['Map veto']),
        # without a check-in mode its settings do nothing
        (
            {'checkin_opens_at': FUTURE, 'checkin_closes_at': FUTURE, 'no_show_rule': NoShowRule.ORGA_DECIDES},
            [],
            ['Check-in from', 'Check-in until', 'Without check-in'],
        ),
        (
            {'checkin_mode': CheckinMode.OFF, 'checkin_opens_at': FUTURE},
            ['Check-in'],
            ['Check-in from'],
        ),
        # without an end nobody is removed
        (
            {'checkin_mode': EVERYONE, 'no_show_rule': NoShowRule.REMOVE},
            ['Check-in'],
            ['Without check-in'],
        ),
        (
            {'checkin_mode': CAPTAIN, 'no_show_rule': NoShowRule.ORGA_DECIDES},
            ['Check-in', 'Without check-in'],
            [],
        ),
    ],
)
# fmt: on
def test_details_note_covers_information_only(
    ctx, monkeypatch, details, enforced, informative
):
    html = _details_html(monkeypatch, **details)

    assert _groups(html) == (enforced, informative)
    assert (_NOTE in html) == bool(informative)
    assert ('Further details' in html) == bool(informative)


_SCHEDULE_CAPTIONS = {
    'registration_opens_at': 'A draft is also published then.',
    'registration_closes_at': 'Registration closes by itself',
    'checkin_opens_at': 'Players can check in from this time.',
    'checkin_closes_at': (
        'Without an end time nobody is removed. '
        'A time in the past removes nobody.'
    ),
    'checkin_mode': 'Without a choice there is no check-in.',
    'no_show_rule': 'not once matches exist or the tournament is running',
    'late_signup': 'until the matches exist',
    'reminders': '60 minutes before the tournament starts',
    'onsite_only': 'Without a check-in it is checked at sign-up.',
}


def test_editor_says_who_must_check_in_without_a_minimum(env, ctx):
    step = wizard._step(wizard._render(env, wizard._make_form()), 4)

    assert 'Without a minimum size all members have to check in.' in step


def test_editor_says_that_a_draft_is_published(env, ctx):
    step = wizard._step(wizard._render(env, wizard._make_form()), 4)

    for name, text in _SCHEDULE_CAPTIONS.items():
        control = re.search(rf'<(?:input|select)[^>]*name="{name}"[^>]*>', step)
        assert f'aria-describedby="{name}-cap"' in control.group(0), name
        caption = re.search(
            rf'<div class="form-caption[^"]*" id="{name}-cap">(.*?)</div>',
            step,
            re.DOTALL,
        )
        assert text in caption.group(1), name

    # The note covers only the fields above the sign-up block.
    notes = re.findall(r'<p class="lt-wiz-info">(.*?)</p>', step, re.DOTALL)
    assert [('for information only' in note) for note in notes] == [True, False]
    assert step.index(notes[0]) < step.index('name="planned_end"')
    assert step.index(notes[1]) < step.index('name="registration_opens_at"')
    assert 'Registration stays closed' not in step
