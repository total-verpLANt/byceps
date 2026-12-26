"""
tests.integration.services.lan_tournament.test_result_status_guard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Results change only in a running or completed tournament, and a
tournament completes only while it runs.
"""

from dataclasses import dataclass
from itertools import count
from typing import Any

import pytest
from sqlalchemy import text

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import log_in_user


PARTY_ID = PartyID('lan-party-2026-result-status')
ADMIN_URL = 'http://admin.acmecon.test/lan-tournaments'

STATUS_ERROR = tournament_match_service.RESULT_STATUS_ERROR
NOT_RUNNING_ERROR = 'Tournament is not in progress.'

CLOSED_STATUSES = [
    TournamentStatus.REGISTRATION_CLOSED,
    TournamentStatus.PAUSED,
    TournamentStatus.CANCELLED,
]

_names = count()


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party 2026 Result Status')


@pytest.fixture(scope='module')
def ticketed(make_user, make_ticket_category, party):
    category = make_ticket_category(party.id, 'Result Status Entry')
    users = [make_user(f'ResultStatus{i:02d}') for i in range(4)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
    return users


@pytest.fixture(scope='module')
def admin(make_user):
    return make_user('ResultStatusAdmin')


@pytest.fixture(scope='module')
def admin_client(make_admin, make_client, admin_app):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.view',
            'lan_tournament.administrate',
            'lan_tournament.update',
        },
        'ResultStatusOrga',
    )
    log_in_user(user.id)
    return make_client(admin_app, user_id=user.id)


@pytest.fixture
def completed_events():
    received = []

    def handler(sender, *, event=None, **kwargs):
        received.append(event)

    signals.tournament_completed.connect(handler)
    yield received
    signals.tournament_completed.disconnect(handler)


@dataclass
class Setup:
    id: Any
    admin: Any
    users: list

    @property
    def tournament(self):
        return tournament_service.get_tournament(self.id)

    @property
    def status(self):
        return self.tournament.tournament_status

    @property
    def champion(self):
        return self.tournament.winner_participant_id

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

    @property
    def third_place(self):
        (p3,) = [m for m in self.matches if m.bracket == Bracket.THIRD_PLACE]
        return p3

    def sides(self, match):
        return [
            c.participant_id
            for c in tournament_match_service.get_contestants_for_match(
                match.id
            )
        ]

    def scores(self, match, winner=None):
        ids = self.sides(match)
        winner = winner or ids[0]
        return {i: 10 if i == winner else 1 for i in ids}

    def user_of(self, participant_id):
        (user_id,) = [
            p.user_id
            for p in tournament_repository.get_participants_for_tournament(
                self.id
            )
            if p.id == participant_id
        ]
        return user_id

    def play(self, match, winner=None):
        scores = self.scores(match, winner)
        tournament_match_service.admin_set_and_confirm_match(
            match.id, self.admin.id, scores
        ).unwrap()
        return max(scores, key=scores.get)

    def move_to(self, status):
        tournament_service.change_status(self.id, status).unwrap()

    def force_status(self, status):
        """Write the status, also where no transition leads to it."""
        tournament_repository.set_tournament_status_flush(
            self.id, status
        ).unwrap()
        tournament_repository.commit_session()

    def remove(self, participant_id):
        tournament_participant_service.admin_remove_participant(
            self.id, participant_id, initiator=self.admin
        ).unwrap()

    def snapshot(self):
        """Return everything a result writer could change."""
        db.session.rollback()
        tournament = self.tournament
        return (
            tournament.tournament_status,
            tournament.winner_participant_id,
            [
                (
                    m.id,
                    m.confirmed_by,
                    sorted(
                        (
                            str(c.participant_id),
                            c.score,
                            c.placement,
                            c.points,
                        )
                        for c in (
                            tournament_match_service.get_contestants_for_match(
                                m.id
                            )
                        )
                    ),
                    len(tournament_match_service.get_comments_from_match(m.id)),
                )
                for m in self.matches
            ],
            len(tournament_log_service.get_entries_for_tournament(self.id)),
        )


def _create(ticketed, admin, players, **settings):
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Result status {next(_names)}',
        contestant_type=ContestantType.SOLO,
        max_players=8,
        **settings,
    ).unwrap()
    setup = Setup(tournament.id, admin, ticketed)
    setup.move_to(TournamentStatus.REGISTRATION_OPEN)
    for user in ticketed[:players]:
        tournament_participant_service.join_tournament(
            tournament.id, user.id
        ).unwrap()
    setup.move_to(TournamentStatus.REGISTRATION_CLOSED)
    return setup


