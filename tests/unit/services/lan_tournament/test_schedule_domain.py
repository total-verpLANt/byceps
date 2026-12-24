"""
tests.unit.services.lan_tournament.test_schedule_domain
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, timedelta, timezone, UTC

import pytest

from byceps.services.lan_tournament import (
    tournament_schedule_domain_service as domain,
)
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionKind as Kind,
)
from byceps.services.lan_tournament.models.tournament import (
    Tournament,
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID

from tests.helpers import generate_uuid


NOW = datetime(2026, 12, 1, 12, 0)
MINUTE = timedelta(minutes=1)
LATER = NOW + timedelta(days=1)
TEAM_A = TournamentTeamID(generate_uuid())
TEAM_B = TournamentTeamID(generate_uuid())


def _tournament(*, status=TournamentStatus.REGISTRATION_OPEN, **kwargs):
    min_in_team = kwargs.pop('min_players_in_team', None)
    return Tournament(
        id=TournamentID(generate_uuid()),
        party_id=PartyID('lan'),
        name='Cup',
        game=None,
        description=None,
        image_url=None,
        ruleset=None,
        start_time=None,
        created_at=NOW,
        min_players=None,
        max_players=None,
        min_teams=None,
        max_teams=None,
        min_players_in_team=min_in_team,
        max_players_in_team=None,
        contestant_type=None,
        tournament_status=status,
        game_format=None,
        elimination_mode=None,
        details=TournamentDetails(**kwargs),
    )


def _player(*, team_id=None, checked=False, created_at=None, removed=False):
    return TournamentParticipant(
        id=TournamentParticipantID(generate_uuid()),
        user_id=UserID(generate_uuid()),
        tournament_id=TournamentID(generate_uuid()),
        substitute_player=False,
        team_id=team_id,
        created_at=created_at or NOW - timedelta(days=1),
        removed_at=NOW if removed else None,
        checked_in_at=NOW.replace(tzinfo=UTC) if checked else None,
        checked_in_by=UserID(generate_uuid()) if checked else None,
    )


def _all_on(**kwargs):
    values = {
        'registration_opens_at': LATER,
        'registration_closes_at': LATER + MINUTE,
        'checkin_opens_at': LATER + 2 * MINUTE,
        'checkin_closes_at': LATER + 3 * MINUTE,
        'checkin_mode': CheckinMode.EVERYONE,
        'reminders': True,
    }
    values.update(kwargs)
    return TournamentDetails(**values)


def test_planned_actions_return_aware_utc_times():
    start = LATER + timedelta(hours=5)

    actions = domain.planned_actions(_all_on(), start, NOW)

    assert actions == {
        kind: due_at.replace(tzinfo=UTC)
        for kind, due_at in [
            (Kind.OPEN_REGISTRATION, LATER),
            (Kind.CLOSE_REGISTRATION, LATER + MINUTE),
            (Kind.REMIND_CHECKIN, LATER + 2 * MINUTE),
            (Kind.CLOSE_CHECKIN, LATER + 3 * MINUTE),
            (Kind.REMIND_START, start - timedelta(minutes=60)),
        ]
    }
    assert all(t.utcoffset() == timedelta(0) for t in actions.values())


def test_planned_actions_accept_aware_times():
    zone = timezone(timedelta(hours=1))
    start = (LATER + timedelta(hours=5)).replace(tzinfo=UTC).astimezone(zone)

    actions = domain.planned_actions(
        TournamentDetails(reminders=True), start, NOW.replace(tzinfo=UTC)
    )

    assert actions == {
        Kind.REMIND_START: (LATER + timedelta(hours=4)).replace(tzinfo=UTC)
    }


@pytest.mark.parametrize('offset', [-MINUTE, timedelta(0)])
def test_planned_actions_skip_past_times(offset):
    due_at = NOW + offset
    details = _all_on(
        registration_opens_at=due_at,
        registration_closes_at=due_at,
        checkin_opens_at=due_at,
        checkin_closes_at=due_at,
    )
    start = due_at + timedelta(minutes=60)

    assert domain.planned_actions(details, start, NOW) == {}


@pytest.mark.parametrize(
    ('minutes', 'planned'), [(59, False), (60, False), (61, True)]
)
def test_start_reminder_is_60_minutes_before(minutes, planned):
    start = NOW + timedelta(minutes=minutes)

    actions = domain.planned_actions(
        TournamentDetails(reminders=True), start, NOW
    )

    assert actions == (
        {Kind.REMIND_START: (NOW + MINUTE).replace(tzinfo=UTC)}
        if planned
        else {}
    )


# fmt: off
@pytest.mark.parametrize(
    ('details', 'start', 'absent'),
    [
        (_all_on(checkin_mode=CheckinMode.OFF), LATER, {Kind.REMIND_CHECKIN, Kind.CLOSE_CHECKIN}),
        (_all_on(checkin_mode=None), LATER, {Kind.REMIND_CHECKIN, Kind.CLOSE_CHECKIN}),
        (_all_on(reminders=False), LATER, {Kind.REMIND_CHECKIN, Kind.REMIND_START}),
        (_all_on(checkin_opens_at=None), LATER, {Kind.REMIND_CHECKIN}),
        (_all_on(checkin_closes_at=None), LATER, {Kind.CLOSE_CHECKIN}),
        (_all_on(registration_opens_at=None), LATER, {Kind.OPEN_REGISTRATION}),
        (_all_on(registration_closes_at=None), LATER, {Kind.CLOSE_REGISTRATION}),
        (_all_on(), None, {Kind.REMIND_START}),
    ],
)
# fmt: on
def test_planned_actions_need_their_switch(details, start, absent):
    start_time = None if start is None else start + timedelta(hours=5)

    actions = domain.planned_actions(details, start_time, NOW)

    assert set(actions) == set(Kind) - absent


@pytest.mark.parametrize('status', list(TournamentStatus))
@pytest.mark.parametrize('late_signup', [False, True])
@pytest.mark.parametrize('has_matches', [False, True])
def test_accepts_registration(status, late_signup, has_matches):
    tournament = _tournament(status=status, late_signup=late_signup)

    expected = status == TournamentStatus.REGISTRATION_OPEN or (
        status == TournamentStatus.REGISTRATION_CLOSED
        and late_signup
        and not has_matches
    )

    assert (
        domain.accepts_registration(tournament, has_matches=has_matches)
        is expected
    )


@pytest.mark.parametrize(
    ('mode', 'expected'),
    [
        (CheckinMode.CAPTAIN, True),
        (CheckinMode.EVERYONE, True),
        (CheckinMode.OFF, False),
        (None, False),
    ],
)
def test_has_checkin(mode, expected):
    assert domain.has_checkin(_tournament(checkin_mode=mode)) is expected


OPENS = NOW
CLOSES = NOW + timedelta(hours=1)
SECOND = timedelta(seconds=1)


# fmt: off
@pytest.mark.parametrize(
    ('opens', 'closes', 'now', 'expected'),
    [
        (OPENS, CLOSES, OPENS - SECOND, domain.CHECKIN_NOT_STARTED_ERROR),
        (OPENS, CLOSES, OPENS, None),
        (OPENS, CLOSES, CLOSES - SECOND, None),
        (OPENS, CLOSES, CLOSES, domain.CHECKIN_ENDED_ERROR),
        (OPENS, CLOSES, CLOSES + SECOND, domain.CHECKIN_ENDED_ERROR),
        (None, CLOSES, OPENS - timedelta(days=9), None),
        (None, CLOSES, CLOSES, domain.CHECKIN_ENDED_ERROR),
        (OPENS, None, CLOSES + timedelta(days=9), None),
        (OPENS, None, OPENS - SECOND, domain.CHECKIN_NOT_STARTED_ERROR),
        (None, None, NOW, None),
        (datetime(2026, 12, 1, 23, 0), datetime(2026, 12, 2, 1, 0), datetime(2026, 12, 2, 0, 30), None),
    ],
)
# fmt: on
@pytest.mark.parametrize('aware_now', [False, True])
def test_checkin_window(opens, closes, now, expected, aware_now):
    tournament = _tournament(
        checkin_mode=CheckinMode.EVERYONE,
        checkin_opens_at=opens,
        checkin_closes_at=closes,
    )
    if aware_now:
        now = now.replace(tzinfo=UTC)

    assert domain.checkin_refusal(tournament, now) == expected


@pytest.mark.parametrize('status', list(TournamentStatus))
def test_checkin_needs_a_status_before_the_start(status):
    tournament = _tournament(status=status, checkin_mode=CheckinMode.CAPTAIN)

    allowed = status in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    )

    assert domain.checkin_refusal(tournament, NOW) == (
        None if allowed else domain.CHECKIN_STATUS_ERROR
    )


@pytest.mark.parametrize('mode', [CheckinMode.OFF, None])
def test_checkin_is_refused_without_a_checkin(mode):
    tournament = _tournament(checkin_mode=mode)

    assert domain.checkin_refusal(tournament, NOW) == domain.NO_CHECKIN_ERROR


# fmt: off
@pytest.mark.parametrize(
    ('minimum', 'checked', 'expected'),
    [
        (2, [True, True, False], True),
        (2, [True, False, False], False),
        (2, [True], False),
        (None, [True, True], True),
        (None, [True, False], False),
        (None, [], False),
        (0, [False], False),
    ],
)
# fmt: on
def test_team_is_checked_in_with_minimum_members(minimum, checked, expected):
    tournament = _tournament(min_players_in_team=minimum)
    members = [_player(team_id=TEAM_A, checked=c) for c in checked]

    assert domain.is_team_checked_in(tournament, members) is expected


@pytest.mark.parametrize('minimum', [None, 3])
def test_captain_check_in_covers_members_who_join_later(minimum):
    tournament = _tournament(
        checkin_mode=CheckinMode.CAPTAIN, min_players_in_team=minimum
    )
    captain = _player(team_id=TEAM_A, checked=True)
    newcomer = _player(team_id=TEAM_A)
    missing = _player(team_id=TEAM_B)

    assert domain.is_team_checked_in(tournament, [captain, newcomer])
    assert domain.no_shows(tournament, [captain, newcomer, missing], NOW) == [
        missing
    ]


def test_removed_members_do_not_count_for_the_team():
    tournament = _tournament()
    checked = _player(team_id=TEAM_A, checked=True)
    gone = _player(team_id=TEAM_A, removed=True)
    gone_checked = _player(team_id=TEAM_A, checked=True, removed=True)

    assert domain.is_team_checked_in(tournament, [checked, gone])
    assert not domain.is_team_checked_in(tournament, [gone_checked])


def test_no_shows_of_a_solo_tournament():
    tournament = _tournament(checkin_mode=CheckinMode.EVERYONE)
    checked = _player(checked=True)
    missing = _player()
    removed = _player(removed=True)

    actual = domain.no_shows(tournament, [checked, missing, removed], NOW)

    assert actual == [missing]


def test_no_shows_of_a_team_tournament():
    tournament = _tournament(
        checkin_mode=CheckinMode.EVERYONE, min_players_in_team=2
    )
    a1 = _player(team_id=TEAM_A, checked=True)
    a2 = _player(team_id=TEAM_A, checked=True)
    a3 = _player(team_id=TEAM_A)
    b1 = _player(team_id=TEAM_B, checked=True)
    b2 = _player(team_id=TEAM_B)
    loner = _player()
    checked_loner = _player(checked=True)

    actual = domain.no_shows(
        tournament, [a1, b1, a2, loner, a3, b2, checked_loner], NOW
    )

    assert actual == [b1, loner, b2]


@pytest.mark.parametrize('aware', [False, True])
def test_no_shows_ignore_players_who_joined_later(aware):
    tournament = _tournament(checkin_mode=CheckinMode.EVERYONE)
    due_at = NOW.replace(tzinfo=UTC)

    def joined(at, **kwargs):
        if aware:
            at = at.replace(tzinfo=UTC)
        return _player(created_at=at, **kwargs)

    before = joined(NOW - SECOND)
    at_due = joined(NOW)
    after = joined(NOW + SECOND)
    # A late joiner must not spoil a team that was complete at the close.
    member = joined(NOW - MINUTE, team_id=TEAM_A, checked=True)
    late_member = joined(NOW + MINUTE, team_id=TEAM_A)

    actual = domain.no_shows(
        tournament, [before, at_due, after, member, late_member], due_at
    )

    assert actual == [before]


def test_no_shows_are_empty_without_a_checkin():
    tournament = _tournament(checkin_mode=CheckinMode.OFF)

    assert domain.no_shows(tournament, [_player()], NOW) == []
