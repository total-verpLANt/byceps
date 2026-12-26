"""
tests.integration.services.lan_tournament.test_substitute_engine_smoke
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run the substitute service against the real database.
"""

from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete, select, text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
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
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


# 0 captains team A with 1 and 2, 3 captains team B with 4, 5 and 6 are free
# candidates with a ticket, 7 has none.
CAPTAIN_A, MEMBER_A1, MEMBER_A2, CAPTAIN_B, MEMBER_B = range(5)
CANDIDATE, OTHER_CANDIDATE, TICKETLESS = 5, 6, 7


@pytest.fixture(scope='module')
def users(make_user, make_ticket_category, party):
    created = [
        make_user(f'SubSmoke{i}-{generate_uuid7().hex[-8:]}') for i in range(8)
    ]
    category = make_ticket_category(
        party.id, f'Substitute Smoke {generate_uuid7().hex[-8:]}'
    )
    for user in created[:TICKETLESS]:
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
def world(party, users, monkeypatch):
    """Build running team tournaments: two teams, one match between them."""
    created = []
    monkeypatch.setattr(invitations.jobqueue, 'enqueue', Mock())

    def build(*, status=TournamentStatus.ONGOING):
        result = tournament_service.create_tournament(
            party.id,
            f'Substitute smoke {generate_uuid7()}',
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

        _set_status(tournament.id, status)
        return SimpleNamespace(
            tournament=tournament,
            team_a=teams[0],
            team_b=teams[1],
            match_id=_add_match(tournament.id, teams),
        )

    yield build
    for tournament_id in created:
        _purge(tournament_id)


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


def _decide_match(world, users, *, winner):
    """Confirm the match between the teams; the other team is out."""
    match = db.session.get(DbTournamentMatch, world.match_id)
    match.confirmed_by = users[TICKETLESS].id
    for side in db.session.scalars(
        select(DbTournamentMatchToContestant).filter_by(
            tournament_match_id=match.id
        )
    ):
        side.score = 3 if side.team_id == winner.id else 1
    db.session.commit()


def _row(world, user):
    return tournament_repository.find_participant_by_user(
        world.tournament.id, user.id
    )


def _removed_row(world, user):
    return tournament_repository.find_soft_deleted_participant_by_user(
        world.tournament.id, user.id
    )


def _logged(world):
    return [
        e.event_type
        for e in tournament_log_service.get_entries_for_tournament(
            world.tournament.id
        )
    ]


def _team_user_ids(team):
    return {m.user_id for m in team_service.get_team_members(team.id)}


def _ok(result):
    assert result.is_ok(), result.unwrap_err()
    return result.unwrap()


def _request(world, users, outgoing, candidate, *, requester=CAPTAIN_A):
    return substitutes.request_substitute(
        world.tournament.id,
        outgoing_participant_id=_row(world, users[outgoing]).id,
        candidate_user_id=users[candidate].id,
        note=None,
        requester=users[requester],
    )


def _accepted(world, users, outgoing, candidate):
    substitution = _ok(_request(world, users, outgoing, candidate))
    return _ok(
        substitutes.accept_substitution(
            world.tournament.id, substitution.id, candidate=users[candidate]
        )
    )


def _activated(world, users, outgoing, candidate):
    accepted = _accepted(world, users, outgoing, candidate)
    return _ok(
        substitutes.approve_substitution(
            world.tournament.id,
            accepted.id,
            reviewer=users[TICKETLESS],
            reason=None,
        )
    )


def test_a_request_needs_the_captain_or_the_member_and_an_eligible_candidate(
    world, users, party
):
    w = world()
    wrong = [
        # (requester, candidate, error)
        (MEMBER_B, CANDIDATE, substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR),
        (MEMBER_A2, CANDIDATE, substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR),
        (CAPTAIN_A, TICKETLESS, substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR),
        (CAPTAIN_A, MEMBER_A2, substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR),
        (CAPTAIN_A, CAPTAIN_B, substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR),
    ]
    for requester, candidate, error in wrong:
        result = _request(w, users, MEMBER_A1, candidate, requester=requester)
        assert result.unwrap_err() == error

    by_member = _request(w, users, MEMBER_A1, CANDIDATE, requester=MEMBER_A1)
    second = _request(w, users, MEMBER_A1, OTHER_CANDIDATE)

    assert _ok(by_member).requested_by == users[MEMBER_A1].id
    assert second.unwrap_err() == substitutes.SUBSTITUTION_OPEN_ERROR


def test_only_a_running_team_tournament_has_substitutions(world, users, party):
    idle = world(status=TournamentStatus.REGISTRATION_OPEN)
    row = _row(idle, users[MEMBER_A1])
    solo = _ok(
        tournament_service.create_tournament(
            party.id, f'Substitute solo {generate_uuid7()}', max_players=4
        )
    )[0]
    reviewer = users[TICKETLESS]

    with_idle = [
        _request(idle, users, MEMBER_A1, CANDIDATE),
        substitutes.approve_substitution(
            idle.tournament.id, generate_uuid7(), reviewer=reviewer, reason=None
        ),
        substitutes.return_original(
            idle.tournament.id, generate_uuid7(), initiator=reviewer, reason='x'
        ),
    ]
    in_solo = [
        substitutes.request_substitute(
            solo.id,
            outgoing_participant_id=row.id,
            candidate_user_id=users[CANDIDATE].id,
            note=None,
            requester=users[CAPTAIN_A],
        ),
        substitutes.decline_substitution(
            solo.id, generate_uuid7(), candidate=users[CANDIDATE], reason=None
        ),
    ]

    assert [r.unwrap_err() for r in with_idle] == (
        [substitutes.SUBSTITUTE_NOT_RUNNING_ERROR] * len(with_idle)
    )
    assert [r.unwrap_err() for r in in_solo] == (
        [substitutes.SUBSTITUTE_TEAM_ONLY_ERROR] * len(in_solo)
    )
    tournament_service.delete_tournament(solo.id)


def test_a_request_awaits_the_candidate_then_the_review_swaps_the_members(
    world, users, events, monkeypatch
):
    w = world()
    refreshed = []
    refresh = readiness.refresh_pairing_and_invitations_flush
    monkeypatch.setattr(
        readiness,
        'refresh_pairing_and_invitations_flush',
        lambda match_id, **kw: (
            refreshed.append(match_id) or refresh(match_id, **kw)
        ),
    )
    outgoing = _row(w, users[MEMBER_A1])

    requested = _ok(_request(w, users, MEMBER_A1, CANDIDATE))
    early = substitutes.approve_substitution(
        w.tournament.id,
        requested.id,
        reviewer=users[TICKETLESS],
        reason=None,
    )

    assert requested.status is SubstitutionStatus.REQUESTED
    assert requested.source is SubstitutionSource.REQUEST
    assert requested.requested_by == users[CAPTAIN_A].id
    assert requested.outgoing_was_captain is False
    assert early.unwrap_err() == substitutes.SUBSTITUTE_AWAITING_CANDIDATE_ERROR
    assert _committed_status(requested.id) is SubstitutionStatus.REQUESTED
    assert [(e.substitution_id, s) for e, s in events.requested] == [
        (requested.id, SubstitutionStatus.REQUESTED)
    ]
    assert events.activated == []

    stranger = substitutes.accept_substitution(
        w.tournament.id, requested.id, candidate=users[OTHER_CANDIDATE]
    )
    accepted = _ok(
        substitutes.accept_substitution(
            w.tournament.id, requested.id, candidate=users[CANDIDATE]
        )
    )

    assert stranger.unwrap_err() == substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
    assert accepted.status is SubstitutionStatus.ACCEPTED
    assert _row(w, users[MEMBER_A1]).id == outgoing.id
    assert _row(w, users[CANDIDATE]) is None
    assert refreshed == []

    approved = _ok(
        substitutes.approve_substitution(
            w.tournament.id,
            accepted.id,
            reviewer=users[TICKETLESS],
            reason=' fine ',
        )
    )

    removed = _removed_row(w, users[MEMBER_A1])
    substitute = _row(w, users[CANDIDATE])
    assert approved.status is SubstitutionStatus.ACTIVE
    assert approved.review_reason == 'fine'
    assert approved.reviewed_by == users[TICKETLESS].id
    assert removed.id == outgoing.id and removed.team_id == w.team_a.id
    assert substitute.team_id == w.team_a.id
    assert approved.substitute_participant_id == substitute.id
    assert _team_user_ids(w.team_a) == {
        users[CAPTAIN_A].id,
        users[MEMBER_A2].id,
        users[CANDIDATE].id,
    }
    assert w.match_id in refreshed
    assert [(e.substitution_id, s) for e, s in events.activated] == [
        (approved.id, SubstitutionStatus.ACTIVE)
    ]
    assert events.captains == []
    logged = _logged(w)
    assert 'participant-substitute-requested' in logged
    assert 'participant-substitute-accepted' in logged
    assert 'participant-substitute-approved' in logged

    chained = _request(w, users, CANDIDATE, OTHER_CANDIDATE)
    assert chained.unwrap_err() == substitutes.SUBSTITUTE_CHAIN_ERROR


def test_decline_cancel_and_reject_close_the_row(world, users):
    w = world()
    tid = w.tournament.id

    declined = _ok(_request(w, users, MEMBER_A1, OTHER_CANDIDATE))
    stranger = substitutes.decline_substitution(
        tid, declined.id, candidate=users[CANDIDATE], reason=None
    )
    declined = _ok(
        substitutes.decline_substitution(
            tid,
            declined.id,
            candidate=users[OTHER_CANDIDATE],
            reason=' no time ',
        )
    )
    cancelled = _ok(_request(w, users, MEMBER_A1, CANDIDATE))
    not_requester = substitutes.cancel_substitution_request(
        tid, cancelled.id, requester=users[MEMBER_A2]
    )
    cancelled = _ok(
        substitutes.cancel_substitution_request(
            tid, cancelled.id, requester=users[CAPTAIN_A]
        )
    )
    accepted = _accepted(w, users, MEMBER_A1, CANDIDATE)
    no_reason = substitutes.reject_substitution(
        tid, accepted.id, reviewer=users[TICKETLESS], reason='  '
    )
    rejected = _ok(
        substitutes.reject_substitution(
            tid, accepted.id, reviewer=users[TICKETLESS], reason='not now'
        )
    )
    late = substitutes.accept_substitution(
        tid, rejected.id, candidate=users[CANDIDATE]
    )

    assert stranger.unwrap_err() == substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
    assert declined.status is SubstitutionStatus.DECLINED
    assert declined.decline_reason == 'no time'
    assert (
        not_requester.unwrap_err() == substitutes.SUBSTITUTE_NOT_ALLOWED_ERROR
    )
    assert cancelled.status is SubstitutionStatus.CANCELLED
    assert (
        no_reason.unwrap_err() == substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR
    )
    assert rejected.status is SubstitutionStatus.REJECTED
    assert rejected.review_reason == 'not now'
    assert late.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR
    assert _team_user_ids(w.team_a) == {u.id for u in users[:3]}
    assert {
        'participant-substitute-declined',
        'participant-substitute-cancelled',
        'participant-substitute-rejected',
    } <= set(_logged(w))

    _set_status(tid, TournamentStatus.COMPLETED)
    open_row = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tid,
        team_id=w.team_a.id,
        outgoing_participant_id=_row(w, users[MEMBER_A2]).id,
        outgoing_user_id=users[MEMBER_A2].id,
        outgoing_was_captain=False,
        candidate_user_id=users[CANDIDATE].id,
        source=SubstitutionSource.REQUEST,
        requested_by=users[CAPTAIN_A].id,
        requested_at=datetime.now(UTC),
    )
    db.session.commit()
    closed = _ok(
        substitutes.decline_substitution(
            tid, open_row.id, candidate=users[CANDIDATE], reason=None
        )
    )
    assert closed.status is SubstitutionStatus.DECLINED


