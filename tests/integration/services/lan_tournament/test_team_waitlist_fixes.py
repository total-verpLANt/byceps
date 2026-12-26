"""
tests.integration.services.lan_tournament.test_team_waitlist_fixes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Metrics, cleanup after a join and roster faults around waiting teams.
"""

# Fixtures imported from the waitlist tests are also parameter names.
# ruff: noqa: F401, F811

from datetime import datetime, UTC
from uuid import uuid4

import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_coin_repository,
    tournament_coin_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_substitute_service,
    tournament_team_search_repository,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    build_contestant_name_lookups,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
)
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_team_waitlist_routes import (
    SITE,
    _get,
    _new_team,
    _register,
    _team_tournament,
    _waiting_team_ids,
    make_player,
    ticket_category,
)
from tests.integration.services.lan_tournament.test_waitlist_routes import (
    _open_tournament,
    _set_status,
    administrator,
)


def _force_status(tournament, status):
    """Write the status; a confirmed result needs a running tournament."""
    tournament_repository.set_tournament_status_flush(
        tournament.id, status
    ).unwrap()
    tournament_repository.commit_session()


def _regular_and_waiting(tournament, make_player):
    regular = _new_team(tournament, make_player, 'Regular')
    waiting = _new_team(tournament, make_player, 'Waiting')
    assert _waiting_team_ids(tournament) == [waiting.id]
    return regular, waiting


def _participant(tournament, user):
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _add_match(tournament):
    db.session.add(
        DbTournamentMatch(
            generate_uuid7(),
            tournament.id,
            datetime.now(UTC),
            match_order=0,
            round=0,
        )
    )
    db.session.commit()


def _post_and_invite(tournament, inviting, player):
    now = datetime.now(UTC)
    tournament_team_search_repository.create_post_flush(
        tournament.id, 'hi', now, user_id=player.id
    )
    invitation = tournament_team_search_repository.create_invitation_flush(
        tournament.id,
        inviting.id,
        player.id,
        inviting.captain.id,
        now,
    )
    db.session.commit()
    return invitation


def _assert_search_closed(tournament, player, invitation):
    db.session.expire_all()
    assert (
        tournament_team_search_repository.find_player_post(
            tournament.id, player.id
        )
        is None
    )
    assert (
        tournament_team_search_repository.find_invitation(invitation.id).status
        == TeamInvitationStatus.EXPIRED
    )


def test_metrics_leave_out_waiting_teams_and_members(
    site_app, party, make_player
):
    def counts():
        return tuple(
            count([party.id]).get(party.id, 0)
            for count in (
                tournament_repository.count_active_teams_by_party,
                tournament_repository.count_active_participants_by_party,
            )
        )

    teams_before, participants_before = counts()
    tournament = _team_tournament(party)
    _regular_and_waiting(tournament, make_player)
    solo = _open_tournament(party, max_players=4)
    _register(solo, make_player('Solo'))

    assert counts() == (teams_before + 1, participants_before + 2)


@pytest.mark.parametrize(
    'way',
    [
        'join',
        'creation',
        'orga',
        'orga_new_participant',
        'orga_new_team',
    ],
)
def test_joining_a_team_clears_post_and_invitations(
    site_app, party, make_player, way
):
    tournament = _team_tournament(party, max_teams=4, size=3)
    inviting = _new_team(tournament, make_player, 'Inviting')
    joined = _new_team(tournament, make_player, 'Joined')
    player = make_player('Player')
    if way in ('join', 'creation', 'orga'):
        _register(tournament, player)
    invitation = _post_and_invite(tournament, inviting, player)

    if way == 'join':
        result = tournament_team_service.join_team_by_user(joined.id, player.id)
    elif way == 'creation':
        result = tournament_team_service.create_team(
            tournament.id,
            f'Own{uuid4().hex[:8]}',
            player.id,
            by_player=True,
        )
    elif way == 'orga':
        result = tournament_team_service.admin_add_member(joined.id, player.id)
    elif way == 'orga_new_participant':
        result = tournament_participant_service.admin_add_participant(
            tournament.id, player.id, team_id=joined.id
        )
    else:
        result = tournament_team_service.admin_create_team_with_members(
            tournament.id,
            f'Orga{uuid4().hex[:8]}',
            [make_player('Captain').id, player.id],
            initiator=inviting.captain,
        )
    assert result.is_ok(), result.unwrap_err()

    _assert_search_closed(tournament, player, invitation)


