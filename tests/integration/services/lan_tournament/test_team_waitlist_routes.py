"""
tests.integration.services.lan_tournament.test_team_waitlist_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the waitlist of teams through the real site apps and database.
"""

# Fixtures imported from the solo waitlist tests are also parameter names.
# ruff: noqa: F401, F811

from types import SimpleNamespace
from uuid import uuid4

import pytest

from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_participant_service,
    tournament_repository,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)

from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _assign_orga,
    _get,
    _open_tournament,
    _orga_url,
    _personal_card,
    _post,
    any_site_app,
    german,
    german_translations,
    gv_app,
    gv_site,
    make_player,
    SITE,
    ticket_category,
    tv36_app,
    tv36_site,
)

from tests.helpers import log_in_user


NOTICE = 'The tournament is full. Your team will be put on the waitlist.'
WAITLIST_INTRO = 'When a place becomes free, the first team moves up.'


def _team_tournament(
    party,
    *,
    max_teams=1,
    waitlist=True,
    auto=True,
    single=True,
    size=2,
    substitutes=0,
):
    return _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=size,
        max_teams=max_teams,
        details=TournamentDetails(
            waitlist_enabled=waitlist,
            waitlist_auto_promote=auto,
            individual_signup=single,
            max_substitutes=substitutes,
        ),
    )


