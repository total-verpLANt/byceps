"""
tests.unit.services.lan_tournament.test_checkin_start_notice
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from types import SimpleNamespace

import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


CAPTAIN = CheckinMode.CAPTAIN
EVERYONE = CheckinMode.EVERYONE


def _players(team_id, *checked_in):
    return [
        SimpleNamespace(
            team_id=team_id,
            checked_in_at=object() if checked else None,
            removed_at=None,
        )
        for checked in checked_in
    ]


# fmt: off
@pytest.mark.parametrize(
    ('mode', 'contestant_type', 'min_size', 'participants', 'missing'),
    [
        # one checked member covers the team, a later member too
        (CAPTAIN, ContestantType.TEAM, None, _players('a', True, False), None),
        (CAPTAIN, ContestantType.TEAM, None, _players('a', False, False), 2),
        # above the minimum size
        (EVERYONE, ContestantType.TEAM, 2, _players('a', True, True, False), None),
        # below the minimum size
        (EVERYONE, ContestantType.TEAM, 3, _players('a', True, False, False), 2),
        (EVERYONE, ContestantType.TEAM, None, _players('a', True, False), 1),
        # players without a team, next to a team that is checked in
        (CAPTAIN, ContestantType.TEAM, None, _players('a', True, False) + _players(None, False, True), 1),
        # one team in, one team out
        (CAPTAIN, ContestantType.TEAM, None, _players('a', True, False) + _players('b', False), 1),
        # the team type follows from the team size
        (CAPTAIN, None, 2, _players('a', True, False), None),
        # solo: every player counts, a stray team does not group them
        (EVERYONE, ContestantType.SOLO, None, _players(None, True, False, False), 2),
        (CAPTAIN, ContestantType.SOLO, None, _players('a', True, False), 1),
    ],
    ids=[
        'captain-later-member',
        'captain-team-out',
        'everyone-above-minimum',
        'everyone-below-minimum',
        'everyone-no-minimum',
        'loose-player',
        'two-teams',
        'derived-team-type',
        'solo',
        'solo-stray-team',
    ],
)
# fmt: on
def test_check_in_notice_counts_players_who_matter(
    monkeypatch, mode, contestant_type, min_size, participants, missing
):
    monkeypatch.setattr(
        helpers.tournament_participant_service,
        'get_participants_for_tournament',
        lambda tournament_id: participants,
    )
    monkeypatch.setattr(
        helpers.tournament_waitlist_repository,
        'get_waiting_team_ids',
        lambda tournament_id: set(),
    )
    monkeypatch.setattr(
        helpers, 'ngettext', lambda one, many, num, **kwargs: str(num)
    )
    tournament = SimpleNamespace(
        id='tournament',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=contestant_type,
        min_players_in_team=min_size,
        max_players_in_team=None,
        details=TournamentDetails(checkin_mode=mode),
    )

    expected = () if missing is None else (str(missing),)

    assert helpers._check_in_notices(tournament) == expected


def test_check_in_notice_leaves_out_waiting_teams(monkeypatch):
    participants = _players('a', False) + _players('waiting', False, False)
    monkeypatch.setattr(
        helpers.tournament_participant_service,
        'get_participants_for_tournament',
        lambda tournament_id: participants,
    )
    monkeypatch.setattr(
        helpers.tournament_waitlist_repository,
        'get_waiting_team_ids',
        lambda tournament_id: {'waiting'},
    )
    monkeypatch.setattr(
        helpers, 'ngettext', lambda one, many, num, **kwargs: str(num)
    )
    tournament = SimpleNamespace(
        id='tournament',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=None,
        max_players_in_team=None,
        details=TournamentDetails(checkin_mode=EVERYONE),
    )

    assert helpers._check_in_notices(tournament) == ('1',)