@pytest.mark.parametrize('way', ['seated_substitute', 'returned_original'])
def test_substitution_clears_post_and_invitations(
    site_app, party, make_player, administrator, way
):
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=4,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    team = _new_team(tournament, make_player, 'Playing')
    inviting = _new_team(tournament, make_player, 'Inviting')
    _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    board = tournament_seeding_service.get_board(tournament.id).unwrap()
    generated = tournament_seeding_service.generate_from_seeding(
        tournament.id,
        expected_version=board.version,
        initiator_id=administrator.id,
    )
    assert generated.is_ok(), generated.unwrap_err()
    _set_status(tournament, TournamentStatus.ONGOING)
    candidate = make_player('Candidate')
    invitation = _post_and_invite(tournament, inviting, candidate)

    requested = tournament_substitute_service.admin_insert_substitute(
        tournament.id,
        outgoing_participant_id=team.participant_id,
        candidate_user_id=candidate.id,
        initiator=administrator,
        reason='test',
    )
    assert requested.is_ok(), requested.unwrap_err()
    substitution_id = requested.unwrap().id
    seated = tournament_substitute_service.accept_substitution(
        tournament.id, substitution_id, candidate=candidate
    )
    assert seated.is_ok(), seated.unwrap_err()
    player = candidate

    if way == 'returned_original':
        player = team.captain
        invitation = _post_and_invite(tournament, inviting, player)
        returned = tournament_substitute_service.return_original(
            tournament.id,
            substitution_id,
            initiator=administrator,
            reason='test',
        )
        assert returned.is_ok(), returned.unwrap_err()

    _assert_search_closed(tournament, player, invitation)


@pytest.mark.parametrize('way', ['player_leaves', 'orga_removes'])
def test_emptied_waiting_team_goes_although_matches_exist(
    site_app, party, make_player, administrator, way
):
    tournament = _team_tournament(party)
    _, waiting = _regular_and_waiting(tournament, make_player)
    next_in_line = _new_team(tournament, make_player, 'Next')
    _add_match(tournament)

    if way == 'player_leaves':
        result = tournament_participant_service.leave_tournament(
            tournament.id, waiting.participant_id
        )
    else:
        result = tournament_participant_service.admin_remove_participant(
            tournament.id, waiting.participant_id, initiator=administrator
        )
    assert result.is_ok(), result.unwrap_err()

    assert tournament_repository.find_team(waiting.id) is None
    assert (
        tournament_waitlist_repository.find_open_entry_by_team(waiting.id)
        is None
    )
    assert _waiting_team_ids(tournament) == [next_in_line.id]


def test_removing_the_size_clears_substitutes(site_app, party, make_player):
    tournament = _team_tournament(party, size=1, substitutes=2)
    teams = _regular_and_waiting(tournament, make_player)
    members = []
    for team in teams:
        player = make_player('Member')
        _register(tournament, player)
        joined = tournament_team_service.join_team_by_user(team.id, player.id)
        assert joined.is_ok(), joined.unwrap_err()
        members.append(player)

    def benched():
        return [_participant(tournament, m).substitute_player for m in members]

    assert benched() == [True, True]

    _resize(tournament.id, None)

    assert benched() == [False, False]


def _resize(tournament_id, size):
    t = tournament_repository.get_tournament(tournament_id, fresh=True)
    result = tournament_service.update_tournament(
        t.id,
        name=t.name,
        category=t.category,
        game=t.game,
        description=t.description,
        start_time=t.start_time,
        min_players=t.min_players,
        max_players=t.max_players,
        min_teams=t.min_teams,
        max_teams=t.max_teams,
        min_players_in_team=t.min_players_in_team,
        max_players_in_team=size,
        contestant_type=t.contestant_type,
        game_format=t.game_format,
        elimination_mode=t.elimination_mode,
        score_ordering=t.score_ordering,
    )
    assert result.is_ok(), result.unwrap_err()


