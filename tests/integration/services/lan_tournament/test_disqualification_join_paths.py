"""
tests.integration.services.lan_tournament.test_disqualification_join_paths
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every way into a tournament refuses a disqualified user.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, UTC
from itertools import count
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_disqualification_service,
    tournament_participant_service as participants,
    tournament_repository,
    tournament_restart_service,
    tournament_ruling_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_search_repository,
    tournament_team_search_service as search,
    tournament_team_service as teams,
    tournament_waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.result import Err, Ok
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

DISQUALIFIED = 'This user is disqualified from this tournament.'
PARTY_ID = PartyID('lan-party-2024-dq-join-paths')

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('dqjoinpathsbrand', 'Disqualification Join Paths')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Join Paths')


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    token = uuid4().hex[:8]
    created = [make_user(f'DqJoin{i}x{token}') for i in range(6)]
    category = make_ticket_category(party.id, f'DQ join paths {token}')
    for user in created:
        ticket_creation_service.create_ticket(category, user, user=user)
    return created


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user(f'DqJoinOrga{uuid4().hex[:8]}')


@pytest.fixture
def world(party, users, orga):
    """Build tournaments for one test and delete them afterwards."""
    built = World(users, orga)
    yield built
    db.session.rollback()
    for tournament_id in built.tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@dataclass
class Case:
    tournament_id: Any
    user: Any
    call: Callable[[], Any]


class World:
    def __init__(self, users, orga):
        self.users = users
        self.orga = orga
        self.tournament_ids = []

    def tournament(self, *, team=False, **settings):
        settings.setdefault(
            'tournament_status', TournamentStatus.REGISTRATION_OPEN
        )
        if team:
            settings.setdefault('contestant_type', ContestantType.TEAM)
            settings.setdefault('game_format', GameFormat.ONE_V_ONE)
            settings.setdefault(
                'elimination_mode', EliminationMode.SINGLE_ELIMINATION
            )
            settings.setdefault('max_players_in_team', 3)
        tournament, _ = tournament_service.create_tournament(
            PARTY_ID, f'DQ join paths {next(_names)}', **settings
        ).unwrap()
        self.tournament_ids.append(tournament.id)
        return tournament.id

    def set_status(self, tournament_id, status):
        db.session.execute(
            text(
                'UPDATE lan_tournaments SET tournament_status = :status'
                ' WHERE id = :id'
            ),
            {'status': status.name, 'id': tournament_id},
        )
        db.session.commit()

    def register(self, tournament_id, user, team_id=None):
        participant = TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=user.id,
            tournament_id=tournament_id,
            substitute_player=False,
            team_id=team_id,
            created_at=datetime.now(UTC),
        )
        tournament_repository.create_participant(participant)
        db.session.commit()
        return participant

    def team(self, tournament_id, *members):
        """Create a team; the first member is its captain."""
        team_id = TournamentTeamID(generate_uuid7())
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=tournament_id,
                name=f'DQ team {team_id}',
                tag=None,
                description=None,
                image_url=None,
                captain_user_id=members[0].id,
                join_code=None,
                created_at=datetime.now(UTC),
            )
        )
        db.session.commit()
        return team_id, [
            self.register(tournament_id, member, team_id) for member in members
        ]

    def entry(self, tournament_id, user, team_id=None):
        entry = tournament_waitlist_repository.create_entry_flush(
            tournament_id, user.id, datetime.now(UTC), team_id=team_id
        )
        db.session.commit()
        return entry

    def disqualify(self, tournament_id, user):
        """Store the row only, so that the guard alone has to refuse."""
        row = tournament_ruling_repository.create_disqualification_flush(
            tournament_id, user.id, 'Cheating.', self.orga.id
        )
        db.session.commit()
        return row

    def lift(self, disqualification):
        tournament_disqualification_service.lift(
            disqualification.id, self.orga.id
        ).unwrap()


def _state(tournament_id):
    """Return what a join could change."""
    db.session.rollback()
    return (
        sorted(
            (str(p.user_id), str(p.team_id))
            for p in tournament_repository.get_participants_for_tournament(
                tournament_id
            )
        ),
        sorted(
            str(t.id)
            for t in tournament_repository.get_teams_for_tournament(
                tournament_id
            )
        ),
        sorted(
            str(e.id)
            for e in tournament_waitlist_repository.get_open_entries(
                tournament_id
            )
        ),
        sorted(
            (str(s.id), s.status.name)
            for s in tournament_substitute_repository.get_substitutions_for_tournament(
                tournament_id
            )
        ),
        sorted(
            str(p.id)
            for p in tournament_team_search_repository.get_posts(tournament_id)
        ),
        sorted(
            db.session.execute(
                text(
                    'SELECT CAST(id AS text), status'
                    ' FROM lan_tournament_team_invitations'
                    ' WHERE tournament_id = :id'
                ),
                {'id': tournament_id},
            ).all()
        ),
    )


def _commit(result):
    """Commit after a check or a flush that a caller would commit."""
    if result.is_ok():
        db.session.commit()
    else:
        db.session.rollback()
    return result


def _promotion_result(outcome, user):
    """Put the fate of the user's entry into the shape of a join result."""
    for entry, reason in outcome.skipped + outcome.skipped_teams:
        if entry.user_id == user.id:
            return Err(reason)
    assert any(
        entry.user_id == user.id
        for entry, _ in (*outcome.promoted, *outcome.promoted_teams)
    )
    return Ok(outcome)


