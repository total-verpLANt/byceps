"""
tests.unit.services.lan_tournament.test_scheduled_actions_box_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The "planned actions" box of the admin tournament page and the audit
labels of the check-in and schedule events.
"""

from datetime import datetime, timedelta, UTC
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from jinja2 import Environment, StrictUndefined
from markupsafe import escape
import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
    tournament_schedule_service as schedule_service,
)
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledAction,
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


_TEMPLATES = (
    Path(__file__).resolve().parents[4]
    / 'byceps/services/lan_tournament/blueprints/admin/templates'
    / 'admin/lan_tournament'
)
_VIEW = _TEMPLATES / 'view.html'
_BOX = _TEMPLATES / '_scheduled_actions.html'

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_translation(monkeypatch):
    monkeypatch.setattr(
        helpers, 'gettext', lambda msgid, **kw: msgid % kw if kw else msgid
    )


def _action(kind, *, due_in=timedelta(hours=1), outcome=None):
    return ScheduledAction(
        id=uuid4(),
        tournament_id=uuid4(),
        kind=kind,
        due_at=NOW + due_in,
        done_at=NOW if outcome else None,
        outcome=outcome,
    )


def _render(actions, *, status=TournamentStatus.REGISTRATION_OPEN):
    """Render only the box, as it stands in its partial."""
    source = _BOX.read_text()
    start = source.index('{%- if scheduled_actions|default(none) %}')
    end = source.index('</section>', start)
    end = source.index('{%- endif %}', end) + len('{%- endif %}')
    env = Environment(autoescape=True, undefined=StrictUndefined)
    env.filters['dateformat'] = lambda value: value.strftime('%d.%m.')
    env.filters['timeformat'] = lambda value, _: value.strftime('%H:%M')
    env.globals['_'] = lambda msgid: msgid
    rows = helpers.build_scheduled_action_rows(
        SimpleNamespace(tournament_status=status), actions, NOW
    )
    return env.from_string(source[start:end]).render(scheduled_actions=rows)


def test_no_box_without_actions():
    assert _render([]).strip() == ''


@pytest.mark.parametrize(
    ('outcome', 'label'),
    [
        (schedule_service.OUTCOME_DONE, 'Done'),
        (
            schedule_service.OUTCOME_SKIPPED_STATUS,
            'Skipped: the tournament status did not fit.',
        ),
        (
            schedule_service.OUTCOME_SKIPPED_MATCHES,
            'Skipped: there are matches already.',
        ),
        (schedule_service.OUTCOME_SKIPPED_LATE, 'Skipped: it was too late.'),
        (
            schedule_service.OUTCOME_ORGA_DECIDES,
            'Nobody removed: you decide about missing players.',
        ),
        (
            schedule_service.OUTCOME_REFUSED,
            'Refused: the action was not possible.',
        ),
        (
            schedule_service.OUTCOME_PARTLY_FAILED,
            'Partly: not all missing players could be removed.',
        ),
    ],
)
def test_each_outcome_is_named(outcome, label):
    html = _render(
        [
            _action(
                ScheduledActionKind.CLOSE_CHECKIN,
                due_in=-timedelta(hours=1),
                outcome=outcome,
            )
        ]
    )

    assert str(escape(label)) in html
    assert 'End of check-in' in html
    assert 'planned' not in html
    assert 'overdue' not in html


@pytest.mark.parametrize(
    ('kind', 'label'),
    [
        (ScheduledActionKind.OPEN_REGISTRATION, 'Open registration'),
        (ScheduledActionKind.CLOSE_REGISTRATION, 'Close registration'),
        (ScheduledActionKind.REMIND_CHECKIN, 'Check-in reminder'),
        (ScheduledActionKind.CLOSE_CHECKIN, 'End of check-in'),
        (ScheduledActionKind.REMIND_START, 'Start reminder'),
    ],
)
def test_each_kind_is_named_with_its_time(kind, label):
    html = _render([_action(kind)])

    assert label in html
    assert '24.12., 13:00' in html
    assert 'planned' in html


@pytest.mark.parametrize(
    ('overdue', 'outcome', 'warns'),
    [
        (timedelta(minutes=5), None, False),
        (timedelta(minutes=5, seconds=1), None, True),
        (timedelta(hours=2), 'done', False),
        (-timedelta(minutes=10), None, False),
    ],
)
def test_late_warning(overdue, outcome, warns):
    action = _action(
        ScheduledActionKind.CLOSE_REGISTRATION,
        due_in=-overdue,
        outcome=outcome,
    )

    html = _render([action])

    assert ('the worker is not running' in html) is warns


@pytest.mark.parametrize(
    ('kind', 'status', 'outcome', 'says_so'),
    [
        ('OPEN_REGISTRATION', TournamentStatus.DRAFT, None, True),
        ('OPEN_REGISTRATION', TournamentStatus.DRAFT, 'done', False),
        (
            'OPEN_REGISTRATION',
            TournamentStatus.REGISTRATION_CLOSED,
            None,
            False,
        ),
        ('CLOSE_REGISTRATION', TournamentStatus.DRAFT, None, False),
    ],
)
def test_draft_text(kind, status, outcome, says_so):
    html = _render(
        [_action(ScheduledActionKind[kind], outcome=outcome)], status=status
    )

    assert ('published and opened' in html) is says_so


# notice about times that nothing has planned


_OPENS = NOW + timedelta(hours=1)
_CLOSES = NOW + timedelta(hours=2)


