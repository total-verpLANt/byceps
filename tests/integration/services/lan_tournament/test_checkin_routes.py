"""
tests.integration.services.lan_tournament.test_checkin_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The check-in routes, the player's box and the orga panel, through the
module templates and the genial-verplant overrides.
"""

from datetime import datetime, timedelta, UTC
import re
from uuid import uuid4

from jinja2 import StrictUndefined
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
    TournamentDetails,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    details_to_json,
)
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import SiteID
from byceps.services.ticketing import ticket_creation_service
from byceps.services.ticketing.dbmodels.ticket import DbTicket

from tests.helpers import http_client, log_in_user

from .test_site_tournament_details import _bind_site


PARTY_ID = PartyID('lan-party-2026-checkin-routes')
BASE = '/lan-tournaments'
S = TournamentStatus
SITES = ['generic', 'genial-verplant']


@pytest.fixture(scope='module')
def checkin_party(make_brand, make_party):
    brand = make_brand('checkinroutesbrand', 'Check-in Routes Brand')
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Check-in Routes')


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, checkin_party):
    return make_ticket_category(checkin_party.id, 'Check-in Routes Entry')


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, checkin_party):
    sites = {
        'generic': (SiteID('checkin-generic'), 'checkin.acmecon.test'),
        'genial-verplant': (
            SiteID('genial-verplant'),
            'gv-checkin.acmecon.test',
        ),
    }
    bindings = []
    apps = {}
    for name, (site_id, server_name) in sites.items():
        binding = _bind_site(site_id, server_name, checkin_party)
        next(binding)
        bindings.append(binding)
        bound = site_service.get_site(site_id).server_name
        app = make_site_app(bound, site_id)
        assert app.jinja_env.undefined is StrictUndefined
        apps[name] = app

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture(scope='module')
def app(site_apps):
    return site_apps['generic']


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    """Make a logged-in user with a ticket, on site if asked."""

    def _make(*, on_site=False):
        user = make_user()
        ticket = ticket_creation_service.create_ticket(
            ticket_category, user, user=user
        )
        if on_site:
            db.session.get(DbTicket, ticket.id).user_checked_in = True
            db.session.commit()
        log_in_user(user.id)
        return user

    return _make


