"""
tests.integration.services.lan_tournament.test_waiting_teams_checkin_pages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A waiting team does not appear in the check-in of the site.
"""

# Fixtures imported from the waitlist tests are also parameter names.
# ruff: noqa: F401, F811

from datetime import datetime, timedelta, UTC
import re

from byceps.services.lan_tournament import tournament_service
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)

from tests.integration.services.lan_tournament.test_team_waitlist_routes import (
    _new_team,
    _waiting_team_ids,
)
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _assign_orga,
    _get,
    _open_tournament,
    _post,
    any_site_app,
    gv_app,
    gv_site,
    make_player,
    SITE,
    ticket_category,
    tv36_app,
    tv36_site,
)


BOX = 'class="block lt-checkin"'
REMOVAL = 'are removed from the tournament'


def _setup(party, make_player):
    """Return an open check-in with one regular and one waiting team."""
    now = datetime.now(UTC).replace(tzinfo=None)
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=1,
        details=TournamentDetails(
            checkin_mode=CheckinMode.EVERYONE,
            checkin_opens_at=now - timedelta(hours=1),
            checkin_closes_at=now + timedelta(hours=1),
            no_show_rule=NoShowRule.REMOVE,
            waitlist_enabled=True,
            waitlist_auto_promote=True,
        ),
    )
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    assert _waiting_team_ids(tournament) == [waiting.id]
    return tournament, regular, waiting


def _check_in(app, tournament, team):
    url = f'{SITE}/{tournament.id}/check-in'
    _, flashes = _post(app, team.captain, url)
    assert [category for category, _ in flashes] == ['success']


def test_orga_panel_leaves_out_waiting_teams(any_site_app, party, make_player):
    app = any_site_app
    tournament, regular, waiting = _setup(party, make_player)
    orga = _assign_orga(make_player, tournament)

    page = _get(app, f'{SITE}/{tournament.id}', orga)

    panel = page[page.index('id="orga-checkin"') :]
    panel = panel[: panel.index('</details>')]
    assert regular.name in panel
    assert waiting.name not in panel
    assert waiting.captain.screen_name not in panel
    assert str(waiting.participant_id) not in panel
    assert '0 of 1 persons checked in' in panel


def test_member_of_waiting_team_gets_no_checkin_box(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament, regular, waiting = _setup(party, make_player)
    url = f'{SITE}/{tournament.id}'

    page = _get(app, url, waiting.captain)

    assert BOX not in page
    assert f'action="{url}/check-in"' not in page
    assert 'You are not checked in yet.' not in page
    assert REMOVAL not in page
    assert 'Waitlist #1' in page

    control = _get(app, url, regular.captain)
    assert BOX in control
    assert f'action="{url}/check-in"' in control
    assert REMOVAL in control


def test_start_notice_ignores_waiting_teams(any_site_app, party, make_player):
    app = any_site_app
    tournament, regular, _ = _setup(party, make_player)
    orga = _assign_orga(make_player, tournament)
    url = f'{SITE}/{tournament.id}'
    assert tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    ).is_ok()

    # Only the captain of the regular team is missing.
    assert '1 participant is not checked in.' in _get(app, url, orga)

    _check_in(app, tournament, regular)

    page = _get(app, url, orga)
    assert 'Start tournament' in page
    assert 'not checked in.' not in page


def test_checked_in_total_ignores_waiting_teams(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament, regular, waiting = _setup(party, make_player)
    _check_in(app, tournament, regular)

    page = _get(app, f'{SITE}/{tournament.id}')

    assert set(re.findall(r'\d+ of \d+ checked in', page)) == {
        '1 of 1 checked in'
    }
    # The player list still shows everyone, and its total agrees with it.
    assert 'Show all players (2)' in page
    assert waiting.captain.screen_name in page