def test_an_admin_insert_is_an_offer_that_the_acceptance_activates(
    world, users, events
):
    w = world()
    tid = w.tournament.id
    outgoing = _row(w, users[MEMBER_A1])

    blank = substitutes.admin_insert_substitute(
        tid,
        outgoing_participant_id=outgoing.id,
        candidate_user_id=users[CANDIDATE].id,
        initiator=users[TICKETLESS],
        reason=' ',
    )
    offer = _ok(
        substitutes.admin_insert_substitute(
            tid,
            outgoing_participant_id=outgoing.id,
            candidate_user_id=users[CANDIDATE].id,
            initiator=users[TICKETLESS],
            reason='  by decree ',
        )
    )

    assert blank.unwrap_err() == substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR
    assert offer.status is SubstitutionStatus.REQUESTED
    assert offer.source is SubstitutionSource.ADMIN_DIRECT
    assert offer.note == 'by decree'
    assert _row(w, users[MEMBER_A1]).id == outgoing.id
    assert len(events.requested) == 1 and events.activated == []

    activated = _ok(
        substitutes.accept_substitution(
            tid, offer.id, candidate=users[CANDIDATE]
        )
    )

    assert activated.status is SubstitutionStatus.ACTIVE
    assert activated.candidate_responded_at is not None
    assert _removed_row(w, users[MEMBER_A1]).id == outgoing.id
    assert _row(w, users[CANDIDATE]).team_id == w.team_a.id
    assert [s for _, s in events.activated] == [SubstitutionStatus.ACTIVE]
    assert 'participant-substitute-inserted' in _logged(w)


