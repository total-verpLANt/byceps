"""
tests.integration.services.lan_tournament.test_dispute_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from itertools import count
from typing import Any

import pytest
from sqlalchemy import select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_dispute_service,
    tournament_log_service,
    tournament_match_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_ruling_service,
    tournament_seeding_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_ruling import DbMatchRuling
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.match_ruling import (
    DisputeResolution,
    RulingKind,
)
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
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

from tests.integration.services.lan_tournament.match_ops import build_ffa_round


pytestmark = pytest.mark.usefixtures('admin_app')

PARTY_ID = PartyID('lan-party-2024-dispute-service')
dispute = tournament_dispute_service

LOCKED = tournament_match_service.DISPUTE_LOCK_ERROR
NO_DISPUTE = tournament_match_service.NO_OPEN_DISPUTE_ERROR
REASON = 'The score is wrong.'
TEXT = 'Checked with both players.'

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('disputeservicebrand', 'Dispute Service')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Dispute Service')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'DisputePlayer{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('DisputeServiceAdmin')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def completed_events():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.tournament_completed.connect(handler)
    yield received
    signals.tournament_completed.disconnect(handler)


@dataclass(frozen=True)
class Setup:
    id: Any
    admin: Any
    users: list

    @property
    def tournament(self):
        db.session.rollback()
        return tournament_repository.get_tournament(self.id, fresh=True)

    @property
    def matches(self):
        db.session.rollback()
        return tournament_repository.get_matches_for_tournament_ordered_fresh(
            self.id
        )

    @property
    def semis(self):
        return [
            m
            for m in self.matches
            if m.round == 0 and m.bracket in (None, Bracket.WINNERS)
        ]

    @property
    def final(self):
        (final,) = [
            m
            for m in self.matches
            if m.round == 1 and m.bracket in (None, Bracket.WINNERS)
        ]
        return final

    @property
    def third(self):
        (third,) = self.bracket(Bracket.THIRD_PLACE)
        return third

    def bracket(self, bracket):
        return [m for m in self.matches if m.bracket == bracket]

    def match(self, match_id):
        db.session.rollback()
        return tournament_repository.find_match_fresh(match_id)

    def contestants(self, match_id):
        db.session.rollback()
        return sorted(
            tournament_repository.get_contestants_for_match(match_id),
            key=lambda c: (c.created_at, str(c.id)),
        )

    def sides(self, match_id):
        return [
            c.team_id or c.participant_id for c in self.contestants(match_id)
        ]

    def scores(self, match_id):
        return {
            c.team_id or c.participant_id: c.score
            for c in self.contestants(match_id)
        }

    def user_of(self, side_id):
        rows = tournament_repository.get_participants_for_tournament(self.id)
        members = {p.user_id for p in rows if side_id in (p.id, p.team_id)}
        return next(u for u in self.users if u.id in members)

    def report(self, match_id, scores=None):
        """Let the second side report its loss; return both players."""
        winner, loser = self.sides(match_id)
        reporter, other = self.user_of(loser), self.user_of(winner)
        tournament_match_service.set_match_scores(
            match_id, reporter.id, scores or {winner: 3, loser: 1}
        ).unwrap()
        return reporter, other

    def play(self, match_id):
        first, second = self.sides(match_id)
        tournament_match_service.admin_set_and_confirm_match(
            match_id, self.admin.id, {first: 3, second: 1}
        ).unwrap()

    def admin_result(self, match_id):
        """Try to enter and confirm a result as an admin."""
        first, second = self.sides(match_id)
        return tournament_match_service.admin_set_and_confirm_match(
            match_id, self.admin.id, {first: 3, second: 1}
        )

    def disputes(self, match_id):
        """Return all dispute rows of the match, oldest first."""
        db.session.rollback()
        return db.session.scalars(
            select(DbMatchRuling)
            .filter_by(match_id=match_id, kind='dispute')
            .order_by(DbMatchRuling.created_at, DbMatchRuling.id)
            .execution_options(populate_existing=True)
        ).all()

    def entries(self, event_type):
        db.session.rollback()
        return [
            e
            for e in tournament_log_service.get_entries_for_tournament(self.id)
            if e.event_type == event_type
        ]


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


def _create(created, admin, users, *, players=4, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Dispute service {next(_names)}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    ).unwrap()
    created.append(tournament.id)
    for user in users[:players]:
        _join(tournament.id, user)
    return Setup(tournament.id, admin, users)


def _set_status(setup, status):
    tournament_service.change_status(setup.id, status, setup.admin.id).unwrap()


def _se(created, admin, users, *, players=4):
    setup = _create(created, admin, users, players=players)
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _de(created, admin, users, *, players=4):
    setup = _create(
        created,
        admin,
        users,
        players=players,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    tournament_match_service.generate_double_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _round_robin(created, admin, users):
    setup = _create(
        created, admin, users, elimination_mode=EliminationMode.ROUND_ROBIN
    )
    tournament_match_service.generate_round_robin_bracket(setup.id).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _groups(created, admin, users, *, release_mode=PlayoffReleaseMode.MANUAL):
    setup = _create(
        created,
        admin,
        users,
        players=8,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=release_mode,
    )
    tournament_match_service.generate_round_robin_bracket(setup.id).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    return setup


def _group_match_scores(setup):
    """Return the scores of each group match; the lower ID always wins.

    The margin is wide for the winner of the first group and narrow
    elsewhere, so no tie blocks the release.
    """
    groups = {}
    for match in setup.matches:
        if match.phase == 1:
            groups.setdefault(match.group_order, []).append(
                (match.id, setup.sides(match.id))
            )
    plan = {}
    for group, matches in sorted(groups.items()):
        members = sorted({i for _, ids in matches for i in ids}, key=str)
        for match_id, ids in matches:
            low, high = sorted(ids, key=str)
            margin = 10 if group == 0 and members.index(low) == 0 else 1
            plan[match_id] = {low: margin, high: 0}
    return plan


def _play_group_matches(setup, plan, *, skip=()):
    for match_id, scores in plan.items():
        if match_id not in skip:
            tournament_match_service.admin_set_and_confirm_match(
                match_id, setup.admin.id, scores
            ).unwrap()


def _report_group_match(setup, match_id, scores):
    """Let the loser report a group match; return both players."""
    winner, loser = sorted(scores, key=scores.get, reverse=True)
    reporter, other = setup.user_of(loser), setup.user_of(winner)
    tournament_match_service.set_match_scores(
        match_id, reporter.id, scores
    ).unwrap()
    return reporter, other


def _release(setup):
    db.session.rollback()
    board = tournament_seeding_service.ensure_playoff_draft(setup.id).unwrap()
    return tournament_qualification_service.release_playoffs(
        setup.id,
        expected_version=board.version,
        initiator_id=setup.admin.id,
    )


def _qualification_ready(setup):
    db.session.rollback()
    return (
        tournament_qualification_service.get_qualification(setup.id)
        .unwrap()
        .ready
    )


def _send(match_id, user, reason=REASON):
    return dispute.send_dispute(match_id, user.id, reason)


def _gate(setup, match_id, user):
    return dispute.dispute_gate(setup.match(match_id), user.id)


def _locks(setup):
    db.session.rollback()
    return dispute.get_locks_for_tournament(setup.id)


def _confirmed_ago(match_id, **delta):
    db.session.execute(
        update(DbTournamentMatch)
        .where(DbTournamentMatch.id == match_id)
        .values(
            confirmed_at=tournament_repository.get_operation_time()
            - timedelta(**delta)
        )
    )
    db.session.commit()


def _remove_member(setup, user):
    db.session.execute(
        update(DbTournamentParticipant)
        .where(
            DbTournamentParticipant.tournament_id == setup.id,
            DbTournamentParticipant.user_id == user.id,
        )
        .values(removed_at=datetime.now(UTC).replace(tzinfo=None))
    )
    db.session.commit()


# -------------------------------------------------------------------- #
# who and when


def test_only_the_other_side_may_dispute(party, created, admin, users):
    setup = _create(
        created,
        admin,
        users,
        players=0,
        contestant_type=ContestantType.TEAM,
        max_teams=2,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    teams = []
    for name, members in [('Blue', users[0:2]), ('Red', users[2:4])]:
        team_id = TournamentTeamID(generate_uuid7())
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=setup.id,
                name=name,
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
            _join(setup.id, user, team_id=team_id)
        teams.append(team_id)
    blue, red = teams
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    (match,) = setup.matches
    reporter, mate, challenger, removed = users[:4]
    stranger = users[4]
    tournament_match_service.set_match_scores(
        match.id, reporter.id, {blue: 1, red: 3}
    ).unwrap()
    _remove_member(setup, removed)

    # The only match of a completed tournament.
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    for user in [reporter, mate, stranger, removed, admin]:
        assert (
            _gate(setup, match.id, user).unwrap_err()
            == dispute.NOT_OTHER_SIDE_ERROR
        )
        assert (
            _send(match.id, user).unwrap_err() == dispute.NOT_OTHER_SIDE_ERROR
        )
    assert setup.disputes(match.id) == []

    side = _gate(setup, match.id, challenger).unwrap()
    assert (side.team_id, side.participant_id) == (red, None)
    assert (side.name, side.reporter_name) == ('Red', 'Blue')
    confirmed_at = setup.match(match.id).confirmed_at
    assert side.until == confirmed_at + dispute.DISPUTE_TIME_LIMIT

    for reason, error in [
        ('  \r\n ', dispute.REASON_REQUIRED_ERROR),
        ('x' * 501, dispute.REASON_TOO_LONG_ERROR),
    ]:
        assert _send(match.id, challenger, reason).unwrap_err() == error

    # A reporter who has left still marks the side that reported.
    _remove_member(setup, reporter)
    _send(match.id, challenger, f'  {REASON} ').unwrap()

    (row,) = setup.disputes(match.id)
    assert (row.subject_team_id, row.subject_participant_id) == (red, None)
    assert (row.created_by, row.public_text) == (challenger.id, REASON)
    assert (row.subject_name, row.resolution) == ('Red', None)
    (entry,) = setup.entries('match-dispute-sent')
    assert entry.initiator_id == challenger.id
    assert entry.data == {'match_id': str(match.id), 'reason': REASON}

    for user in [mate, stranger, removed, admin]:
        assert (
            dispute.withdraw_dispute(match.id, user.id).unwrap_err()
            == dispute.NOT_DISPUTING_SIDE_ERROR
        )
    assert setup.disputes(match.id)[0].closed_at is None


def test_orga_results_and_wrong_states_are_not_disputable(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    first, second = setup.semis
    player = setup.user_of(setup.sides(first.id)[0])

    assert (
        _gate(setup, first.id, player).unwrap_err()
        == dispute.NOT_DISPUTABLE_ERROR
    )

    setup.play(first.id)
    assert _send(first.id, player).unwrap_err() == dispute.NOT_DISPUTABLE_ERROR

    reporter, other = setup.report(second.id)
    _set_status(setup, TournamentStatus.PAUSED)
    assert _gate(setup, second.id, other).is_ok()

    _set_status(setup, TournamentStatus.CANCELLED)
    assert _send(second.id, other).unwrap_err() == dispute.STATUS_ERROR
    assert setup.disputes(second.id) == []


def test_limit_ends_with_next_result_and_ignores_byes(
    party, created, admin, users
):
    # One real first-round match; its loser meets a bye in the losers bracket.
    setup = _de(created, admin, users, players=5)
    (match,) = [m for m in setup.semis if len(setup.sides(m.id)) == 2]
    reporter, other = setup.report(match.id)

    stored = setup.match(match.id)
    bye = setup.match(stored.loser_next_match_id)
    assert bye.confirmed_by is not None
    assert len(setup.sides(bye.id)) == 1
    following = dispute.following_matches(
        stored,
        setup.matches,
        tournament_repository.get_contestants_for_tournament(setup.id),
    )
    assert {m.id for m in following} == {
        stored.next_match_id,
        bye.next_match_id,
    }

    # No 30 minutes while following matches wait, despite the walkover.
    _confirmed_ago(match.id, hours=2)
    assert _gate(setup, match.id, other).unwrap().until is None

    setup.play(stored.next_match_id)

    assert _gate(setup, match.id, other).unwrap_err() == dispute.TOO_LATE_ERROR
    assert _send(match.id, other).unwrap_err() == dispute.TOO_LATE_ERROR
    assert setup.disputes(match.id) == []


def test_limit_is_30_minutes_without_following_match(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    for match in setup.semis:
        setup.play(match.id)
    final = setup.final
    reporter, other = setup.report(final.id)
    setup.play(setup.third.id)
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED

    _confirmed_ago(final.id, minutes=31)
    assert _gate(setup, final.id, other).unwrap_err() == dispute.TOO_LATE_ERROR
    assert _send(final.id, other).unwrap_err() == dispute.TOO_LATE_ERROR

    _confirmed_ago(final.id, minutes=29)
    until = _gate(setup, final.id, other).unwrap().until
    assert until == setup.match(final.id).confirmed_at + timedelta(minutes=30)
    _send(final.id, other).unwrap()
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert _locks(setup) == {}


def test_group_match_keeps_the_limit_after_the_release(
    party, created, admin, users
):
    setup = _groups(created, admin, users)
    plan = _group_match_scores(setup)
    match_id = next(iter(plan))
    reporter, other = _report_group_match(setup, match_id, plan[match_id])
    _play_group_matches(setup, plan, skip={match_id})

    _confirmed_ago(match_id, minutes=31)
    assert _gate(setup, match_id, other).unwrap_err() == dispute.TOO_LATE_ERROR

    _release(setup).unwrap()

    assert _gate(setup, match_id, other).unwrap_err() == dispute.TOO_LATE_ERROR
    _confirmed_ago(match_id, minutes=29)
    assert _gate(setup, match_id, other).unwrap().until is not None


def test_result_of_a_playing_orga_counts_for_that_side(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    entered, decided = setup.semis
    orga, other = [setup.user_of(side) for side in setup.sides(entered.id)]
    first, second = setup.sides(entered.id)
    tournament_match_service.admin_set_and_confirm_match(
        entered.id, orga.id, {first: 3, second: 1}
    ).unwrap()

    assert _gate(setup, entered.id, orga).unwrap_err() == (
        dispute.NOT_OTHER_SIDE_ERROR
    )
    assert _gate(setup, entered.id, other).unwrap().reporter_name == (
        orga.screen_name
    )

    # A decision is the orga's own ruling, not a report.
    orga, other = [setup.user_of(side) for side in setup.sides(decided.id)]
    tournament_ruling_service.decide_match(
        decided.id,
        orga.id,
        kind=RulingKind.DEFWIN,
        subject_id=setup.sides(decided.id)[0],
    ).unwrap()

    assert _send(decided.id, other).unwrap_err() == dispute.NOT_DISPUTABLE_ERROR


def test_free_for_all_result_is_not_disputable(party, created, admin, users):
    setup = _create(
        created,
        admin,
        users,
        players=2,
        game_format=GameFormat.FREE_FOR_ALL,
        group_size_min=2,
        group_size_max=4,
        advancement_count=1,
        point_table=[10, 6],
    )
    build_ffa_round(setup.id, initiator_id=admin.id).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    (lobby,) = setup.matches
    first, second = setup.sides(lobby.id)
    reporter, other = setup.user_of(second), setup.user_of(first)
    tournament_match_service.set_and_confirm_ffa_match(
        lobby.id, {str(first): 1, str(second): 2}, reporter.id
    ).unwrap()

    assert _send(lobby.id, other).unwrap_err() == dispute.NOT_DISPUTABLE_ERROR


# -------------------------------------------------------------------- #
# the lock


def test_lock_blocks_every_result_path(
    party, created, admin, users, monkeypatch
):
    setup = _se(created, admin, users)
    disputed, played = setup.semis
    reporter, other = setup.report(disputed.id)
    _send(disputed.id, other).unwrap()
    setup.play(played.id)
    final, third = setup.final, setup.third

    assert _locks(setup) == {final.id: disputed.id, third.id: disputed.id}

    winner, loser = setup.sides(final.id)
    attempts = {
        'set scores': lambda: tournament_match_service.set_match_scores(
            final.id, setup.user_of(loser).id, {winner: 3, loser: 1}
        ),
        'admin confirm': lambda: setup.admin_result(final.id),
        'decide': lambda: tournament_ruling_service.decide_match(
            final.id, admin.id, kind=RulingKind.DEFWIN, subject_id=winner
        ),
        'draw': lambda: tournament_ruling_service.draw_random_winner(
            final.id, admin.id
        ),
        'third place': lambda: setup.admin_result(third.id),
    }
    for name, attempt in attempts.items():
        assert attempt().unwrap_err() == LOCKED, name
    for match_id in (final.id, third.id):
        assert setup.match(match_id).confirmed_by is None
        assert list(setup.scores(match_id).values()) == [None, None]

    # Ready stays possible.
    current = setup.match(final.id)
    db.session.rollback()
    tournament_match_service.claim_ready(
        final.id,
        MatchSide.A,
        setup.user_of(setup.sides(final.id)[0]).id,
        expected_pairing_generation=current.pairing_generation,
        expected_readiness_revision=current.readiness_revision,
    ).unwrap()
    tournament_repository.commit_session()

    dispute.uphold_result(disputed.id, admin.id, TEXT).unwrap()
    setup.admin_result(final.id).unwrap()


def test_lock_blocks_free_for_all_confirmation(
    party, created, admin, users, monkeypatch
):
    # No valid playoff settings let a disputable match precede a lobby,
    # so the lock is given here.
    setup = _create(
        created,
        admin,
        users,
        game_format=GameFormat.FREE_FOR_ALL,
        group_size_min=2,
        group_size_max=4,
        advancement_count=2,
        point_table=[10, 6, 3, 1],
    )
    build_ffa_round(setup.id, initiator_id=admin.id).unwrap()
    _set_status(setup, TournamentStatus.ONGOING)
    (lobby,) = setup.matches
    placements = {
        str(side): place
        for place, side in enumerate(setup.sides(lobby.id), start=1)
    }
    monkeypatch.setattr(
        dispute, 'get_locks_for_tournament', lambda _: {lobby.id: lobby.id}
    )

    submitted = tournament_match_service.set_and_confirm_ffa_match(
        lobby.id, placements, admin.id
    )
    tournament_match_service.set_ffa_placements(lobby.id, placements).unwrap()
    confirmed = tournament_match_service.confirm_ffa_match(lobby.id, admin.id)

    assert submitted.unwrap_err() == LOCKED
    assert confirmed.unwrap_err() == LOCKED
    assert setup.match(lobby.id).confirmed_by is None


def test_lock_covers_both_next_matches(party, created, admin, users):
    setup = _de(created, admin, users)
    disputed, played = setup.semis
    reporter, other = setup.report(disputed.id)
    _send(disputed.id, other).unwrap()
    setup.play(played.id)
    stored = setup.match(disputed.id)
    targets = [stored.next_match_id, stored.loser_next_match_id]

    assert _locks(setup) == dict.fromkeys(targets, disputed.id)
    for target_id in targets:
        assert setup.admin_result(target_id).unwrap_err() == LOCKED

    dispute.withdraw_dispute(disputed.id, other.id).unwrap()

    assert _locks(setup) == {}
    for target_id in targets:
        setup.admin_result(target_id).unwrap()


def _bracket_reset(created, admin, users):
    """Play up to a reported first grand final that needs a second one."""
    setup = _de(created, admin, users)
    for match in setup.semis:
        setup.play(match.id)
    (winners_final,) = [
        m for m in setup.bracket(Bracket.WINNERS) if m.round == 1
    ]
    setup.play(winners_final.id)
    for match in sorted(setup.bracket(Bracket.LOSERS), key=lambda m: m.round):
        setup.play(match.id)
    (grand_final,) = setup.bracket(Bracket.GRAND_FINAL)

    contestants = tournament_repository.get_contestants_for_match(
        grand_final.id
    )
    winners_champion = next(
        side
        for side in setup.sides(winners_final.id)
        if setup.scores(winners_final.id)[side] == 3
    )
    (losers_champion,) = [
        side
        for c in contestants
        if (side := c.participant_id) != winners_champion
    ]
    reporter = setup.user_of(winners_champion)
    other = setup.user_of(losers_champion)
    tournament_match_service.set_match_scores(
        grand_final.id,
        reporter.id,
        {winners_champion: 1, losers_champion: 3},
    ).unwrap()
    reset_id = setup.match(grand_final.id).next_match_id
    assert reset_id is not None

    return setup, grand_final.id, reset_id, winners_champion, other


def test_bracket_reset_is_locked_and_correction_keeps_the_warning(
    party, created, admin, users
):
    setup, grand_final_id, reset_id, champion, other = _bracket_reset(
        created, admin, users
    )
    _send(grand_final_id, other).unwrap()

    assert _locks(setup) == {reset_id: grand_final_id}
    assert setup.admin_result(reset_id).unwrap_err() == LOCKED

    second = next(s for s in setup.sides(grand_final_id) if s != champion)
    scores = {champion: 3, second: 1}
    refused = dispute.correct_disputed_result(
        grand_final_id, admin.id, scores, TEXT, acknowledged=False
    )

    assert 'bracket-reset' in refused.unwrap_err()
    assert setup.disputes(grand_final_id)[0].closed_at is None

    dispute.correct_disputed_result(
        grand_final_id, admin.id, scores, TEXT, acknowledged=True
    ).unwrap()

    assert setup.match(reset_id) is None
    assert setup.disputes(grand_final_id)[0].resolution == 'corrected'
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert setup.tournament.winner_participant_id == champion


# -------------------------------------------------------------------- #
# release and completion


def test_group_dispute_holds_release_and_locks_released_playoffs(
    party, created, admin, users
):
    setup = _groups(created, admin, users)
    plan = _group_match_scores(setup)
    first_id, second_id = list(plan)[:2]
    _, first_other = _report_group_match(setup, first_id, plan[first_id])
    _, second_other = _report_group_match(setup, second_id, plan[second_id])
    _play_group_matches(setup, plan, skip={first_id, second_id})
    db.session.rollback()
    board = tournament_seeding_service.ensure_playoff_draft(setup.id).unwrap()
    assert _qualification_ready(setup)
    _send(first_id, first_other).unwrap()

    # The panel and the board must wait, not only the release itself.
    assert not _qualification_ready(setup)
    held = tournament_qualification_service.release_playoffs(
        setup.id, expected_version=board.version, initiator_id=admin.id
    )

    assert (
        held.unwrap_err() == tournament_qualification_service.ERR_DISPUTE_OPEN
    )
    assert setup.tournament.playoff_released_at is None
    assert [m for m in setup.matches if m.phase == 2] == []

    dispute.uphold_result(first_id, admin.id, TEXT).unwrap()
    _release(setup).unwrap()
    _send(second_id, second_other).unwrap()

    playoffs = [m for m in setup.matches if m.phase == 2]
    assert len(playoffs) == 4
    assert _locks(setup) == dict.fromkeys([m.id for m in playoffs], second_id)
    opening = next(m for m in playoffs if len(setup.sides(m.id)) == 2)
    assert setup.admin_result(opening.id).unwrap_err() == LOCKED

    low, high = plan[second_id]
    corrected = dispute.correct_disputed_result(
        second_id, admin.id, {low: 0, high: 1}, TEXT, acknowledged=True
    )

    assert corrected.unwrap_err() == dispute.RELEASED_ERROR
    assert setup.disputes(second_id)[0].closed_at is None
    assert setup.scores(second_id) == plan[second_id]

    dispute.withdraw_dispute(second_id, second_other.id).unwrap()
    setup.admin_result(opening.id).unwrap()


def _close(how, setup, match_id, user):
    if how == 'uphold':
        return dispute.uphold_result(match_id, setup.admin.id, TEXT)
    if how == 'withdraw':
        return dispute.withdraw_dispute(match_id, user.id)
    first, second = setup.sides(match_id)
    return dispute.correct_disputed_result(
        match_id,
        setup.admin.id,
        {first: 5, second: 1},
        TEXT,
        acknowledged=False,
    )


CLOSINGS = ['uphold', 'withdraw', 'correct']


@pytest.mark.parametrize('how', CLOSINGS)
def test_uphold_and_withdraw_resume_completion_and_release(
    party, created, admin, users, completed_events, how
):
    setup = _round_robin(created, admin, users)
    first, *rest = setup.matches
    reporter, other = setup.report(first.id)
    _send(first.id, other).unwrap()
    for match in rest:
        setup.play(match.id)

    assert setup.tournament.tournament_status is TournamentStatus.ONGOING
    assert completed_events == []

    _close(how, setup, first.id, other).unwrap()

    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert len(completed_events) == 1


@pytest.mark.parametrize('how', CLOSINGS)
def test_disputed_third_place_holds_the_completion_of_a_bracket(
    party, created, admin, users, completed_events, how
):
    setup = _se(created, admin, users)
    for match in setup.semis:
        setup.play(match.id)
    third, final = setup.third, setup.final
    reporter, other = setup.report(third.id)
    _send(third.id, other).unwrap()

    setup.play(final.id)
    _set_status(setup, TournamentStatus.PAUSED)
    _set_status(setup, TournamentStatus.ONGOING)

    assert setup.tournament.tournament_status is TournamentStatus.ONGOING
    assert completed_events == []

    _close(how, setup, third.id, other).unwrap()

    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert len(completed_events) == 1


@pytest.mark.parametrize('how', CLOSINGS)
def test_closing_a_dispute_releases_automatically(
    party, created, admin, users, how
):
    setup = _groups(
        created, admin, users, release_mode=PlayoffReleaseMode.AUTOMATIC
    )
    plan = _group_match_scores(setup)
    match_id = next(iter(plan))
    reporter, other = _report_group_match(setup, match_id, plan[match_id])
    _send(match_id, other).unwrap()
    _play_group_matches(setup, plan, skip={match_id})

    assert setup.tournament.playoff_released_at is None

    _close(how, setup, match_id, other).unwrap()

    assert setup.tournament.playoff_released_at is not None


# -------------------------------------------------------------------- #
# decisions on a dispute


@pytest.mark.parametrize('swap', [True, False])
def test_correct_swaps_contestants_and_closes_dispute(
    party, created, admin, users, swap
):
    setup = _se(created, admin, users)
    disputed, played = setup.semis
    winner, loser = setup.sides(disputed.id)
    reporter, other = setup.report(disputed.id)
    _send(disputed.id, other).unwrap()
    setup.play(played.id)
    scores = {winner: 1, loser: 3} if swap else {winner: 3, loser: 2}
    previous = {str(winner): 3, str(loser): 1}

    result = dispute.correct_disputed_result(
        disputed.id, admin.id, scores, f' {TEXT} ', acknowledged=False
    )

    assert result.is_ok(), result.unwrap_err()
    assert setup.scores(disputed.id) == scores
    advanced, dropped = (loser, winner) if swap else (winner, loser)
    assert advanced in setup.sides(setup.final.id)
    assert dropped in setup.sides(setup.third.id)
    (row,) = setup.disputes(disputed.id)
    assert (row.resolution, row.closed_by) == ('corrected', admin.id)
    assert row.resolution_text == TEXT
    (entry,) = setup.entries('match-dispute-resolved')
    assert entry.initiator_id == admin.id
    assert entry.data == {
        'match_id': str(disputed.id),
        'resolution': DisputeResolution.CORRECTED.value,
        'public_text': TEXT,
        'previous_scores': previous,
        'new_scores': {str(side): score for side, score in scores.items()},
    }
    assert len(setup.entries('match-result-corrected')) == 1
    assert _locks(setup) == {}
    setup.admin_result(setup.final.id).unwrap()


def test_correct_disputed_final_of_a_completed_tournament(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    for match in setup.semis:
        setup.play(match.id)
    setup.play(setup.third.id)
    final = setup.final
    winner, loser = setup.sides(final.id)
    reporter, other = setup.report(final.id)
    assert setup.tournament.winner_participant_id == winner
    _send(final.id, other).unwrap()

    dispute.correct_disputed_result(
        final.id, admin.id, {winner: 1, loser: 3}, TEXT, acknowledged=False
    ).unwrap()

    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert setup.tournament.winner_participant_id == loser
    assert setup.disputes(final.id)[0].resolution == 'corrected'


def test_decisions_need_an_open_dispute_and_a_text(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    winner, loser = setup.sides(match.id)
    reporter, other = setup.report(match.id)
    scores = {winner: 1, loser: 3}
    required = tournament_ruling_service.PUBLIC_TEXT_REQUIRED_ERROR

    assert (
        dispute.uphold_result(match.id, admin.id, TEXT).unwrap_err()
        == NO_DISPUTE
    )
    assert (
        dispute.withdraw_dispute(match.id, other.id).unwrap_err() == NO_DISPUTE
    )
    assert (
        dispute.correct_disputed_result(
            match.id, admin.id, scores, TEXT, acknowledged=True
        ).unwrap_err()
        == NO_DISPUTE
    )
    assert (
        tournament_match_service.correct_match_result(
            match.id,
            admin.id,
            reason=TEXT,
            corrected_scores=scores,
            ack_critical=True,
            dispute_resolution=tournament_match_service.NewResolution(
                public_text=TEXT
            ),
        ).unwrap_err()
        == NO_DISPUTE
    )

    _send(match.id, other).unwrap()

    assert (
        dispute.uphold_result(match.id, admin.id, '  ').unwrap_err() == required
    )
    assert (
        dispute.correct_disputed_result(
            match.id, admin.id, scores, '', acknowledged=True
        ).unwrap_err()
        == required
    )
    assert (
        dispute.correct_disputed_result(
            match.id, admin.id, {}, TEXT, acknowledged=True
        ).unwrap_err()
        == dispute.SCORES_REQUIRED_ERROR
    )
    assert setup.scores(match.id) == {winner: 3, loser: 1}
    assert setup.disputes(match.id)[0].closed_at is None


@pytest.mark.parametrize('retract', [True, False])
def test_plain_correction_is_refused_while_disputed(
    party, created, admin, users, retract
):
    setup = _se(created, admin, users)
    for match in setup.semis:
        setup.play(match.id)
    third = setup.third
    winner, loser = setup.sides(third.id)
    _, other = setup.report(third.id)
    _send(third.id, other).unwrap()
    setup.play(setup.final.id)
    before = setup.scores(third.id)

    result = tournament_match_service.correct_match_result(
        third.id,
        admin.id,
        reason=TEXT,
        corrected_scores=None if retract else {winner: 1, loser: 3},
        ack_critical=True,
    )

    assert result.unwrap_err() == tournament_match_service.OPEN_DISPUTE_ERROR
    assert setup.scores(third.id) == before
    assert setup.match(third.id).confirmed_by is not None
    assert setup.disputes(third.id)[0].closed_at is None


@pytest.mark.parametrize('how', ['uphold', 'withdraw'])
def test_one_dispute_per_result(party, created, admin, users, how):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    reporter, other = setup.report(match.id)
    _send(match.id, other).unwrap()

    assert _send(match.id, other).unwrap_err() == dispute.ALREADY_DISPUTED_ERROR

    _close(how, setup, match.id, other).unwrap()

    (row,) = setup.disputes(match.id)
    assert row.resolution == {'uphold': 'upheld', 'withdraw': 'withdrawn'}[how]
    assert row.closed_at is not None
    assert _send(match.id, other).unwrap_err() == dispute.ALREADY_DISPUTED_ERROR
    assert len(setup.disputes(match.id)) == 1
    if how == 'uphold':
        (entry,) = setup.entries('match-dispute-resolved')
        assert entry.data['resolution'] == 'upheld'
        assert entry.data['public_text'] == TEXT
        assert entry.data['previous_scores'] == entry.data['new_scores']
    else:
        (entry,) = setup.entries('match-dispute-withdrawn')
        assert entry.initiator_id == other.id
        assert entry.data == {'match_id': str(match.id)}

    tournament_match_service.unconfirm_match(match.id, admin.id).unwrap()
    winner, loser = setup.sides(match.id)
    tournament_match_service.set_match_scores(
        match.id, setup.user_of(loser).id, {winner: 2, loser: 0}
    ).unwrap()

    _send(match.id, setup.user_of(winner)).unwrap()

    assert len(setup.disputes(match.id)) == 2


def test_dashboard_lists_open_disputes(party, created, admin, users):
    bracket = _se(created, admin, users)
    match = bracket.semis[0]
    winner, loser = bracket.sides(match.id)
    reporter, other = bracket.report(match.id)
    _send(match.id, other).unwrap()

    grouped = _groups(created, admin, users)
    plan = _group_match_scores(grouped)
    group_match_id = next(iter(plan))
    _, group_other = _report_group_match(
        grouped, group_match_id, plan[group_match_id]
    )
    _send(group_match_id, group_other, 'Wrong map.').unwrap()
    db.session.rollback()

    first, second = dispute.get_open_disputes_for_dashboard(PARTY_ID, None)

    assert (first.match.id, first.tournament_id) == (match.id, bracket.id)
    assert [(s.side_id, s.name, s.score) for s in first.sides] == [
        (winner, other.screen_name, 3),
        (loser, reporter.screen_name, 1),
    ]
    assert (first.reason, first.disputed_by) == (REASON, other.screen_name)
    assert first.created_at <= second.created_at
    assert (first.locked_match_count, first.holds_release) == (2, False)
    assert (second.match.id, second.reason) == (group_match_id, 'Wrong map.')
    assert (second.locked_match_count, second.holds_release) == (0, True)
    assert [
        d.tournament_id
        for d in dispute.get_open_disputes_for_dashboard(PARTY_ID, [grouped.id])
    ] == [grouped.id]
    assert dispute.get_open_disputes_for_dashboard(PARTY_ID, []) == []
