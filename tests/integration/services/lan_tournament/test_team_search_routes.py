"""
tests.integration.services.lan_tournament.test_team_search_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the team search through the real site apps and database.
"""

# Fixtures imported from the waitlist tests are also parameter names.
# ruff: noqa: F401, F811

from types import SimpleNamespace
from uuid import uuid4

from markupsafe import escape
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_search_repository as search_repository,
    tournament_team_search_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.user import user_command_service

from tests.integration.services.lan_tournament.test_waitlist_routes import (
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
from tests.helpers import http_client


def _tournament(party, *, search=True, size=3, substitutes=0):
    return _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=size,
        max_teams=8,
        details=TournamentDetails(
            team_search=search,
            max_substitutes=substitutes,
        ),
    )


def _register(tournament, user):
    result = tournament_participant_service.admin_add_participant(
        tournament.id, user.id
    )
    assert result.is_ok(), result.unwrap_err()


def _player(tournament, make_player, label='Player'):
    user = make_player(label)
    _register(tournament, user)
    return user


def _team(tournament, make_player, label='Captain', *, join_code=None):
    captain = _player(tournament, make_player, label)
    name = f'{label}{uuid4().hex[:8]}'
    result = tournament_team_service.create_team(
        tournament.id, name, captain.id, join_code=join_code, by_player=True
    )
    assert result.is_ok(), result.unwrap_err()
    return SimpleNamespace(id=result.unwrap()[0].id, name=name, captain=captain)


def _listed(tournament, make_player, note='Looking for a team.'):
    user = _player(tournament, make_player, 'Listed')
    result = tournament_team_search_service.set_player_post(
        tournament.id, user.id, note
    )
    assert result.is_ok(), result.unwrap_err()
    return user


def _invite(team, player):
    result = tournament_team_search_service.invite(
        team.id, team.captain.id, player.id
    )
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _url(tournament):
    return f'{SITE}/{tournament.id}'


def _invitation_url(invitation, verb):
    return f'{SITE}/team-invitations/{invitation.id}/{verb}'


def _status(invitation):
    return search_repository.find_invitation(invitation.id).status


def _team_of(tournament, user):
    participant = tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )
    return participant.team_id if participant is not None else None


def _code(app, path, user=None):
    with http_client(app, user_id=None if user is None else user.id) as client:
        return client.get(path).status_code


def test_tab_only_with_search_on(any_site_app, party, make_player):
    app = any_site_app
    on = _tournament(party)
    off = _tournament(party, search=False)
    user = make_player('Visitor')

    for path in ('', '/teams', '/matches'):
        assert f'href="{_url(on)}/team-search"' in _get(
            app, _url(on) + path, user
        )
        assert f'{_url(off)}/team-search' not in _get(
            app, _url(off) + path, user
        )


def test_page_is_404_when_off(any_site_app, party, make_player):
    app = any_site_app
    off = _tournament(party, search=False)
    user = _player(off, make_player)
    solo = _open_tournament(
        party,
        max_players=8,
        details=TournamentDetails(team_search=True),
    )

    for tournament in (off, solo):
        assert _code(app, f'{_url(tournament)}/team-search', user) == 404
    assert _code(app, f'{SITE}/nope/team-search', user) == 404


