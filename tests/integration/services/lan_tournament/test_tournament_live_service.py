"""
tests.integration.services.lan_tournament.test_tournament_live_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, UTC
from itertools import count
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_disqualification_service,
    tournament_dispute_service,
    tournament_live_service,
    tournament_match_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match_ruling import (
    DbMatchRuling,
    DbTournamentDisqualification,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

live = tournament_live_service
matches_service = tournament_match_service
dispute = tournament_dispute_service

PARTY_ID = PartyID('lan-party-2024-live-state')
OTHER_PARTY_ID = PartyID('lan-party-2024-live-other')

ALL = {'match', 'tournament', 'own'}
MATCH_ONLY = {'match'}

_names = count()


@pytest.fixture(scope='module')
def brand_(make_brand):
    return make_brand('livestatebrand', 'Live State')


@pytest.fixture(scope='module')
def party(make_party, brand_):
    return make_party(brand_, PARTY_ID, 'LAN Party 2024 Live State')


@pytest.fixture(scope='module')
def other_party(make_party, brand_):
    return make_party(brand_, OTHER_PARTY_ID, 'LAN Party 2024 Live Other')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'LivePlayer{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('LiveStateAdmin')


@pytest.fixture(scope='module')
def outsider(make_user):
    return make_user('LiveStateOutsider')


@pytest.fixture
def created(party, other_party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


# -------------------------------------------------------------------- #
# set-up


def _create(created, *, party_id=PARTY_ID, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    settings.setdefault(
        'tournament_status', TournamentStatus.REGISTRATION_CLOSED
    )
    tournament, _ = tournament_service.create_tournament(
        party_id, f'Live state {next(_names)}', **settings
    ).unwrap()
    created.append(tournament.id)
    return tournament.id


def _join(tournament_id, user, *, team_id=None):
    participant_id = TournamentParticipantID(generate_uuid7())
    tournament_repository.create_participant(
        TournamentParticipant(
            id=participant_id,
            user_id=user.id,
            tournament_id=tournament_id,
            substitute_player=False,
            team_id=team_id,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()
    return participant_id


def _set_status(tournament_id, status, admin):
    tournament_service.change_status(tournament_id, status, admin.id).unwrap()


def _matches(tournament_id):
    db.session.rollback()
    return tournament_repository.get_matches_for_tournament_ordered_fresh(
        tournament_id
    )


def _sides(match_id):
    db.session.rollback()
    contestants = sorted(
        tournament_repository.get_contestants_for_match(match_id),
        key=lambda c: (c.created_at, str(c.id)),
    )
    return [c.team_id or c.participant_id for c in contestants]


def _setup(tournament_id, admin, users):
    """Describe the first match of a started tournament."""
    db.session.rollback()
    participants = tournament_repository.get_participants_for_tournament(
        tournament_id
    )
    by_id = {u.id: u for u in users}

    def user_of(side_id):
        return next(
            by_id[p.user_id]
            for p in participants
            if side_id in (p.id, p.team_id)
        )

    playable = [m for m in _matches(tournament_id) if len(_sides(m.id)) == 2]
    match_id = playable[0].id
    first, second = _sides(match_id)
    return SimpleNamespace(
        id=tournament_id,
        admin=admin,
        match_id=match_id,
        other_match_id=playable[1].id if len(playable) > 1 else None,
        sides=(first, second),
        user_of=user_of,
        player=user_of(first),
        opponent=user_of(second),
    )


def _se(created, admin, users, *, players=4):
    tournament_id = _create(created)
    for user in users[:players]:
        _join(tournament_id, user)
    matches_service.generate_single_elimination_bracket(
        tournament_id, initiator_id=admin.id
    ).unwrap()
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    return _setup(tournament_id, admin, users)


def _states(setup, user=None):
    db.session.rollback()
    tournament = tournament_repository.get_tournament(setup.id, fresh=True)
    return {
        'match': live.get_match_state(tournament, setup.match_id),
        'tournament': live.get_tournament_state(tournament),
        'own': live.get_own_state(PARTY_ID, (user or setup.player).id),
    }


def _changed(before, after):
    return {scope for scope in before if before[scope] != after[scope]}


# -------------------------------------------------------------------- #
# changes


def _nothing(setup):
    pass


def _readiness(setup, action, user, side):
    match = tournament_repository.find_match_fresh(setup.match_id)
    action(
        setup.match_id,
        side,
        user.id,
        expected_pairing_generation=match.pairing_generation,
        expected_readiness_revision=match.readiness_revision,
    ).unwrap()
    db.session.commit()


def _claim(setup):
    _readiness(setup, matches_service.claim_ready, setup.player, MatchSide.A)


def _revoke(setup):
    _readiness(setup, matches_service.revoke_ready, setup.player, MatchSide.A)


def _report(setup, match_id=None):
    """Let the second side report its loss."""
    match_id = match_id or setup.match_id
    winner, loser = _sides(match_id)
    matches_service.set_match_scores(
        match_id, setup.user_of(loser).id, {winner: 3, loser: 1}
    ).unwrap()


def _confirm(setup, match_id=None):
    match_id = match_id or setup.match_id
    first, second = _sides(match_id)
    matches_service.admin_set_and_confirm_match(
        match_id, setup.admin.id, {first: 3, second: 1}
    ).unwrap()


def _retract(setup):
    matches_service.unconfirm_match(setup.match_id, setup.admin.id).unwrap()


def _dispute(setup):
    dispute.send_dispute(
        setup.match_id, setup.player.id, 'The score is wrong.'
    ).unwrap()


def _reported_and_disputed(setup):
    _report(setup)
    _dispute(setup)


def _withdraw(setup):
    dispute.withdraw_dispute(setup.match_id, setup.player.id).unwrap()


def _uphold(setup):
    dispute.uphold_result(
        setup.match_id, setup.admin.id, 'Checked with both players.'
    ).unwrap()


def _pause(setup):
    _set_status(setup.id, TournamentStatus.PAUSED, setup.admin)


def _comment(setup):
    matches_service.add_comment(
        setup.match_id, setup.opponent.id, 'On my way.'
    ).unwrap()


def _comment_id(setup):
    (comment,) = matches_service.get_comments_from_match(setup.match_id)
    return comment.id


def _edit_comment(setup):
    matches_service.update_comment(_comment_id(setup), 'Delayed.').unwrap()


def _delete_comment(setup):
    matches_service.delete_comment(_comment_id(setup), setup.match_id).unwrap()


# fmt: off
@pytest.mark.parametrize(
    ('prepare', 'change', 'expected'),
    [
        (_nothing, _claim, ALL),
        (_claim, _revoke, ALL),
        (_nothing, _report, ALL),
        (_nothing, _confirm, ALL),
        (_confirm, _retract, ALL),
        (_report, _dispute, ALL),
        (_reported_and_disputed, _withdraw, ALL),
        (_reported_and_disputed, _uphold, ALL),
        (_nothing, _pause, ALL),
        (_nothing, _comment, MATCH_ONLY),
        (_comment, _edit_comment, MATCH_ONLY),
        (_comment, _delete_comment, MATCH_ONLY),
    ],
    ids=[
        'readiness', 'readiness-revoked', 'reported-score', 'confirmation',
        'retraction', 'dispute', 'dispute-withdrawn', 'result-upheld',
        'status', 'comment-added', 'comment-edited', 'comment-deleted',
    ],
)
# fmt: on
def test_visible_change_gives_a_new_state(
    created, admin, users, prepare, change, expected
):
    setup = _se(created, admin, users)
    prepare(setup)
    before = _states(setup)

    change(setup)

    assert _changed(before, _states(setup)) == expected


def test_state_is_stable_without_a_change(created, admin, users):
    setup = _se(created, admin, users)
    _report(setup)
    _dispute(setup)
    _comment(setup)

    first = _states(setup)

    assert _states(setup) == first
    assert len(set(first.values())) == 3
    for value in first.values():
        assert len(value) == 32
        int(value, 16)


def test_open_dispute_on_an_earlier_match_changes_the_locked_match(
    created, admin, users
):
    setup = _se(created, admin, users)
    _report(setup)
    _confirm(setup, setup.other_match_id)
    (final,) = [
        m
        for m in _matches(setup.id)
        if m.round == 1 and m.bracket != Bracket.THIRD_PLACE
    ]
    final_setup = SimpleNamespace(**vars(setup) | {'match_id': final.id})
    before = _states(final_setup)

    _dispute(setup)

    assert final.id in dispute.get_locks_for_tournament(setup.id)
    assert _states(final_setup)['match'] != before['match']


def test_change_in_another_match_keeps_the_match_and_own_state(
    created, admin, users
):
    setup = _se(created, admin, users)
    before = _states(setup)

    _confirm(setup, setup.other_match_id)

    assert _changed(before, _states(setup)) == {'tournament'}


def test_hidden_columns_do_not_change_the_state(created, admin, users):
    setup = _se(created, admin, users)
    _report(setup)
    _dispute(setup)
    before = _states(setup)

    result = db.session.execute(
        update(DbMatchRuling)
        .where(DbMatchRuling.match_id == setup.match_id)
        .values(
            internal_note='Only for orgas.',
            public_text='Another reason.',
            created_by=admin.id,
        )
    )
    db.session.commit()

    assert result.rowcount == 1
    assert _states(setup) == before


def test_submitted_highscore_changes_the_tournament_state(
    created, admin, users
):
    tournament_id = _create(
        created,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    participant_id = _join(tournament_id, users[0])
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    tournament = tournament_repository.get_tournament(tournament_id)
    before = live.get_tournament_state(tournament)

    tournament_score_service.submit_score(
        tournament_id, 42, participant_id=participant_id
    ).unwrap()

    assert live.get_tournament_state(tournament) != before


def test_qualification_decision_changes_the_tournament_state(
    created, admin, users
):
    tournament_id = _create(
        created,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    for user in users:
        _join(tournament_id, user)
    matches_service.generate_round_robin_bracket(tournament_id).unwrap()
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    for match in _matches(tournament_id):
        first, second = _sides(match.id)
        # Every match is a draw, so the groups end in a tie.
        matches_service.admin_set_and_confirm_match(
            match.id, admin.id, {first: 1, second: 1}
        ).unwrap()
    db.session.rollback()
    block = (
        tournament_qualification_service.get_qualification(tournament_id)
        .unwrap()
        .blockers[0]
    )
    tournament = tournament_repository.get_tournament(tournament_id)
    before = live.get_tournament_state(tournament)

    tournament_qualification_service.save_decision(
        tournament_id,
        block.scope,
        list(block.contestant_ids),
        reason='Coin toss.',
        initiator_id=admin.id,
    ).unwrap()

    assert live.get_tournament_state(tournament) != before


def test_own_state_covers_team_members(created, admin, users, outsider):
    tournament_id = _create(
        created,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    for number in range(4):
        members = users[2 * number : 2 * number + 2]
        team_id = TournamentTeamID(generate_uuid7())
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=tournament_id,
                name=f'Team {number}',
                tag=None,
                description=None,
                image_url=None,
                captain_user_id=members[0].id,
                join_code=None,
                created_at=datetime.now(UTC),
            )
        )
        db.session.commit()
        for user in members:
            _join(tournament_id, user, team_id=team_id)
    matches_service.generate_single_elimination_bracket(
        tournament_id, initiator_id=admin.id
    ).unwrap()
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    setup = _setup(tournament_id, admin, users)

    def own_states():
        db.session.rollback()
        return {u.id: live.get_own_state(PARTY_ID, u.id) for u in users}

    before = own_states()
    first, second = setup.sides
    playing = {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
        if p.team_id in setup.sides
    }

    matches_service.admin_set_and_confirm_match(
        setup.match_id, admin.id, {first: 3, second: 1}
    ).unwrap()

    after = own_states()
    nothing = live.get_own_state(PARTY_ID, outsider.id)
    assert len(playing) == 4
    assert {u for u in after if after[u] != before[u]} == playing
    assert nothing not in after.values()


def test_own_state_ignores_other_parties_and_drafts(
    created, admin, users, outsider
):
    nothing = live.get_own_state(PARTY_ID, outsider.id)

    elsewhere = _create(created, party_id=OTHER_PARTY_ID)
    _join(elsewhere, outsider)
    draft = _create(created, tournament_status=TournamentStatus.DRAFT)
    _join(draft, outsider)

    assert live.get_own_state(PARTY_ID, outsider.id) == nothing

    _join(_create(created), outsider)

    assert live.get_own_state(PARTY_ID, outsider.id) != nothing


def test_own_state_can_be_limited_to_one_tournament(created, admin, users):
    setup = _se(created, admin, users)
    other = _se(created, admin, users)
    db.session.rollback()
    user = setup.player

    def own(tournament_id=None):
        db.session.rollback()
        return live.get_own_state(PARTY_ID, user.id, tournament_id)

    everything, limited = own(), own(setup.id)

    _set_status(other.id, TournamentStatus.PAUSED, admin)

    assert own() != everything
    assert own(setup.id) == limited


def test_own_state_has_the_status_without_a_participation(
    created, admin, users, outsider
):
    setup = _se(created, admin, users)

    def own():
        db.session.rollback()
        return (
            live.get_own_state(PARTY_ID, outsider.id),
            live.get_own_state(PARTY_ID, outsider.id, setup.id),
        )

    for status in (TournamentStatus.PAUSED, TournamentStatus.ONGOING):
        before = own()

        _set_status(setup.id, status, admin)

        after = own()
        assert after[0] != before[0], status
        assert after[1] != before[1], status


def _generate(tournament_id, admin):
    board = tournament_seeding_service.get_board(tournament_id).unwrap()
    tournament_seeding_service.generate_from_seeding(
        tournament_id,
        expected_version=board.version,
        initiator_id=admin.id,
    ).unwrap()


def _confirm_lobby(match_id, admin):
    matches_service.set_and_confirm_ffa_match(
        match_id,
        {str(side): place for place, side in enumerate(_sides(match_id), 1)},
        admin.id,
    ).unwrap()


def _ffa_first_phase(created, admin, users):
    tournament_id = _create(
        created,
        game_format=GameFormat.FREE_FOR_ALL,
        group_size_min=2,
        group_size_max=4,
        advancement_count=2,
        point_table=[10, 6, 3, 1],
    )
    for user in users:
        _join(tournament_id, user)
    _generate(tournament_id, admin)
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    return tournament_id


def _ffa_playoffs(created, admin, users):
    tournament_id = _create(
        created,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        playoff_game_format=GameFormat.FREE_FOR_ALL,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_qualifier_count=8,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
        group_size_min=2,
        group_size_max=4,
        advancement_count=1,
        point_table=[10, 6, 3, 1],
    )
    participant_ids = [_join(tournament_id, user) for user in users]
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    for score, participant_id in enumerate(participant_ids, 1):
        tournament_score_service.submit_score(
            tournament_id, score, participant_id=participant_id
        ).unwrap()
    tournament_score_service.close_leaderboard(
        tournament_id, initiator_id=admin.id
    ).unwrap()
    db.session.rollback()
    board = tournament_seeding_service.ensure_playoff_draft(
        tournament_id
    ).unwrap()
    tournament_qualification_service.release_playoffs(
        tournament_id,
        expected_version=board.version,
        initiator_id=admin.id,
    ).unwrap()
    return tournament_id


@pytest.mark.parametrize('start', [_ffa_first_phase, _ffa_playoffs])
def test_another_ffa_lobby_changes_the_own_state(created, admin, users, start):
    tournament_id = start(created, admin, users)
    first, second = [m.id for m in _matches(tournament_id)][:2]
    user_id = next(
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament_id
        )
        if p.id in _sides(first)
    )

    def own():
        db.session.rollback()
        return live.get_own_state(PARTY_ID, user_id)

    before = own()

    _confirm_lobby(second, admin)

    assert own() != before


def _highscore(created, admin, users):
    tournament_id = _create(
        created,
        game_format=GameFormat.HIGHSCORE,
        elimination_mode=EliminationMode.NONE,
        score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
    )
    participant_ids = [_join(tournament_id, user) for user in users[:2]]
    _set_status(tournament_id, TournamentStatus.ONGOING, admin)
    return tournament_id, participant_ids


def test_another_score_changes_the_own_state(created, admin, users):
    tournament_id, (own_id, other_id) = _highscore(created, admin, users)
    tournament_score_service.submit_score(
        tournament_id, 1, participant_id=own_id
    ).unwrap()

    def own():
        db.session.rollback()
        return live.get_own_state(PARTY_ID, users[0].id)

    before = own()

    submission = tournament_score_service.submit_score(
        tournament_id, 2, participant_id=other_id
    ).unwrap()

    complete = own()
    assert complete != before

    tournament_score_service.void_score_submission(
        tournament_id, submission.id, initiator_id=admin.id, reason='Typo.'
    ).unwrap()

    assert own() != complete


def test_disqualification_changes_the_tournament_state(created, admin, users):
    tournament_id, (_, other_id) = _highscore(created, admin, users)

    def state():
        db.session.rollback()
        return live.get_tournament_state(
            tournament_repository.get_tournament(tournament_id, fresh=True)
        )

    before = state()

    tournament_disqualification_service.disqualify(
        tournament_id,
        participant_id=other_id,
        public_text='Cheated.',
        initiator=admin,
    ).unwrap()

    disqualified = state()
    assert disqualified != before

    (row,) = db.session.execute(
        select(DbTournamentDisqualification.id).where(
            DbTournamentDisqualification.tournament_id == tournament_id
        )
    ).one()
    tournament_disqualification_service.lift(row, admin.id).unwrap()

    assert state() != disqualified


@pytest.mark.parametrize('players', [4, 8])
def test_statement_count_does_not_depend_on_the_rows(
    created, admin, users, players
):
    setup = _se(created, admin, users, players=players)
    tournament = tournament_repository.get_tournament(setup.id)

    with _statements() as match_statements:
        live.get_match_state(tournament, setup.match_id)
    with _statements() as tournament_statements:
        live.get_tournament_state(tournament)
    with _statements() as own_statements:
        live.get_own_state(PARTY_ID, setup.player.id)

    assert len(match_statements) == 5
    assert len(tournament_statements) == 6
    assert len(own_statements) == 5


@contextmanager
def _statements():
    seen = []

    def record(conn, cursor, statement, *args):
        seen.append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield seen
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)


def test_digest_does_not_depend_on_the_time_zone():
    utc = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    local = utc.astimezone(timezone(timedelta(hours=1)))

    def digest(value):
        return tournament_live_service._digest('match', [[(value,)]])

    assert digest(utc) == digest(local)
    assert digest(utc) == digest(utc.replace(tzinfo=None))
    assert digest(utc) != digest(utc + timedelta(seconds=1))