def _tournament(
    *,
    party_id=PARTY_ID,
    mode=CheckinMode.CAPTAIN,
    team=False,
    onsite_only=False,
    late=False,
    closes=None,
    status=S.REGISTRATION_OPEN,
):
    result = tournament_service.create_tournament(
        party_id,
        f'Box {uuid4().hex[:8]}',
        contestant_type=ContestantType.TEAM if team else ContestantType.SOLO,
        max_players_in_team=4 if team else None,
        details=TournamentDetails(
            checkin_mode=mode,
            no_show_rule=NoShowRule.REMOVE,
            checkin_closes_at=closes,
            onsite_only=onsite_only,
            late_signup=late,
        ),
        tournament_status=S.DRAFT,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    for new_status in (S.REGISTRATION_OPEN, status):
        if (
            new_status
            != tournament_service.find_tournament(
                tournament.id
            ).tournament_status
        ):
            changed = tournament_service.change_status(
                tournament.id, new_status
            )
            assert changed.is_ok(), changed.unwrap_err()
    return tournament


def _join(tournament, *users):
    for user in users:
        sign_up = (
            tournament_participant_service.admin_add_participant
            if tournament.contestant_type == ContestantType.TEAM
            else tournament_participant_service.join_tournament
        )
        result = sign_up(tournament.id, user.id)
        assert result.is_ok(), result.unwrap_err()


def _team(tournament, admin, users):
    result = tournament_team_service.admin_create_team_with_members(
        tournament.id,
        f'Team {uuid4().hex[:8]}',
        [u.id for u in users],
        initiator=admin,
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _checked(tournament, *users):
    db.session.expire_all()
    return [
        tournament_repository.find_participant_by_user(
            tournament.id, user.id
        ).checked_in_at
        is not None
        for user in users
    ]


def _path(tournament):
    return f'{BASE}/{tournament.id}'


def _get(app, user, path):
    with http_client(app, user_id=user.id if user else None) as client:
        response = client.get(path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _post(app, user, path, *, follow=True):
    with http_client(app, user_id=user.id if user else None) as client:
        return client.post(path, follow_redirects=follow)


def _text(app, user, path):
    response = _post(app, user, path)
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _box(html):
    """Return the check-in box, or an empty string."""
    start = html.find('lt-checkin ')
    if start < 0:
        start = html.find('lt-checkin"')
    return '' if start < 0 else html[start : html.find('</section>', start)]


@pytest.mark.parametrize('site', SITES)
def test_player_sees_and_uses_the_box(site_apps, make_player, site):
    app = site_apps[site]
    tournament = _tournament(mode=CheckinMode.EVERYONE)
    user, other = make_player(), make_player()
    _join(tournament, user, other)
    path = _path(tournament)

    page = _get(app, user, path)
    assert f'action="{path}/check-in"' in page
    assert f'action="{path}/check-in/undo"' not in page
    assert 'lt-checked-mark' not in page
    assert '0 of 2 checked in' in page

    response = _post(app, user, f'{path}/check-in', follow=False)

    assert response.status_code == 302
    assert response.location.endswith(path)
    assert _checked(tournament, user, other) == [True, False]
    page = _get(app, user, path)
    assert f'action="{path}/check-in/undo"' in page
    assert f'action="{path}/check-in"' not in page
    assert page.count('class="lt-checked-mark"') == 1
    assert '1 of 2 checked in' in page
    primary = 'gv-btn' if site == 'genial-verplant' else 'button'
    assert f'type="submit" class="{primary}' in _box(page)

    assert 'The check-in has been undone.' in _text(
        app, user, f'{path}/check-in/undo'
    )
    assert _checked(tournament, user) == [False]


def test_other_party_gives_404(app, party, make_player):
    tournament = _tournament(party_id=party.id)
    user = make_player()

    for suffix in ('check-in', 'check-in/undo'):
        response = _post(
            app, user, f'{_path(tournament)}/{suffix}', follow=False
        )
        assert response.status_code == 404


@pytest.mark.parametrize('site', SITES)
def test_captain_checks_in_the_team(site_apps, make_player, admin_user, site):
    app = site_apps[site]
    tournament = _tournament(team=True)
    captain, member = make_player(), make_player()
    _team(tournament, admin_user, [captain, member])
    path = _path(tournament)

    page = _get(app, captain, path)
    assert f'action="{path}/check-in"' in page
    assert 'Changing your team clears your check-in.' in page

    assert 'Check-in saved.' in _text(app, captain, f'{path}/check-in')

    assert _checked(tournament, captain, member) == [True, True]
    assert f'action="{path}/check-in/undo"' in _get(app, captain, path)


@pytest.mark.parametrize('site', SITES)
def test_member_may_not_check_in_the_team(
    site_apps, make_player, admin_user, site
):
    app = site_apps[site]
    tournament = _tournament(team=True)
    captain, member = make_player(), make_player()
    _team(tournament, admin_user, [captain, member])
    path = _path(tournament)

    page = _get(app, member, path)
    assert 'Your captain checks in the team.' in page
    assert f'action="{path}/check-in' not in page

    _post(app, member, f'{path}/check-in')

    assert _checked(tournament, captain, member) == [False, False]


def test_stranger_and_anonymous_see_no_box(app, make_player):
    tournament = _tournament()
    player, stranger = make_player(), make_player()
    _join(tournament, player)
    path = _path(tournament)

    assert not _box(_get(app, stranger, path))
    assert not _box(_get(app, None, path))
    assert 'lt-checkin' in _get(app, player, path)

    _post(app, stranger, f'{path}/check-in')
    anonymous = _post(app, None, f'{path}/check-in', follow=False)

    assert anonymous.status_code == 302
    assert 'log_in' in anonymous.location
    assert _checked(tournament, player) == [False]


def test_missing_names_reach_the_captain_only(app, make_player, admin_user):
    tournament = _tournament(team=True, onsite_only=True)
    captain = make_player(on_site=True)
    present, absent = make_player(on_site=True), make_player()
    stranger = make_player()
    _team(tournament, admin_user, [captain, present, absent])
    path = _path(tournament)

    refused = _text(app, captain, f'{path}/check-in')

    assert f'Missing: {absent.screen_name}' in refused
    assert _checked(tournament, captain, present, absent) == [False] * 3
    for user in (present, absent, stranger):
        assert 'Missing:' not in _text(app, user, f'{path}/check-in')
        assert 'Missing:' not in _text(app, user, f'{path}/check-in/undo')
    assert 'Missing:' not in _get(app, captain, path)


def test_player_not_on_site_in_everyone_mode_gets_no_names(
    app, make_player, admin_user
):
    tournament = _tournament(
        mode=CheckinMode.EVERYONE, team=True, onsite_only=True
    )
    captain, absent = make_player(), make_player()
    _team(tournament, admin_user, [captain, absent])

    refused = _text(app, captain, f'{_path(tournament)}/check-in')

    assert 'Missing:' not in refused
    assert _checked(tournament, captain, absent) == [False, False]


def test_overdue_closing_is_not_bypassed(app, make_player):
    tournament = _tournament(closes=datetime(2099, 1, 1))
    user = make_player()
    _join(tournament, user)
    # The closing time has passed, but the job has not run yet.
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    db_tournament = db.session.get(DbTournament, tournament.id)
    db_tournament.details = details_to_json(
        TournamentDetails(
            checkin_mode=CheckinMode.CAPTAIN, checkin_closes_at=past
        )
    )
    db.session.commit()

    _post(app, user, f'{_path(tournament)}/check-in')

    assert _checked(tournament, user) == [False]
    assert f'action="{_path(tournament)}/check-in' not in _get(
        app, user, _path(tournament)
    )


def test_team_links_show_during_late_sign_up(site_apps, make_player):
    app = site_apps['genial-verplant']
    tournament = _tournament(team=True, late=True, status=S.REGISTRATION_CLOSED)
    closed = _tournament(team=True, status=S.REGISTRATION_CLOSED)
    user = make_player()

    assert 'Find team' in _get(app, user, _path(tournament))
    assert 'Find team' not in _get(app, user, _path(closed))


def _make_orga(tournament, make_player, admin):
    orga = make_player()
    assigned = tournament_orga_service.assign_orga(
        tournament.id, orga.id, admin.id
    )
    assert assigned.is_ok(), assigned.unwrap_err()
    return orga


def _participant_id(tournament, user):
    return str(
        tournament_repository.find_participant_by_user(
            tournament.id, user.id
        ).id
    )


def _orga_post(app, user, tournament, ids, checked_in='1', *, follow=True):
    with http_client(app, user_id=user.id if user else None) as client:
        return client.post(
            f'{_path(tournament)}/orga/check-in',
            data={'participant_id': ids, 'checked_in': checked_in},
            follow_redirects=follow,
        )


def _panel(html):
    """Return the orga check-in panel, or an empty string."""
    start = html.find('id="orga-checkin"')
    if start < 0:
        return ''
    depth = 1
    for tag in re.finditer(r'<(/?)div\b', html[start:]):
        depth += -1 if tag.group(1) else 1
        if depth == 0:
            return html[start : start + tag.start()]
    raise AssertionError('unclosed panel')


def _entry(panel, name):
    """Return the form of the panel row with that name."""
    at = panel.index(f'<strong>{name}</strong>')
    return panel[panel.rfind('<form', 0, at) : panel.index('</form>', at)]


@pytest.mark.parametrize('site', SITES)
def test_scoped_orga_can_check_in(site_apps, make_player, admin_user, site):
    app = site_apps[site]
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    # The window is over and the player is not on site: an orga may still.
    db_tournament = db.session.get(DbTournament, tournament.id)
    db_tournament.details = details_to_json(
        TournamentDetails(
            checkin_mode=CheckinMode.CAPTAIN,
            checkin_closes_at=datetime(2000, 1, 1),
            onsite_only=True,
        )
    )
    db.session.commit()
    orga = _make_orga(tournament, make_player, admin_user)
    ids = [_participant_id(tournament, user)]

    panel = _panel(_get(app, orga, _path(tournament)))
    entry = _entry(panel, user.screen_name)
    assert 'Not checked in' in entry
    assert 'value="1"' in entry
    assert 'value="0"' not in entry
    assert 'on site' not in panel

    response = _orga_post(app, orga, tournament, ids, follow=False)

    assert response.status_code == 302
    assert response.location.endswith(
        f'{_path(tournament)}?checkin=open#orga-checkin'
    )
    assert _checked(tournament, user) == [True]
    entries = tournament_log_service.get_entries_for_tournament(tournament.id)
    (audit,) = [e for e in entries if e.event_type == 'participant-checked-in']
    assert audit.initiator_id == orga.id
    assert audit.data['user_ids'] == [str(user.id)]

    entry = _entry(_panel(_get(app, orga, _path(tournament))), user.screen_name)
    assert 'value="0"' in entry
    assert 'value="1"' not in entry
    assert 'confirm(' in entry

    undone = _orga_post(app, orga, tournament, ids, '0')

    assert 'The check-in has been undone.' in undone.get_data(as_text=True)
    assert _checked(tournament, user) == [False]


def test_scoped_orga_of_other_tournament_gets_403(app, make_player, admin_user):
    tournament, other = _tournament(), _tournament()
    user = make_player()
    _join(tournament, user)
    orga = _make_orga(other, make_player, admin_user)
    ids = [_participant_id(tournament, user)]

    response = _orga_post(app, orga, tournament, ids, follow=False)

    assert response.status_code == 403
    assert _checked(tournament, user) == [False]


def test_player_without_orga_role_gets_403(app, make_player):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    ids = [_participant_id(tournament, user)]

    response = _orga_post(app, user, tournament, ids, follow=False)
    anonymous = _orga_post(app, None, tournament, ids, follow=False)

    assert response.status_code == 403
    assert anonymous.status_code == 302
    assert 'log_in' in anonymous.location
    assert _checked(tournament, user) == [False]
    assert not _panel(_get(app, user, _path(tournament)))


def test_orga_route_gives_404_for_other_party(
    app, party, make_player, admin_user
):
    tournament = _tournament(party_id=party.id)
    orga = _make_orga(tournament, make_player, admin_user)

    response = _orga_post(app, orga, tournament, [str(uuid4())], follow=False)

    assert response.status_code == 404


def test_orga_cannot_check_in_a_foreign_participant(
    app, make_player, admin_user
):
    tournament, other = _tournament(), _tournament()
    user, foreigner = make_player(), make_player()
    _join(tournament, user)
    _join(other, foreigner)
    orga = _make_orga(tournament, make_player, admin_user)
    ids = [
        _participant_id(tournament, user),
        _participant_id(other, foreigner),
    ]

    response = _orga_post(app, orga, tournament, ids)

    assert response.status_code == 200
    # The message is at the page top, so there is no jump to the panel.
    assert response.history[0].location.endswith('?checkin=open')
    assert 'Participant does not belong to this tournament.' in (
        response.get_data(as_text=True)
    )
    assert _checked(tournament, user) == [False]
    assert _checked(other, foreigner) == [False]


@pytest.mark.parametrize('ids', [['nope'], []])
def test_orga_post_with_malformed_id_is_refused(
    app, make_player, admin_user, ids
):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    orga = _make_orga(tournament, make_player, admin_user)
    if ids:
        ids = [_participant_id(tournament, user), *ids]

    response = _orga_post(app, orga, tournament, ids)

    assert response.status_code == 200
    assert 'Participant does not belong to this tournament.' in (
        response.get_data(as_text=True)
    )
    assert _checked(tournament, user) == [False]


def test_orga_post_without_a_target_state_is_refused(
    app, make_player, admin_user
):
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    orga = _make_orga(tournament, make_player, admin_user)
    ids = [_participant_id(tournament, user)]

    response = _orga_post(app, orga, tournament, ids, 'yes', follow=False)

    assert response.status_code == 400
    assert _checked(tournament, user) == [False]


@pytest.mark.parametrize('site', SITES)
def test_orga_sets_a_whole_team_entry(site_apps, make_player, admin_user, site):
    app = site_apps[site]
    tournament = _tournament(mode=CheckinMode.EVERYONE, team=True)
    captain, member, loner = make_player(), make_player(), make_player()
    team = _team(tournament, admin_user, [captain, member])
    _join(tournament, loner)
    orga = _make_orga(tournament, make_player, admin_user)
    path = _path(tournament)
    _post(app, captain, f'{path}/check-in')

    panel = _panel(_get(app, orga, path))

    assert '1 of 3 persons checked in' in panel
    assert '1 of 1 teams have a complete line-up' in panel
    entry = _entry(panel, team.name)
    assert '1 of 2' in entry
    assert 'value="1"' in entry
    assert 'value="0"' in entry
    assert entry.count('name="participant_id"') == 2
    assert _entry(panel, loner.screen_name).count('name="participant_id"') == 1
    assert captain.screen_name not in panel

    ids = [_participant_id(tournament, u) for u in (captain, member)]
    _orga_post(app, orga, tournament, ids)

    assert _checked(tournament, captain, member, loner) == [True, True, False]
    entry = _entry(_panel(_get(app, orga, path)), team.name)
    assert 'Checked in' in entry
    assert 'value="1"' not in entry


def test_panel_needs_a_check_in_and_ends_with_the_start(
    app, make_player, admin_user
):
    none = _tournament(mode=None)
    started = _tournament()
    closed = _tournament(status=S.REGISTRATION_CLOSED)
    user = make_player()
    shown = []
    for tournament in (none, started, closed):
        _join_open(tournament, user)
        orga = _make_orga(tournament, make_player, admin_user)
        if tournament is started:
            db_tournament = db.session.get(DbTournament, tournament.id)
            db_tournament.tournament_status = S.ONGOING.name
            db.session.commit()
        shown.append(bool(_panel(_get(app, orga, _path(tournament)))))

    assert shown == [False, False, True]


def _join_open(tournament, user):
    """Join a tournament, reopening a closed one for the moment."""
    status = tournament_service.find_tournament(tournament.id).tournament_status
    if status != S.REGISTRATION_OPEN:
        assert tournament_service.change_status(
            tournament.id, S.REGISTRATION_OPEN
        ).is_ok()
    _join(tournament, user)
    if status != S.REGISTRATION_OPEN:
        assert tournament_service.change_status(tournament.id, status).is_ok()


@pytest.mark.parametrize('site', SITES)
def test_panel_is_folded_and_stays_open_after_a_change(
    site_apps, make_player, admin_user, site
):
    app = site_apps[site]
    tournament = _tournament()
    user = make_player()
    _join(tournament, user)
    orga = _make_orga(tournament, make_player, admin_user)
    ids = [_participant_id(tournament, user)]

    panel = _panel(_get(app, orga, _path(tournament)))

    assert '<details>' in panel
    assert panel.index('<h2') < panel.index('<details')
    assert panel.index('0 of 1 checked in') < panel.index('<details')
    assert panel.index('<summary>Manage check-in') < panel.index('<form')

    changed = _orga_post(app, orga, tournament, ids)

    assert '<details open>' in _panel(changed.get_data(as_text=True))


def test_panel_lists_the_open_entries_first(app, make_player, admin_user):
    tournament = _tournament(mode=CheckinMode.EVERYONE, team=True)
    players = [make_player() for _ in range(5)]
    for name, members in (
        ('delta', players[:1]),
        ('Bravo', players[1:2]),
        ('charlie', players[2:4]),
        ('Alpha', players[4:]),
    ):
        created = tournament_team_service.admin_create_team_with_members(
            tournament.id,
            name,
            [u.id for u in members],
            initiator=admin_user,
        )
        assert created.is_ok(), created.unwrap_err()
    orga = _make_orga(tournament, make_player, admin_user)
    # Alpha and Bravo are complete, charlie is mixed, delta is open.
    _orga_post(
        app,
        orga,
        tournament,
        [_participant_id(tournament, players[i]) for i in (4, 1, 2)],
    )

    panel = _panel(_get(app, orga, _path(tournament)))

    assert re.findall(r'<strong>(.*?)</strong>', panel) == [
        'charlie',
        'delta',
        'Alpha',
        'Bravo',
    ]