def test_return_original_restores_the_member_and_the_captaincy(
    world, users, events
):
    w = world()
    tid = w.tournament.id
    original = _row(w, users[CAPTAIN_A])
    substitution = _ok(
        _request(w, users, CAPTAIN_A, CANDIDATE, requester=CAPTAIN_A)
    )
    assert substitution.outgoing_was_captain is True
    _ok(
        substitutes.accept_substitution(
            tid, substitution.id, candidate=users[CANDIDATE]
        )
    )
    activated = _ok(
        substitutes.approve_substitution(
            tid, substitution.id, reviewer=users[TICKETLESS], reason=None
        )
    )

    assert team_service.get_team(w.team_a.id).captain_user_id == (
        users[MEMBER_A1].id
    )
    assert events.captains == [(users[CAPTAIN_A].id, users[MEMBER_A1].id)]

    reviewer = users[TICKETLESS]
    on_active = [
        substitutes.approve_substitution(
            tid, activated.id, reviewer=reviewer, reason=None
        ),
        substitutes.reject_substitution(
            tid, activated.id, reviewer=reviewer, reason='no'
        ),
        substitutes.cancel_substitution_request(
            tid, activated.id, requester=users[CAPTAIN_A]
        ),
        substitutes.decline_substitution(
            tid, activated.id, candidate=users[CANDIDATE], reason=None
        ),
    ]
    no_reason = substitutes.return_original(
        tid, activated.id, initiator=users[TICKETLESS], reason=' '
    )
    returned = _ok(
        substitutes.return_original(
            tid, activated.id, initiator=users[TICKETLESS], reason='back'
        )
    )

    assert [r.unwrap_err() for r in on_active] == (
        [substitutes.SUBSTITUTION_STATUS_ERROR] * len(on_active)
    )
    assert (
        no_reason.unwrap_err() == substitutes.SUBSTITUTE_REASON_REQUIRED_ERROR
    )
    assert returned.status is SubstitutionStatus.RETURNED
    assert returned.return_reason == 'back'
    assert 'participant-substitute-returned' in _logged(w)
    assert _row(w, users[CAPTAIN_A]).id == original.id
    assert _row(w, users[CANDIDATE]) is None
    assert (
        _removed_row(w, users[CANDIDATE]).id
        == activated.substitute_participant_id
    )
    assert _team_user_ids(w.team_a) == {u.id for u in users[:3]}
    assert team_service.get_team(w.team_a.id).captain_user_id == (
        users[CAPTAIN_A].id
    )
    assert events.captains[-1] == (users[MEMBER_A1].id, users[CAPTAIN_A].id)
    assert [(e.substitution_id, s) for e, s in events.returned] == [
        (returned.id, SubstitutionStatus.RETURNED)
    ]
    again = substitutes.return_original(
        tid, activated.id, initiator=users[TICKETLESS], reason='back'
    )
    assert again.unwrap_err() == substitutes.SUBSTITUTION_STATUS_ERROR