# -------------------------------------------------------------------- #
# participant service


def _join_tournament(world):
    tid = world.tournament(max_players=4)
    user = world.users[0]
    return Case(tid, user, lambda: participants.join_tournament(tid, user.id))


def _admin_add_participant(world):
    tid = world.tournament(max_players=4)
    user = world.users[0]
    return Case(
        tid, user, lambda: participants.admin_add_participant(tid, user.id)
    )


def _check_new_signup_flush(world):
    tid = world.tournament(max_players=4)
    user = world.users[0]

    def call():
        tournament = tournament_repository.get_tournament_for_update(tid)
        return _commit(participants.check_new_signup_flush(tournament, user.id))

    return Case(tid, user, call)


# -------------------------------------------------------------------- #
# waitlist service


def _join_waitlist(world):
    tid = world.tournament(max_players=1)
    world.register(tid, world.users[1])
    user = world.users[0]
    return Case(tid, user, lambda: waitlist.join_waitlist(tid, user.id))


def _admin_promote_entry(world):
    tid = world.tournament(max_players=1)
    user = world.users[0]
    entry = world.entry(tid, user)
    return Case(
        tid,
        user,
        lambda: waitlist.admin_promote_entry(
            tid, entry.id, reason=None, initiator=world.orga
        ),
    )


def _promote_pending(world):
    tid = world.tournament(max_players=1)
    user = world.users[0]
    world.entry(tid, user)
    return Case(
        tid,
        user,
        lambda: _promotion_result(
            waitlist.promote_pending(tid, initiator_id=None), user
        ),
    )


def _promote_after_free_slot_flush(world):
    tid = world.tournament(max_players=1)
    user = world.users[0]
    world.entry(tid, user)

    def call():
        tournament = tournament_repository.get_tournament_for_update(tid)
        outcome = waitlist.promote_after_free_slot_flush(
            tournament, now=datetime.now(UTC), initiator_id=None
        )
        db.session.commit()
        return _promotion_result(outcome, user)

    return Case(tid, user, call)


def _promote_waiting_team(world):
    tid = world.tournament(team=True, max_teams=2)
    user = world.users[0]
    team_id, _ = world.team(tid, world.users[1], user)
    world.entry(tid, world.users[1], team_id)

    def call():
        outcome = waitlist.promote_pending(tid, initiator_id=None)
        return _promotion_result(outcome, world.users[1])

    return Case(tid, user, call)


# -------------------------------------------------------------------- #
# team service


def _create_team_by_player(world):
    tid = world.tournament(team=True)
    user = world.users[0]
    return Case(
        tid,
        user,
        lambda: teams.create_team(tid, 'Players', user.id, by_player=True),
    )


def _create_team_by_orga(world):
    tid = world.tournament(team=True)
    user = world.users[0]
    world.register(tid, user)
    return Case(tid, user, lambda: teams.create_team(tid, 'Orgas', user.id))


def _admin_create_team_with_members(world):
    tid = world.tournament(team=True)
    captain, user = world.users[1], world.users[0]
    return Case(
        tid,
        user,
        lambda: teams.admin_create_team_with_members(
            tid, 'Named', [captain.id, user.id], initiator=world.orga
        ),
    )


def _team_and_loner(world):
    tid = world.tournament(team=True)
    team_id, _ = world.team(tid, world.users[1])
    user = world.users[0]
    return tid, team_id, user, world.register(tid, user)


