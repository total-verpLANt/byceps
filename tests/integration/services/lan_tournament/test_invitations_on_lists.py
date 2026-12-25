"""
tests.integration.services.lan_tournament.test_invitations_on_lists
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Show received team invitations on the tournament lists.
"""

# Fixtures imported from other test modules are also parameter names.
# ruff: noqa: F401, F811

from uuid import uuid4

from markupsafe import escape
import pytest

from byceps.services.lan_tournament import (
    tournament_team_search_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.ticketing import ticket_creation_service

from tests.integration.services.lan_tournament.test_team_search_routes import (
    _invitation_url,
    _invite,
    _listed,
    _status,
    _team,
    _team_of,
    _team_without_signup,
    _tournament,
)
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _full_tournament,
    _get,
    _open_tournament,
    _personal_card,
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


LIST = f'{SITE}/'
MINE = f'{SITE}/mine'


def _invited(party, make_player, **kwargs):
    """Invite a player who is not signed up into a team."""
    tournament = _tournament(party, single=False, **kwargs)
    team = _team_without_signup(tournament, make_player)
    player = _looking(tournament, make_player)
    return tournament, team, player, _invite(team, player)


def _looking(tournament, make_player, user=None):
    """List a player without a team in the search, so that teams can invite."""
    user = user or make_player('Invited')
    result = tournament_team_search_service.set_player_post(
        tournament.id, user.id, 'Looking for a team.'
    )
    assert result.is_ok(), result.unwrap_err()
    return user


def _box_text(tournament, team) -> str:
    return (
        f'<b>{escape(team.name)}</b> invites you to join their team: '
        f'<a href="{SITE}/{tournament.id}">{escape(tournament.name)}</a>'
    )


def test_list_shows_own_invitation_with_tournament_name(
    any_site_app, party, make_player
):
    tournament, team, player, invitation = _invited(party, make_player)

    page = _get(any_site_app, LIST, player)

    assert _box_text(tournament, team) in page
    accept = _invitation_url(invitation, 'accept')
    decline = _invitation_url(invitation, 'decline')
    # The orange button is the last one.
    assert page.index(decline) < page.index(accept)
    assert 'name="next" value="list"' in page
    # The card repeats it, below the box.
    hint = f'Invitation from {team.name}'
    assert page.count(hint) == 1
    assert page.index('data-tournament-category=') < page.index(hint)


def test_team_name_is_escaped_on_the_lists(any_site_app, party, make_player):
    tournament = _tournament(party, single=False)
    captain = make_player('Captain')
    name = f'<i>&{uuid4().hex[:8]}'
    created = tournament_team_service.create_team(
        tournament.id, name, captain.id, by_player=True
    )
    assert created.is_ok(), created.unwrap_err()
    player = _looking(tournament, make_player)
    team = created.unwrap()[0]
    invited = _invite(
        type('Team', (), {'id': team.id, 'captain': captain}), player
    )
    assert invited.status == TeamInvitationStatus.OPEN

    page = _get(any_site_app, LIST, player)

    assert name not in page
    assert f'<b>{escape(name)}</b> invites you' in page
    assert f'Invitation from {escape(name)}' in page


def test_category_filter_keeps_invitation(any_site_app, party, make_player):
    tournament, team, player, invitation = _invited(party, make_player)
    other = _open_tournament(
        party, max_players=8, category=TournamentCategory.FUN
    )

    page = _get(any_site_app, f'{LIST}?category=FUN', player)

    assert f'{SITE}/{other.id}' in page
    assert _box_text(tournament, team) in page
    assert _invitation_url(invitation, 'accept') in page
    # The card of the invitation is filtered away.
    assert f'Invitation from {team.name}' not in page


def test_other_party_and_other_user_not_shown(
    any_site_app,
    party,
    brand,
    make_party,
    make_ticket_category,
    make_player,
):
    tournament, team, player, invitation = _invited(party, make_player)
    other_party = make_party(brand, title=f'Other {uuid4().hex[:8]}')
    category = make_ticket_category(other_party.id, f'Entry {uuid4().hex[:8]}')
    captain = make_player('Away', ticket=False)
    for user in (captain, player):
        ticket_creation_service.create_ticket(category, user, user=user)
    away = _tournament(other_party, single=False)
    created = tournament_team_service.create_team(
        away.id, f'Away{uuid4().hex[:8]}', captain.id, by_player=True
    )
    assert created.is_ok(), created.unwrap_err()
    away_team = type(
        'Team', (), {'id': created.unwrap()[0].id, 'captain': captain}
    )
    _looking(away, make_player, player)
    foreign = _invite(away_team, player)
    stranger = make_player('Stranger')

    for path in (LIST, MINE):
        page = _get(any_site_app, path, player)
        assert _invitation_url(invitation, 'accept') in page
        assert _invitation_url(foreign, 'accept') not in page

        page = _get(any_site_app, path, stranger)
        assert _invitation_url(invitation, 'accept') not in page
        assert team.name not in page


def test_anonymous_sees_none(any_site_app, party, make_player):
    _, team, _, invitation = _invited(party, make_player)

    page = _get(any_site_app, LIST)

    assert _invitation_url(invitation, 'accept') not in page
    assert 'invites you' not in page
    assert f'Invitation from {team.name}' not in page


def test_personal_page_shows_invitation_without_signup(
    any_site_app, party, make_player
):
    tournament, team, player, invitation = _invited(party, make_player)

    page = _get(any_site_app, MINE, player)

    assert _box_text(tournament, team) in page
    assert _invitation_url(invitation, 'accept') in page
    assert 'name="next" value="mine"' in page
    assert f'data-personal-tournament="{tournament.id}"' not in page


def test_personal_card_names_the_inviting_team(
    any_site_app, party, make_player
):
    tournament = _tournament(party)
    team = _team(tournament, make_player)
    player = _listed(tournament, make_player)
    _invite(team, player)

    page = _get(any_site_app, MINE, player)

    start = page.index(f'data-personal-tournament="{tournament.id}"')
    card = page[start : page.index('</article>', start)]
    assert f'Invitation from {team.name}' in card


@pytest.mark.parametrize(
    ('next_name', 'expected'),
    [
        ('list', LIST),
        ('mine', MINE),
        ('https://evil.example/', LIST),
        ('/mine', LIST),
    ],
)
def test_answer_returns_to_the_list(
    any_site_app, party, make_player, next_name, expected
):
    for verb in ('accept', 'decline'):
        tournament, team, player, invitation = _invited(party, make_player)

        response, flashes = _post(
            any_site_app,
            player,
            _invitation_url(invitation, verb),
            next=next_name,
            tournament_id=str(tournament.id),
        )

        assert response.status_code == 302
        location = response.headers['Location']
        assert location.split('acmecon.test')[-1] == expected
        assert flashes[0][0] == 'success'
        if verb == 'accept':
            assert _team_of(tournament, player) == team.id
        else:
            assert _status(invitation) == TeamInvitationStatus.DECLINED


@pytest.mark.parametrize(
    ('auto', 'solo_text', 'team_text'),
    [
        (
            True,
            'You will be registered automatically when a place becomes free.',
            'Your team moves up automatically when a place becomes free.',
        ),
        (
            False,
            'An orga decides who moves up from the waitlist.',
            'An orga decides when your team moves up from the waitlist.',
        ),
    ],
)
def test_personal_waitlist_says_who_moves_up(
    any_site_app, party, make_player, auto, solo_text, team_text
):
    details = TournamentDetails(waitlist_auto_promote=auto)
    solo, _, (player,) = _full_tournament(
        party, make_player, waiting=1, details=details
    )
    teams = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=1,
        details=details,
    )
    _team(teams, make_player, 'Regular')
    waiting = _team(teams, make_player, 'Waiting')

    card = _personal_card(_get(any_site_app, MINE, player), solo)
    assert solo_text in card

    card = _personal_card(_get(any_site_app, MINE, waiting.captain), teams)
    assert team_text in card
    assert 'registered automatically' not in card


@pytest.mark.parametrize(
    ('next_page', 'path'), [('list', LIST), ('mine', MINE)]
)
@pytest.mark.parametrize(
    ('category', 'query'),
    [
        ('MAIN', '?category=MAIN'),
        ('https://evil.example/', ''),
        (None, ''),
    ],
)
def test_answer_returns_to_the_filtered_list(
    site_app, make_player, next_page, path, category, query
):
    data = {'next': next_page}
    if category is not None:
        data['category'] = category

    for verb in ('accept', 'decline'):
        response, _ = _post(
            site_app,
            make_player('Nobody'),
            f'{SITE}/team-invitations/{uuid4()}/{verb}',
            **data,
        )

        assert response.status_code == 302
        assert response.headers['Location'].endswith(f'{path}{query}')


def test_invitation_forms_carry_the_category(any_site_app, party, make_player):
    _, _, player, _ = _invited(party, make_player)
    field = '<input type="hidden" name="category" value="MAIN">'

    for path in (LIST, MINE):
        assert 'name="category"' not in _get(any_site_app, path, player)
        page = _get(any_site_app, f'{path}?category=MAIN', player)
        assert page.count(field) == 2