def test_a_row_of_another_tournament_is_not_found_and_delete_removes_rows(
    world, users
):
    mine, other = world(), world()
    requested = _ok(_request(mine, users, MEMBER_A1, CANDIDATE))
    active = _activated(mine, users, MEMBER_A2, OTHER_CANDIDATE)
    tid = other.tournament.id
    reviewer = users[TICKETLESS]

    results = [
        substitutes.accept_substitution(
            tid, requested.id, candidate=users[CANDIDATE]
        ),
        substitutes.decline_substitution(
            tid, requested.id, candidate=users[CANDIDATE], reason=None
        ),
        substitutes.cancel_substitution_request(
            tid, requested.id, requester=users[CAPTAIN_A]
        ),
        substitutes.approve_substitution(
            tid, requested.id, reviewer=reviewer, reason=None
        ),
        substitutes.reject_substitution(
            tid, requested.id, reviewer=reviewer, reason='no'
        ),
        substitutes.return_original(
            tid, active.id, initiator=reviewer, reason='no'
        ),
    ]

    assert [r.unwrap_err() for r in results] == (
        [substitutes.SUBSTITUTION_NOT_FOUND_ERROR] * len(results)
    )
    assert _committed_status(requested.id) is SubstitutionStatus.REQUESTED
    assert _committed_status(active.id) is SubstitutionStatus.ACTIVE
    assert _row(other, users[MEMBER_A2]) is not None

    tournament_service.delete_tournament(mine.tournament.id)

    with db.engine.connect() as connection:
        remaining = connection.execute(
            text(
                'SELECT count(*) FROM lan_tournament_substitutions'
                ' WHERE tournament_id = :id'
            ),
            {'id': mine.tournament.id},
        ).scalar_one()
    assert tournament_repository.find_tournament(mine.tournament.id) is None
    assert remaining == 0