def _timed(status=TournamentStatus.DRAFT, opens=_OPENS, closes=_CLOSES):
    return SimpleNamespace(
        tournament_status=status,
        start_time=None,
        details=TournamentDetails(
            registration_opens_at=opens.replace(tzinfo=None),
            registration_closes_at=closes.replace(tzinfo=None),
        ),
    )


def _planned(kind, due_at, outcome=None):
    return _action(kind, due_in=due_at - NOW, outcome=outcome)


_OPEN = ScheduledActionKind.OPEN_REGISTRATION
_CLOSE = ScheduledActionKind.CLOSE_REGISTRATION
_BOTH = ['Open registration', 'Close registration']


@pytest.mark.parametrize(
    'status',
    [
        TournamentStatus.DRAFT,
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ],
)
def test_times_without_a_row_are_named(status):
    names = helpers.build_unplanned_action_names(_timed(status), [], NOW)

    assert names == _BOTH


@pytest.mark.parametrize(
    ('actions', 'names'),
    [
        ([_planned(_OPEN, _OPENS), _planned(_CLOSE, _CLOSES)], []),
        ([_planned(_OPEN, _OPENS, 'done'), _planned(_CLOSE, _CLOSES)], []),
        ([_planned(_OPEN, _OPENS)], ['Close registration']),
        # A finished action of an earlier time does not cover a new one.
        (
            [
                _planned(_OPEN, NOW - timedelta(days=1), 'done'),
                _planned(_CLOSE, _CLOSES),
            ],
            ['Open registration'],
        ),
    ],
    ids=['normal', 'finished', 'one-missing', 'finished-earlier'],
)
def test_planned_and_finished_actions_are_not_named(actions, names):
    assert helpers.build_unplanned_action_names(_timed(), actions, NOW) == names


@pytest.mark.parametrize(
    'status',
    [
        TournamentStatus.ONGOING,
        TournamentStatus.PAUSED,
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
        None,
    ],
)
def test_no_notice_from_the_start_on(status):
    assert helpers.build_unplanned_action_names(_timed(status), [], NOW) == []


def test_past_times_are_not_named():
    tournament = _timed(opens=NOW - timedelta(hours=1), closes=NOW)

    assert helpers.build_unplanned_action_names(tournament, [], NOW) == []


def _render_notice(names, *, may_edit):
    source = _VIEW.read_text()
    start = source.index('{%- if unplanned_action_names|default(none) %}')
    end = source.index('{%- set has_late = ', start)
    env = Environment(autoescape=True, undefined=StrictUndefined)
    env.globals['_'] = lambda msgid: msgid
    env.globals['url_for'] = lambda endpoint, **kw: f'/{endpoint}'
    env.globals['g'] = SimpleNamespace(
        user=SimpleNamespace(has_permission=lambda name: may_edit)
    )
    return env.from_string(source[start:end]).render(
        unplanned_action_names=names,
        tournament=SimpleNamespace(id=uuid4()),
    )


@pytest.mark.parametrize('may_edit', [True, False])
def test_notice_names_the_actions_and_links_the_editor(may_edit):
    html = _render_notice(_BOTH, may_edit=may_edit)

    assert 'Open registration, Close registration.' in html
    assert 'Save the tournament once, then they are planned.' in html
    assert ('href="/.update_form"' in html) is may_edit


def test_no_notice_without_names():
    assert _render_notice([], may_edit=True).strip() == ''


# audit log


def _entry(event_type, data):
    return SimpleNamespace(event_type=event_type, data=data)


@pytest.mark.parametrize(
    ('event_type', 'label'),
    [
        ('participant-checked-in', 'Checked in'),
        ('participant-check-in-undone', 'Check-in undone'),
        ('participant-no-show-removed', 'Removed as missing'),
        ('scheduled-action-run', 'Automatic action'),
    ],
)
def test_audit_events_are_labelled_and_listed(event_type, label):
    assert helpers.seeding_event_label(event_type) == label
    assert helpers.is_seeding_audit_entry(_entry(event_type, {}))


def test_audit_details_name_the_players():
    first, second = uuid4(), uuid4()
    users = {
        first: SimpleNamespace(screen_name='Ada'),
        second: SimpleNamespace(screen_name='Bob'),
    }
    data = {'user_ids': [str(first), str(second), 'junk']}

    assert (
        helpers._seeding_event_details(
            'participant-checked-in', data, users_by_id=users
        )
        == 'Ada, Bob'
    )
    assert (
        helpers._seeding_event_details(
            'participant-no-show-removed',
            {'user_id': str(second)},
            users_by_id=users,
        )
        == 'Bob'
    )
    entries = [
        _entry('participant-check-in-undone', data),
        _entry('participant-no-show-removed', {'user_id': str(first)}),
    ]
    assert helpers._check_in_user_ids(entries) == {first, second}


def test_audit_details_of_an_automatic_action(monkeypatch):
    monkeypatch.setattr(helpers, '_in_user_timezone', lambda moment: moment)
    data = {
        'kind': 'CLOSE_CHECKIN',
        'due_at': '2026-12-24T18:30:00+00:00',
        'outcome': 'orga_decides',
    }

    details = helpers._seeding_event_details('scheduled-action-run', data)

    assert details == (
        'End of check-in · 24.12. 18:30 · '
        'Nobody removed: you decide about missing players.'
    )
    assert helpers._seeding_event_details('scheduled-action-run', {}) == ''