def _register(tournament, user):
    result = tournament_participant_service.join_tournament(
        tournament.id, user.id
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()[0]


def _new_team(tournament, make_player, label):
    captain = make_player(label)
    participant = _register(tournament, captain)
    name = f'{label}{uuid4().hex[:8]}'
    result = tournament_team_service.create_team(
        tournament.id, name, captain.id, by_player=True
    )
    assert result.is_ok(), result.unwrap_err()
    return SimpleNamespace(
        id=result.unwrap()[0].id,
        name=name,
        captain=captain,
        participant_id=participant.id,
    )


def _new_team_without_signup(tournament, make_player):
    result = tournament_team_service.create_team(
        tournament.id,
        f'Solo{uuid4().hex[:8]}',
        make_player('Captain').id,
        by_player=True,
    )
    assert result.is_ok(), result.unwrap_err()


def _queue(tournament):
    return tournament_waitlist_repository.get_open_entries(tournament.id)


def _waiting_team_ids(tournament):
    return [entry.team_id for entry in _queue(tournament)]


def _empty_team(tournament, team):
    result = tournament_participant_service.leave_tournament(
        tournament.id, team.participant_id
    )
    assert result.is_ok(), result.unwrap_err()


def _promote_reasons(tournament):
    entries = tournament_log_service.get_recent_entries_for_tournament(
        tournament.id, ('team-',), limit=100
    )
    return [
        entry.data['reason']
        for entry in entries
        if entry.event_type == 'team-promoted'
    ]


def test_full_tournament_offers_waiting_team(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party)
    url = f'{SITE}/{tournament.id}'
    _new_team(tournament, make_player, 'Regular')
    newcomer = make_player('Newcomer')
    _register(tournament, newcomer)

    page = _get(app, url, newcomer)
    assert NOTICE in page
    assert 'Join waitlist' not in page
    assert f'href="{url}/teams/create"' in _get(app, f'{url}/teams', newcomer)

    name = f'Late{uuid4().hex[:8]}'
    response, flashes = _post(app, newcomer, f'{url}/teams/create', name=name)
    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['success']
    (team_id,) = _waiting_team_ids(tournament)
    assert tournament_repository.get_team(team_id).name == name
    page = _get(app, f'{url}/teams', make_player('Viewer'))
    regular_part, _, waiting_part = page.partition(WAITLIST_INTRO)
    assert name not in regular_part
    assert name in waiting_part

    closed = _team_tournament(party, waitlist=False)
    _new_team(closed, make_player, 'Regular')
    _register(closed, newcomer)
    closed_url = f'{SITE}/{closed.id}'
    assert NOTICE not in _get(app, closed_url, newcomer)
    assert f'href="{closed_url}/teams/create"' not in _get(
        app, f'{closed_url}/teams', newcomer
    )


def test_own_waiting_team_shows_place(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party)
    url = f'{SITE}/{tournament.id}'
    regular = _new_team(tournament, make_player, 'Regular')
    first = _new_team(tournament, make_player, 'First')
    second = _new_team(tournament, make_player, 'Second')
    member = make_player('Member')
    _register(tournament, member)
    response, _ = _post(app, member, f'{SITE}/teams/{second.id}/join')
    assert response.status_code == 302

    # Captain and member see the place of their own team.
    for user, place in ((first.captain, 1), (second.captain, 2), (member, 2)):
        page = _get(app, url, user)
        assert f'Waitlist #{place}' in page
        assert 'Your team moves up automatically' in page
        assert f'{url}/waitlist/leave' not in page
        assert NOTICE not in page

    page = _get(app, url, regular.captain)
    assert 'Waitlist #' not in page
    assert 'Your team moves up' not in page

    manual = _team_tournament(party, auto=False)
    _new_team(manual, make_player, 'Regular')
    waiting = _new_team(manual, make_player, 'Waiting')
    page = _get(app, f'{SITE}/{manual.id}', waiting.captain)
    assert 'An orga decides when your team moves up' in page
    assert 'Your team moves up automatically' not in page


def test_single_signup_button_hidden_when_off(any_site_app, party, make_player):
    app = any_site_app
    newcomer = make_player('Newcomer')

    on = _team_tournament(party, max_teams=4)
    on_team = _new_team(on, make_player, 'Regular')
    assert f'action="{SITE}/{on.id}/join"' in _get(
        app, f'{SITE}/{on.id}', newcomer
    )
    # Joining a team signs the user up, with the switch on too.
    response, flashes = _post(app, newcomer, f'{SITE}/teams/{on_team.id}/join')
    assert [category for category, _ in flashes] == ['success']
    participant = tournament_repository.find_participant_by_user(
        on.id, newcomer.id
    )
    assert participant.team_id == on_team.id

    off = _team_tournament(party, max_teams=4, single=False)
    url = f'{SITE}/{off.id}'
    newcomer = make_player('Another')
    captain = make_player('Captain')
    created = tournament_team_service.create_team(
        off.id, f'Off{uuid4().hex[:8]}', captain.id, by_player=True
    )
    assert created.is_ok(), created.unwrap_err()
    team_id = created.unwrap()[0].id

    page = _get(app, url, newcomer)
    assert f'action="{url}/join"' not in page

    # Joining a team signs the user up in one step.
    response, flashes = _post(app, newcomer, f'{SITE}/teams/{team_id}/join')
    assert [category for category, _ in flashes] == ['success']
    participant = tournament_repository.find_participant_by_user(
        off.id, newcomer.id
    )
    assert participant.team_id == team_id


@pytest.mark.parametrize('single', [True, False])
def test_team_page_offers_the_join_to_the_unregistered(
    any_site_app, party, make_player, make_user, single
):
    app = any_site_app
    tournament = _team_tournament(party, max_teams=4, single=single)
    captain = make_player('Captain')
    created = tournament_team_service.create_team(
        tournament.id, f'T{uuid4().hex[:8]}', captain.id, by_player=True
    )
    assert created.is_ok(), created.unwrap_err()
    url = f'{SITE}/teams/{created.unwrap()[0].id}'
    form = f'action="{url}/join"'
    ticketless = make_user(f'NoTicket{uuid4().hex[:8]}')
    log_in_user(ticketless.id)

    assert form in _get(app, url, make_player('Newcomer'))

    page = _get(app, url, ticketless)
    assert form not in page
    assert 'You need a ticket for this party to take part.' in page

    # The team has two places.
    _post(app, make_player('Second'), f'{url}/join')
    assert form not in _get(app, url, make_player('Third'))


def test_orga_promotes_entry(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party, auto=False)
    url = f'{SITE}/{tournament.id}'
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    orga = _assign_orga(make_player, tournament)
    (entry,) = _queue(tournament)
    promote = _orga_url(tournament, entry, 'promote')

    page = _get(app, url, orga)
    panel = page[page.index('id="orga-waitlist"') :]
    assert waiting.name in panel
    assert waiting.captain.screen_name in panel
    assert promote not in panel

    _empty_team(tournament, regular)
    page = _get(app, url, orga)
    panel = page[page.index('id="orga-waitlist"') :]
    assert f'formaction="{promote}"' in panel
    assert 'placeholder="Reason (only needed to move to the head' in panel
    assert 'One place is free.' in panel
    # The orange button comes last.
    assert panel.index(_orga_url(tournament, entry, 'remove')) < panel.index(
        promote
    )

    response, _ = _post(app, waiting.captain, promote)
    assert response.status_code == 403
    assert _waiting_team_ids(tournament) == [waiting.id]

    response, flashes = _post(app, orga, promote, reason='  Seat is free  ')
    assert response.status_code == 302
    assert flashes == [('success', 'The entry has moved up from the waitlist.')]
    assert _queue(tournament) == []
    assert _promote_reasons(tournament) == ['Seat is free']


def test_foreign_entry_is_404(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party, auto=False)
    other = _team_tournament(party, auto=False)
    regular = _new_team(other, make_player, 'Regular')
    waiting = _new_team(other, make_player, 'Waiting')
    _empty_team(other, regular)
    orga = _assign_orga(make_player, tournament)
    (entry,) = _queue(other)

    for url in (
        _orga_url(tournament, entry, 'promote'),
        f'{SITE}/orga/tournaments/{tournament.id}/waitlist/nope/promote',
    ):
        response, flashes = _post(app, orga, url)
        assert response.status_code == 404
        assert flashes == []

    # The orga of one tournament has no right in the other one.
    response, _ = _post(app, orga, _orga_url(other, entry, 'promote'))
    assert response.status_code == 403
    assert _waiting_team_ids(other) == [waiting.id]


def test_personal_page_lists_waiting_team(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party)
    _new_team(tournament, make_player, 'Regular')
    _new_team(tournament, make_player, 'First')
    second = _new_team(tournament, make_player, 'Second')
    member = make_player('Member')
    _register(tournament, member)
    response, _ = _post(app, member, f'{SITE}/teams/{second.id}/join')
    assert response.status_code == 302

    for user in (second.captain, member):
        page = _get(app, f'{SITE}/mine', user)
        assert '#2' in _personal_card(page, tournament)
        # Listed once, on the waitlist, not as a taken place.
        assert page.count(f'data-personal-waitlist="{tournament.id}"') == 1
        assert f'{SITE}/{tournament.id}/bracket' not in page


@pytest.mark.parametrize('data', [{}, {'reason': '   '}])
def test_promote_without_reason(site_app, party, make_player, data):
    tournament = _team_tournament(party, auto=False)
    regular = _new_team(tournament, make_player, 'Regular')
    _new_team(tournament, make_player, 'Waiting')
    _empty_team(tournament, regular)
    orga = _assign_orga(make_player, tournament)
    (entry,) = _queue(tournament)

    response, flashes = _post(
        site_app, orga, _orga_url(tournament, entry, 'promote'), **data
    )

    assert response.status_code == 302
    assert flashes == [('success', 'The entry has moved up from the waitlist.')]
    assert _queue(tournament) == []
    assert _promote_reasons(tournament) == [None]


def _join(app, tournament, make_player, team, label):
    user = make_player(label)
    _register(tournament, user)
    response, _ = _post(app, user, f'{SITE}/teams/{team.id}/join')
    assert response.status_code == 302
    return user


def test_waiting_team_states_render_in_both_sets(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _team_tournament(party)
    url = f'{SITE}/{tournament.id}'
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    viewer = make_player('Viewer')

    # Teams page: the waiting team stands in its own part, with its place.
    page = _get(app, f'{url}/teams', viewer)
    regular_part, _, waiting_part = page.partition(WAITLIST_INTRO)
    assert regular.name in regular_part
    assert waiting.name not in regular_part
    assert waiting.name in waiting_part
    assert '1 / 2 players' in waiting_part

    # Tournament page: own list after the teams, and the count of waiting
    # teams in the head.
    page = _get(app, url, viewer)
    assert '1 team waiting' in page
    assert 'Players waiting' not in page
    assert page.index(regular.name) < page.index('Waitlist</h3>')
    assert page.index('Waitlist</h3>') < page.index(waiting.name)

    # Team page: stamp for everybody, the rules for members only.
    note = (
        'Your team is <b>number 1</b> on the waitlist and moves up '
        'automatically.'
    )
    team_url = f'{SITE}/teams/{waiting.id}'
    page = _get(app, team_url, viewer)
    assert 'Waitlist #1' in page
    assert note not in page
    page = _get(app, team_url, waiting.captain)
    assert note in page
    assert 'Whoever leaves a team on the waitlist' in page
    assert 'Waitlist #' not in _get(app, f'{SITE}/teams/{regular.id}', viewer)

    # Create form: the place the new team would get, and what the button does.
    newcomer = make_player('Newcomer')
    _register(tournament, newcomer)
    page = _get(app, f'{url}/teams/create', newcomer)
    assert 'Your team gets <b>place 2</b> on the waitlist' in page
    assert 'The one place is taken. Your team gets' in page
    assert 'Put on the waitlist' in page
    page = _get(app, f'{url}/teams', newcomer)
    assert 'The <b>one place</b> is taken.' in page
    assert 'Put team on the waitlist' in page

    manual = _team_tournament(party, auto=False)
    _new_team(manual, make_player, 'Regular')
    _new_team(manual, make_player, 'Waiting')
    page = _get(app, f'{SITE}/{manual.id}/teams', viewer)
    assert 'An orga decides which team moves up.' in page
    assert WAITLIST_INTRO not in page


def test_signup_with_team_only_offers_both_ways(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _team_tournament(party, max_teams=4, single=False)
    url = f'{SITE}/{tournament.id}'

    page = _get(app, url, make_player('Newcomer'))

    assert 'In this tournament you sign up with a team' in page
    # The primary action comes last.
    assert page.index(f'href="{url}/teams/create"') < page.index('Find team')
    assert 'Found a team' in page
    assert NOTICE not in page


def test_full_roster_with_substitute_shows_active_size(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _team_tournament(party, size=5, substitutes=2)
    url = f'{SITE}/{tournament.id}'
    team = _new_team(tournament, make_player, 'Big')
    for number in range(5):
        _join(app, tournament, make_player, team, f'Member{number}')
    assert (
        tournament_team_service.get_team_member_counts(tournament.id)[team.id]
        == 6
    )
    waiting = _new_team(tournament, make_player, 'Waiting')
    for number in range(5):
        _join(app, tournament, make_player, waiting, f'Queued{number}')
    viewer = make_player('Viewer')

    for path in (url, f'{url}/teams', f'{SITE}/teams/{team.id}'):
        page = _get(app, path, viewer)
        assert '5 / 5 players' in page, path
        assert '6 / 5' not in page, path
        assert '6 players' not in page, path
        assert '6 members' not in page, path
    # The regular team and the waiting one, in both lists.
    for path in (url, f'{url}/teams'):
        assert _get(app, path, viewer).count('5 / 5 players') == 2, path


def test_team_page_lists_substitutes(any_site_app, party, make_player):
    app = any_site_app
    tournament = _team_tournament(party, max_teams=4, substitutes=1)
    team = _new_team(tournament, make_player, 'Full')
    team_url = f'{SITE}/teams/{team.id}'
    active = _join(app, tournament, make_player, team, 'Active')
    outsider = make_player('Outsider')
    _register(tournament, outsider)

    page = _get(app, team_url, outsider)
    assert 'Substitutes' not in page
    assert 'Join as substitute' in page

    bench = _join(app, tournament, make_player, team, 'Bench')
    page = _get(app, team_url, outsider)
    lineup, _, substitutes = page.partition('Substitutes')
    assert active.screen_name in lineup
    assert bench.screen_name not in lineup
    assert bench.screen_name in substitutes
    assert '2 / 2 players' in page
    # The roster is full now: nobody else can join.
    assert f'action="{team_url}/join"' not in page


def test_create_form_says_why_a_new_team_waits(
    any_site_app, party, make_player
):
    app = any_site_app
    full = _team_tournament(party, max_teams=2)
    _new_team(full, make_player, 'First')
    _new_team(full, make_player, 'Second')
    newcomer = make_player('Newcomer')
    _register(full, newcomer)

    page = _get(app, f'{SITE}/{full.id}/teams/create', newcomer)
    assert 'All 2 places are taken. Your team gets' in page
    page = _get(app, f'{SITE}/{full.id}/teams', newcomer)
    assert 'All <b>2 places</b> are taken.' in page

    # A free place, but another team waits for it already.
    manual = _team_tournament(party, auto=False)
    regular = _new_team(manual, make_player, 'Regular')
    _new_team(manual, make_player, 'Waiting')
    _empty_team(manual, regular)
    _register(manual, newcomer)

    page = _get(app, f'{SITE}/{manual.id}/teams/create', newcomer)
    assert 'on the waitlist. An orga decides' in page
    assert 'is taken.' not in page


def test_player_without_team_can_found_one_when_full(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _team_tournament(party)
    url = f'{SITE}/{tournament.id}'
    newcomer = make_player('Newcomer')
    _register(tournament, newcomer)

    page = _get(app, url, newcomer)
    assert 'Found a team' not in page
    assert NOTICE not in page

    _new_team(tournament, make_player, 'Regular')
    page = _get(app, url, newcomer)
    assert page.count(NOTICE) == 1
    # The line stands above the buttons.
    assert page.index(NOTICE) < page.index('Found a team')
    assert page.index(NOTICE) < page.index(f'href="{url}/teams/create"')
    assert 'Find team' in page or 'Team finden' in page

    signup_by_team = _team_tournament(party, single=False)
    _new_team_without_signup(signup_by_team, make_player)
    url = f'{SITE}/{signup_by_team.id}'
    page = _get(app, url, make_player('Outsider'))
    assert page.count(NOTICE) == 1
    assert page.index(NOTICE) < page.index(f'href="{url}/teams/create"')


def test_transfer_captain_needs_another_member(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _team_tournament(party, max_teams=4)
    team = _new_team(tournament, make_player, 'Solo')
    team_url = f'{SITE}/teams/{team.id}'

    assert 'Transfer captain' not in _get(app, team_url, team.captain)

    _join(app, tournament, make_player, team, 'Member')
    assert 'Transfer captain' in _get(app, team_url, team.captain)


@pytest.mark.parametrize(
    ('msgid', 'msgstr'),
    [
        (
            'An orga decides which team moves up.',
            'Die Orga entscheidet, welches Team nachrückt.',
        ),
        ('Found a team', 'Team gründen'),
        (
            '%(team)s invites you to join their team.',
            'Das Team %(team)s lädt dich ein.',
        ),
        (
            '%(team)s invites you to join their team: %(tournament)s',
            'Das Team %(team)s lädt dich ein: %(tournament)s',
        ),
        (
            'Reason (only needed to move to the head or to remove)',
            'Begründung (nur für Vorziehen und Entfernen nötig)',
        ),
        ('The one place is taken.', 'Der eine Platz ist vergeben.'),
        (
            (
                'Your team gets %(strong)splace %(place)s%(end_strong)s on the '
                'waitlist. An orga decides when it moves up.'
            ),
            (
                'Dein Team kommt auf %(strong)sPlatz %(place)s%(end_strong)s der '
                'Warteliste. Die Orga entscheidet, wann es nachrückt.'
            ),
        ),
        (
            (
                'Your team is %(strong)snumber %(place)s%(end_strong)s on the '
                'waitlist. An orga decides when it moves up.'
            ),
            (
                'Euer Team steht auf %(strong)sPlatz %(place)s%(end_strong)s der '
                'Warteliste. Die Orga entscheidet, wann es nachrückt.'
            ),
        ),
    ],
)
def test_german_texts(german, msgid, msgstr):
    assert german.gettext(msgid) == msgstr