def test_the_held_original_cannot_rejoin_and_the_engine_skips_it(
    world, users, events
):
    w = world()
    tid = w.tournament.id
    _activated(w, users, MEMBER_A1, CANDIDATE)
    as_candidate = _request(w, users, MEMBER_A2, MEMBER_A1)
    _set_status(tid, TournamentStatus.REGISTRATION_OPEN)

    joined = team_service.join_team_by_user(w.team_b.id, users[MEMBER_A1].id)
    created = team_service.create_team(
        tid, f'Team {generate_uuid7()}', users[MEMBER_A1].id, by_player=True
    )
    waiting = waitlist.join_waitlist(tid, users[MEMBER_A1].id)
    entry = tournament_waitlist_repository.create_entry_flush(
        tid, users[MEMBER_A1].id, datetime.now(UTC)
    )
    db.session.commit()
    outcome = waitlist.promote_pending(tid, initiator_id=None)

    held = participant_service.SUBSTITUTED_OUT_ERROR
    assert (
        as_candidate.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )
    assert joined.unwrap_err() == held
    assert created.unwrap_err() == held
    assert waiting.unwrap_err() == waitlist.WAITLIST_TEAM_REQUIRED_ERROR
    assert outcome.promoted == ()
    # A team tournament never looks at a single entry.
    assert outcome.skipped == ()
    assert events.skipped == []
    assert _row(w, users[MEMBER_A1]) is None
    assert (
        tournament_waitlist_repository.find_open_entry_by_user(
            tid, users[MEMBER_A1].id
        )
        is not None
    )