def test_size_change_settles_substitutes(site_app, party, make_player):
    tournament = _team_tournament(party, size=2, substitutes=1)
    teams = _regular_and_waiting(tournament, make_player)
    members = []
    for team in teams:
        player = make_player('Member')
        _register(tournament, player)
        joined = tournament_team_service.join_team_by_user(team.id, player.id)
        assert joined.is_ok(), joined.unwrap_err()
        members.append(player)

    def benched():
        return [_participant(tournament, m).substitute_player for m in members]

    assert benched() == [False, False]

    _resize(tournament.id, 1)
    assert benched() == [True, True]

    _resize(tournament.id, 2)
    assert benched() == [False, False]


@pytest.mark.parametrize('confirmed', [False, True])
@pytest.mark.parametrize(
    'way', ['leave_team', 'leave_tournament', 'orga_removes', 'purge']
)
def test_emptied_team_is_deleted_although_matches_exist(
    site_app, party, make_player, administrator, monkeypatch, way, confirmed
):
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=2,
        max_teams=3,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        details=TournamentDetails(
            waitlist_enabled=True,
            waitlist_auto_promote=True,
        ),
    )
    regulars = [
        _new_team(tournament, make_player, label)
        for label in ('One', 'Two', 'Three')
    ]
    waiting = _new_team(tournament, make_player, 'Waiting')
    assert _waiting_team_ids(tournament) == [waiting.id]
    player = make_player('Invited')
    _register(tournament, player)
    _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    _generate(tournament, administrator)

    pairing = next(
        (match_id, contestants)
        for match_id, contestants in _assignments(tournament).items()
        if len(contestants) == 2
    )
    match_id, contestants = pairing
    team = next(t for t in regulars if t.id == contestants[0].team_id)
    if confirmed:
        _force_status(tournament, TournamentStatus.ONGOING)
        result = tournament_match_service.admin_set_and_confirm_match(
            match_id,
            administrator.id,
            {contestants[0].team_id: 1, contestants[1].team_id: 0},
        )
        assert result.is_ok(), result.unwrap_err()
        _force_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    invitation = _post_and_invite(tournament, team, player)
    tournament_team_search_repository.create_post_flush(
        tournament.id, 'hi', datetime.now(UTC), team_id=team.id
    )
    db.session.commit()

    if way == 'leave_team':
        result = tournament_team_service.leave_team(team.participant_id)
    elif way == 'leave_tournament':
        _set_status(tournament, TournamentStatus.REGISTRATION_OPEN)
        result = tournament_participant_service.leave_tournament(
            tournament.id, team.participant_id
        )
        _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    elif way == 'orga_removes':
        result = tournament_participant_service.admin_remove_participant(
            tournament.id, team.participant_id, initiator=administrator
        )
    else:
        result = _purge(monkeypatch, party, tournament, team.captain)
    assert result.is_ok(), result.unwrap_err()

    db.session.expire_all()
    assert tournament_repository.find_team(team.id) is None
    assert team.id not in {
        c.team_id for cs in _assignments(tournament).values() for c in cs
    }
    assert tournament_team_search_repository.find_team_post(team.id) is None
    assert (
        tournament_team_search_repository.find_invitation(invitation.id) is None
    )
    assert _waiting_team_ids(tournament) == []

    url = f'{SITE}/{tournament.id}'
    for page in (url, f'{url}/bracket'):
        assert team.name not in _get(site_app, page, waiting.captain)

    board = tournament_seeding_service.get_board(tournament.id).unwrap()
    assert board.stale
    assert board.stale_leaver_ids == (str(team.id),)
    assert board.stale_joiner_ids == (str(waiting.id),)

    reseeded = tournament_seeding_service.apply_action(
        tournament.id,
        'initial',
        tournament_seeding_service.ReseedKeepTiers(),
        expected_version=board.version,
        initiator_id=administrator.id,
    )
    assert reseeded.is_ok(), reseeded.unwrap_err()
    _generate(tournament, administrator)
    expected = {t.id for t in (*regulars, waiting)} - {team.id}
    assert {
        c.team_id for cs in _assignments(tournament).values() for c in cs
    } == expected
    started = tournament_service.start_tournament(tournament.id)
    assert started.is_ok(), started.unwrap_err()


