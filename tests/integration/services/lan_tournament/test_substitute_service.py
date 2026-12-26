"""
tests.integration.services.lan_tournament.test_substitute_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run the substitute service flows against the real database.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete, select, text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_elimination_service,
    tournament_invitation_service as invitations,
    tournament_log_service,
    tournament_participant_service as participant_service,
    tournament_readiness_service as readiness,
    tournament_repository,
    tournament_service,
    tournament_substitute_repository,
    tournament_substitute_service as substitutes,
    tournament_team_service as team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service as waitlist,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.match_readiness import (
    DbMatchInvitation,
    DbMatchPairing,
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
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


# 0 captains team A with 1 and 2, 3 captains team B with 4. 5, 6 and 7 are
# free candidates with a ticket, 8 is registered without a team, 9 has no
# ticket (the reviewer), 10 is suspended.
CAPTAIN_A, MEMBER_A1, MEMBER_A2, CAPTAIN_B, MEMBER_B = range(5)
CANDIDATE, OTHER_CANDIDATE, THIRD_CANDIDATE, TEAMLESS = 5, 6, 7, 8
TICKETLESS, SUSPENDED = 9, 10

REQUESTED = SubstitutionStatus.REQUESTED
ACCEPTED = SubstitutionStatus.ACCEPTED
ACTIVE = SubstitutionStatus.ACTIVE


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    token = generate_uuid7().hex[-8:]
    created = [make_user(f'SubSvc{i}-{token}') for i in range(TICKETLESS)]
    created.append(make_user(f'SubSvcX-{token}'))
    created.append(make_user(f'SubSvcS-{token}', suspended=True))
    category = make_ticket_category(party.id, f'Substitute Service {token}')
    for user in created[:TICKETLESS] + created[SUSPENDED:]:
        ticket_creation_service.create_ticket(category, user, user=user)
    return created


def _committed_status(substitution_id):
    """Read the status through a connection of its own: committed rows only."""
    with db.engine.connect() as connection:
        value = connection.execute(
            text(
                'SELECT status FROM lan_tournament_substitutions WHERE id = :id'
            ),
            {'id': substitution_id},
        ).scalar_one()
    return SubstitutionStatus(value)


def _committed_count(tournament_id):
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_substitutions'
                ' WHERE tournament_id = :id'
            ),
            {'id': tournament_id},
        ).scalar_one()


def _purge(tournament_id):
    db.session.rollback()
    if tournament_repository.find_tournament(tournament_id) is not None:
        tournament_service.delete_tournament(tournament_id)
    for model in (DbMatchInvitation, DbMatchPairing, DbTournamentLogEntry):
        db.session.execute(
            delete(model).where(model.tournament_id == tournament_id)
        )
    db.session.commit()


@pytest.fixture
def enqueue(monkeypatch):
    """Stand in for the queue that the invitation dispatch uses."""
    mock = Mock()
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', mock)
    return mock


@pytest.fixture
def world(party, users, enqueue):
    """Build running team tournaments: two teams, one match between them."""
    created = []

    def build(*, status=TournamentStatus.ONGOING):
        result = tournament_service.create_tournament(
            party.id,
            f'Substitute service {generate_uuid7()}',
            contestant_type=ContestantType.TEAM,
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=EliminationMode.SINGLE_ELIMINATION,
            tournament_status=TournamentStatus.REGISTRATION_OPEN,
            max_players_in_team=3,
        )
        assert result.is_ok(), result.unwrap_err()
        tournament, _ = result.unwrap()
        created.append(tournament.id)

        teams = []
        for captain, *members in (users[:3], users[3:5]):
            added = participant_service.admin_add_participant(
                tournament.id, captain.id
            )
            assert added.is_ok(), added.unwrap_err()
            created_team = team_service.create_team(
                tournament.id, f'Team {generate_uuid7()}', captain.id
            )
            assert created_team.is_ok(), created_team.unwrap_err()
            team, _ = created_team.unwrap()
            for member in members:
                added = participant_service.admin_add_participant(
                    tournament.id, member.id, team_id=team.id
                )
                assert added.is_ok(), added.unwrap_err()
            teams.append(team)

        added = participant_service.admin_add_participant(
            tournament.id, users[TEAMLESS].id
        )
        assert added.is_ok(), added.unwrap_err()

        _set_status(tournament.id, status)
        return SimpleNamespace(
            tournament=tournament,
            users=users,
            team_a=teams[0],
            team_b=teams[1],
            match_id=_add_match(tournament.id, teams),
        )

    yield build
    for tournament_id in created:
        _purge(tournament_id)


@pytest.fixture
def solo(party, users):
    """Build a running solo tournament with two registered players."""
    result = tournament_service.create_tournament(
        party.id,
        f'Substitute solo {generate_uuid7()}',
        max_players=4,
        tournament_status=TournamentStatus.REGISTRATION_OPEN,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    for user in users[:2]:
        added = participant_service.admin_add_participant(
            tournament.id, user.id
        )
        assert added.is_ok(), added.unwrap_err()

    yield tournament
    _purge(tournament.id)


def _set_status(tournament_id, status):
    db.session.get(DbTournament, tournament_id).tournament_status = status.name
    db.session.commit()


def _add_match(tournament_id, teams):
    now = datetime.now(UTC).replace(tzinfo=None)
    match = DbTournamentMatch(
        generate_uuid7(), tournament_id, now, match_order=0, round=0
    )
    db.session.add(match)
    db.session.flush()
    for team in teams:
        db.session.add(
            DbTournamentMatchToContestant(
                generate_uuid7(), match.id, now, team_id=team.id
            )
        )
    db.session.commit()
    return match.id


@pytest.fixture
def events():
    """Record the substitution and captaincy signals, and what was committed."""
    recorded = SimpleNamespace(
        requested=[], activated=[], returned=[], captains=[], skipped=[]
    )

    def on_substitution(bucket):
        def receiver(sender, event):
            bucket.append((event, _committed_status(event.substitution_id)))

        return receiver

    def on_captain(sender, event):
        recorded.captains.append(
            (event.old_captain_user_id, event.new_captain_user_id)
        )

    def on_skipped(sender, event):
        recorded.skipped.append(event)

    connected = [
        (signals.substitution_requested, on_substitution(recorded.requested)),
        (signals.substitution_activated, on_substitution(recorded.activated)),
        (signals.substitution_returned, on_substitution(recorded.returned)),
        (signals.captain_transferred, on_captain),
        (signals.waitlist_promotion_skipped, on_skipped),
    ]
    for signal, receiver in connected:
        signal.connect(receiver, weak=False)
    yield recorded
    for signal, receiver in connected:
        signal.disconnect(receiver)


def _decide_match(w, *, winner):
    """Confirm the match between the teams; the other team is out."""
    match = db.session.get(DbTournamentMatch, w.match_id)
    match.confirmed_by = w.users[TICKETLESS].id
    for side in db.session.scalars(
        select(DbTournamentMatchToContestant).filter_by(
            tournament_match_id=match.id
        )
    ):
        side.score = 3 if side.team_id == winner.id else 1
    db.session.commit()


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _errors(results):
    """Return the error of every result, and fail on one that succeeded."""
    for result in results:
        assert result.is_err(), f'unexpected success: {result.unwrap()!r}'
    return [result.unwrap_err() for result in results]


def _row(w, user_index):
    return tournament_repository.find_participant_by_user(
        w.tournament.id, w.users[user_index].id
    )


def _removed_row(w, user_index):
    return tournament_repository.find_soft_deleted_participant_by_user(
        w.tournament.id, w.users[user_index].id
    )


def _team_user_ids(team):
    return {m.user_id for m in team_service.get_team_members(team.id)}


def _user_ids(w, *indexes):
    return {w.users[i].id for i in indexes}


def _captain(team):
    return team_service.get_team(team.id).captain_user_id


def _logged(w):
    return [
        e.event_type
        for e in tournament_log_service.get_entries_for_tournament(
            w.tournament.id
        )
    ]


def _request(w, outgoing, candidate, *, requester=CAPTAIN_A, note=None):
    return substitutes.request_substitute(
        w.tournament.id,
        outgoing_participant_id=_row(w, outgoing).id,
        candidate_user_id=w.users[candidate].id,
        note=note,
        requester=w.users[requester],
    )


def _offer(w, outgoing, candidate, *, reason='by decree'):
    return substitutes.admin_insert_substitute(
        w.tournament.id,
        outgoing_participant_id=_row(w, outgoing).id,
        candidate_user_id=w.users[candidate].id,
        initiator=w.users[TICKETLESS],
        reason=reason,
    )


def _accept(w, substitution, candidate):
    return substitutes.accept_substitution(
        w.tournament.id, substitution.id, candidate=w.users[candidate]
    )


def _approve(w, substitution, *, reason=None):
    return substitutes.approve_substitution(
        w.tournament.id,
        substitution.id,
        reviewer=w.users[TICKETLESS],
        reason=reason,
    )


def _return(w, substitution, *, reason='back'):
    return substitutes.return_original(
        w.tournament.id,
        substitution.id,
        initiator=w.users[TICKETLESS],
        reason=reason,
    )


def _join_team_b(w, user_index):
    added = participant_service.admin_add_participant(
        w.tournament.id, w.users[user_index].id, team_id=w.team_b.id
    )
    assert added.is_ok(), added.unwrap_err()


def _accepted(w, outgoing, candidate, *, requester=CAPTAIN_A):
    substitution = _ok(_request(w, outgoing, candidate, requester=requester))
    return _ok(_accept(w, substitution, candidate))


def _activated(w, outgoing, candidate, *, requester=CAPTAIN_A):
    accepted = _accepted(w, outgoing, candidate, requester=requester)
    return _ok(_approve(w, accepted))


# -------------------------------------------------------------------- #
# Request, candidate answer and review
# -------------------------------------------------------------------- #


@pytest.mark.parametrize(
    'requester', [CAPTAIN_A, MEMBER_A1], ids=['captain', 'member']
)
def test_captain_request_never_swaps(world, events, requester):
    w = world()
    outgoing = _row(w, MEMBER_A1)
    roster = _team_user_ids(w.team_a)

    requested = _ok(
        _request(w, MEMBER_A1, CANDIDATE, requester=requester, note=' ill ')
    )

    assert requested.status is REQUESTED
    assert requested.source is SubstitutionSource.REQUEST
    assert requested.requested_by == w.users[requester].id
    assert requested.outgoing_participant_id == outgoing.id
    assert requested.candidate_user_id == w.users[CANDIDATE].id
    assert requested.outgoing_was_captain is False
    assert requested.note == 'ill'
    assert requested.substitute_participant_id is None
    assert _committed_status(requested.id) is REQUESTED
    assert _row(w, MEMBER_A1).id == outgoing.id
    assert _row(w, CANDIDATE) is None
    assert _team_user_ids(w.team_a) == roster
    assert [(e.substitution_id, s) for e, s in events.requested] == [
        (requested.id, REQUESTED)
    ]

    accepted = _ok(_accept(w, requested, CANDIDATE))

    assert accepted.status is ACCEPTED
    assert accepted.candidate_responded_at is not None
    assert accepted.substitute_participant_id is None
    assert _row(w, MEMBER_A1).id == outgoing.id
    assert _removed_row(w, MEMBER_A1) is None
    assert _row(w, CANDIDATE) is None
    assert _team_user_ids(w.team_a) == roster
    assert events.activated == []
    assert 'participant-substitute-requested' in _logged(w)
    assert 'participant-substitute-approved' not in _logged(w)


def test_only_the_captain_or_the_member_may_request(world):
    w = world()

    refused = [
        _request(w, MEMBER_A1, CANDIDATE, requester=MEMBER_A2),
        _request(w, MEMBER_A1, CANDIDATE, requester=CAPTAIN_B),
        _request(w, MEMBER_A1, CANDIDATE, requester=CANDIDATE),
        _request(w, MEMBER_A1, CANDIDATE, requester=TICKETLESS),
    ]

    assert _errors(refused) == (
        [substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR] * len(refused)
    )
    assert _committed_count(w.tournament.id) == 0


def test_request_awaits_candidate_before_review(world, events):
    w = world()
    requested = _ok(_request(w, MEMBER_A1, CANDIDATE))
    offer = _ok(_offer(w, MEMBER_A2, OTHER_CANDIDATE))
    roster = _team_user_ids(w.team_a)

    early = [_approve(w, requested), _approve(w, offer)]

    assert _errors(early) == (
        [substitutes.SUBSTITUTE_AWAITING_CANDIDATE_ERROR] * len(early)
    )
    assert _committed_status(requested.id) is REQUESTED
    assert _committed_status(offer.id) is REQUESTED
    assert _team_user_ids(w.team_a) == roster
    assert events.activated == []

    _ok(
        substitutes.decline_substitution(
            w.tournament.id,
            requested.id,
            candidate=w.users[CANDIDATE],
            reason=None,
        )
    )
    after_decline = _approve(w, requested)
    assert after_decline.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR

    again = _ok(_request(w, MEMBER_A1, THIRD_CANDIDATE))
    accepted = _ok(_accept(w, again, THIRD_CANDIDATE))
    approved = _ok(_approve(w, accepted))

    assert approved.status is ACTIVE
    assert approved.reviewed_by == w.users[TICKETLESS].id
    assert _removed_row(w, MEMBER_A1) is not None


def test_candidate_declines_request(world, events):
    w = world()
    roster = _team_user_ids(w.team_a)
    requested = _ok(_request(w, MEMBER_A1, CANDIDATE))
    tid = w.tournament.id

    by_others = [
        substitutes.decline_substitution(
            tid, requested.id, candidate=w.users[i], reason=None
        )
        for i in (OTHER_CANDIDATE, CAPTAIN_A, TICKETLESS)
    ]
    declined = _ok(
        substitutes.decline_substitution(
            tid, requested.id, candidate=w.users[CANDIDATE], reason=' no time '
        )
    )

    assert _errors(by_others) == (
        [substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR] * len(by_others)
    )
    assert declined.status is SubstitutionStatus.DECLINED
    assert declined.decline_reason == 'no time'
    assert declined.candidate_responded_at is not None
    assert _committed_status(requested.id) is SubstitutionStatus.DECLINED
    assert _team_user_ids(w.team_a) == roster
    assert _row(w, CANDIDATE) is None
    assert 'participant-substitute-declined' in _logged(w)
    assert events.activated == []

    later = [
        _accept(w, requested, CANDIDATE),
        _approve(w, requested),
        substitutes.decline_substitution(
            tid, requested.id, candidate=w.users[CANDIDATE], reason=None
        ),
    ]
    assert _errors(later) == (
        [
            substitutes.SUBSTITUTION_STATUS_ERROR,
            substitutes.SUBSTITUTION_STATUS_ERROR,
            substitutes.SUBSTITUTION_STATUS_ERROR,
        ]
    )

    accepted = _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    too_late = substitutes.decline_substitution(
        tid, accepted.id, candidate=w.users[OTHER_CANDIDATE], reason=None
    )
    assert too_late.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR
    assert _committed_status(accepted.id) is ACCEPTED

    free = _request(w, MEMBER_A1, OTHER_CANDIDATE)
    assert free.is_ok(), 'a declined row must free the slot'


def test_requester_cancels_request(world, events):
    w = world()
    tid = w.tournament.id
    roster = _team_user_ids(w.team_a)
    requested = _ok(_request(w, MEMBER_A1, CANDIDATE))

    by_others = [
        substitutes.cancel_substitution_request(
            tid, requested.id, requester=w.users[i]
        )
        for i in (MEMBER_A1, MEMBER_A2, CAPTAIN_B, CANDIDATE, TICKETLESS)
    ]
    cancelled = _ok(
        substitutes.cancel_substitution_request(
            tid, requested.id, requester=w.users[CAPTAIN_A]
        )
    )

    assert _errors(by_others) == (
        [substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR] * len(by_others)
    )
    assert cancelled.status is SubstitutionStatus.CANCELLED
    assert _committed_status(requested.id) is SubstitutionStatus.CANCELLED
    assert _team_user_ids(w.team_a) == roster
    assert _row(w, CANDIDATE) is None
    assert 'participant-substitute-cancelled' in _logged(w)
    assert events.activated == []

    again = substitutes.cancel_substitution_request(
        tid, requested.id, requester=w.users[CAPTAIN_A]
    )
    late = _accept(w, requested, CANDIDATE)
    assert again.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR
    assert late.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR

    own = _ok(_request(w, MEMBER_A1, THIRD_CANDIDATE, requester=MEMBER_A1))
    by_captain = substitutes.cancel_substitution_request(
        tid, own.id, requester=w.users[CAPTAIN_A]
    )
    by_member = substitutes.cancel_substitution_request(
        tid, own.id, requester=w.users[MEMBER_A1]
    )
    assert by_captain.unwrap_err() == substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
    assert by_member.is_ok(), by_member.unwrap_err()

    accepted = _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    withdrawn = _ok(
        substitutes.cancel_substitution_request(
            tid, accepted.id, requester=w.users[CAPTAIN_A]
        )
    )
    active = _activated(w, MEMBER_A1, CANDIDATE)
    too_late = substitutes.cancel_substitution_request(
        tid, active.id, requester=w.users[CAPTAIN_A]
    )
    assert withdrawn.status is SubstitutionStatus.CANCELLED
    assert too_late.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR
    assert _committed_status(active.id) is ACTIVE


def test_admin_direct_insert_activates_on_candidate_acceptance(world, events):
    w = world()
    outgoing = _row(w, MEMBER_A1)

    blank = _offer(w, MEMBER_A1, CANDIDATE, reason='  ')
    ticketless = _offer(w, MEMBER_A1, TICKETLESS)
    offer = _ok(_offer(w, MEMBER_A1, CANDIDATE, reason='  by decree '))

    assert blank.unwrap_err() == substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR
    assert ticketless.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    assert offer.status is REQUESTED
    assert offer.source is SubstitutionSource.ADMIN_DIRECT
    assert offer.note == 'by decree'
    assert offer.requested_by == w.users[TICKETLESS].id
    assert _committed_status(offer.id) is REQUESTED
    assert _row(w, MEMBER_A1).id == outgoing.id
    assert _row(w, CANDIDATE) is None
    assert [s for _, s in events.requested] == [REQUESTED]
    assert events.activated == []

    early = _approve(w, offer)
    stranger = _accept(w, offer, OTHER_CANDIDATE)
    assert early.unwrap_err() == substitutes.SUBSTITUTE_AWAITING_CANDIDATE_ERROR
    assert stranger.unwrap_err() == substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
    assert _row(w, MEMBER_A1).id == outgoing.id

    activated = _ok(_accept(w, offer, CANDIDATE))

    substitute = _row(w, CANDIDATE)
    assert activated.status is ACTIVE
    assert activated.candidate_responded_at is not None
    assert activated.reviewed_by is None and activated.reviewed_at is None
    assert activated.substitute_participant_id == substitute.id
    assert _committed_status(offer.id) is ACTIVE
    assert _removed_row(w, MEMBER_A1).id == outgoing.id
    assert substitute.team_id == w.team_a.id
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A2, CANDIDATE
    )
    assert [(e.substitution_id, s) for e, s in events.activated] == [
        (offer.id, ACTIVE)
    ]
    logged = _logged(w)
    assert 'participant-substitute-inserted' in logged
    assert 'participant-substitute-approved' not in logged


@pytest.mark.parametrize(
    'candidate', [CANDIDATE, TEAMLESS], ids=['unregistered', 'teamless']
)
def test_approve_soft_removes_outgoing_and_attaches_candidate(
    world, events, candidate
):
    w = world()
    outgoing = _row(w, MEMBER_A1)
    before = _row(w, candidate)
    accepted = _accepted(w, MEMBER_A1, candidate)

    assert _row(w, MEMBER_A1).id == outgoing.id
    assert _row(w, candidate) == before

    approved = _ok(_approve(w, accepted, reason=' fine '))

    removed = _removed_row(w, MEMBER_A1)
    substitute = _row(w, candidate)
    assert approved.status is ACTIVE
    assert approved.review_reason == 'fine'
    assert approved.reviewed_by == w.users[TICKETLESS].id
    assert approved.reviewed_at is not None
    assert _row(w, MEMBER_A1) is None
    assert removed.id == outgoing.id
    assert removed.user_id == w.users[MEMBER_A1].id
    assert removed.team_id == w.team_a.id
    assert removed.removed_at is not None
    assert substitute.team_id == w.team_a.id
    assert substitute.removed_at is None
    assert substitute.substitute_player is False
    assert substitute.user_id == w.users[candidate].id
    assert approved.substitute_participant_id == substitute.id
    if before is not None:
        assert substitute.id == before.id
    assert _removed_row(w, candidate) is None
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A2, candidate
    )
    assert _team_user_ids(w.team_b) == _user_ids(w, CAPTAIN_B, MEMBER_B)
    assert [(e.substitution_id, s) for e, s in events.activated] == [
        (approved.id, ACTIVE)
    ]
    assert 'participant-substitute-approved' in _logged(w)


def test_return_original_reactivates_and_removes_substitute(world, events):
    w = world()
    original = _row(w, MEMBER_A1)
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    substitute_id = activated.substitute_participant_id

    blank = _return(w, activated, reason=' ')
    assert blank.unwrap_err() == substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR
    assert _committed_status(activated.id) is ACTIVE

    returned = _ok(_return(w, activated, reason=' back '))

    reactivated = _row(w, MEMBER_A1)
    assert returned.status is SubstitutionStatus.RETURNED
    assert returned.return_reason == 'back'
    assert returned.returned_by == w.users[TICKETLESS].id
    assert returned.returned_at is not None
    assert _committed_status(activated.id) is SubstitutionStatus.RETURNED
    assert reactivated.id == original.id
    assert reactivated.team_id == w.team_a.id
    assert reactivated.removed_at is None
    assert reactivated.user_id == w.users[MEMBER_A1].id
    assert _row(w, CANDIDATE) is None
    gone = _removed_row(w, CANDIDATE)
    assert gone.id == substitute_id
    assert gone.removed_at is not None
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A1, MEMBER_A2
    )
    assert _captain(w.team_a) == w.users[CAPTAIN_A].id
    assert events.captains == []
    assert [(e.substitution_id, s) for e, s in events.returned] == [
        (returned.id, SubstitutionStatus.RETURNED)
    ]
    assert 'participant-substitute-returned' in _logged(w)

    again = _return(w, activated)
    assert again.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR

    # Neither the returned original nor the removed substitute is held.
    second = _request(w, MEMBER_A1, OTHER_CANDIDATE)
    third = _request(w, MEMBER_A2, CANDIDATE)
    assert second.is_ok(), second.unwrap_err()
    assert third.is_ok(), third.unwrap_err()


# -------------------------------------------------------------------- #
# Candidates
# -------------------------------------------------------------------- #


def test_candidate_from_out_team_eligible(world, events):
    w = world()
    tid = w.tournament.id
    captain_b = w.users[CAPTAIN_B].id

    def eligible():
        return substitutes.is_eligible_candidate(
            w.tournament, captain_b, outgoing_team_id=w.team_a.id
        )

    still_in = eligible()
    _decide_match(w, winner=w.team_a)
    out_states = tournament_elimination_service.get_out_states(tid)
    out = eligible()

    assert still_in.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    assert out_states[str(w.team_b.id)] is OutReason.BRACKET_LOSS
    assert out_states[str(w.team_a.id)] is OutReason.NOT_OUT
    assert out.is_ok(), out.unwrap_err()

    outgoing = _row(w, MEMBER_A1)
    activated = _activated(w, MEMBER_A1, CAPTAIN_B)

    moved = _row(w, CAPTAIN_B)
    assert moved.team_id == w.team_a.id
    assert activated.substitute_participant_id == moved.id
    assert activated.candidate_previous_team_id == w.team_b.id
    assert _removed_row(w, MEMBER_A1).id == outgoing.id
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A2, CAPTAIN_B
    )
    assert _team_user_ids(w.team_b) == _user_ids(w, MEMBER_B)
    assert _captain(w.team_b) == w.users[MEMBER_B].id
    assert events.captains == [(captain_b, w.users[MEMBER_B].id)]


def test_candidate_active_in_other_team_refused(world):
    w = world()
    refused = substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR

    in_other_team = [
        _request(w, MEMBER_A1, CAPTAIN_B),
        _request(w, MEMBER_A1, MEMBER_B),
        _offer(w, MEMBER_A1, MEMBER_B),
    ]
    assert _errors(in_other_team) == [refused] * 3

    # The candidate takes a place in a team that is still in, after the ask.
    asked = _ok(_request(w, MEMBER_A1, OTHER_CANDIDATE))
    _join_team_b(w, OTHER_CANDIDATE)
    on_accept = _accept(w, asked, OTHER_CANDIDATE)

    assert on_accept.unwrap_err() == refused
    assert _committed_status(asked.id) is REQUESTED

    # The same, after the candidate accepted and before the review.
    late = world()
    answered = _accepted(late, MEMBER_A2, THIRD_CANDIDATE)
    _join_team_b(late, THIRD_CANDIDATE)
    on_review = _approve(late, answered)

    assert on_review.unwrap_err() == refused
    assert _committed_status(answered.id) is ACCEPTED
    assert _row(late, MEMBER_A2) is not None
    assert _row(w, MEMBER_A1) is not None

    # Team A is out: its own members stay refused, so does a substitute.
    other = world()
    _decide_match(other, winner=other.team_b)
    own_team = _request(other, MEMBER_A1, MEMBER_A2)
    a_substitute_first = _activated(other, MEMBER_A1, CANDIDATE)
    a_substitute = _request(other, MEMBER_B, CANDIDATE, requester=CAPTAIN_B)
    assert own_team.unwrap_err() == refused
    assert a_substitute.unwrap_err() == refused
    assert _row(other, CANDIDATE).id == (
        a_substitute_first.substitute_participant_id
    )


def test_unregistered_ticket_holder_eligible(world):
    w = world()
    tid = w.tournament.id

    def check(user_index):
        return substitutes.is_eligible_candidate(
            w.tournament,
            w.users[user_index].id,
            outgoing_team_id=w.team_a.id,
        )

    assert (
        tournament_repository.find_participant_by_user(
            tid, w.users[CANDIDATE].id
        )
        is None
    )
    assert _removed_row(w, CANDIDATE) is None

    free = check(CANDIDATE)
    teamless = check(TEAMLESS)
    ticketless = check(TICKETLESS)
    suspended = check(SUSPENDED)
    unknown = substitutes.is_eligible_candidate(
        w.tournament, generate_uuid7(), outgoing_team_id=w.team_a.id
    )

    assert free.is_ok(), free.unwrap_err()
    assert teamless.is_ok(), teamless.unwrap_err()
    assert ticketless.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    assert suspended.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    assert unknown.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR

    activated = _activated(w, MEMBER_A1, CANDIDATE)

    created = _row(w, CANDIDATE)
    assert created.team_id == w.team_a.id
    assert created.substitute_player is False
    assert activated.substitute_participant_id == created.id
    assert activated.candidate_previous_team_id is None


# -------------------------------------------------------------------- #
# Gates and guards
# -------------------------------------------------------------------- #


@pytest.mark.parametrize(
    'status',
    [
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ],
    ids=lambda status: status.name.lower(),
)
def test_status_gate_refuses_completed(world, events, status):
    w = world()
    tid = w.tournament.id
    for_decline = _ok(
        _request(w, MEMBER_B, THIRD_CANDIDATE, requester=CAPTAIN_B)
    )
    for_cancel = _ok(_request(w, CAPTAIN_B, TEAMLESS, requester=CAPTAIN_B))
    for_reject = _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    for_return = _activated(w, MEMBER_A1, CANDIDATE)
    roster = _team_user_ids(w.team_a)
    requested_before = len(events.requested)
    _set_status(tid, status)

    gated = [
        _request(w, CAPTAIN_A, TEAMLESS),
        _offer(w, CAPTAIN_A, TEAMLESS),
        _accept(w, for_cancel, TEAMLESS),
        _approve(w, for_reject),
        _return(w, for_return),
    ]

    assert _errors(gated) == (
        [substitutes.SUBSTITUTE_NOT_RUNNING_ERROR] * len(gated)
    )
    assert _committed_status(for_cancel.id) is REQUESTED
    assert _committed_status(for_reject.id) is ACCEPTED
    assert _committed_status(for_return.id) is ACTIVE
    assert _team_user_ids(w.team_a) == roster
    assert len(events.requested) == requested_before
    assert len(events.returned) == 0

    declined = _ok(
        substitutes.decline_substitution(
            tid,
            for_decline.id,
            candidate=w.users[THIRD_CANDIDATE],
            reason=None,
        )
    )
    cancelled = _ok(
        substitutes.cancel_substitution_request(
            tid, for_cancel.id, requester=w.users[CAPTAIN_B]
        )
    )
    rejected = _ok(
        substitutes.reject_substitution(
            tid, for_reject.id, reviewer=w.users[TICKETLESS], reason='over'
        )
    )
    assert declined.status is SubstitutionStatus.DECLINED
    assert cancelled.status is SubstitutionStatus.CANCELLED
    assert rejected.status is SubstitutionStatus.REJECTED


def test_status_gate_allows_a_paused_tournament(world):
    w = world(status=TournamentStatus.PAUSED)

    requested = _ok(_request(w, MEMBER_A1, CANDIDATE))
    accepted = _ok(_accept(w, requested, CANDIDATE))
    approved = _ok(_approve(w, accepted))
    returned = _ok(_return(w, approved))

    assert returned.status is SubstitutionStatus.RETURNED


def test_captain_outgoing_hands_over_captaincy(world, events):
    w = world()
    original = _row(w, CAPTAIN_A)

    requested = _ok(_request(w, CAPTAIN_A, CANDIDATE))
    accepted = _ok(_accept(w, requested, CANDIDATE))
    assert requested.outgoing_was_captain is True
    assert _captain(w.team_a) == w.users[CAPTAIN_A].id
    assert events.captains == []

    activated = _ok(_approve(w, accepted))

    assert activated.outgoing_was_captain is True
    assert _removed_row(w, CAPTAIN_A).id == original.id
    assert _team_user_ids(w.team_a) == _user_ids(
        w, MEMBER_A1, MEMBER_A2, CANDIDATE
    )
    # The longest-standing member leads, not the substitute.
    assert _captain(w.team_a) == w.users[MEMBER_A1].id
    assert events.captains == [(w.users[CAPTAIN_A].id, w.users[MEMBER_A1].id)]


@pytest.mark.parametrize(
    'holder', [MEMBER_A1, CANDIDATE], ids=['longest-standing', 'substitute']
)
def test_return_restores_captaincy_to_original(world, events, holder):
    w = world()
    activated = _activated(w, CAPTAIN_A, CANDIDATE)
    assert _captain(w.team_a) == w.users[MEMBER_A1].id
    if holder == CANDIDATE:
        _ok(team_service.transfer_captain(w.team_a.id, w.users[CANDIDATE].id))
    assert _captain(w.team_a) == w.users[holder].id

    returned = _ok(_return(w, activated))

    assert returned.status is SubstitutionStatus.RETURNED
    assert _captain(w.team_a) == w.users[CAPTAIN_A].id
    assert events.captains[-1] == (w.users[holder].id, w.users[CAPTAIN_A].id)
    assert _row(w, CAPTAIN_A).id == activated.outgoing_participant_id
    assert _row(w, CANDIDATE) is None
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A1, MEMBER_A2
    )


def test_return_hands_a_substitute_captaincy_to_the_longest_standing_member(
    world, events
):
    w = world()
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    assert activated.outgoing_was_captain is False
    _ok(team_service.transfer_captain(w.team_a.id, w.users[CANDIDATE].id))

    _ok(_return(w, activated))

    assert _captain(w.team_a) == w.users[CAPTAIN_A].id
    assert events.captains[-1] == (w.users[CANDIDATE].id, w.users[CAPTAIN_A].id)
    assert _row(w, MEMBER_A1) is not None
    assert _row(w, CANDIDATE) is None


def test_held_original_cannot_be_readded_or_substitute_elsewhere(world, events):
    w = world()
    tid = w.tournament.id
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    held = participant_service.SUBSTITUTED_OUT_ERROR
    refused = substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR

    as_candidate = [
        _request(w, MEMBER_B, MEMBER_A1, requester=CAPTAIN_B),
        _offer(w, MEMBER_B, MEMBER_A1),
        _request(w, CAPTAIN_B, MEMBER_A1, requester=CAPTAIN_B),
    ]
    replaced = [
        participant_service.admin_add_participant(
            tid, w.users[MEMBER_A1].id, team_id=team.id
        )
        for team in (w.team_a, w.team_b)
    ]
    _set_status(tid, TournamentStatus.REGISTRATION_OPEN)
    registered = [
        team_service.join_team_by_user(w.team_b.id, w.users[MEMBER_A1].id),
        team_service.create_team(
            tid,
            f'Team {generate_uuid7()}',
            w.users[MEMBER_A1].id,
            by_player=True,
        ),
        participant_service.admin_add_participant(tid, w.users[MEMBER_A1].id),
        waitlist.join_waitlist(tid, w.users[MEMBER_A1].id),
    ]
    entry = tournament_waitlist_repository.create_entry_flush(
        tid, w.users[MEMBER_A1].id, datetime.now(UTC)
    )
    db.session.commit()
    promoted = waitlist.promote_pending(tid, initiator_id=None)
    _set_status(tid, TournamentStatus.REGISTRATION_CLOSED)
    closed = participant_service.admin_add_participant(
        tid, w.users[MEMBER_A1].id
    )

    assert _errors(as_candidate) == [refused] * 3
    assert _errors(replaced) == [held] * 2
    assert _errors(registered) == [held] * 3 + [
        waitlist.WAITLIST_TEAM_REQUIRED_ERROR
    ]
    assert closed.unwrap_err() == held
    assert promoted.promoted == ()
    # A team tournament never looks at a single entry.
    assert promoted.skipped == ()
    assert tournament_waitlist_repository.find_open_entry_by_user(
        tid, w.users[MEMBER_A1].id
    ).id == entry.id
    assert events.skipped == []
    assert _row(w, MEMBER_A1) is None
    assert _removed_row(w, MEMBER_A1).id == activated.outgoing_participant_id
    assert _committed_status(activated.id) is ACTIVE
    assert _team_user_ids(w.team_b) == _user_ids(w, CAPTAIN_B, MEMBER_B)
    assert _team_user_ids(w.team_a) == _user_ids(
        w, CAPTAIN_A, MEMBER_A2, CANDIDATE
    )


def test_chained_substitution_refused(world):
    w = world()
    tid = w.tournament.id
    activated = _activated(w, MEMBER_A1, CANDIDATE)
    substitute = _row(w, CANDIDATE)
    assert activated.substitute_participant_id == substitute.id

    refused = [
        _request(w, CANDIDATE, OTHER_CANDIDATE),
        _request(w, CANDIDATE, OTHER_CANDIDATE, requester=CANDIDATE),
        substitutes.admin_insert_substitute(
            tid,
            outgoing_participant_id=substitute.id,
            candidate_user_id=w.users[OTHER_CANDIDATE].id,
            initiator=w.users[TICKETLESS],
            reason='by decree',
        ),
    ]

    assert _errors(refused) == (
        [substitutes.SUBSTITUTE_CHAIN_ERROR] * len(refused)
    )
    assert _committed_count(tid) == 1

    # The outgoing member became an active substitute after the request.
    late = world()
    accepted = _accepted(late, MEMBER_A1, CANDIDATE)
    other = tournament_substitute_repository.create_substitution_flush(
        tournament_id=late.tournament.id,
        team_id=late.team_b.id,
        outgoing_participant_id=_row(late, CAPTAIN_B).id,
        outgoing_user_id=late.users[CAPTAIN_B].id,
        outgoing_was_captain=False,
        candidate_user_id=late.users[OTHER_CANDIDATE].id,
        source=SubstitutionSource.REQUEST,
        requested_by=late.users[CAPTAIN_B].id,
        requested_at=datetime.now(UTC),
    )
    assert tournament_substitute_repository.transition_status_flush(
        other.id,
        expected=REQUESTED,
        new=ACTIVE,
        substitute_participant_id=_row(late, MEMBER_A1).id,
    )
    db.session.commit()

    looped = _approve(late, accepted)

    assert looped.unwrap_err() == substitutes.SUBSTITUTE_CHAIN_ERROR
    assert _committed_status(accepted.id) is ACCEPTED
    assert _row(late, MEMBER_A1) is not None
    assert _row(late, CANDIDATE) is None


def test_solo_tournament_has_no_substitution(solo, users):
    player = tournament_repository.find_participant_by_user(
        solo.id, users[CAPTAIN_A].id
    )
    unknown = generate_uuid7()
    reviewer = users[TICKETLESS]

    def writers():
        return [
            substitutes.request_substitute(
                solo.id,
                outgoing_participant_id=player.id,
                candidate_user_id=users[CANDIDATE].id,
                note=None,
                requester=users[CAPTAIN_A],
            ),
            substitutes.admin_insert_substitute(
                solo.id,
                outgoing_participant_id=player.id,
                candidate_user_id=users[CANDIDATE].id,
                initiator=reviewer,
                reason='by decree',
            ),
            substitutes.accept_substitution(
                solo.id, unknown, candidate=users[CANDIDATE]
            ),
            substitutes.decline_substitution(
                solo.id, unknown, candidate=users[CANDIDATE], reason=None
            ),
            substitutes.cancel_substitution_request(
                solo.id, unknown, requester=users[CAPTAIN_A]
            ),
            substitutes.approve_substitution(
                solo.id, unknown, reviewer=reviewer, reason=None
            ),
            substitutes.reject_substitution(
                solo.id, unknown, reviewer=reviewer, reason='no'
            ),
            substitutes.return_original(
                solo.id, unknown, initiator=reviewer, reason='no'
            ),
        ]

    while_open = writers()
    _set_status(solo.id, TournamentStatus.ONGOING)
    while_running = writers()

    expected = [substitutes.SUBSTITUTE_TEAM_ONLY_ERROR] * 8
    assert _errors(while_open) == expected
    assert _errors(while_running) == expected
    assert _committed_count(solo.id) == 0
    assert (
        tournament_repository.find_participant_by_user(
            solo.id, users[CAPTAIN_A].id
        ).id
        == player.id
    )


# -------------------------------------------------------------------- #
# Matches and deletion
# -------------------------------------------------------------------- #


def _invitations(w):
    db.session.expire_all()
    rows = db.session.scalars(
        select(DbMatchInvitation).where(
            DbMatchInvitation.match_id == w.match_id
        )
    ).all()
    return {row.recipient_id: row for row in rows}


def _pairings(w):
    db.session.expire_all()
    return db.session.scalars(
        select(DbMatchPairing).where(DbMatchPairing.match_id == w.match_id)
    ).all()


def _dispatched(enqueue):
    return {
        invitation_id
        for call in enqueue.call_args_list
        for invitation_id in call.args[1]
    }


def test_pairings_and_invitations_refreshed(world, enqueue):
    w = world()
    refreshed = readiness.refresh_pairing_and_invitations_flush(
        w.match_id, occurred_at=datetime.now(UTC)
    )
    assert refreshed.is_ok(), refreshed.unwrap_err()
    db.session.commit()
    before = _invitations(w)
    pairing = _pairings(w)
    assert set(before) == _user_ids(
        w, CAPTAIN_A, MEMBER_A1, MEMBER_A2, CAPTAIN_B, MEMBER_B
    )
    assert {row.status for row in before.values()} == {'pending'}
    assert len(pairing) == 1 and pairing[0].ended_at is None
    enqueue.reset_mock()

    activated = _activated(w, MEMBER_A1, CANDIDATE)

    after = _invitations(w)
    candidate = after[w.users[CANDIDATE].id]
    outgoing = after[w.users[MEMBER_A1].id]
    assert candidate.status == 'pending'
    assert candidate.pairing_generation == (
        before[w.users[MEMBER_A1].id].pairing_generation
    )
    assert outgoing.status == 'suppressed'
    assert outgoing.last_error == 'recipient_not_current'
    for index in (CAPTAIN_A, MEMBER_A2, CAPTAIN_B, MEMBER_B):
        assert after[w.users[index].id].status == 'pending'
        assert after[w.users[index].id].id == before[w.users[index].id].id
    assert [p.id for p in _pairings(w)] == [p.id for p in pairing]
    dispatched = _dispatched(enqueue)
    assert candidate.id in dispatched
    assert outgoing.id not in dispatched
    enqueue.reset_mock()

    _ok(_return(w, activated))

    returned = _invitations(w)
    assert returned[w.users[MEMBER_A1].id].status == 'pending'
    assert returned[w.users[MEMBER_A1].id].id == outgoing.id
    assert returned[w.users[CANDIDATE].id].status == 'suppressed'
    assert returned[w.users[CANDIDATE].id].last_error == 'recipient_not_current'
    dispatched = _dispatched(enqueue)
    assert outgoing.id in dispatched
    assert candidate.id not in dispatched


def test_delete_tournament_with_substitutions_succeeds(world):
    w = world()
    other = world()
    tid = w.tournament.id
    _activated(w, MEMBER_A1, CANDIDATE)
    _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    _ok(_request(w, MEMBER_B, THIRD_CANDIDATE, requester=CAPTAIN_B))
    declined = _ok(_request(w, CAPTAIN_B, TEAMLESS, requester=CAPTAIN_B))
    _ok(
        substitutes.decline_substitution(
            tid, declined.id, candidate=w.users[TEAMLESS], reason=None
        )
    )
    kept = _ok(_request(other, MEMBER_A1, CANDIDATE))
    assert _committed_count(tid) == 4
    _set_status(tid, TournamentStatus.CANCELLED)

    deleted = tournament_service.delete_tournament_if_allowed(tid)

    assert deleted.is_ok(), deleted.unwrap_err()
    assert tournament_repository.find_tournament(tid) is None
    assert _committed_count(tid) == 0
    assert _committed_count(other.tournament.id) == 1
    assert _committed_status(kept.id) is REQUESTED