def test_an_activation_revalidates_and_a_failing_writer_rolls_back(
    world, users, monkeypatch
):
    w = world()
    tid = w.tournament.id
    stale = _accepted(w, users, MEMBER_A1, CANDIDATE)
    ineligible = _accepted(w, users, MEMBER_A2, OTHER_CANDIDATE)
    rollbacks = []
    rollback = tournament_repository.rollback_session
    monkeypatch.setattr(
        tournament_repository,
        'rollback_session',
        lambda: rollbacks.append(True) or rollback(),
    )

    # The candidate joined a team that is still in, after accepting.
    _ok(
        participant_service.admin_add_participant(
            tid, users[OTHER_CANDIDATE].id, team_id=w.team_b.id
        )
    )
    refused = substitutes.approve_substitution(
        tid, ineligible.id, reviewer=users[TICKETLESS], reason=None
    )
    first_rollbacks = len(rollbacks)
    # The outgoing member became an active substitute, after the request.
    chained = _ok(_request(w, users, MEMBER_B, CANDIDATE, requester=CAPTAIN_B))
    _ok(
        substitutes.accept_substitution(
            tid, chained.id, candidate=users[CANDIDATE]
        )
    )
    other = tournament_substitute_repository.create_substitution_flush(
        tournament_id=tid,
        team_id=w.team_b.id,
        outgoing_participant_id=_row(w, users[CAPTAIN_B]).id,
        outgoing_user_id=users[CAPTAIN_B].id,
        outgoing_was_captain=False,
        candidate_user_id=users[OTHER_CANDIDATE].id,
        source=SubstitutionSource.REQUEST,
        requested_by=users[CAPTAIN_B].id,
        requested_at=datetime.now(UTC),
    )
    assert tournament_substitute_repository.transition_status_flush(
        other.id,
        expected=SubstitutionStatus.REQUESTED,
        new=SubstitutionStatus.ACTIVE,
        substitute_participant_id=_row(w, users[MEMBER_B]).id,
    )
    db.session.commit()
    looped = substitutes.approve_substitution(
        tid, chained.id, reviewer=users[TICKETLESS], reason=None
    )
    # The outgoing member became captain, after the request.
    _ok(team_service.transfer_captain(w.team_a.id, users[MEMBER_A1].id))
    outdated = substitutes.approve_substitution(
        tid, stale.id, reviewer=users[TICKETLESS], reason=None
    )

    assert refused.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    assert first_rollbacks and len(rollbacks) > first_rollbacks
    assert outdated.unwrap_err() == substitutes.SUBSTITUTE_STALE_ERROR
    assert looped.unwrap_err() == substitutes.SUBSTITUTE_CHAIN_ERROR
    assert _committed_status(chained.id) is SubstitutionStatus.ACCEPTED
    assert _committed_status(ineligible.id) is SubstitutionStatus.ACCEPTED
    assert _committed_status(stale.id) is SubstitutionStatus.ACCEPTED
    assert _row(w, users[MEMBER_A1]) is not None
    assert _row(w, users[MEMBER_A2]) is not None
    assert _row(w, users[OTHER_CANDIDATE]).team_id == w.team_b.id


def test_a_candidate_may_come_from_an_eliminated_team(world, users, events):
    w = world()
    _decide_match(w, users, winner=w.team_a)
    own = world()
    _decide_match(own, users, winner=own.team_b)

    from_team_b = _activated(w, users, MEMBER_A1, CAPTAIN_B)
    from_own_team = _request(own, users, MEMBER_A1, MEMBER_A2)
    _activated(own, users, MEMBER_A1, CANDIDATE)
    a_substitute = _request(
        own, users, MEMBER_B, CANDIDATE, requester=CAPTAIN_B
    )

    assert from_team_b.substitute_participant_id == _row(w, users[CAPTAIN_B]).id
    assert _row(w, users[CAPTAIN_B]).team_id == w.team_a.id
    assert _team_user_ids(w.team_b) == {users[MEMBER_B].id}
    assert team_service.get_team(w.team_b.id).captain_user_id == (
        users[MEMBER_B].id
    )
    assert events.captains == [(users[CAPTAIN_B].id, users[MEMBER_B].id)]
    assert (
        from_own_team.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )
    assert (
        a_substitute.unwrap_err() == substitutes.SUBSTITUTE_NOT_ELIGIBLE_ERROR
    )