def test_invitation_shows_on_overview_teams_and_search(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    other = _player(tournament, make_player)
    invitation = _invite(team, player)
    accept = _invitation_url(invitation, 'accept')
    decline = _invitation_url(invitation, 'decline')

    for path in ('', '/teams', '/team-search'):
        page = _get(app, _url(tournament) + path, player)
        assert f'<b>{team.name}</b> invites you to join their team.' in page
        # The orange button is the last one.
        assert page.index(decline) < page.index(accept)
        assert accept not in _get(app, _url(tournament) + path, other)


def test_accept_joins_without_code(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team_without_signup(tournament, make_player, join_code='s3cret')
    player = make_player('Listed')
    listed = tournament_team_search_service.set_player_post(
        tournament.id, player.id, 'Hello'
    )
    assert listed.is_ok(), listed.unwrap_err()
    invitation = _invite(team, player)

    response, flashes = _post(
        app,
        player,
        _invitation_url(invitation, 'accept'),
        next='teams',
        tournament_id=str(tournament.id),
    )

    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'{_url(tournament)}/teams')
    assert flashes == [('success', f'You have joined the team "{team.name}".')]
    assert _team_of(tournament, player) == team.id


def _team_without_signup(tournament, make_player, *, join_code=None):
    captain = make_player('Captain')
    name = f'Code{uuid4().hex[:8]}'
    result = tournament_team_service.create_team(
        tournament.id, name, captain.id, join_code=join_code, by_player=True
    )
    assert result.is_ok(), result.unwrap_err()
    return SimpleNamespace(id=result.unwrap()[0].id, name=name, captain=captain)


def test_foreign_invitation_not_found(site_app, party, make_player):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    stranger = _player(tournament, make_player)
    invitation = _invite(team, player)

    for actor, verb in (
        (stranger, 'accept'),
        (stranger, 'decline'),
        (stranger, 'withdraw'),
        (team.captain, 'accept'),
    ):
        _, flashes = _post(site_app, actor, _invitation_url(invitation, verb))
        assert flashes == [('danger', 'Invitation not found.')]
    assert _status(invitation) == TeamInvitationStatus.OPEN
    assert _team_of(tournament, stranger) is None

    response, _ = _post(
        site_app, player, f'{SITE}/team-invitations/nope/accept'
    )
    assert response.status_code == 404


def test_only_captain_invites(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    other = _team(tournament, make_player, 'Other')
    player = _listed(tournament, make_player)
    invite = f'{SITE}/teams/{team.id}/invitations'

    page = _get(app, f'{_url(tournament)}/team-search', team.captain)
    assert f'action="{invite}"' in page

    for actor in (other.captain, player):
        _, flashes = _post(app, actor, invite, user_id=str(player.id))
        assert flashes == [
            ('danger', 'Only the team captain can update this team.')
        ]
        _, flashes = _post(
            app, actor, f'{SITE}/teams/{team.id}/recruiting', note='Mine'
        )
        assert flashes == [
            ('danger', 'Only the team captain can update this team.')
        ]
    assert search_repository.get_open_invitations_for_team(team.id) == []
    assert search_repository.get_posts(tournament.id)[0].user_id == player.id

    _, flashes = _post(app, team.captain, invite, user_id=str(player.id))
    assert flashes == [('success', 'The invitation has been sent.')]
    page = _get(app, f'{_url(tournament)}/team-search', team.captain)
    assert f'action="{invite}"' not in page
    assert 'Invited</span>' in page


def test_team_page_offers_withdraw_to_the_captain_only(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    member = _player(tournament, make_player, 'Member')
    participant = tournament_repository.find_participant_by_user(
        tournament.id, member.id
    )
    joined = tournament_team_service.join_team(participant.id, team.id)
    assert joined.is_ok(), joined.unwrap_err()
    player = _listed(tournament, make_player)
    invitation = _invite(team, player)
    url = f'{SITE}/teams/{team.id}'
    withdraw = _invitation_url(invitation, 'withdraw')
    search = f'href="{_url(tournament)}/team-search"'

    page = _get(app, url, team.captain)
    assert f'action="{withdraw}"' in page
    assert 'Withdraw</button>' in page
    assert 'Find players</a>' in page
    assert player.screen_name in page

    for user in (member, player, None):
        page = _get(app, url, user)
        assert withdraw not in page
        assert 'Find players' not in page
        # The tab stays, the button of the captain does not.
        assert page.count(search) == 1

    _, flashes = _post(
        app, team.captain, withdraw, next='team', team_id=str(team.id)
    )
    assert flashes == [('success', 'The invitation has been withdrawn.')]
    page = _get(app, url, team.captain)
    assert withdraw not in page
    assert 'Find players</a>' in page


def test_coin_sentences_follow_the_coin_switch(
    any_site_app, party, make_player, monkeypatch
):
    app = any_site_app
    # Patched: the party is shared and coins cannot be switched back.
    enabled = [False]
    monkeypatch.setattr(
        tournament_coin_service, 'is_enabled', lambda party_id: enabled[0]
    )
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=1,
        coin_cost=3,
    )
    _team(tournament, make_player, 'Regular')
    waiting = _team(tournament, make_player, 'Waiting')
    newcomer = _player(tournament, make_player)
    team_url = f'{SITE}/teams/{waiting.id}'
    create_url = f'{_url(tournament)}/teams/create'

    def _pages():
        response, _ = _post(app, newcomer, create_url, name='')
        assert response.status_code == 200
        return [
            _get(app, team_url, waiting.captain),
            _get(app, create_url, newcomer),
            response.get_data(as_text=True),
        ]

    for page in _pages():
        assert 'waitlist' in page
        assert 'Coins are only taken then.' not in page
        assert 'too few free coins' not in page

    enabled[0] = True
    for page in _pages():
        assert 'Coins are only taken then.' in page


def test_declined_player_cannot_be_invited_again(site_app, party, make_player):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    invitation = _invite(team, player)

    _, flashes = _post(site_app, player, _invitation_url(invitation, 'decline'))
    assert flashes == [('success', 'You have declined the invitation.')]

    page = _get(site_app, f'{_url(tournament)}/team-search', team.captain)
    assert 'Turned down</span>' in page
    _, flashes = _post(
        site_app,
        team.captain,
        f'{SITE}/teams/{team.id}/invitations',
        user_id=str(player.id),
    )
    assert flashes == [
        ('danger', 'This player has declined an invitation of this team.')
    ]


def test_full_roster_refuses_accept(site_app, party, make_player):
    tournament = _tournament(party, size=2)
    team = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    invitation = _invite(team, player)
    filler = _player(tournament, make_player)
    participant = tournament_repository.find_participant_by_user(
        tournament.id, filler.id
    )
    joined = tournament_team_service.join_team(participant.id, team.id)
    assert joined.is_ok(), joined.unwrap_err()

    _, flashes = _post(site_app, player, _invitation_url(invitation, 'accept'))

    assert flashes == [('danger', 'Team is full.')]
    assert _team_of(tournament, player) is None
    assert _status(invitation) == TeamInvitationStatus.OPEN


def test_note_is_escaped(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    player = _player(tournament, make_player)
    viewer = _player(tournament, make_player)
    player_note = '<script>alert("p")</script>'
    team_note = '"><img src=x onerror=alert(1)>'

    _, flashes = _post(
        app, player, f'{_url(tournament)}/team-search', note=player_note
    )
    assert [category for category, _ in flashes] == ['success']
    _, flashes = _post(
        app,
        team.captain,
        f'{SITE}/teams/{team.id}/recruiting',
        note=team_note,
    )
    assert [category for category, _ in flashes] == ['success']

    # The lists show both notes, the forms of the authors repeat them.
    for user in (viewer, player, team.captain):
        page = _get(app, f'{_url(tournament)}/team-search', user)
        assert player_note not in page
        assert team_note not in page
        assert str(escape(player_note)) in page
        assert str(escape(team_note)) in page


def test_outsider_does_not_see_board(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    _listed(tournament, make_player, 'Secret note')
    outsider = make_player('Outsider', ticket=False)
    url = f'{_url(tournament)}/team-search'

    for user in (outsider, None):
        page = _get(app, url, user)
        assert 'Secret note' not in page
        assert 'name="note"' not in page

    for path, data in (
        (url, {'note': 'Let me in'}),
        (f'{url}/withdraw', {}),
    ):
        response, _ = _post(app, None, path, **data)
        assert '/authentication/log_in' in response.headers['Location']
    _, flashes = _post(app, outsider, url, note='Let me in')
    assert flashes == [
        ('danger', 'You cannot use the team search of this tournament.')
    ]


def test_player_lists_and_withdraws(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    player = _player(tournament, make_player)
    url = f'{_url(tournament)}/team-search'

    assert f'{url}/withdraw' not in _get(app, url, player)
    _, flashes = _post(app, player, url, note='Support main')
    assert flashes == [('success', 'Your team search entry has been saved.')]
    assert f'formaction="{url}/withdraw"' in _get(app, url, player)

    _, flashes = _post(app, player, f'{url}/withdraw')
    assert flashes == [('success', 'Your team search entry has been removed.')]
    assert search_repository.get_posts(tournament.id) == []


def test_captain_stops_searching(site_app, party, make_player):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    recruiting = f'{SITE}/teams/{team.id}/recruiting'
    _post(site_app, team.captain, recruiting, note='Need one')
    assert len(search_repository.get_posts(tournament.id)) == 1

    _, flashes = _post(
        site_app, team.captain, recruiting, note='Need one', stop='y'
    )

    assert flashes == [('success', 'The team search entry has been removed.')]
    assert search_repository.get_posts(tournament.id) == []


@pytest.mark.parametrize(
    'target',
    ['https://evil.example/', '//evil.example', 'nonsense', ''],
)
def test_redirect_targets_are_fixed(site_app, party, make_player, target):
    player = make_player('Nobody')

    response, _ = _post(
        site_app,
        player,
        f'{SITE}/team-invitations/{uuid4()}/decline',
        next=target,
        tournament_id=target,
    )

    assert response.headers['Location'].endswith(f'{SITE}/')


def test_used_up_invitations_hide_the_button(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    other = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    invite = f'{SITE}/teams/{team.id}/invitations'
    button = f'action="{invite}"'
    search = f'{_url(tournament)}/team-search'

    def _withdrawn(inviting):
        invitation = _invite(inviting, player)
        result = tournament_team_search_service.withdraw(
            invitation.id, inviting.captain.id, party_id=party.id
        )
        assert result.is_ok(), result.unwrap_err()

    # Invitations of another team do not count.
    _withdrawn(other)
    _withdrawn(other)
    _withdrawn(team)
    assert button in _get(app, search, team.captain)

    _withdrawn(team)
    assert button not in _get(app, search, team.captain)

    _, flashes = _post(app, team.captain, invite, user_id=str(player.id))
    assert flashes == [('danger', 'This team cannot invite this player again.')]


def _search_url(tournament):
    return f'{_url(tournament)}/team-search'


def _join(tournament, make_player, team):
    member = _player(tournament, make_player, 'Member')
    participant = tournament_repository.find_participant_by_user(
        tournament.id, member.id
    )
    joined = tournament_team_service.join_team(participant.id, team.id)
    assert joined.is_ok(), joined.unwrap_err()
    return member


def _invitee(tournament, make_player, label):
    user = _player(tournament, make_player, label)
    result = tournament_team_search_service.set_player_post(
        tournament.id, user.id, 'Looking for a team.'
    )
    assert result.is_ok(), result.unwrap_err()
    return user


def _sent_block(page):
    assert page.count('Invitations</h3>') == 1
    return page.split('Invitations</h3>')[1].split('</ul>')[0]


def _withdraw_form(page, invitation):
    action = f'action="{_invitation_url(invitation, "withdraw")}"'
    assert page.count(action) == 1
    return page.split(action)[1].split('</form>')[0]


def test_search_page_lists_sent_invitations(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    search = _search_url(tournament)
    assert 'Withdraw</button>' not in _get(app, search, team.captain)
    assert 'Invitations</h3>' not in _get(app, search, team.captain)

    first = _invitee(tournament, make_player, 'First')
    second = _invitee(tournament, make_player, 'Second')
    invitations = [_invite(team, first), _invite(team, second)]

    page = _get(app, search, team.captain)
    block = _sent_block(page)
    assert block.count('Invited on ') == 2
    assert first.screen_name in block
    assert second.screen_name in block
    for invitation in invitations:
        form = _withdraw_form(page, invitation)
        assert 'name="next" value="search"' in form
        assert f'name="tournament_id" value="{tournament.id}"' in form
        assert 'Withdraw</button>' in form
    # The button to this page belongs to the team page.
    assert 'Find players' not in page

    response, flashes = _post(
        app,
        team.captain,
        _invitation_url(invitations[0], 'withdraw'),
        next='search',
        tournament_id=str(tournament.id),
    )
    assert flashes == [('success', 'The invitation has been withdrawn.')]
    assert response.headers['Location'].endswith(search)
    page = _get(app, search, team.captain)
    assert _invitation_url(invitations[0], 'withdraw') not in page
    assert first.screen_name not in _sent_block(page)
    _withdraw_form(page, invitations[1])


@pytest.mark.parametrize('target', ['https://evil.example/', '//evil.example'])
def test_withdraw_ignores_outside_address(site_app, party, make_player, target):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    invitation = _invite(team, _invitee(tournament, make_player, 'Invitee'))

    response, flashes = _post(
        site_app,
        team.captain,
        _invitation_url(invitation, 'withdraw'),
        next=target,
        tournament_id=target,
    )

    assert flashes == [('success', 'The invitation has been withdrawn.')]
    assert response.headers['Location'].endswith(f'{SITE}/')
    assert 'evil' not in response.headers['Location']


def test_sent_invitations_are_for_the_captain_only(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    other = _team(tournament, make_player, 'Other')
    member = _join(tournament, make_player, team)
    invitee = _invitee(tournament, make_player, 'Invitee')
    invitation = _invite(team, invitee)
    elsewhere = _invitee(tournament, make_player, 'Elsewhere')
    others_invitation = _invite(other, elsewhere)
    withdraw = _invitation_url(invitation, 'withdraw')
    search = _search_url(tournament)

    page = _get(app, search, team.captain)
    assert withdraw in page
    assert _invitation_url(others_invitation, 'withdraw') not in page
    assert elsewhere.screen_name not in _sent_block(page)

    teamless = _player(tournament, make_player, 'Teamless')
    for user in (member, teamless, make_player('Visitor'), None):
        page = _get(app, search, user)
        assert withdraw not in page
        assert 'Invited on ' not in page
        assert 'Invitations</h3>' not in page

    closed = tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    )
    assert closed.is_ok(), closed.unwrap_err()
    page = _get(app, search, team.captain)
    assert withdraw not in page
    assert 'Invited on ' not in page


def test_sent_invitation_names_are_safe(any_site_app, party, make_player):
    app = any_site_app
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    hostile = _invitee(tournament, make_player, '<b>x</b>')
    gone = _invitee(tournament, make_player, 'Gone')
    invitations = [_invite(team, hostile), _invite(team, gone)]
    user_command_service.delete_account(gone, gone, 'test')

    for path in (_search_url(tournament), f'{SITE}/teams/{team.id}'):
        page = _get(app, path, team.captain)
        assert hostile.screen_name not in page
        block = _sent_block(page)
        assert str(escape(hostile.screen_name)) in block
        assert 'Deleted user' in block
        assert 'None' not in block
        assert f'>{gone.id}<' not in block
        for invitation in invitations:
            _withdraw_form(page, invitation)


def test_sent_invitations_cost_no_query_each(site_app, party, make_player):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    search = _search_url(tournament)
    statements = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def _count():
        statements.clear()
        event.listen(Engine, 'before_cursor_execute', _record)
        try:
            _get(site_app, search, team.captain)
        finally:
            event.remove(Engine, 'before_cursor_execute', _record)
        return len(statements)

    _invite(team, _invitee(tournament, make_player, 'One'))
    _count()  # warm up
    with_one = _count()
    for name in ('Two', 'Three', 'Four'):
        _invite(team, _invitee(tournament, make_player, name))
    assert _count() == with_one
