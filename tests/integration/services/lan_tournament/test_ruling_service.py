"""
tests.integration.services.lan_tournament.test_ruling_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import dataclass
from datetime import datetime, UTC
from itertools import count
from typing import Any

import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_coin_service,
    tournament_config_domain_service,
    tournament_log_service,
    tournament_match_service,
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
from byceps.services.lan_tournament.models.match_ruling import (
    DisputeResolution,
    NewRuling,
    RulingKind,
    RulingReason,
)
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatchID,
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
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.match_ops import build_ffa_round


pytestmark = pytest.mark.usefixtures('admin_app')

PARTY_ID = PartyID('lan-party-2024-ruling-service')
ruling = tournament_ruling_service

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('rulingservicebrand', 'Ruling Service')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Ruling Service')


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'RulingPlayer{i}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('RulingServiceAdmin')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def confirmed_events():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.match_confirmed.connect(handler)
    yield received
    signals.match_confirmed.disconnect(handler)


@dataclass
class Setup:
    id: Any
    admin: Any
    users: list

    @property
    def tournament(self):
        return tournament_repository.get_tournament(self.id, fresh=True)

    @property
    def matches(self):
        return tournament_match_service.get_matches_for_tournament_ordered(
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

    def match(self, match_id):
        return tournament_repository.find_match_fresh(match_id)

    def sides(self, match_id):
        return [
            c.team_id or c.participant_id
            for c in tournament_repository.get_contestants_for_match(match_id)
        ]

    def scores(self, match_id):
        return {
            c.team_id or c.participant_id: c.score
            for c in tournament_repository.get_contestants_for_match(match_id)
        }

    def name_of(self, participant_id):
        (user,) = [
            u
            for u, p in zip(self.users, self.participant_ids(), strict=False)
            if p == participant_id
        ]
        return user.screen_name

    def participant_ids(self):
        rows = tournament_repository.get_participants_for_tournament(self.id)
        by_user = {p.user_id: p.id for p in rows}
        return [by_user[u.id] for u in self.users if u.id in by_user]

    def play(self, match_id, scores=None):
        first, second = sorted(self.sides(match_id), key=str)
        tournament_match_service.admin_set_and_confirm_match(
            match_id, self.admin.id, scores or {first: 3, second: 1}
        ).unwrap()

    def rulings(self, match_id):
        """Return all ruling rows of the match, oldest first."""
        db.session.rollback()
        rows = db.session.scalars(
            select(DbMatchRuling)
            .filter_by(match_id=match_id)
            .order_by(DbMatchRuling.created_at, DbMatchRuling.id)
            .execution_options(populate_existing=True)
        ).all()
        return [(r.kind, r.resolution, r.closed_by) for r in rows]

    def comments(self, match_id):
        return tournament_match_service.get_comments_from_match(match_id)

    def entries(self, event_type):
        return [
            e
            for e in tournament_log_service.get_entries_for_tournament(self.id)
            if e.event_type == event_type
        ]

    def snapshot(self):
        """Return everything a decision could change."""
        db.session.rollback()
        return (
            self.tournament.tournament_status,
            self.tournament.winner_participant_id,
            [
                (
                    m.id,
                    m.confirmed_by,
                    sorted(
                        (str(side), score)
                        for side, score in self.scores(m.id).items()
                    ),
                    len(self.comments(m.id)),
                    self.rulings(m.id),
                )
                for m in self.matches
            ],
            len(tournament_log_service.get_entries_for_tournament(self.id)),
        )


def _join(tournament_id, user, *, team_id=None, coins=0):
    participant_id = TournamentParticipantID(generate_uuid7())
    tournament_repository.create_participant(
        TournamentParticipant(
            id=participant_id,
            user_id=user.id,
            tournament_id=tournament_id,
            substitute_player=False,
            team_id=team_id,
            created_at=datetime.now(UTC),
            coin_cost_bound=coins,
        )
    )
    db.session.commit()
    return participant_id


def _create(created, admin, users, *, players=4, coins=0, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Ruling service {next(_names)}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    ).unwrap()
    created.append(tournament.id)
    for user in users[:players]:
        _join(tournament.id, user, coins=coins)
    return Setup(tournament.id, admin, users)


def _start(setup):
    tournament_service.change_status(
        setup.id, TournamentStatus.ONGOING, setup.admin.id
    ).unwrap()


def _se(created, admin, users, *, players=4, coins=0):
    setup = _create(created, admin, users, players=players, coins=coins)
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _start(setup)
    return setup


def _de(created, admin, users):
    setup = _create(
        created,
        admin,
        users,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
    )
    tournament_match_service.generate_double_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _start(setup)
    return setup


def _decide(setup, match_id, subject_id, **kwargs):
    kwargs.setdefault('kind', RulingKind.DEFWIN)
    return ruling.decide_match(
        match_id, setup.admin.id, subject_id=subject_id, **kwargs
    )


# -------------------------------------------------------------------- #
# decisions


@pytest.mark.parametrize('bracket', ['se', 'de'])
def test_defwin_advances_winner_and_loser(
    party, created, admin, users, confirmed_events, bracket
):
    setup = {'se': _se, 'de': _de}[bracket](created, admin, users)
    match = setup.semis[0]
    loser, winner = setup.sides(match.id)

    result = _decide(
        setup,
        match.id,
        winner,
        reason=RulingReason.NOT_READY,
        public_text='  Was not at the seat in time.  ',
        internal_note='  Said so on the phone.  ',
    )

    assert result.is_ok(), result.unwrap_err()
    stored = setup.match(match.id)
    assert stored.confirmed_by == admin.id
    assert stored.confirmed_at is not None
    assert setup.scores(match.id) == {winner: 1, loser: 0}
    assert winner in setup.sides(stored.next_match_id)
    if bracket == 'de':
        assert setup.sides(stored.loser_next_match_id) == [loser]

    # The text is on the decision card only, not a match comment too.
    assert setup.comments(match.id) == []

    public = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert public.kind is RulingKind.DEFWIN
    assert public.reason_code is RulingReason.NOT_READY
    assert public.public_text == 'Was not at the seat in time.'
    assert public.subject_participant_id == winner
    assert public.subject_team_id is None
    assert public.subject_name == setup.name_of(winner)
    assert public.created_by == admin.id
    assert (
        tournament_ruling_repository.find_internal_note(match.id)
        == 'Said so on the phone.'
    )

    (entry,) = setup.entries('match-ruling-created')
    assert entry.initiator_id == admin.id
    assert entry.data == {
        'match_id': str(match.id),
        'kind': 'defwin',
        'reason': 'not_ready',
        'public_text': 'Was not at the seat in time.',
        'sides': sorted([str(winner), str(loser)]),
        'winner': str(winner),
        'internal_note': 'present',
    }
    assert setup.entries('match-result-entered') == []
    (event,) = confirmed_events
    assert event.winner_participant_id == winner


def test_defwin_without_texts_stores_no_comment(party, created, admin, users):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    winner = setup.sides(match.id)[0]

    _decide(setup, match.id, winner, public_text='   ').unwrap()

    assert setup.comments(match.id) == []
    (entry,) = setup.entries('match-ruling-created')
    assert entry.data['reason'] is None
    assert entry.data['public_text'] is None
    assert 'internal_note' not in entry.data
    assert 'comment_id' not in entry.data


def test_disqualification_lets_the_other_side_win(party, created, admin, users):
    setup = _de(created, admin, users)
    match = setup.semis[0]
    subject, other = setup.sides(match.id)

    _decide(
        setup,
        match.id,
        subject,
        kind=RulingKind.DISQUALIFICATION,
        public_text='Used forbidden software.',
    ).unwrap()

    stored = setup.match(match.id)
    assert setup.scores(match.id) == {other: 1, subject: 0}
    assert other in setup.sides(stored.next_match_id)
    assert setup.sides(stored.loser_next_match_id) == [subject]
    decision = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert decision.kind is RulingKind.DISQUALIFICATION
    assert decision.subject_participant_id == subject
    assert decision.subject_name == setup.name_of(subject)
    (entry,) = setup.entries('match-ruling-created')
    assert entry.data['winner'] == str(other)


def test_decision_of_a_team_match_stores_the_team(party, created, admin, users):
    setup = _create(
        created,
        admin,
        users,
        players=0,
        contestant_type=ContestantType.TEAM,
        max_teams=4,
        min_players_in_team=1,
        max_players_in_team=2,
    )
    team_names = {}
    for index, user in enumerate(users[:2]):
        team_id = TournamentTeamID(generate_uuid7())
        name = f'Ruling team {index}'
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=setup.id,
                name=name,
                tag=None,
                description=None,
                image_url=None,
                captain_user_id=user.id,
                join_code=None,
                created_at=datetime.now(UTC),
            )
        )
        db.session.commit()
        _join(setup.id, user, team_id=team_id)
        team_names[team_id] = name
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    _start(setup)
    (final,) = setup.matches
    winner = setup.sides(final.id)[1]

    _decide(setup, final.id, winner).unwrap()

    decision = tournament_ruling_repository.get_public_rulings_for_matches(
        [final.id]
    )[final.id].decision
    assert decision.subject_team_id == winner
    assert decision.subject_participant_id is None
    assert decision.subject_name == team_names[winner]
    assert setup.tournament.winner_team_id == winner


def test_ids_may_come_as_strings(
    party, created, admin, users, confirmed_events
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    subject, other = setup.sides(match.id)

    result = _decide(
        setup,
        str(match.id),
        str(subject),
        kind=RulingKind.DISQUALIFICATION,
        public_text='Gave up.',
    )

    assert result.is_ok(), result.unwrap_err()
    assert setup.scores(match.id) == {other: 1, subject: 0}
    # Listeners get real IDs, not the strings of the URL.
    (event,) = confirmed_events
    assert event.match_id == match.id


@pytest.mark.parametrize(
    ('kind', 'reason', 'public_text'),
    [
        (RulingKind.DEFWIN, RulingReason.OTHER, None),
        (RulingKind.DEFWIN, RulingReason.OTHER, '  \r\n '),
        (RulingKind.DISQUALIFICATION, None, None),
        (RulingKind.DISQUALIFICATION, RulingReason.GAVE_UP, ''),
    ],
)
def test_other_reason_needs_public_text(
    party, created, admin, users, kind, reason, public_text
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    before = setup.snapshot()

    result = _decide(
        setup,
        match.id,
        setup.sides(match.id)[0],
        kind=kind,
        reason=reason,
        public_text=public_text,
        internal_note='note',
    )

    assert result.unwrap_err() == ruling.PUBLIC_TEXT_REQUIRED_ERROR
    assert setup.snapshot() == before


@pytest.mark.parametrize(
    ('arguments', 'error'),
    [
        ({'public_text': 'x' * 501}, ruling.PUBLIC_TEXT_TOO_LONG_ERROR),
        ({'internal_note': 'x' * 1001}, ruling.INTERNAL_NOTE_TOO_LONG_ERROR),
        (
            {'public_text': 'a\x00b'},
            tournament_config_domain_service.UNSTORABLE_CHARACTER_ERROR,
        ),
        (
            {'internal_note': 'a\ud800b'},
            tournament_config_domain_service.UNSTORABLE_CHARACTER_ERROR,
        ),
        ({'kind': RulingKind.RANDOM_DEFWIN}, ruling.DECISION_KIND_ERROR),
        ({'kind': RulingKind.DISPUTE}, ruling.DECISION_KIND_ERROR),
    ],
)
def test_unusable_input_is_refused(
    party, created, admin, users, arguments, error
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    before = setup.snapshot()

    result = _decide(setup, match.id, setup.sides(match.id)[0], **arguments)

    assert result.unwrap_err() == error
    assert setup.snapshot() == before


def test_texts_at_the_limit_are_stored(party, created, admin, users):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    public_text = 'a' * 249 + '\r\n' + 'b' * 250

    _decide(
        setup,
        match.id,
        setup.sides(match.id)[0],
        public_text=public_text,
        internal_note='n' * 1000,
    ).unwrap()

    public = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert public.public_text == 'a' * 249 + '\n' + 'b' * 250
    note = tournament_ruling_repository.find_internal_note(match.id)
    assert note == 'n' * 1000


def test_subject_must_play_in_the_match(party, created, admin, users):
    setup = _se(created, admin, users)
    first, second = setup.semis
    before = setup.snapshot()

    result = _decide(setup, first.id, setup.sides(second.id)[0])

    assert result.unwrap_err() == ruling.SUBJECT_ERROR
    assert setup.snapshot() == before


def test_unknown_match_is_refused(party, admin):
    match_id = TournamentMatchID(generate_uuid7())

    decided = ruling.decide_match(
        match_id,
        admin.id,
        kind=RulingKind.DEFWIN,
        subject_id=TournamentParticipantID(generate_uuid7()),
    )
    drawn = ruling.draw_random_winner(match_id, admin.id)

    assert decided.unwrap_err() == 'Match not found.'
    assert drawn.unwrap_err() == 'Match not found.'


@pytest.mark.parametrize(
    'status',
    [
        TournamentStatus.REGISTRATION_CLOSED,
        TournamentStatus.PAUSED,
        TournamentStatus.CANCELLED,
    ],
    ids=lambda s: s.name,
)
def test_refused_while_the_tournament_does_not_run(
    party, created, admin, users, status, monkeypatch
):
    draws = []
    monkeypatch.setattr(ruling.secrets, 'choice', draws.append)
    setup = _se(created, admin, users)
    match = setup.semis[0]
    tournament_repository.set_tournament_status_flush(setup.id, status).unwrap()
    tournament_repository.commit_session()
    before = setup.snapshot()

    decided = _decide(setup, match.id, setup.sides(match.id)[0])
    drawn = ruling.draw_random_winner(match.id, admin.id)
    flushed = ruling.decide_match_flush(
        match.id,
        admin.id,
        kind=RulingKind.DEFWIN,
        subject_id=setup.sides(match.id)[0],
    )
    tournament_repository.rollback_session()

    error = tournament_match_service.RESULT_STATUS_ERROR
    assert decided.unwrap_err() == error
    assert drawn.unwrap_err() == error
    assert flushed.unwrap_err() == error
    assert setup.snapshot() == before
    assert draws == []


# -------------------------------------------------------------------- #
# the draw


def test_random_winner_uses_secrets_and_logs_both_candidates(
    party, created, admin, users, confirmed_events, monkeypatch
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    candidates = sorted(setup.sides(match.id), key=str)
    calls = []

    def choice(sequence):
        calls.append(list(sequence))
        return sequence[-1]

    monkeypatch.setattr(ruling.secrets, 'choice', choice)

    result = ruling.draw_random_winner(match.id, admin.id)

    assert result.unwrap() == candidates[1]
    assert calls == [candidates]
    assert setup.scores(match.id) == {candidates[1]: 1, candidates[0]: 0}
    assert setup.comments(match.id) == []
    decision = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert decision.kind is RulingKind.RANDOM_DEFWIN
    assert decision.subject_participant_id == candidates[1]
    assert decision.subject_name == setup.name_of(candidates[1])
    assert decision.public_text is None
    (entry,) = setup.entries('match-ruling-created')
    assert entry.data == {
        'match_id': str(match.id),
        'kind': 'random_defwin',
        'reason': None,
        'public_text': None,
        'sides': [str(c) for c in candidates],
        'candidates': [str(c) for c in candidates],
        'winner': str(candidates[1]),
    }
    (event,) = confirmed_events
    assert event.winner_participant_id == candidates[1]


def test_draw_can_pick_either_side(party, created, admin, users):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    sides = setup.sides(match.id)

    winner = ruling.draw_random_winner(match.id, admin.id).unwrap()

    assert winner in sides
    assert setup.scores(match.id)[winner] == 1


# -------------------------------------------------------------------- #
# refusals


def _ffa(created, admin, users):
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
    _start(setup)
    return setup


def _released_group(created, admin, users):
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
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    tournament_match_service.generate_round_robin_bracket(setup.id).unwrap()
    _start(setup)
    tournament_repository.set_playoff_release(
        setup.id,
        released_at=datetime.now(UTC).replace(tzinfo=None),
        released_by=admin.id,
    )
    tournament_repository.commit_session()
    return setup


def test_refused_for_ffa_bye_confirmed_and_released_phase1(
    party, created, admin, users, monkeypatch
):
    draws = []
    monkeypatch.setattr(ruling.secrets, 'choice', draws.append)
    ffa = _ffa(created, admin, users)
    byes = _se(created, admin, users, players=3)
    (bye,) = [
        m for m in byes.matches if m.round == 0 and len(byes.sides(m.id)) == 1
    ]
    confirmed = _se(created, admin, users)
    played = confirmed.semis[0]
    confirmed.play(played.id)
    released = _released_group(created, admin, users)
    cases = [
        (
            ffa,
            ffa.matches[0].id,
            tournament_match_service.PLACEMENT_FORMAT_CONFIRM_ERROR,
        ),
        (byes, bye.id, ruling.TWO_SIDES_ERROR),
        (confirmed, played.id, 'Match is already confirmed.'),
        (
            released,
            released.matches[0].id,
            tournament_match_service.PHASE1_LOCKED_ERROR,
        ),
    ]

    for setup, match_id, error in cases:
        before = setup.snapshot()

        decided = _decide(setup, match_id, setup.sides(match_id)[0])
        drawn = ruling.draw_random_winner(match_id, admin.id)

        assert decided.unwrap_err() == error
        assert drawn.unwrap_err() == error
        assert setup.snapshot() == before
    assert draws == []


# -------------------------------------------------------------------- #
# completion and coins


def _balances(users):
    balances = tournament_coin_service.get_balances(
        PARTY_ID, [u.id for u in users[:4]]
    )
    return [(balances[u.id].bound, balances[u.id].free) for u in users[:4]]


def _coins_up_to_the_end(created, admin, users, finish):
    setup = _se(created, admin, users, coins=4)
    for match in setup.semis:
        setup.play(match.id)
    final = setup.final
    before = _balances(users)
    winner = sorted(setup.sides(final.id), key=str)[0]
    finish(setup, final.id, winner)
    return setup, winner, before, _balances(users)


def test_defwin_in_final_completes_tournament(party, created, admin, users):
    settings = tournament_coin_service.set_party_coin_settings(
        PARTY_ID,
        enabled=True,
        default_coins=10,
        expected_revision=0,
        confirm_overbook=False,
        initiator=admin,
    )
    assert settings.is_ok(), settings.unwrap_err()

    def normal(setup, match_id, winner):
        loser = next(s for s in setup.sides(match_id) if s != winner)
        setup.play(match_id, {winner: 3, loser: 1})

    def defwin(setup, match_id, winner):
        _decide(setup, match_id, winner).unwrap()

    played, _, before_played, after_played = _coins_up_to_the_end(
        created, admin, users, normal
    )
    decided, winner, before_decided, after_decided = _coins_up_to_the_end(
        created, admin, users, defwin
    )

    assert decided.tournament.tournament_status == TournamentStatus.COMPLETED
    assert decided.tournament.winner_participant_id == winner
    assert played.tournament.tournament_status == TournamentStatus.COMPLETED
    assert before_decided == before_played
    assert after_decided == after_played
    # The final still held coins, so the decision is what freed them.
    assert any(bound for bound, _ in before_decided)
    assert after_decided == [(0, 10)] * 4


# -------------------------------------------------------------------- #
# closing


def _correct(setup, match_id, scores):
    result = tournament_match_service.correct_match_result(
        match_id,
        setup.admin.id,
        reason='wrong',
        corrected_scores=scores,
        ack_critical=True,
    )
    assert result.is_ok(), result.unwrap_err()


def test_correction_and_cascade_close_the_ruling(party, created, admin, users):
    superseded = [('defwin', 'superseded', admin.id)]

    # Same winner: the scores are written in place.
    in_place = _se(created, admin, users)
    match = in_place.semis[0]
    winner, loser = in_place.sides(match.id)
    _decide(in_place, match.id, winner).unwrap()
    _correct(in_place, match.id, {winner: 5, loser: 2})
    assert in_place.match(match.id).confirmed_by == admin.id
    assert in_place.rulings(match.id) == superseded

    # Swapped winner: retraction and a new result.
    swapped = _se(created, admin, users)
    match = swapped.semis[0]
    winner, loser = swapped.sides(match.id)
    _decide(swapped, match.id, winner).unwrap()
    _correct(swapped, match.id, {winner: 2, loser: 5})
    assert swapped.scores(match.id) == {winner: 2, loser: 5}
    assert swapped.rulings(match.id) == superseded

    # Cascade: taking back a semi-final also takes back the decided final.
    cascade = _se(created, admin, users)
    first, second = cascade.semis
    _decide(cascade, first.id, cascade.sides(first.id)[0]).unwrap()
    cascade.play(second.id)
    final = cascade.final
    _decide(cascade, final.id, cascade.sides(final.id)[0]).unwrap()
    dispute = tournament_ruling_repository.create_ruling_flush(
        NewRuling(
            tournament_id=cascade.id,
            match_id=final.id,
            kind=RulingKind.DISPUTE,
            subject_name='x',
            created_by=admin.id,
        )
    )
    tournament_repository.commit_session()
    assert dispute.is_open

    tournament_match_service.unconfirm_match(
        first.id, admin.id, reason='wrong'
    ).unwrap()

    assert cascade.match(final.id).confirmed_by is None
    assert cascade.rulings(first.id) == superseded
    assert sorted(cascade.rulings(final.id)) == [
        ('defwin', DisputeResolution.SUPERSEDED.value, admin.id),
        ('dispute', DisputeResolution.SUPERSEDED.value, admin.id),
    ]


@pytest.mark.parametrize('terminal', [True, False])
def test_a_real_one_to_nil_replaces_the_decision(
    party, created, admin, users, terminal
):
    setup = _se(created, admin, users)
    if terminal:
        for semi in setup.semis:
            setup.play(semi.id)
    match = setup.final if terminal else setup.semis[0]
    winner, loser = setup.sides(match.id)
    _decide(setup, match.id, winner).unwrap()
    scores = {winner: 1, loser: 0}
    assert setup.scores(match.id) == scores

    _correct(setup, match.id, scores)

    assert setup.scores(match.id) == scores
    assert setup.match(match.id).confirmed_by == admin.id
    assert setup.rulings(match.id) == [('defwin', 'superseded', admin.id)]

    # It is a played result now, so the same scores change nothing.
    again = tournament_match_service.correct_match_result(
        match.id,
        admin.id,
        reason='wrong',
        corrected_scores=scores,
        ack_critical=True,
    )
    assert again.unwrap_err().startswith('The submitted scores are identical')


def test_a_retracted_match_can_be_decided_again(party, created, admin, users):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    first, second = setup.sides(match.id)
    _decide(setup, match.id, first).unwrap()
    tournament_match_service.unconfirm_match(
        match.id, admin.id, reason='wrong'
    ).unwrap()

    _decide(setup, match.id, second).unwrap()

    assert setup.rulings(match.id) == [
        ('defwin', 'superseded', admin.id),
        ('defwin', None, None),
    ]
    decision = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert decision.subject_participant_id == second


# -------------------------------------------------------------------- #
# the flush-only path and the engine parameter


def test_decision_flush_leaves_the_transaction_to_the_caller(
    party, created, admin, users, confirmed_events
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    winner = setup.sides(match.id)[0]
    before = setup.snapshot()

    def flush():
        return ruling.decide_match_flush(
            match.id,
            admin.id,
            kind=RulingKind.DEFWIN,
            subject_id=winner,
            public_text='Left early.',
        )

    decision = flush().unwrap()
    assert decision.winner_id == winner
    assert decision.match_id == match.id
    assert decision.tournament_id == setup.id
    # The owner of the commit reconciles timing with this time.
    assert decision.changed_at is not None
    assert confirmed_events == []
    tournament_repository.rollback_session()
    assert setup.snapshot() == before

    decision = flush().unwrap()
    tournament_repository.commit_session()

    db.session.rollback()
    assert setup.match(match.id).confirmed_by == admin.id
    assert setup.match(match.id).confirmed_at == decision.changed_at
    assert setup.rulings(match.id) == [('defwin', None, None)]
    assert setup.comments(match.id) == []
    assert len(setup.entries('match-ruling-created')) == 1
    # The owner of the commit sends the events.
    assert confirmed_events == []
    assert decision.confirmation[0].match_id == match.id
    assert decision.confirmation[0].winner_participant_id == winner


def test_confirm_with_a_ruling_stores_it_instead_of_the_result_entry(
    party, created, admin, users
):
    setup = _se(created, admin, users)
    match = setup.semis[0]
    winner, loser = setup.sides(match.id)

    result = tournament_match_service.admin_set_and_confirm_match(
        match.id,
        admin.id,
        {winner: 1, loser: 0},
        ruling=NewRuling(
            tournament_id=setup.id,
            match_id=match.id,
            kind=RulingKind.DEFWIN,
            subject_name='x',
            created_by=admin.id,
        ),
    )

    assert result.is_ok(), result.unwrap_err()
    assert setup.rulings(match.id) == [('defwin', None, None)]
    assert len(setup.entries('match-ruling-created')) == 1
    assert setup.entries('match-result-entered') == []