def _join_team(world):
    tid, team_id, user, participant = _team_and_loner(world)
    return Case(tid, user, lambda: teams.join_team(participant.id, team_id))


def _join_team_by_user(world):
    tid, team_id, user, _ = _team_and_loner(world)
    return Case(tid, user, lambda: teams.join_team_by_user(team_id, user.id))


def _admin_add_member(world):
    tid, team_id, user, _ = _team_and_loner(world)
    return Case(
        tid,
        user,
        lambda: teams.admin_add_member(
            team_id, user.id, initiator_id=world.orga.id
        ),
    )


# -------------------------------------------------------------------- #
# team search service


def _search_tournament(world):
    tid = world.tournament(
        team=True, details=TournamentDetails(team_search=True)
    )
    captain = world.users[1]
    team_id, _ = world.team(tid, captain)
    return tid, team_id, captain, world.users[0]


def _set_player_post(world):
    tid, _, _, user = _search_tournament(world)
    return Case(
        tid, user, lambda: search.set_player_post(tid, user.id, 'Looking')
    )


def _invite(world):
    tid, team_id, captain, user = _search_tournament(world)
    search.set_player_post(tid, user.id, 'Looking').unwrap()
    return Case(tid, user, lambda: search.invite(team_id, captain.id, user.id))


def _accept(world):
    tid, team_id, captain, user = _search_tournament(world)
    search.set_player_post(tid, user.id, 'Looking').unwrap()
    invitation = search.invite(team_id, captain.id, user.id).unwrap()
    return Case(
        tid,
        user,
        lambda: search.accept(invitation.id, user.id, party_id=PARTY_ID),
    )


# -------------------------------------------------------------------- #
# substitute service and restart


@dataclass
class Running:
    tid: Any
    captain: Any
    member: Any
    member_participant: Any
    candidate: Any


def _running_team(world):
    tid = world.tournament(team=True)
    captain, member, candidate = world.users[1], world.users[2], world.users[0]
    _, (_, member_participant) = world.team(tid, captain, member)
    world.set_status(tid, TournamentStatus.ONGOING)
    return Running(tid, captain, member, member_participant, candidate)


def _request(running):
    return substitutes.request_substitute(
        running.tid,
        outgoing_participant_id=running.member_participant.id,
        candidate_user_id=running.candidate.id,
        note=None,
        requester=running.captain,
    )


def _admin_offer(world, running):
    return substitutes.admin_insert_substitute(
        running.tid,
        outgoing_participant_id=running.member_participant.id,
        candidate_user_id=running.candidate.id,
        initiator=world.orga,
        reason='Ill',
    )


def _request_substitute(world):
    running = _running_team(world)
    return Case(running.tid, running.candidate, lambda: _request(running))


def _admin_insert_substitute(world):
    running = _running_team(world)
    return Case(
        running.tid, running.candidate, lambda: _admin_offer(world, running)
    )


def _accept_case(running, substitution):
    return Case(
        running.tid,
        running.candidate,
        lambda: substitutes.accept_substitution(
            running.tid, substitution.id, candidate=running.candidate
        ),
    )


def _accept_substitution_request(world):
    running = _running_team(world)
    return _accept_case(running, _request(running).unwrap())


def _accept_substitution_offer(world):
    running = _running_team(world)
    return _accept_case(running, _admin_offer(world, running).unwrap())


def _approve_substitution(world):
    running = _running_team(world)
    substitution = _request(running).unwrap()
    substitutes.accept_substitution(
        running.tid, substitution.id, candidate=running.candidate
    ).unwrap()
    return Case(
        running.tid,
        running.candidate,
        lambda: substitutes.approve_substitution(
            running.tid, substitution.id, reviewer=world.orga, reason=None
        ),
    )


def _return_original(world):
    running = _running_team(world)
    offer = _admin_offer(world, running).unwrap()
    substitutes.accept_substitution(
        running.tid, offer.id, candidate=running.candidate
    ).unwrap()
    return Case(
        running.tid,
        running.member,
        lambda: substitutes.return_original(
            running.tid, offer.id, initiator=world.orga, reason='Well again'
        ),
    )


def _create_team_with_restart(world):
    tid = world.tournament(team=True)
    world.team(tid, world.users[1])
    world.set_status(tid, TournamentStatus.ONGOING)
    user = world.users[0]
    return Case(
        tid,
        user,
        lambda: tournament_restart_service.create_team_with_restart(
            tid,
            'Late team',
            user.id,
            reason='A late team joins',
            confirm_restart=True,
            initiator_id=world.orga.id,
        ),
    )


