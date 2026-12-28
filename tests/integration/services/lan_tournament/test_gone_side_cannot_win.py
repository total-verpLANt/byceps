"""
tests.integration.services.lan_tournament.test_gone_side_cannot_win
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from itertools import count
from uuid import uuid4

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_dispute_service,
    tournament_disqualification_service,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match_ruling import DbMatchRuling
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.match_ruling import RulingKind
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_dispute_service import (
    _join,
    _set_status,
    Setup,
)


pytestmark = pytest.mark.usefixtures('admin_app')

GONE = 'This side is no longer in the tournament and cannot win the match.'

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('gonesidebrand', 'Gone Side')
    return make_party(brand, PartyID('lan-party-2024-gone-side'), 'Gone Side')


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'Gs{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user(f'GsAdmin{uuid4().hex[:8]}')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


def _create(created, party, admin, users, *, players=4, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    tournament, _ = tournament_service.create_tournament(
        party.id,
        f'Gone side {next(_names)}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    ).unwrap()
    created.append(tournament.id)
    for user in users[:players]:
        _join(tournament.id, user)
    return Setup(tournament.id, admin, users)


def _se(created, party, admin, users):
    setup = _create(created, party, admin, users)
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _de(created, party, admin, users):
    setup = _create(
        created,
        party,
        admin,
        users,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    tournament_match_service.generate_double_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _round_robin(created, party, admin, users):
    setup = _create(
        created,
        party,
        admin,
        users,
        elimination_mode=EliminationMode.ROUND_ROBIN,
    )
    tournament_match_service.generate_round_robin_bracket(setup.id).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _sides(setup, match_id):
    return [c.team_id or c.participant_id for c in setup.contestants(match_id)]


def _snapshot(setup):
    """Return everything a refused correction must leave alone."""
    tournament = setup.tournament
    matches = [
        (
            m.id,
            m.confirmed_by,
            m.confirmed_at,
            sorted(map(str, setup.scores(m.id).items())),
        )
        for m in setup.matches
    ]
    db.session.rollback()
    rulings = db.session.execute(
        select(DbMatchRuling.id, DbMatchRuling.closed_at)
        .filter_by(tournament_id=setup.id)
        .order_by(DbMatchRuling.id)
    ).all()
    return (
        tournament.tournament_status,
        tournament.winner_participant_id,
        tournament.winner_team_id,
        matches,
        rulings,
        len(tournament_log_service.get_entries_for_tournament(setup.id)),
    )


def _correct(setup, match_id, winner_id, **kwargs):
    (loser_id,) = [s for s in _sides(setup, match_id) if s != winner_id]
    db.session.rollback()
    return tournament_match_service.correct_match_result(
        match_id,
        setup.admin.id,
        reason='Wrong entry.',
        corrected_scores={winner_id: 5, loser_id: 1},
        ack_critical=True,
        **kwargs,
    )


def _result(setup, match_id):
    """Return the winner and the loser of a confirmed match."""
    scores = setup.scores(match_id)
    winner = max(scores, key=scores.__getitem__)
    (loser,) = [s for s in scores if s != winner]
    return winner, loser


def _remove(setup, participant_id):
    db.session.rollback()
    tournament_participant_service.admin_remove_participant(
        setup.id, participant_id, initiator=setup.admin
    ).unwrap()


def _disqualify(setup, **kwargs):
    db.session.rollback()
    tournament_disqualification_service.disqualify(
        setup.id, initiator=setup.admin, public_text='Cheated.', **kwargs
    ).unwrap()


def _play_to_end(setup, gone):
    """Play every open match; the gone side must not turn up in any."""
    while True:
        open_ = [m for m in setup.matches if m.confirmed_by is None]
        for match in open_:
            assert gone not in _sides(setup, match.id)
        playable = [m for m in open_ if len(_sides(setup, m.id)) == 2]
        if not playable:
            break
        setup.play(playable[0].id)
    assert [m for m in setup.matches if m.confirmed_by is None] == []
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED


def _teams(created, party, admin, users, *, teams=4, size=2):
    setup = _create(
        created,
        party,
        admin,
        users,
        players=0,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=size,
    )
    for index in range(teams):
        members = users[index * size : (index + 1) * size]
        team_id = TournamentTeamID(generate_uuid7())
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=setup.id,
                name=f'Gone team {index} {team_id}',
                tag=None,
                description=None,
                image_url=None,
                captain_user_id=members[0].id,
                join_code=None,
                created_at=tournament_repository.get_operation_time(),
            )
        )
        db.session.commit()
        for user in members:
            _join(setup.id, user, team_id=team_id)
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


@pytest.mark.parametrize('contestants', ['solo', 'team'])
def test_disqualified_finalist_cannot_be_corrected_to_win(
    party, created, admin, users, contestants
):
    if contestants == 'team':
        setup = _teams(created, party, admin, users)
        key = 'team_id'
    else:
        setup = _se(created, party, admin, users)
        key = 'participant_id'
    for match in setup.semis:
        setup.play(match.id)
    final_id = setup.final.id
    loser_id = _sides(setup, final_id)[0]
    _disqualify(setup, match_id=final_id, **{key: loser_id})
    before = _snapshot(setup)

    result = _correct(setup, final_id, loser_id)

    assert result.unwrap_err() == GONE
    assert _snapshot(setup) == before


def test_removed_semifinal_loser_cannot_be_corrected_to_win(
    party, created, admin, users
):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    setup.play(match_id)
    _, loser_id = _result(setup, match_id)
    _remove(setup, loser_id)
    before = _snapshot(setup)

    result = _correct(setup, match_id, loser_id)

    assert result.unwrap_err() == GONE
    assert _snapshot(setup) == before


def test_gone_side_cannot_be_entered_as_winner(party, created, admin, users):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    setup.play(match_id)
    winner_id, loser_id = _result(setup, match_id)
    _remove(setup, loser_id)
    db.session.rollback()
    tournament_match_service.unconfirm_match(match_id, admin.id).unwrap()
    before = _snapshot(setup)

    db.session.rollback()
    result = tournament_match_service.admin_set_and_confirm_match(
        match_id, admin.id, {winner_id: 1, loser_id: 3}
    )

    assert result.unwrap_err() == GONE
    assert _snapshot(setup) == before


@pytest.mark.parametrize('when', ['other_semi_first', 'other_semi_later'])
@pytest.mark.parametrize('mode', ['third_place', 'double_elimination'])
def test_gone_loser_is_not_placed_and_the_tournament_can_finish(
    party, created, admin, users, mode, when
):
    build = _de if mode == 'double_elimination' else _se
    setup = build(created, party, admin, users)
    first, second = setup.semis
    setup.play(first.id)
    gone_id, active_id = _result(setup, first.id)
    if when == 'other_semi_first':
        setup.play(second.id)
    _remove(setup, gone_id)

    result = _correct(setup, first.id, active_id)

    assert result.is_ok(), result.unwrap_err()
    loser_target = setup.match(first.id).loser_next_match_id
    assert gone_id not in _sides(setup, loser_target)
    assert active_id in _sides(setup, setup.match(first.id).next_match_id)
    if when == 'other_semi_later':
        setup.play(second.id)
    _play_to_end(setup, gone_id)


def test_gone_winners_champion_gets_no_bracket_reset(
    party, created, admin, users
):
    setup = _de(created, party, admin, users)
    while True:
        (grand_final,) = setup.bracket(Bracket.GRAND_FINAL)
        if len(_sides(setup, grand_final.id)) == 2:
            break
        playable = [
            m
            for m in setup.matches
            if m.confirmed_by is None and len(_sides(setup, m.id)) == 2
        ]
        setup.play(playable[0].id)
    (winners_final,) = [
        m for m in setup.bracket(Bracket.WINNERS) if m.round == 1
    ]
    champion, _ = _result(setup, winners_final.id)
    (other,) = [s for s in _sides(setup, grand_final.id) if s != champion]
    db.session.rollback()
    tournament_match_service.admin_set_and_confirm_match(
        grand_final.id, admin.id, {champion: 3, other: 1}
    ).unwrap()
    _remove(setup, champion)

    result = _correct(setup, grand_final.id, other)

    assert result.is_ok(), result.unwrap_err()
    assert len(setup.bracket(Bracket.GRAND_FINAL)) == 1
    tournament = setup.tournament
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert tournament.winner_participant_id == other


def test_match_only_ruling_is_no_ban(party, created, admin, users):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    ruled_out = _sides(setup, match_id)[0]
    db.session.rollback()
    tournament_ruling_service.decide_match(
        match_id,
        admin.id,
        kind=RulingKind.DISQUALIFICATION,
        subject_id=ruled_out,
        public_text='Late.',
    ).unwrap()

    result = _correct(setup, match_id, ruled_out)

    assert result.is_ok(), result.unwrap_err()
    assert ruled_out in _sides(setup, setup.final.id)


def test_one_disqualified_member_does_not_take_the_team_out(
    party, created, admin, users
):
    setup = _teams(created, party, admin, users)
    match_id = setup.semis[0].id
    team_id = _sides(setup, match_id)[0]
    member = [
        p
        for p in tournament_repository.get_participants_for_tournament(setup.id)
        if p.team_id == team_id
    ][1]
    _disqualify(setup, participant_id=member.id)
    (other,) = [s for s in _sides(setup, match_id) if s != team_id]
    db.session.rollback()

    result = tournament_match_service.admin_set_and_confirm_match(
        match_id, admin.id, {team_id: 3, other: 1}
    )

    assert result.is_ok(), result.unwrap_err()


def test_lifting_rewrites_nothing(party, created, admin, users):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    loser_id = _sides(setup, match_id)[0]
    _disqualify(setup, participant_id=loser_id, match_id=match_id)
    (row,) = tournament_ruling_repository.get_active_for_tournament(setup.id)
    matches = _snapshot(setup)[3]
    db.session.rollback()

    tournament_disqualification_service.lift(row.id, admin.id).unwrap()

    assert _snapshot(setup)[3] == matches
    before = _snapshot(setup)
    assert _correct(setup, match_id, loser_id).unwrap_err() == GONE
    assert _snapshot(setup) == before


def test_round_robin_result_of_a_gone_player_stays_correctable(
    party, created, admin, users
):
    setup = _round_robin(created, party, admin, users)
    match_id = setup.matches[0].id
    setup.play(match_id)
    _, loser_id = _result(setup, match_id)
    _remove(setup, loser_id)

    result = _correct(setup, match_id, loser_id)

    assert result.is_ok(), result.unwrap_err()
    assert _result(setup, match_id)[0] == loser_id


def test_disputed_result_cannot_be_corrected_to_a_gone_side(
    party, created, admin, users
):
    setup = _se(created, party, admin, users)
    match_id = setup.semis[0].id
    reporter, challenger = setup.report(match_id)
    winner_id, loser_id = _result(setup, match_id)
    db.session.rollback()
    tournament_dispute_service.send_dispute(
        match_id, challenger.id, 'Wrong.'
    ).unwrap()
    _remove(setup, loser_id)
    before = _snapshot(setup)
    db.session.rollback()

    result = tournament_dispute_service.correct_disputed_result(
        match_id,
        admin.id,
        {winner_id: 1, loser_id: 3},
        'Checked.',
        acknowledged=True,
    )

    assert result.unwrap_err() == GONE
    assert _snapshot(setup) == before
    (dispute,) = setup.disputes(match_id)
    assert dispute.closed_at is None
