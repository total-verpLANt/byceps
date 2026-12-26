"""
tests.integration.services.lan_tournament.test_team_search_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Team search posts and team invitations.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, UTC
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tournament_coin_service as coins,
    tournament_notification_service,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_service,
    tournament_team_search_repository as search_repository,
    tournament_team_search_service as search,
    tournament_team_service as teams,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_details_domain_service import (
    details_to_json,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service


COST = 3
NOT_FOUND = 'Invitation not found.'
NOT_CAPTAIN = 'Only the team captain can update this team.'


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'SearchAdmin{uuid4().hex[:8]}')


@pytest.fixture
def make_world(make_brand, make_party, make_user, make_ticket_category, admin):
    """Build a party with coins and an open team tournament with search."""
    created = []

    def _make(
        *,
        individual_signup=False,
        team_search=True,
        team_size=5,
        max_substitutes=None,
    ):
        suffix = uuid4().hex[:8]
        brand = make_brand(f'search{suffix}', f'Search Brand {suffix}')
        party = make_party(
            brand,
            PartyID(f'lan-party-search-{suffix}'),
            f'LAN Party Search {suffix}',
        )
        category = make_ticket_category(party.id, 'Search Entry')

        def user(name, *, ticket=True):
            u = make_user(f'{name}{uuid4().hex[:8]}')
            if ticket:
                ticket_creation_service.create_ticket(category, u, user=u)
            return u

        result = tournament_service.create_tournament(
            party.id,
            f'Search {suffix}',
            contestant_type=ContestantType.TEAM,
            min_players_in_team=1,
            max_players_in_team=team_size,
            max_teams=8,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            details=TournamentDetails(
                individual_signup=individual_signup,
                team_search=team_search,
                max_substitutes=max_substitutes,
            ),
        )
        assert result.is_ok(), result.unwrap_err()
        tournament_id = result.unwrap()[0].id
        _set_column(tournament_id, coin_cost=COST)
        assert coins.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=10,
            expected_revision=0,
            confirm_overbook=False,
            initiator=admin,
        ).is_ok()
        created.append(tournament_id)

        return SimpleNamespace(
            party=party, tournament_id=tournament_id, user=user
        )

    yield _make

    db.session.rollback()
    for tournament_id in created:
        tournament_service.delete_tournament(tournament_id)


def _set_column(tournament_id, **values):
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament_id)
        .values(**values)
    )
    db.session.commit()


@contextmanager
def _capture(signal):
    events = []

    def _receiver(sender, *, event):
        events.append(event)

    signal.connect(_receiver)
    try:
        yield events
    finally:
        signal.disconnect(_receiver)


def _tournament(world):
    db.session.rollback()
    return tournament_repository.get_tournament(world.tournament_id, fresh=True)


def _team(world, *, name='captain', join_code=None):
    captain = world.user(name)
    if _tournament(world).details.individual_signup:
        assert participants.join_tournament(
            world.tournament_id, captain.id
        ).is_ok()
    result = teams.create_team(
        world.tournament_id,
        f'Team {uuid4().hex[:8]}',
        captain.id,
        join_code=join_code,
        by_player=True,
    )
    assert result.is_ok(), result.unwrap_err()

    return SimpleNamespace(team=result.unwrap()[0], captain=captain)


def _listed(world, name='player'):
    player = world.user(name)
    result = search.set_player_post(world.tournament_id, player.id, 'Hello')
    assert result.is_ok(), result.unwrap_err()

    return player


def _invite(world, team, player):
    result = search.invite(team.team.id, team.captain.id, player.id)
    assert result.is_ok(), result.unwrap_err()

    return result.unwrap()


def _accept(world, invitation, user):
    return search.accept(invitation.id, user.id, party_id=world.party.id)


def _participant(world, user):
    db.session.rollback()
    return tournament_repository.find_participant_by_user(
        world.tournament_id, user.id
    )


def _status(invitation):
    db.session.rollback()
    return search_repository.find_invitation(invitation.id).status


def _events(world):
    db.session.rollback()
    return set(
        db.session.scalars(
            select(DbTournamentLogEntry.event_type).filter_by(
                tournament_id=world.tournament_id
            )
        ).all()
    )


def test_accept_joins_without_code(make_world):
    world = make_world()
    team = _team(world, join_code='sesame')
    other = _team(world, name='other')
    player = _listed(world)
    invitation = _invite(world, team, player)
    second = _invite(world, other, player)

    with (
        _capture(signals.participant_joined) as joined,
        _capture(signals.team_member_joined) as members,
        _capture(signals.team_invitation_accepted) as accepted,
    ):
        result = _accept(world, invitation, player)

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]
    assert [e.participant_id for e in members] == [participant.id]
    assert [e.user_id for e in accepted] == [player.id]
    assert _status(invitation) == TeamInvitationStatus.ACCEPTED
    assert _status(second) == TeamInvitationStatus.EXPIRED
    assert (
        search_repository.find_player_post(world.tournament_id, player.id)
        is None
    )
    assert {
        'team-search-post-set',
        'team-invitation-sent',
        'team-invitation-accepted',
    } <= _events(world)

    again = _accept(world, invitation, player)
    assert again.unwrap_err() == 'Invitation is no longer open.'


def _switch_individual_signup_on(world):
    """Turn the switch after invitations reached unregistered players."""
    db_tournament = db.session.get(DbTournament, world.tournament_id)
    db_tournament.details = db_tournament.details | {'individual_signup': True}
    db.session.commit()


def test_accept_registers_with_individual_signup(make_world):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)
    _switch_individual_signup_on(world)

    _set_column(world.tournament_id, coin_cost=11)
    assert _accept(world, invitation, player).is_err()
    assert _participant(world, player) is None
    assert _status(invitation) == TeamInvitationStatus.OPEN
    _set_column(world.tournament_id, coin_cost=COST)

    with _capture(signals.participant_joined) as joined:
        result = _accept(world, invitation, player)

    assert result.is_ok(), result.unwrap_err()
    participant = _participant(world, player)
    assert participant.team_id == team.team.id
    assert participant.coin_cost_bound == COST
    assert [e.participant_id for e in joined] == [participant.id]


def test_accept_cannot_overtake_the_queue(make_world):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)
    _switch_individual_signup_on(world)
    _set_column(world.tournament_id, max_players=1)
    queued = world.user('queued')
    assert waitlist.join_waitlist(world.tournament_id, queued.id).is_ok()
    # One place, freed by a plain column write: the queue takes it first.
    _set_column(world.tournament_id, max_players=2)

    result = _accept(world, invitation, player)

    assert result.unwrap_err() == 'Tournament is full.'
    assert _participant(world, player) is None
    assert _participant(world, queued) is not None


def test_accept_of_a_registered_player(make_world):
    world = make_world(individual_signup=True)
    team = _team(world)
    player = world.user('player')
    assert participants.join_tournament(world.tournament_id, player.id).is_ok()
    assert search.set_player_post(world.tournament_id, player.id, 'Hi').is_ok()
    invitation = _invite(world, team, player)

    with _capture(signals.participant_joined) as joined:
        assert _accept(world, invitation, player).is_ok()

    assert _participant(world, player).team_id == team.team.id
    assert joined == []


def test_accept_rechecks_under_the_lock(make_world, monkeypatch):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)

    def _refused(error):
        result = _accept(world, invitation, player)
        assert result.unwrap_err() == error
        assert _participant(world, player) is None
        assert _status(invitation) == TeamInvitationStatus.OPEN
        assert search_repository.find_player_post(
            world.tournament_id, player.id
        )

    _set_column(world.tournament_id, coin_cost=11)
    assert _accept(world, invitation, player).is_err()
    assert _participant(world, player) is None
    _set_column(world.tournament_id, coin_cost=COST)

    _set_column(
        world.tournament_id,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
    )
    _refused('Registration is not open.')
    _set_column(
        world.tournament_id,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    )

    monkeypatch.setattr(
        search.ticket_service,
        'uses_any_ticket_for_party',
        lambda user_id, party_id: False,
    )
    _refused('You must have a valid ticket for this party to join.')


def test_accept_of_a_registered_player_rechecks_the_ticket(
    make_world, monkeypatch
):
    world = make_world(individual_signup=True)
    team = _team(world)
    player = world.user('player')
    assert participants.join_tournament(world.tournament_id, player.id).is_ok()
    assert search.set_player_post(world.tournament_id, player.id, 'Hi').is_ok()
    invitation = _invite(world, team, player)
    monkeypatch.setattr(
        search.ticket_service,
        'uses_any_ticket_for_party',
        lambda user_id, party_id: False,
    )

    result = _accept(world, invitation, player)

    assert result.unwrap_err() == (
        'You must have a valid ticket for this party to join.'
    )
    assert _participant(world, player).team_id is None


def test_foreign_invitation_not_found(make_world):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    player = _listed(world)
    stranger = _listed(world, 'stranger')
    invitation = _invite(world, team, player)
    party_id = world.party.id
    foreign_party = make_world().party.id

    results = [
        search.accept(invitation.id, stranger.id, party_id=party_id),
        search.decline(invitation.id, stranger.id, party_id=party_id),
        search.accept(invitation.id, player.id, party_id=foreign_party),
        search.decline(invitation.id, player.id, party_id=foreign_party),
        search.withdraw(invitation.id, other.captain.id, party_id=party_id),
        search.withdraw(invitation.id, player.id, party_id=party_id),
        search.withdraw(invitation.id, team.captain.id, party_id=foreign_party),
        search.accept(uuid4(), player.id, party_id=party_id),
        search.decline(uuid4(), player.id, party_id=party_id),
        search.withdraw(uuid4(), team.captain.id, party_id=party_id),
    ]

    assert [r.unwrap_err() for r in results] == [NOT_FOUND] * len(results)
    assert _status(invitation) == TeamInvitationStatus.OPEN
    assert _participant(world, stranger) is None


def test_only_captain_invites(make_world):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    member = world.user('member')
    assert teams.join_team_by_user(team.team.id, member.id).is_ok()
    player = _listed(world)

    for user in (member, other.captain, player):
        results = [
            search.invite(team.team.id, user.id, player.id),
            search.set_team_post(team.team.id, user.id, 'Join us'),
            search.clear_team_post(team.team.id, user.id),
        ]
        assert [r.unwrap_err() for r in results] == [NOT_CAPTAIN] * 3
    assert search.invite(uuid4(), team.captain.id, player.id).unwrap_err() == (
        NOT_CAPTAIN
    )

    invitation = _invite(world, team, player)
    assert teams.transfer_captain(
        team.team.id, member.id, acting_captain_id=team.captain.id
    ).is_ok()

    # The former captain has lost the right to invite and to withdraw.
    party_id = world.party.id
    former = search.withdraw(invitation.id, team.captain.id, party_id=party_id)
    assert former.unwrap_err() == NOT_FOUND
    assert (
        search.invite(team.team.id, team.captain.id, player.id).unwrap_err()
        == NOT_CAPTAIN
    )

    assert search.withdraw(invitation.id, member.id, party_id=party_id).is_ok()
    assert _status(invitation) == TeamInvitationStatus.WITHDRAWN
    assert 'team-invitation-withdrawn' in _events(world)


def test_invite_needs_a_listed_player_without_team(make_world):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    unlisted = world.user('unlisted')
    joined = _listed(world, 'joined')
    assert teams.join_team_by_user(other.team.id, joined.id).is_ok()

    for user in (unlisted, joined):
        result = search.invite(team.team.id, team.captain.id, user.id)
        assert result.unwrap_err() == 'This player is not looking for a team.'

    player = _listed(world)
    _invite(world, team, player)
    result = search.invite(team.team.id, team.captain.id, player.id)
    assert result.unwrap_err() == 'This player is already invited.'


def test_declined_player_cannot_be_invited_again(make_world):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    player = _listed(world)
    invitation = _invite(world, team, player)

    assert search.decline(
        invitation.id, player.id, party_id=world.party.id
    ).is_ok()

    assert _status(invitation) == TeamInvitationStatus.DECLINED
    assert 'team-invitation-declined' in _events(world)
    result = search.invite(team.team.id, team.captain.id, player.id)
    assert result.unwrap_err() == (
        'This player has declined an invitation of this team.'
    )
    _invite(world, other, player)


def test_eleventh_open_invitation_refused(make_world):
    world = make_world()
    team = _team(world)
    invitations = [
        _invite(world, team, _listed(world, f'p{i}')) for i in range(10)
    ]
    eleventh = _listed(world, 'eleventh')

    result = search.invite(team.team.id, team.captain.id, eleventh.id)

    assert result.unwrap_err() == 'The team has too many open invitations.'
    assert search.withdraw(
        invitations[0].id, team.captain.id, party_id=world.party.id
    ).is_ok()
    _invite(world, team, eleventh)


def test_third_invitation_refused(make_world):
    world = make_world()
    team = _team(world)
    other = _team(world, name='other')
    player = _listed(world)
    party_id = world.party.id
    for _ in range(2):
        invitation = _invite(world, team, player)
        assert search.withdraw(
            invitation.id, team.captain.id, party_id=party_id
        ).is_ok()

    result = search.invite(team.team.id, team.captain.id, player.id)

    assert result.unwrap_err() == 'This team cannot invite this player again.'
    # The limit counts per team and player.
    _invite(world, other, player)
    _invite(world, team, _listed(world, 'second'))


def test_full_roster_refuses_accept(make_world):
    world = make_world(team_size=2)
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)
    late = _listed(world, 'late')
    assert teams.join_team_by_user(team.team.id, world.user('mate').id).is_ok()

    result = _accept(world, invitation, player)

    assert result.unwrap_err() == 'Team is full.'
    assert _participant(world, player) is None
    assert _status(invitation) == TeamInvitationStatus.OPEN
    invite = search.invite(team.team.id, team.captain.id, late.id)
    assert invite.unwrap_err() == 'Team is full.'


def test_outsider_does_not_see_board(make_world):
    world = make_world()
    team = _team(world)
    assert search.set_team_post(
        team.team.id, team.captain.id, 'Join us'
    ).is_ok()
    player = _listed(world)
    outsider = world.user('outsider', ticket=False)
    ticket_holder = world.user('holder')

    tournament = _tournament(world)
    assert not search.may_see_search(tournament, outsider.id)
    assert search.may_see_search(tournament, ticket_holder.id)
    board = search.get_board(tournament, outsider.id)
    assert (board.players, board.teams) == ((), ())
    result = search.set_player_post(world.tournament_id, outsider.id, 'Hi')
    assert result.unwrap_err() == (
        'You cannot use the team search of this tournament.'
    )

    board = search.get_board(tournament, ticket_holder.id)
    assert [p.user_id for p in board.players] == [player.id]
    assert [t.team.id for t in board.teams] == [team.team.id]

    # With individual sign-up, a ticket alone is not enough.
    solo = make_world(individual_signup=True)
    assert not search.may_see_search(_tournament(solo), solo.user('t').id)


def test_board_lists_only_free_teams_and_players_without_team(make_world):
    world = make_world(team_size=2, max_substitutes=1)
    team = _team(world)
    full = _team(world, name='full')
    gone = _team(world, name='gone')
    for listed in (team, full, gone):
        assert search.set_team_post(
            listed.team.id, listed.captain.id, 'Join us'
        ).is_ok()
    player = _listed(world)
    joined = _listed(world, 'joined')
    invitation = _invite(world, team, player)
    declined = _listed(world, 'declined')
    refusal = _invite(world, team, declined)
    assert search.decline(
        refusal.id, declined.id, party_id=world.party.id
    ).is_ok()
    gone_invitation = _invite(world, gone, player)

    assert teams.join_team_by_user(full.team.id, joined.id).is_ok()
    tournament_repository.soft_delete_team_flush(
        gone.team.id, datetime.now(UTC)
    )
    db.session.commit()

    board = search.get_board(_tournament(world), team.captain.id)
    assert [t.team.id for t in board.teams] == [team.team.id]
    assert [p.user_id for p in board.players] == [player.id, declined.id]
    assert board.captain_team.id == team.team.id
    assert board.own_post.team_id == team.team.id
    assert [i.id for i in board.sent_invitations] == [invitation.id]
    assert board.player_states == {
        player.id: TeamInvitationStatus.OPEN,
        declined.id: TeamInvitationStatus.DECLINED,
    }

    mine = search.get_board(_tournament(world), player.id)
    assert mine.own_post.user_id == player.id
    assert [i.id for i in mine.invitations] == [invitation.id]
    assert mine.captain_team is None

    result = _accept(world, gone_invitation, player)
    assert result.unwrap_err() == 'Unknown team.'


def test_open_invitations_of_a_party(make_world):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    invitation = _invite(world, team, player)

    def _ids():
        db.session.rollback()
        return [
            i.id
            for i in search.get_open_invitations_for_user(
                world.party.id, player.id
            )
        ]

    assert _ids() == [invitation.id]

    _set_column(
        world.tournament_id,
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
    )
    assert _ids() == []
    assert (
        search.invite(team.team.id, team.captain.id, player.id).unwrap_err()
        == 'Registration is not open.'
    )
    _set_column(
        world.tournament_id,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    )

    details = _tournament(world).details
    off = details_to_json(replace(details, team_search=False))
    _set_column(world.tournament_id, details=off)
    assert _ids() == []
    result = _accept(world, invitation, player)
    assert result.unwrap_err() == (
        'The team search is not available for this tournament.'
    )


def test_clearing_posts(make_world):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    assert search.set_team_post(team.team.id, team.captain.id, 'First').is_ok()
    assert search.set_team_post(team.team.id, team.captain.id, 'Second').is_ok()
    assert search_repository.find_team_post(team.team.id).note == 'Second'

    assert search.clear_team_post(team.team.id, team.captain.id).is_ok()
    assert search.clear_player_post(world.tournament_id, player.id).is_ok()

    db.session.rollback()
    assert search_repository.get_posts(world.tournament_id) == []
    assert 'team-search-post-cleared' in _events(world)

    member = search.set_player_post(world.tournament_id, team.captain.id, 'Me')
    assert member.unwrap_err() == (
        'Only players without a team can list themselves in the team search.'
    )


def test_note_is_plain_one_line_text(make_world):
    world = make_world()
    player = world.user('player')

    def _set(note):
        return search.set_player_post(world.tournament_id, player.id, note)

    too_long = 'The note must have 1 to 200 characters.'
    assert _set('   ').unwrap_err() == too_long
    assert _set('x' * 201).unwrap_err() == too_long
    assert _set('a\nb').unwrap_err() == 'The note must be a single line.'
    assert _set('a\x00b').unwrap_err() == (
        'The note contains characters that cannot be stored.'
    )
    assert _set('x' * 200).is_ok()
    assert _set('  <b>hi</b>  ').unwrap().note == '<b>hi</b>'


def test_invitation_mail_after_commit_only(make_world, monkeypatch):
    world = make_world()
    team = _team(world)
    player = _listed(world)
    mails = []

    def _sender(kind):
        def _send(tournament_id, team_id, user_id):
            # Another connection sees only committed rows.
            with db.engine.connect() as connection:
                status = connection.exec_driver_sql(
                    'SELECT status FROM lan_tournament_team_invitations'
                    ' WHERE team_id = %(team_id)s AND user_id = %(user_id)s',
                    {'team_id': team_id, 'user_id': user_id},
                ).scalar()
            mails.append((kind, team_id, user_id, status))

        return _send

    for kind in ('invitation', 'invitation_accepted'):
        monkeypatch.setattr(
            tournament_notification_service,
            f'send_team_{kind}_email',
            _sender(kind),
        )
    notification_handlers.enable_match_notifications()

    # A failed commit sends nothing.
    with monkeypatch.context() as patched:

        def _boom():
            raise RuntimeError('commit failed')

        patched.setattr(tournament_repository, 'commit_session', _boom)
        with pytest.raises(RuntimeError):
            search.invite(team.team.id, team.captain.id, player.id)
    assert mails == []

    invitation = _invite(world, team, player)
    assert mails == [('invitation', team.team.id, player.id, 'open')]

    mails.clear()
    with monkeypatch.context() as patched:
        patched.setattr(tournament_repository, 'commit_session', _boom)
        with pytest.raises(RuntimeError):
            _accept(world, invitation, player)
    assert mails == []

    assert _accept(world, invitation, player).is_ok()
    assert mails == [
        ('invitation_accepted', team.team.id, player.id, 'accepted')
    ]
