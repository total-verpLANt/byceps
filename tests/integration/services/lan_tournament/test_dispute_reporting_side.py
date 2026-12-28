"""
tests.integration.services.lan_tournament.test_dispute_reporting_side
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from uuid import uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_dispute_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.party.models import PartyID

from tests.integration.services.lan_tournament.test_gone_side_cannot_win import (
    _round_robin,
    _se,
    _sides,
    _teams,
)


pytestmark = pytest.mark.usefixtures('admin_app')

dispute = tournament_dispute_service


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('reportingsidebrand', 'Reporting Side')
    return make_party(
        brand, PartyID('lan-party-2024-reporting-side'), 'Reporting Side'
    )


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'Rs{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'RsAdmin{uuid4().hex[:8]}')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


def _setup(created, party, admin, users):
    """Two teams of two, one match; return it with the sides and players."""
    setup = _teams(created, party, admin, users, teams=2)
    (match,) = setup.matches
    a, b = _sides(setup, match.id)
    rows = tournament_repository.get_participants_for_tournament(setup.id)

    def members(team_id):
        team = tournament_repository.get_team(team_id)
        ids = [p.user_id for p in rows if p.team_id == team_id]
        ids.sort(key=lambda i: i != team.captain_user_id)
        return [next(u for u in users if u.id == i) for i in ids]

    return setup, match, (a, b), (members(a), members(b))


def _report(match_id, user, winner, loser):
    db.session.rollback()
    tournament_match_service.set_match_scores(
        match_id, user.id, {winner: 3, loser: 1}
    ).unwrap()


def _gate(setup, match_id, user):
    match = setup.match(match_id)
    return dispute.dispute_gate(match, user.id)


def _side(setup, match_id):
    return setup.match(match_id).reported_by_side_id


def _remove_by_captain(setup, team_id, user):
    db.session.rollback()
    tournament_team_service.remove_team_member(team_id, user.id).unwrap()


def _remove_by_admin(setup, team_id, user):
    participant = tournament_repository.find_participant_by_user(
        setup.id, user.id
    )
    db.session.rollback()
    tournament_participant_service.admin_remove_participant(
        setup.id, participant.id, initiator=setup.admin
    ).unwrap()


@pytest.mark.parametrize('remove', [_remove_by_captain, _remove_by_admin])
def test_the_other_side_may_still_dispute_after_the_reporter_is_gone(
    party, created, admin, users, remove
):
    setup, match, (a, b), (team_a, team_b) = _setup(
        created, party, admin, users
    )
    captain_a, reporter = team_a
    _report(match.id, reporter, b, a)
    assert _side(setup, match.id) == a

    remove(setup, a, reporter)

    assert (
        _gate(setup, match.id, captain_a).unwrap_err()
        == dispute.NOT_OTHER_SIDE_ERROR
    )
    side = _gate(setup, match.id, team_b[1]).unwrap()
    assert side.team_id == b
    db.session.rollback()
    dispute.send_dispute(match.id, team_b[1].id, 'Wrong.').unwrap()
    assert (
        dispute.send_dispute(match.id, team_b[0].id, 'Wrong.').unwrap_err()
        == dispute.ALREADY_DISPUTED_ERROR
    )


def test_report_of_a_playing_orga_counts_for_their_side(
    party, created, admin, users
):
    setup, match, (a, b), (team_a, team_b) = _setup(
        created, party, admin, users
    )
    db.session.rollback()
    tournament_match_service.admin_set_and_confirm_match(
        match.id, team_a[0].id, {a: 1, b: 3}
    ).unwrap()

    assert _side(setup, match.id) == a
    assert _gate(setup, match.id, team_b[0]).is_ok()


def test_result_of_a_non_playing_orga_cannot_be_disputed(
    party, created, admin, users
):
    setup, match, (a, b), (team_a, team_b) = _setup(
        created, party, admin, users
    )
    db.session.rollback()
    tournament_match_service.admin_set_and_confirm_match(
        match.id, admin.id, {a: 1, b: 3}
    ).unwrap()

    assert _side(setup, match.id) is None
    for user in (team_a[0], team_b[0]):
        assert (
            _gate(setup, match.id, user).unwrap_err()
            == dispute.NOT_DISPUTABLE_ERROR
        )


def test_replaced_result_and_retraction_refresh_the_side(
    party, created, admin, users
):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    reporter, _ = setup.report(match_id)
    winner, loser = sorted(
        setup.scores(match_id), key=setup.scores(match_id).get, reverse=True
    )
    assert _side(setup, match_id) == loser

    # The winner stays: the result is replaced in place.
    db.session.rollback()
    tournament_match_service.correct_match_result(
        match_id,
        admin.id,
        reason='Typo.',
        corrected_scores={winner: 4, loser: 1},
    ).unwrap()
    assert _side(setup, match_id) is None

    db.session.rollback()
    tournament_match_service.correct_match_result(
        match_id,
        setup.user_of(winner).id,
        reason='Typo.',
        corrected_scores={winner: 5, loser: 1},
    ).unwrap()
    assert _side(setup, match_id) == winner

    db.session.rollback()
    tournament_match_service.unconfirm_match(match_id, admin.id).unwrap()
    assert _side(setup, match_id) is None


def test_row_from_before_the_column_uses_the_membership(
    party, created, admin, users
):
    setup, match, (a, b), (team_a, team_b) = _setup(
        created, party, admin, users
    )
    _report(match.id, team_a[1], b, a)
    db.session.execute(
        update(DbTournamentMatch)
        .where(DbTournamentMatch.id == match.id)
        .values(reported_by_side_id=None)
    )
    db.session.commit()

    assert _gate(setup, match.id, team_b[0]).is_ok()
    assert (
        _gate(setup, match.id, team_a[0]).unwrap_err()
        == dispute.NOT_OTHER_SIDE_ERROR
    )


def test_reported_draw_stores_the_side(party, created, admin, users):
    setup = _round_robin(created, party, admin, users)
    match_id = setup.matches[0].id
    first, second = _sides(setup, match_id)
    reporter = setup.user_of(first)

    db.session.rollback()
    tournament_match_service.set_match_scores(
        match_id, reporter.id, {first: 1, second: 1}
    ).unwrap()

    assert _side(setup, match_id) == first