JOIN_PATHS = [
    _join_tournament,
    _admin_add_participant,
    _check_new_signup_flush,
    _join_waitlist,
    _admin_promote_entry,
    _promote_pending,
    _promote_after_free_slot_flush,
    _promote_waiting_team,
    _create_team_by_player,
    _create_team_by_orga,
    _admin_create_team_with_members,
    _join_team,
    _join_team_by_user,
    _admin_add_member,
    _set_player_post,
    _invite,
    _accept,
    _request_substitute,
    _accept_substitution_request,
    _accept_substitution_offer,
    _approve_substitution,
    _admin_insert_substitute,
    _return_original,
    _create_team_with_restart,
]


@pytest.mark.parametrize(
    'build', JOIN_PATHS, ids=[path.__name__.lstrip('_') for path in JOIN_PATHS]
)
def test_join_path_refuses_disqualified_user(world, build):
    case = build(world)
    disqualification = world.disqualify(case.tournament_id, case.user)
    before = _state(case.tournament_id)

    result = case.call()

    assert result.is_err()
    assert result.unwrap_err() == DISQUALIFIED
    assert _state(case.tournament_id) == before

    # The disqualification is the only obstacle.
    world.lift(disqualification)
    allowed = case.call()
    assert allowed.is_ok(), allowed.unwrap_err()


def test_admin_promote_of_a_waiting_team_names_the_disqualification(world):
    tid = world.tournament(team=True, max_teams=2)
    captain, user = world.users[1], world.users[0]
    team_id, _ = world.team(tid, captain, user)
    entry = world.entry(tid, captain, team_id)
    world.disqualify(tid, user)

    result = waitlist.admin_promote_entry(
        tid, entry.id, reason=None, initiator=world.orga
    )

    assert result == Err(DISQUALIFIED)


@pytest.fixture
def skip_signals():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.waitlist_promotion_skipped.connect(handler)
    signals.team_promotion_skipped.connect(handler)
    yield received
    signals.waitlist_promotion_skipped.disconnect(handler)
    signals.team_promotion_skipped.disconnect(handler)


def test_promotion_takes_the_next_entry(world, skip_signals):
    tid = world.tournament(max_players=1)
    disqualified, waiting = world.users[0], world.users[1]
    skipped_entry = world.entry(tid, disqualified)
    world.entry(tid, waiting)
    world.disqualify(tid, disqualified)

    outcome = waitlist.promote_pending(tid, initiator_id=None)

    assert [entry.user_id for entry, _ in outcome.promoted] == [waiting.id]
    (kept,) = tournament_waitlist_repository.get_open_entries(tid)
    assert kept.id == skipped_entry.id
    assert kept.last_skip_reason == DISQUALIFIED
    # The entry is audited, but nobody is mailed about it.
    assert skip_signals == []


def test_own_removal_does_not_promote_the_disqualified_user(world):
    tid = world.tournament(max_players=1)
    disqualified, waiting = world.users[0], world.users[1]
    participant = world.register(tid, disqualified)
    # A leftover entry of the same user, ahead of the next one.
    world.entry(tid, disqualified)
    world.entry(tid, waiting)

    tournament_disqualification_service.disqualify(
        tid,
        participant_id=participant.id,
        public_text='Cheating.',
        initiator=world.orga,
    ).unwrap()

    db.session.rollback()
    active = tournament_repository.get_participants_for_tournament(tid)
    assert [p.user_id for p in active] == [waiting.id]


def test_disqualified_user_may_join_again_only_after_the_lift(world):
    tid = world.tournament(max_players=4)
    user = world.users[0]
    participant, _ = participants.join_tournament(tid, user.id).unwrap()
    tournament_disqualification_service.disqualify(
        tid,
        participant_id=participant.id,
        public_text='Cheating.',
        initiator=world.orga,
    ).unwrap()

    assert participants.join_tournament(tid, user.id) == Err(DISQUALIFIED)
    assert participants.admin_add_participant(tid, user.id) == Err(DISQUALIFIED)

    (row,) = tournament_ruling_repository.get_active_for_tournament(tid)
    world.lift(row)
    assert participants.join_tournament(tid, user.id).is_ok()


def test_other_tournaments_stay_open(world):
    barred = world.tournament(max_players=4)
    other = world.tournament(max_players=4)
    user = world.users[0]
    world.disqualify(barred, user)

    assert participants.join_tournament(other, user.id).is_ok()