@pytest.mark.parametrize('confirmed', [False, True])
@pytest.mark.parametrize(
    'way', ['leave_tournament', 'orga_removes', 'purge']
)
def test_removed_solo_player_leaves_matches_before_the_start(
    site_app, party, make_player, administrator, monkeypatch, way, confirmed
):
    tournament = _open_tournament(
        party,
        max_players=4,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    users = {}
    for label in ('One', 'Two', 'Three', 'Four'):
        user = make_player(label)
        users[_register(tournament, user).id] = user
    _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    _generate(tournament, administrator)

    match_id, contestants = next(iter(_assignments(tournament).items()))
    gone, other = (c.participant_id for c in contestants)
    if confirmed:
        _force_status(tournament, TournamentStatus.ONGOING)
        result = tournament_match_service.admin_set_and_confirm_match(
            match_id, administrator.id, {gone: 1, other: 0}
        )
        assert result.is_ok(), result.unwrap_err()
        _force_status(tournament, TournamentStatus.REGISTRATION_CLOSED)

    if way == 'leave_tournament':
        _set_status(tournament, TournamentStatus.REGISTRATION_OPEN)
        result = tournament_participant_service.leave_tournament(
            tournament.id, gone
        )
        _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    elif way == 'orga_removes':
        result = tournament_participant_service.admin_remove_participant(
            tournament.id, gone, initiator=administrator
        )
    else:
        result = _purge(monkeypatch, party, tournament, users[gone])
    assert result.is_ok(), result.unwrap_err()

    db.session.expire_all()
    remaining = set(users) - {gone}
    assert _participant(tournament, users[gone]) is None
    assert gone not in {
        c.participant_id
        for cs in _assignments(tournament).values()
        for c in cs
    }

    board = tournament_seeding_service.get_board(tournament.id).unwrap()
    assert board.stale
    assert board.stale_leaver_ids == (str(gone),)
    reseeded = tournament_seeding_service.apply_action(
        tournament.id,
        'initial',
        tournament_seeding_service.ReseedKeepTiers(),
        expected_version=board.version,
        initiator_id=administrator.id,
    )
    assert reseeded.is_ok(), reseeded.unwrap_err()
    _generate(tournament, administrator)
    assert {
        c.participant_id
        for cs in _assignments(tournament).values()
        for c in cs
    } == remaining
    started = tournament_service.start_tournament(tournament.id)
    assert started.is_ok(), started.unwrap_err()


@pytest.mark.parametrize(
    ('status', 'champion'),
    [
        (TournamentStatus.COMPLETED, False),
        (TournamentStatus.COMPLETED, True),
        (TournamentStatus.CANCELLED, False),
    ],
)
def test_removed_solo_player_forfeits_open_matches_after_the_end(
    site_app, party, make_player, administrator, monkeypatch, status, champion
):
    tournament = _open_tournament(
        party,
        max_players=4,
        coin_cost=2,
        contestant_type=ContestantType.SOLO,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    if not tournament_coin_service.is_enabled(party.id):
        settings = tournament_coin_repository.find_settings(party.id)
        tournament_coin_service.set_party_coin_settings(
            party.id,
            enabled=True,
            default_coins=5,
            expected_revision=settings.revision if settings else 0,
            confirm_overbook=False,
            initiator=administrator,
        ).unwrap()
    users = {}
    for label in ('One', 'Two', 'Three', 'Four'):
        user = make_player(label)
        users[_register(tournament, user).id] = user
    _set_status(tournament, TournamentStatus.REGISTRATION_CLOSED)
    _generate(tournament, administrator)
    tournament_service.start_tournament(tournament.id).unwrap()

    def win(match_id, winner):
        scores = {
            c.participant_id: int(c.participant_id == winner)
            for c in _assignments(tournament)[match_id]
        }
        tournament_match_service.admin_set_and_confirm_match(
            match_id, administrator.id, scores
        ).unwrap()

    first, second = _assignments(tournament)
    gone = _assignments(tournament)[first][0].participant_id
    finalist = _assignments(tournament)[second][0].participant_id
    win(first, gone)
    win(second, finalist)
    final = tournament_repository.get_match(first).next_match_id
    if champion:
        win(final, gone)  # completes the tournament
    else:
        _set_status(tournament, status)
    before = tournament_repository.get_tournament(tournament.id)
    assert before.winner_participant_id == (gone if champion else None)
    played = _assignments(tournament)

    sent = []
    monkeypatch.setattr(
        tournament_participant_service.signals.tournament_completed,
        'send',
        lambda *args, **kwargs: sent.append(kwargs),
    )
    result = tournament_participant_service.admin_remove_participant(
        tournament.id, gone, initiator=administrator
    )
    assert result.is_ok(), result.unwrap_err()

    db.session.expire_all()
    after = tournament_repository.get_tournament(tournament.id)
    assert after.tournament_status is status
    assert after.winner_participant_id == before.winner_participant_id
    if champion:
        names = tournament_service.get_winner_display_names([after])
        assert names == {tournament.id: users[gone].screen_name}
    assert sent == []
    assert _participant(tournament, users[gone]) is None

    # Played results stay; the other side takes the open final.
    left = _assignments(tournament)
    _, names_by_id = build_contestant_name_lookups(
        tournament.id, list(left.values())
    )
    assert names_by_id[gone].screen_name == users[gone].screen_name
    assert left[first] == played[first]
    assert left[second] == played[second]
    if champion:
        assert left[final] == played[final]
    else:
        assert [c.participant_id for c in left[final]] == [finalist]
        assert tournament_repository.get_match(final).confirmed_by is not None

    balance = tournament_coin_service.get_balance(party.id, users[gone].id)
    assert (balance.bound, balance.free) == (0, balance.total)


def _purge(monkeypatch, party, tournament, ticketless_user):
    monkeypatch.setattr(
        tournament_participant_service.ticket_service,
        'select_ticket_users_for_party',
        lambda user_ids, party_id: set(user_ids) - {ticketless_user.id},
    )
    return tournament_participant_service.remove_participants_without_tickets(
        tournament.id, party.id, initiator_id=None
    )


def _assignments(tournament):
    return tournament_repository.get_contestants_for_tournament(tournament.id)


def _generate(tournament, administrator):
    board = tournament_seeding_service.get_board(tournament.id).unwrap()
    generated = tournament_seeding_service.generate_from_seeding(
        tournament.id,
        expected_version=board.version,
        initiator_id=administrator.id,
    )
    assert generated.is_ok(), generated.unwrap_err()


def test_orga_adds_member_to_waiting_team_without_coins(
    site_app, party, make_player
):
    tournament = _open_tournament(
        party,
        max_players=None,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=3,
        max_teams=1,
        coin_cost=2,
        details=TournamentDetails(waitlist_enabled=True),
    )
    regular, waiting = _regular_and_waiting(tournament, make_player)
    bound_to = {}
    for label, team in (('waiting', waiting), ('regular', regular)):
        player = make_player('Added')
        added = tournament_participant_service.admin_add_participant(
            tournament.id,
            player.id,
            team_id=team.id,
            ack_coin_overbook=True,
            coin_overbook_reason='test',
            initiator=regular.captain,
        )
        assert added.is_ok(), added.unwrap_err()
        bound_to[label] = _participant(tournament, player).coin_cost_bound

    assert bound_to == {'waiting': 0, 'regular': 2}