def _se(ticketed, admin, players=4):
    setup = _create(
        ticketed,
        admin,
        players,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    tournament_match_service.generate_single_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    setup.move_to(TournamentStatus.ONGOING)
    return setup


def _de(ticketed, admin, *, use_bracket_reset=False):
    setup = _create(
        ticketed,
        admin,
        4,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        use_bracket_reset=use_bracket_reset,
    )
    tournament_match_service.generate_double_elimination_bracket(
        setup.id, initiator_id=admin.id
    ).unwrap()
    setup.move_to(TournamentStatus.ONGOING)
    return setup


def _ffa(ticketed, admin):
    """A running FFA tournament with its single, deciding lobby."""
    setup = _create(
        ticketed,
        admin,
        4,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        group_size_min=2,
        group_size_max=4,
        advancement_count=2,
        point_table=[10, 6, 3, 1],
    )
    tournament_match_service.generate_ffa_round(
        setup.id, initiator_id=admin.id
    ).unwrap()
    setup.move_to(TournamentStatus.ONGOING)
    return setup


def _placements(setup, match):
    return {str(cid): n for n, cid in enumerate(setup.sides(match), 1)}


def _play_up_to_grand_final(setup):
    for _ in range(20):
        playable = [
            m
            for m in setup.matches
            if m.confirmed_by is None
            and m.bracket != Bracket.GRAND_FINAL
            and len(setup.sides(m)) == 2
        ]
        if not playable:
            break
        setup.play(playable[0])
    (grand_final,) = [
        m for m in setup.matches if m.bracket == Bracket.GRAND_FINAL
    ]
    return grand_final


# -------------------------------------------------------------------- #
# entry points


def _enter_and_confirm(setup, match):
    return tournament_match_service.admin_set_and_confirm_match(
        match.id, setup.admin.id, setup.scores(match), confirmation_comment='x'
    )


def _confirm(setup, match):
    return tournament_match_service.confirm_match(match.id, setup.admin.id)


def _participant_scores(setup, match):
    winner, loser = setup.sides(match)
    return tournament_match_service.set_match_scores(
        match.id, setup.user_of(loser), {winner: 10, loser: 1}
    )


def _set_score(setup, match):
    return tournament_match_service.set_score(
        match.id, setup.sides(match)[0], 5
    )


def _set_score_by_participant(setup, match):
    mine = setup.sides(match)[0]
    return tournament_match_service.set_score_by_participant(
        match.id, setup.user_of(mine), mine, 5
    )


def _retract(setup, match):
    return tournament_match_service.unconfirm_match(
        match.id, setup.admin.id, reason='wrong'
    )


def _correct(setup, match):
    first, second = setup.sides(match)
    return tournament_match_service.correct_match_result(
        match.id,
        setup.admin.id,
        reason='wrong',
        corrected_scores={first: 1, second: 10},
        ack_critical=True,
    )


def _unplayed(ticketed, admin):
    setup = _se(ticketed, admin)
    return setup, setup.semis[0]


def _scored(ticketed, admin):
    setup, match = _unplayed(ticketed, admin)
    for cid, score in setup.scores(match).items():
        tournament_match_service.set_score(match.id, cid, score).unwrap()
    return setup, match


def _played(ticketed, admin):
    setup, match = _unplayed(ticketed, admin)
    setup.play(match)
    return setup, match


BRACKET_WRITERS = [
    ('admin_set_and_confirm', _unplayed, _enter_and_confirm, STATUS_ERROR),
    ('confirm', _scored, _confirm, STATUS_ERROR),
    ('set_match_scores', _unplayed, _participant_scores, NOT_RUNNING_ERROR),
    ('set_score', _unplayed, _set_score, STATUS_ERROR),
    (
        'set_score_by_participant',
        _unplayed,
        _set_score_by_participant,
        NOT_RUNNING_ERROR,
    ),
    ('unconfirm', _played, _retract, STATUS_ERROR),
    ('correct', _played, _correct, STATUS_ERROR),
]


@pytest.mark.parametrize('status', CLOSED_STATUSES, ids=lambda s: s.name)
@pytest.mark.parametrize(
    ('prepare', 'write', 'error'),
    [case[1:] for case in BRACKET_WRITERS],
    ids=[case[0] for case in BRACKET_WRITERS],
)
def test_bracket_writer_is_refused(
    party, ticketed, admin, prepare, write, error, status
):
    setup, match = prepare(ticketed, admin)
    setup.force_status(status)
    before = setup.snapshot()

    result = write(setup, match)

    assert result.is_err()
    assert result.unwrap_err() == error
    assert setup.snapshot() == before


def _ffa_unplaced(ticketed, admin):
    setup = _ffa(ticketed, admin)
    return setup, setup.matches[0]


def _ffa_placed(ticketed, admin):
    setup, match = _ffa_unplaced(ticketed, admin)
    tournament_match_service.set_ffa_placements(
        match.id, _placements(setup, match)
    ).unwrap()
    return setup, match


def _ffa_played(ticketed, admin):
    setup, match = _ffa_placed(ticketed, admin)
    tournament_match_service.confirm_ffa_match(match.id, admin.id).unwrap()
    return setup, match


FFA_WRITERS = [
    (
        'set_placements',
        _ffa_unplaced,
        lambda s, m: tournament_match_service.set_ffa_placements(
            m.id, _placements(s, m)
        ),
    ),
    (
        'confirm_ffa',
        _ffa_placed,
        lambda s, m: tournament_match_service.confirm_ffa_match(
            m.id, s.admin.id, confirmation_comment='x'
        ),
    ),
    (
        'set_and_confirm_ffa',
        _ffa_unplaced,
        lambda s, m: tournament_match_service.set_and_confirm_ffa_match(
            m.id, _placements(s, m), s.admin.id, confirmation_comment='x'
        ),
    ),
    ('unconfirm_ffa', _ffa_played, _retract),
]


@pytest.mark.parametrize('status', CLOSED_STATUSES, ids=lambda s: s.name)
@pytest.mark.parametrize(
    ('prepare', 'write'),
    [case[1:] for case in FFA_WRITERS],
    ids=[case[0] for case in FFA_WRITERS],
)
def test_ffa_writer_is_refused(party, ticketed, admin, prepare, write, status):
    setup, match = prepare(ticketed, admin)
    setup.force_status(status)
    before = setup.snapshot()

    result = write(setup, match)

    assert result.is_err()
    assert result.unwrap_err() == STATUS_ERROR
    assert setup.snapshot() == before


@pytest.mark.parametrize(
    'write', [_enter_and_confirm, _participant_scores, _set_score]
)
def test_status_is_read_under_the_lock(
    party, ticketed, admin, monkeypatch, write
):
    """A pause committing while the writer waits for the lock is seen."""
    setup, match = _unplayed(ticketed, admin)
    lock = tournament_repository.lock_tournament_for_update
    # A strong reference keeps the row in the identity map.
    stale = db.session.get(DbTournament, setup.id)
    paused = []

    def pause_then_lock(tournament_id):
        if not paused:
            paused.append(True)
            with db.engine.begin() as connection:
                connection.execute(
                    text(
                        'UPDATE lan_tournaments SET tournament_status = '
                        "'PAUSED' WHERE id = :id"
                    ),
                    {'id': setup.id},
                )
        lock(tournament_id)

    monkeypatch.setattr(
        tournament_repository, 'lock_tournament_for_update', pause_then_lock
    )

    result = write(setup, match)

    assert paused and stale is not None
    assert result.is_err()
    assert setup.status is TournamentStatus.PAUSED
    assert setup.tournament.winner_participant_id is None
    assert [c for c in setup.snapshot()[2] if c[0] == match.id][0][1] is None


def test_ongoing_and_completed_allow_results(party, ticketed, admin):
    setup = _se(ticketed, admin)
    for semi in setup.semis:
        setup.play(semi)
    champion = setup.play(setup.final)
    assert setup.status is TournamentStatus.COMPLETED

    # The game for third place is still open.
    bronze = setup.play(setup.third_place)
    assert setup.champion == champion

    # Corrections work in a completed tournament.
    other = [i for i in setup.sides(setup.third_place) if i != bronze][0]
    tournament_match_service.correct_match_result(
        setup.third_place.id,
        admin.id,
        reason='swapped',
        corrected_scores={bronze: 1, other: 10},
    ).unwrap()
    assert setup.status is TournamentStatus.COMPLETED

    # Correcting the final replaces the champion.
    runner_up = [i for i in setup.sides(setup.final) if i != champion][0]
    tournament_match_service.correct_match_result(
        setup.final.id,
        admin.id,
        reason='swapped',
        corrected_scores={champion: 1, runner_up: 10},
    ).unwrap()
    assert setup.status is TournamentStatus.COMPLETED
    assert setup.champion == runner_up


def test_late_final_stores_the_champion(party, ticketed, admin):
    setup = _se(ticketed, admin)
    for semi in setup.semis:
        setup.play(semi)
    tournament_service.change_status(
        setup.id, TournamentStatus.COMPLETED, ack_open_matches=True
    ).unwrap()
    assert setup.champion is None

    champion = setup.play(setup.final)

    assert setup.status is TournamentStatus.COMPLETED
    assert setup.champion == champion


# -------------------------------------------------------------------- #
# walkovers while paused


def _pause_remove_resume(setup, leaving, completed_events):
    """Remove contestants while paused; only the resume may complete."""
    setup.move_to(TournamentStatus.PAUSED)
    for participant_id in leaving:
        setup.remove(participant_id)

    assert setup.status is TournamentStatus.PAUSED
    assert setup.champion is None
    assert completed_events == []

    setup.move_to(TournamentStatus.ONGOING)


def _assert_completed(setup, champion, completed_events):
    assert setup.status is TournamentStatus.COMPLETED
    assert setup.champion == champion
    (event,) = completed_events
    assert event.winner_participant_id == champion


def test_se_walkover_while_paused_completes_on_resume(
    party, ticketed, admin, completed_events
):
    setup = _se(ticketed, admin)
    for semi in setup.semis:
        setup.play(semi)
    champion, leaving = setup.sides(setup.final)

    _pause_remove_resume(setup, [leaving], completed_events)

    _assert_completed(setup, champion, completed_events)


def test_three_player_walkover_while_paused_completes_on_resume(
    party, ticketed, admin, completed_events
):
    """With no opponent for places 2 and 3, the final's winner is crowned."""
    setup = _se(ticketed, admin, players=3)
    (semi,) = [m for m in setup.semis if len(setup.sides(m)) == 2]
    winner = setup.play(semi)
    (loser,) = [i for i in setup.sides(semi) if i != winner]
    champion = setup.play(setup.final)
    assert setup.status is TournamentStatus.ONGOING

    _pause_remove_resume(setup, [loser], completed_events)

    _assert_completed(setup, champion, completed_events)


def test_de_walkover_while_paused_completes_on_resume(
    party, ticketed, admin, completed_events
):
    setup = _de(ticketed, admin)
    grand_final = _play_up_to_grand_final(setup)
    champion, leaving = setup.sides(grand_final)

    _pause_remove_resume(setup, [leaving], completed_events)

    _assert_completed(setup, champion, completed_events)


def test_de_bracket_reset_walkover_while_paused_completes_on_resume(
    party, ticketed, admin, completed_events
):
    setup = _de(ticketed, admin, use_bracket_reset=True)
    grand_final = _play_up_to_grand_final(setup)
    # The losers bracket champion takes the second slot.
    setup.play(grand_final, winner=setup.sides(grand_final)[1])
    (reset,) = [
        m
        for m in setup.matches
        if m.bracket == Bracket.GRAND_FINAL and m.id != grand_final.id
    ]
    champion, leaving = setup.sides(reset)

    _pause_remove_resume(setup, [leaving], completed_events)

    _assert_completed(setup, champion, completed_events)


def test_ffa_walkover_while_paused_completes_on_resume(
    party, ticketed, admin, completed_events
):
    setup = _ffa(ticketed, admin)
    champion, *leaving = setup.sides(setup.matches[0])

    _pause_remove_resume(setup, leaving, completed_events)

    _assert_completed(setup, champion, completed_events)


def test_resume_without_a_decided_final_stays_ongoing(
    party, ticketed, admin, completed_events
):
    setup = _se(ticketed, admin)
    for semi in setup.semis:
        setup.play(semi)

    setup.move_to(TournamentStatus.PAUSED)
    setup.move_to(TournamentStatus.ONGOING)

    assert setup.status is TournamentStatus.ONGOING
    assert setup.champion is None
    assert completed_events == []


@pytest.mark.parametrize('status', CLOSED_STATUSES, ids=lambda s: s.name)
def test_auto_completion_needs_a_running_tournament(
    party, ticketed, admin, status
):
    setup = _se(ticketed, admin)
    for semi in setup.semis:
        setup.play(semi)
    final = setup.final
    setup.force_status(status)
    winner = tournament_match_service.get_contestants_for_match(final.id)[0]

    completed = tournament_match_service._try_auto_complete_tournament(
        final, setup.tournament, winner
    )
    tournament_repository.commit_session()

    assert completed.unwrap() is False
    assert setup.status is status
    assert setup.champion is None


# -------------------------------------------------------------------- #
# admin match page


def _page(client, match):
    response = client.get(f'{ADMIN_URL}/matches/{match.id}')
    assert response.status_code == 200
    return response.get_data(as_text=True)


RESULT_CONTROLS = {
    'unplayed': (_unplayed, ['/confirm_with_scores', "name='score_"]),
    'played': (_played, ['/correct_result']),
    'ffa_unplayed': (_ffa_unplaced, ['/set_ffa_placements', '/confirm_ffa']),
    'ffa_played': (_ffa_played, ['/unconfirm']),
}


@pytest.mark.parametrize('case', RESULT_CONTROLS)
def test_admin_page_hides_result_controls(
    party, ticketed, admin, admin_client, case
):
    prepare, controls = RESULT_CONTROLS[case]
    setup, match = prepare(ticketed, admin)

    html = _page(admin_client, match)
    for control in controls:
        assert control in html

    for status in CLOSED_STATUSES:
        setup.force_status(status)

        html = _page(admin_client, match)

        for control in controls:
            assert control not in html, status
        assert 'notification color-info' in html
