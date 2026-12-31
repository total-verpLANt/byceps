"""
tests.integration.services.lan_tournament.test_tmt2_flow
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Automatic matches from "both ready" to "winner advanced", with the
simulator, the real signals and the queued jobs.
"""

from datetime import datetime, timedelta, UTC
from random import Random
from uuid import UUID

import pytest
from sqlalchemy import select, update

from byceps.database import db
from byceps.services.lan_tournament import (
    notification_handlers,
    signals,
    tmt2_simulator,
    tournament_dispute_service as dispute,
    tournament_match_service,
    tournament_participant_service,
    tournament_readiness_service,
    tournament_repository,
    tournament_service,
    tournament_tmt2_mail_service,
    tournament_tmt2_reconcile_service as reconciler,
    tournament_tmt2_repository as repository,
    tournament_tmt2_session_service as service,
    tournament_tmt2_settings_service as settings_service,
)
from byceps.services.lan_tournament.dbmodels.tmt2 import DbTmt2Session
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2Problem,
    Tmt2State,
)
from byceps.services.lan_tournament.models.tournament_details import (
    SeriesScore,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

POOL = (
    'de_ancient, de_anubis, de_dust2, de_inferno, de_mirage, de_nuke, de_train'
)
A, B = MatchSide.A, MatchSide.B
RNG = Random(19)  # noqa: S311


class FakeQueue:
    """Collect jobs; `pump` runs them as a worker would."""

    def __init__(self):
        self.now = []
        self.later = []

    def enqueue(self, func, *args):
        self.now.append((func, args))

    def enqueue_at(self, at, func, *args):
        self.later.append((func.__name__, args, at))

    def pump(self):
        for _ in range(100):
            if not self.now:
                return
            func, args = self.now.pop(0)
            func(*args)
            db.session.rollback()
        raise AssertionError('The jobs do not come to an end.')


@pytest.fixture(scope='module', autouse=True)
def connected(admin_app):
    notification_handlers.enable_match_notifications()


@pytest.fixture(autouse=True)
def queue(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(reconciler, 'jobqueue', fake)
    return fake


@pytest.fixture(autouse=True)
def mails(monkeypatch):
    sent = []
    for name in (
        'send_veto_open',
        'send_confirm_ready',
        'send_server_ready',
        'send_orga_needed',
    ):
        monkeypatch.setattr(
            tournament_tmt2_mail_service,
            name,
            lambda session, name=name: sent.append((name, session.match_id)),
        )
    return sent


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Tmt2Flow{i}') for i in range(4)]


@pytest.fixture(scope='module')
def bot(make_user):
    return make_user('Tmt2FlowBot')


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user('Tmt2FlowOrga')


class World:
    def __init__(self, party, category, users, bot, orga, queue):
        self.party = party
        self.category = category
        self.users = users
        self.bot = bot
        self.orga = orga
        self.queue = queue
        self.ticketed = False
        self.servers(4)

    # -- setup --

    def servers(self, count):
        settings_service.save_sim_flow(
            self.party.id,
            server_count=count,
            auto=False,
            initiator_id=self.bot.id,
        ).unwrap()

    def tournament(
        self,
        *,
        elimination=EliminationMode.SINGLE_ELIMINATION,
        players=4,
        **details,
    ):
        values = {
            'tmt2_enabled': True,
            'map_pool': POOL,
            'map_veto': True,
            'best_of': 1,
        } | details
        tournament, _ = tournament_service.create_tournament(
            self.party.id,
            f'TMT2 flow {generate_uuid7()}',
            game_format=GameFormat.ONE_V_ONE,
            elimination_mode=elimination,
            contestant_type=ContestantType.SOLO,
            max_players=8,
            details=TournamentDetails(**values),
        ).unwrap()
        self._status(tournament.id, TournamentStatus.REGISTRATION_OPEN)
        for user in self.users[:players]:
            if not self.ticketed:
                ticket_creation_service.create_ticket(
                    self.category, user, user=user
                )
            tournament_participant_service.join_tournament(
                tournament.id, user.id
            ).unwrap()
        self.ticketed = True
        self._status(tournament.id, TournamentStatus.REGISTRATION_CLOSED)
        generate = {
            EliminationMode.SINGLE_ELIMINATION: (
                tournament_match_service.generate_single_elimination_bracket
            ),
            EliminationMode.DOUBLE_ELIMINATION: (
                tournament_match_service.generate_double_elimination_bracket
            ),
            EliminationMode.ROUND_ROBIN: (
                tournament_match_service.generate_round_robin_bracket
            ),
        }[elimination]
        generate(tournament.id).unwrap()
        self._status(tournament.id, TournamentStatus.ONGOING)
        return tournament

    def _status(self, tournament_id, status):
        tournament_service.change_status(tournament_id, status).unwrap()

    # -- reading --

    def match(self, match_id):
        return tournament_repository.find_match_fresh(match_id)

    def matches(self, tournament):
        return tournament_repository.get_matches_for_tournament_ordered_fresh(
            tournament.id
        )

    def rows(self, match_id):
        return tournament_repository.get_contestants_for_match(match_id)

    def playable(self, tournament):
        return [
            m
            for m in self.matches(tournament)
            if m.confirmed_by is None and len(self.rows(m.id)) == 2
        ]

    def session(self, match_id):
        db.session.rollback()
        found = repository.get_session_revisions([match_id]).get(match_id)
        return None if found is None else repository.find_session(found[0])

    def captain(self, match_id, side):
        pairing = tournament_repository.get_match_pairing(match_id)
        identity = pairing.side_a if side == A else pairing.side_b
        participant = tournament_repository.find_participant(identity.id)
        return participant.user_id

    def identity(self, session, side):
        row_id = (
            session.contestant_a_id if side == A else session.contestant_b_id
        )
        return next(
            r.participant_id
            for r in self.rows(session.match_id)
            if r.id == row_id
        )

    def running(self):
        matches = tmt2_simulator.get_matches(self.party.id)
        db.session.rollback()
        return [
            str(m.id)
            for m in matches
            if not m.is_stopped and m.state != 'FINISHED'
        ]

    def audit(self, tournament, event_type):
        rows = db.session.scalars(
            select(DbTournamentLogEntry)
            .filter_by(tournament_id=tournament.id, event_type=event_type)
            .order_by(DbTournamentLogEntry.occurred_at)
        ).all()
        return [(r.initiator_id, r.data) for r in rows]

    # -- what the players, the jobs and the servers do --

    def claim(self, match_id, side):
        match = self.match(match_id)
        change = tournament_readiness_service.claim_ready_flush(
            match.id,
            side,
            self.captain(match_id, side),
            expected_pairing_generation=match.pairing_generation,
            expected_readiness_revision=match.readiness_revision,
        ).unwrap()
        db.session.commit()
        tournament_readiness_service.dispatch_readiness_effects(change)

    def both_ready(self, match_id):
        self.claim(match_id, A)
        self.claim(match_id, B)
        self.queue.pump()
        return self.session(match_id)

    def veto(self, match_id):
        session = self.session(match_id)
        while session.state == Tmt2State.VETO:
            step = next(s for s in session.steps if s.map_name is None)
            taken = {s.map_name for s in session.steps}
            service.choose_map(
                match_id,
                step.side,
                next(m for m in session.map_pool if m not in taken),
                sum(s.map_name is not None for s in session.steps),
                self.captain(match_id, step.side),
            ).unwrap()
            session = self.session(match_id)
        self.queue.pump()

    def confirm(self, match_id, *sides):
        for side in sides or (A, B):
            service.confirm_ready(
                match_id, side, self.captain(match_id, side)
            ).unwrap()
        self.queue.pump()
        return self.session(match_id)

    def to_server(self, match_id):
        self.both_ready(match_id)
        self.veto(match_id)
        return self.confirm(match_id)

    def reconcile(self, match_id):
        reconciler.reconcile(self.session(match_id).id)
        self.queue.pump()
        return self.session(match_id)

    def play(self, match_id, *actions):
        """Act in the simulator; the next poll sees it."""
        session = self.session(match_id)
        for action in actions:
            tmt2_simulator.play(
                UUID(session.tmt_match_id),
                tmt2_simulator.SimAction[action],
                RNG,
                party_id=self.party.id,
            ).unwrap()
        db.session.rollback()
        return self.reconcile(match_id)

    def win(self, match_id, side=A):
        """Let `side` win the series on the assigned server."""
        session = self.session(match_id)
        needed = session.best_of // 2 + 1
        self.play(match_id, 'JOIN')
        return self.play(match_id, *[f'MAP_{side.value.upper()}'] * needed)

    def patch(self, match_id, **values):
        db.session.execute(
            update(DbTmt2Session)
            .filter_by(id=self.session(match_id).id)
            .values(**values)
        )
        db.session.commit()

    # -- the end of a match --

    def release_after_kick(self, match_id):
        """Release the server once TMT2 has had time to kick the players."""
        session = self.session(match_id)
        assert session.release_pending
        assert session.next_attempt_at > session.polled_at
        self.patch(match_id, next_attempt_at=None)
        return self.reconcile(match_id)

    def assert_entered(self, tournament, match_id, scores):
        """`scores` are those of side A and side B."""
        session = self.release_after_kick(match_id)
        assert session.state == Tmt2State.CLOSED, session
        assert session.closed_reason == 'result_entered'
        assert not session.release_pending

        match = self.match(match_id)
        assert match.confirmed_by == self.bot.id
        by_row = {r.id: r.score for r in self.rows(match_id)}
        assert (
            by_row[session.contestant_a_id],
            by_row[session.contestant_b_id],
        ) == scores

        entered = [
            (initiator, data)
            for initiator, data in self.audit(
                tournament, 'match-result-entered'
            )
            if data['match_id'] == str(match_id)
        ]
        assert len(entered) == 1
        assert entered[0][0] == self.bot.id
        assert entered[0][1]['automatic'] is True
        assert entered[0][1]['simulated'] is True
        assert session.tmt_match_id not in self.running()

        winner = self.identity(session, A if scores[0] > scores[1] else B)
        if match.next_match_id is not None:
            advanced = [
                r.participant_id for r in self.rows(match.next_match_id)
            ]
            assert winner in advanced
        return winner


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture
def world(make_party, brand, make_ticket_category, users, bot, orga, queue):
    token = generate_uuid7().hex[-12:]
    party = make_party(brand, PartyID(f'tmt2-flow-{token}'), f'Flow {token}')
    category = make_ticket_category(party.id, 'Flow entry')
    settings_service.save_settings(
        party.id,
        mode=Tmt2Mode.SIMULATOR,
        base_url=None,
        access_token=None,
        webhook_base_url=None,
        log_address=None,
        bot_user_id=bot.id,
        expected_revision=None,
        initiator_id=bot.id,
    ).unwrap()
    return World(party, category, users, bot, orga, queue)


# -- series lengths and veto --


@pytest.mark.parametrize(
    ('best_of', 'scores'),
    # fmt: off
    [
        (1, (13, 0)),
        (3, (2, 0)),
        (5, (3, 0)),
    ],
    # fmt: on
)
def test_series_from_ready_to_the_next_match(world, mails, best_of, scores):
    tournament = world.tournament(best_of=best_of)
    match = world.playable(tournament)[0]

    session = world.both_ready(match.id)
    assert session.state == Tmt2State.VETO
    assert session.best_of == best_of
    world.veto(match.id)
    session = world.confirm(match.id)

    assert session.state == Tmt2State.ASSIGNED
    assert len(world.running()) == 1
    world.win(match.id)

    world.assert_entered(tournament, match.id, scores)
    assert not world.running()
    assert [name for name, _ in mails] == [
        'send_veto_open',
        'send_confirm_ready',
        'send_server_ready',
    ]


def test_without_veto_the_maps_are_drawn(world):
    tournament = world.tournament(best_of=3, map_veto=False)
    match = world.playable(tournament)[0]

    session = world.both_ready(match.id)

    assert session.state == Tmt2State.READY_CHECK
    assert len(session.steps) == 3
    assert all(step.drawn for step in session.steps)
    assert world.confirm(match.id).state == Tmt2State.ASSIGNED
    world.win(match.id, B)
    world.assert_entered(tournament, match.id, (0, 2))


def test_veto_nobody_clicks_is_drawn_step_by_step(world, queue):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    session = world.both_ready(match.id)
    deadlines = [at for name, _, at in queue.later if name == 'reconcile']
    assert session.step_deadline.replace(tzinfo=None) in [
        at.replace(tzinfo=None) for at in deadlines
    ]

    for _ in range(len(session.map_pool)):
        if session.state != Tmt2State.VETO:
            break
        world.patch(match.id, step_deadline=_now() - timedelta(seconds=1))
        session = world.reconcile(match.id)

    assert session.state == Tmt2State.READY_CHECK
    assert all(s.drawn for s in session.steps if s.side is not None)
    assert world.confirm(match.id).state == Tmt2State.ASSIGNED
    world.win(match.id)
    world.assert_entered(tournament, match.id, (13, 0))


def test_side_that_never_confirms_alerts_the_orgas(world, mails):
    tournament = world.tournament(tmt2_ready_alert_minutes=1)
    match = world.playable(tournament)[0]
    world.both_ready(match.id)
    world.veto(match.id)
    session = world.confirm(match.id, A)
    assert session.state == Tmt2State.READY_CHECK
    assert session.problem is None

    world.patch(match.id, ready_check_since=_now() - timedelta(minutes=2))
    session = world.reconcile(match.id)
    session = world.reconcile(match.id)

    assert session.state == Tmt2State.READY_CHECK
    assert session.problem == Tmt2Problem.SIDE_NOT_READY
    assert [name for name, _ in mails].count('send_orga_needed') == 1
    assert not world.running()

    # The late side may still confirm.
    session = world.confirm(match.id, B)
    assert session.state == Tmt2State.ASSIGNED
    assert session.problem is None


# -- servers --


def test_queue_without_a_server_is_served_in_order(world, queue):
    world.servers(0)
    tournament = world.tournament()
    first, second = world.playable(tournament)
    assert world.to_server(first.id).state == Tmt2State.WAITING
    assert world.to_server(second.id).state == Tmt2State.WAITING

    world.servers(1)
    assert world.reconcile(second.id).state == Tmt2State.WAITING
    assert world.reconcile(first.id).state == Tmt2State.ASSIGNED
    assert world.reconcile(second.id).state == Tmt2State.WAITING

    world.win(first.id)
    world.assert_entered(tournament, first.id, (13, 0))

    # The freed server goes to the waiting match; the next tick sees to it.
    reconciler.tick(world.party.id)
    queue.pump()
    assert world.session(second.id).state == Tmt2State.ASSIGNED


def test_unready_before_the_start_gives_the_server_back(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    first = world.to_server(match.id)

    service.withdraw_ready(match.id, A, world.captain(match.id, A)).unwrap()
    world.queue.pump()
    released = world.session(match.id)

    assert released.state == Tmt2State.READY_CHECK
    assert released.tmt_match_id is None
    assert released.server_password is None
    assert released.steps == first.steps
    assert not world.running()

    again = world.confirm(match.id, A)
    assert again.state == Tmt2State.ASSIGNED
    assert again.tmt_match_id != first.tmt_match_id
    assert world.running() == [again.tmt_match_id]


def test_server_crash_replays_the_map(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    world.to_server(match.id)
    session = world.play(match.id, 'JOIN', 'ROUND_A', 'ROUND_A', 'ROUND_B')
    assert session.state == Tmt2State.LIVE
    assert (session.maps[0].score_a, session.maps[0].score_b) == (2, 1)

    session = world.play(match.id, 'CRASH')

    assert session.state == Tmt2State.LIVE
    assert (session.maps[0].score_a, session.maps[0].score_b) == (0, 0)
    world.play(match.id, 'JOIN', 'MAP_B')
    world.assert_entered(tournament, match.id, (0, 13))


def test_stopped_match_needs_the_orga_and_can_be_retried(world, mails):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    first = world.to_server(match.id)
    world.play(match.id, 'JOIN')

    session = world.play(match.id, 'STOP')

    assert session.state == Tmt2State.NEEDS_ORGA
    assert session.problem == Tmt2Problem.STOPPED
    assert [name for name, _ in mails].count('send_orga_needed') == 1
    assert world.match(match.id).confirmed_by is None

    service.retry(session.id, world.orga.id).unwrap()
    session = world.reconcile(match.id)

    assert session.state == Tmt2State.ASSIGNED
    assert session.tmt_match_id != first.tmt_match_id
    world.win(match.id)
    world.assert_entered(tournament, match.id, (13, 0))


def test_unclear_round_score_is_entered_with_one_click(world):
    tournament = world.tournament(
        best_of=3, tmt2_series_score=SeriesScore.ROUNDS
    )
    match = world.playable(tournament)[0]
    world.to_server(match.id)
    # 13:11, 3:13 and 13:11: side A wins the maps, side B the rounds.
    session = world.play(
        match.id,
        'JOIN',
        *['ROUND_B'] * 11,
        'MAP_A',
        *['ROUND_A'] * 3,
        'MAP_B',
        *['ROUND_B'] * 11,
        'MAP_A',
    )

    assert session.state == Tmt2State.NEEDS_ORGA
    assert session.problem == Tmt2Problem.UNCLEAR_RESULT
    assert world.match(match.id).confirmed_by is None

    service.accept_maps_score(session.id, world.orga.id).unwrap()
    world.queue.pump()

    session = world.release_after_kick(match.id)
    assert session.state == Tmt2State.CLOSED
    assert not session.release_pending
    assert world.match(match.id).confirmed_by == world.orga.id
    by_row = {r.id: r.score for r in world.rows(match.id)}
    assert by_row[session.contestant_a_id] == 2
    assert by_row[session.contestant_b_id] == 1
    assert len(world.audit(tournament, 'tmt2-accept-maps-score')) == 1
    (entry,) = world.audit(tournament, 'match-result-entered')
    assert entry[0] == world.orga.id
    assert 'automatic' not in entry[1]


# -- whole brackets --


def _play_out(world, tournament, pick_side):
    """Play every match on the connector until none is left."""
    played = []
    for _ in range(20):
        open_matches = world.playable(tournament)
        if not open_matches:
            return played
        match = open_matches[0]
        assert world.to_server(match.id).state == Tmt2State.ASSIGNED
        side = pick_side(world, match)
        world.win(match.id, side)
        world.assert_entered(
            tournament, match.id, (13, 0) if side == A else (0, 13)
        )
        played.append(world.match(match.id))
    raise AssertionError('The bracket does not end.')


def _status_of(tournament):
    return tournament_repository.get_tournament(tournament.id).tournament_status


def test_round_robin_is_played_out(world):
    tournament = world.tournament(elimination=EliminationMode.ROUND_ROBIN)

    played = _play_out(world, tournament, lambda w, m: A)

    assert len(played) == 6
    assert _status_of(tournament) == TournamentStatus.COMPLETED
    assert not world.running()


def test_third_place_match_is_played(world):
    tournament = world.tournament(best_of_third_place=3)
    first_round = world.playable(tournament)
    third = next(
        m for m in world.matches(tournament) if m.bracket == Bracket.THIRD_PLACE
    )
    losers = set()
    for match in first_round:
        world.to_server(match.id)
        world.win(match.id)
        winner = world.assert_entered(tournament, match.id, (13, 0))
        losers |= {r.participant_id for r in world.rows(match.id)} - {winner}
    assert {r.participant_id for r in world.rows(third.id)} == losers

    session = world.to_server(third.id)
    assert session.best_of == 3
    world.win(third.id, B)

    world.assert_entered(tournament, third.id, (0, 2))


def test_bracket_reset_match_gets_its_own_session(world):
    tournament = world.tournament(
        elimination=EliminationMode.DOUBLE_ELIMINATION
    )
    winners_champion = []

    def pick_side(world, match):
        if match.bracket != Bracket.GRAND_FINAL or match.match_order != 0:
            return A
        # The side from the losers bracket wins and forces the reset.
        session = world.session(match.id)
        winners_champion.append(
            world.identity(session, A) in _unbeaten(world, tournament)
        )
        return B if winners_champion[-1] else A

    played = _play_out(world, tournament, pick_side)

    finals = [m for m in played if m.bracket == Bracket.GRAND_FINAL]
    assert [m.match_order for m in finals] == [0, 1]
    assert world.session(finals[0].id).id != world.session(finals[1].id).id
    assert _status_of(tournament) == TournamentStatus.COMPLETED


def _unbeaten(world, tournament):
    """Return the participants that have not lost a match."""
    everyone, losers = set(), set()
    for match in world.matches(tournament):
        rows = world.rows(match.id)
        everyone |= {r.participant_id for r in rows}
        if match.confirmed_by is not None and len(rows) == 2:
            losers.add(min(rows, key=lambda r: r.score).participant_id)
    return everyone - losers


# -- what an orga or the jobs do meanwhile --


def test_pause_during_a_live_match_holds_the_result(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    world.to_server(match.id)
    world.play(match.id, 'JOIN', 'ROUND_A')

    tournament_service.pause_tournament(tournament.id).unwrap()
    world.queue.pump()
    assert world.session(match.id).state == Tmt2State.LIVE
    assert len(world.running()) == 1

    session = world.play(match.id, 'MAP_A')
    assert session.state == Tmt2State.FINISHED
    assert world.match(match.id).confirmed_by is None

    tournament_service.resume_tournament(tournament.id).unwrap()
    world.queue.pump()
    reconciler.tick(world.party.id)
    world.queue.pump()

    world.assert_entered(tournament, match.id, (13, 0))


def test_manual_result_during_a_live_match_stays(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    session = world.to_server(match.id)
    world.play(match.id, 'JOIN', 'ROUND_A')
    rows = {r.id: r.participant_id for r in world.rows(match.id)}

    tournament_match_service.admin_set_and_confirm_match(
        match.id,
        world.orga.id,
        {
            rows[session.contestant_a_id]: 4,
            rows[session.contestant_b_id]: 16,
        },
    ).unwrap()
    world.queue.pump()

    session = world.session(match.id)
    assert session.state == Tmt2State.CLOSED
    assert session.closed_reason == 'confirmed'
    assert not session.release_pending
    assert not world.running()
    assert world.match(match.id).confirmed_by == world.orga.id
    by_row = {r.id: r.score for r in world.rows(match.id)}
    assert by_row[session.contestant_b_id] == 16
    assert not world.audit(tournament, 'tmt2-result-entered')


@pytest.mark.parametrize('stage', ['veto', 'live'])
def test_a_player_cannot_report_while_the_server_session_is_open(world, stage):
    tournament = world.tournament(elimination=EliminationMode.ROUND_ROBIN)
    match = world.playable(tournament)[0]
    if stage == 'veto':
        world.both_ready(match.id)
    else:
        world.to_server(match.id)
        world.play(match.id, 'JOIN', 'ROUND_A')
    session = world.session(match.id)
    scores = {
        world.identity(session, A): 0,
        world.identity(session, B): 0,
    }
    captain = world.captain(match.id, B)

    refused = tournament_match_service.set_match_scores(
        match.id, captain, scores
    )

    assert refused.unwrap_err() == (
        tournament_match_service.SERVER_MATCH_REPORT_ERROR
    )
    assert world.match(match.id).confirmed_by is None
    assert world.session(match.id).state != Tmt2State.CLOSED

    tournament_match_service.admin_set_and_confirm_match(
        match.id, world.orga.id, scores
    ).unwrap()


def test_two_matches_that_end_in_the_same_tick(world, queue):
    tournament = world.tournament()
    first, second = world.playable(tournament)
    for match in (first, second):
        world.to_server(match.id)
        session = world.session(match.id)
        for action in ('JOIN', 'MAP_A'):
            tmt2_simulator.play(
                UUID(session.tmt_match_id),
                tmt2_simulator.SimAction[action],
                RNG,
                party_id=world.party.id,
            ).unwrap()
    db.session.rollback()

    reconciler.tick(world.party.id)
    queue.pump()

    for match in (first, second):
        world.assert_entered(tournament, match.id, (13, 0))
    final, third = world.playable(tournament)
    assert len(world.rows(final.id)) == len(world.rows(third.id)) == 2
    assert not world.running()


def test_same_job_twice_changes_nothing_more(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    world.both_ready(match.id)
    world.veto(match.id)
    session = world.confirm(match.id)

    reconciler.reconcile(session.id)
    reconciler.reconcile(session.id)
    world.queue.pump()
    assert world.running() == [session.tmt_match_id]

    world.win(match.id)
    closed = world.session(match.id)
    reconciler.reconcile(closed.id)
    reconciler.reconcile(closed.id)
    world.queue.pump()

    assert world.session(match.id).revision == closed.revision
    world.assert_entered(tournament, match.id, (13, 0))
    assert len(world.audit(tournament, 'tmt2-result-entered')) == 1
    assert len(world.audit(tournament, 'tmt2-server-assigned')) == 1


# -- disputing what the server entered --


def _entered(world, tournament, winner=A):
    """Return a first-round match that the server has decided."""
    match = world.playable(tournament)[0]
    world.to_server(match.id)
    world.win(match.id, winner)
    world.assert_entered(
        tournament, match.id, (13, 0) if winner == A else (0, 13)
    )
    return world.match(match.id)


@pytest.mark.parametrize(('side', 'other'), [(A, B), (B, A)])
def test_either_side_may_dispute_an_automatic_result(world, side, other):
    tournament = world.tournament()
    match = _entered(world, tournament)
    user_id = world.captain(match.id, side)

    offered = dispute.dispute_gate(match, user_id).unwrap()
    assert offered.reporter_name is None
    assert offered.until is None

    dispute.send_dispute(match.id, user_id, 'Wrong winner.').unwrap()

    refused = dispute.send_dispute(
        match.id, world.captain(match.id, other), 'Me too.'
    )
    assert refused.unwrap_err() == dispute.ALREADY_DISPUTED_ERROR
    assert dispute.get_locks_for_tournament(tournament.id)


def test_a_stranger_may_not_dispute_an_automatic_result(world):
    tournament = world.tournament()
    match = _entered(world, tournament)
    outsider = next(
        user
        for user in world.users
        if user.id
        not in (world.captain(match.id, A), world.captain(match.id, B))
    )

    for user in (outsider, world.bot, world.orga):
        refused = dispute.send_dispute(match.id, user.id, 'No.')
        assert refused.unwrap_err() == dispute.NOT_OTHER_SIDE_ERROR


def test_a_result_that_an_orga_entered_stays_final(world):
    tournament = world.tournament(
        best_of=3, tmt2_series_score=SeriesScore.ROUNDS
    )
    match = world.playable(tournament)[0]
    world.to_server(match.id)
    session = world.play(
        match.id,
        'JOIN',
        *['ROUND_B'] * 11,
        'MAP_A',
        *['ROUND_A'] * 3,
        'MAP_B',
        *['ROUND_B'] * 11,
        'MAP_A',
    )
    service.accept_maps_score(session.id, world.orga.id).unwrap()
    world.queue.pump()

    for side in (A, B):
        refused = dispute.dispute_gate(
            world.match(match.id), world.captain(match.id, side)
        )
        assert refused.unwrap_err() == dispute.NOT_DISPUTABLE_ERROR


def test_a_result_that_an_orga_corrected_stays_final(world):
    tournament = world.tournament()
    match = _entered(world, tournament)
    session = world.session(match.id)
    scores = {
        world.identity(session, A): 16,
        world.identity(session, B): 14,
    }

    tournament_match_service.correct_match_result(
        match.id,
        world.orga.id,
        reason='Typo.',
        corrected_scores=scores,
        ack_critical=True,
    ).unwrap()

    refused = dispute.dispute_gate(
        world.match(match.id), world.captain(match.id, B)
    )
    assert refused.unwrap_err() == dispute.NOT_DISPUTABLE_ERROR


def test_orga_decision_repairs_a_result_for_the_wrong_side(world):
    tournament = world.tournament()
    match = _entered(world, tournament, winner=A)
    session = world.session(match.id)
    wrong = world.identity(session, A)
    right = world.identity(session, B)
    dispute.send_dispute(
        match.id, world.captain(match.id, B), 'We won.'
    ).unwrap()

    dispute.correct_disputed_result(
        match.id,
        world.orga.id,
        {wrong: 0, right: 13},
        'Checked with both.',
        acknowledged=True,
    ).unwrap()
    world.queue.pump()

    assert world.match(match.id).confirmed_by == world.orga.id
    advanced = [r.participant_id for r in world.rows(match.next_match_id)]
    assert right in advanced
    assert wrong not in advanced
    assert not dispute.get_locks_for_tournament(tournament.id)


def test_a_result_typed_in_by_the_bot_account_stays_final(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    session = world.to_server(match.id)
    world.play(match.id, 'JOIN')

    tournament_match_service.admin_set_and_confirm_match(
        match.id,
        world.bot.id,
        {
            world.identity(session, A): 16,
            world.identity(session, B): 3,
        },
    ).unwrap()
    world.queue.pump()

    refused = dispute.dispute_gate(
        world.match(match.id), world.captain(match.id, B)
    )
    assert refused.unwrap_err() == dispute.NOT_DISPUTABLE_ERROR


def test_a_reported_result_asks_nothing_of_the_connector(world, monkeypatch):
    tournament = world.tournament(tmt2_enabled=False)
    match = world.playable(tournament)[0]
    loser = world.captain(match.id, B)
    pairing = tournament_repository.get_match_pairing(match.id)
    scores = {pairing.side_a.id: 16, pairing.side_b.id: 3}
    tournament_match_service.set_match_scores(match.id, loser, scores).unwrap()

    def refuse(*args):
        raise AssertionError('The connector was asked.')

    monkeypatch.setattr(repository, 'find_settings', refuse)

    offered = dispute.dispute_gate(
        world.match(match.id), world.captain(match.id, A)
    ).unwrap()
    assert offered.reporter_name is not None


# -- the final ends before the match for third place --


def _bracket_with_third(world):
    """Play the first round; return tournament, final and third place."""
    tournament = world.tournament()
    for match in world.playable(tournament):
        world.to_server(match.id)
        world.win(match.id)
    open_matches = world.playable(tournament)
    third = next(m for m in open_matches if m.bracket == Bracket.THIRD_PLACE)
    final = next(m for m in open_matches if m.id != third.id)
    return tournament, final, third


def _complete(tournament):
    """Complete by hand with matches still open."""
    tournament_service.change_status(
        tournament.id, TournamentStatus.COMPLETED, ack_open_matches=True
    ).unwrap()


def _play_final(world, tournament, final):
    world.to_server(final.id)
    world.win(final.id)
    world.queue.pump()
    assert _status_of(tournament) == TournamentStatus.COMPLETED


@pytest.fixture
def completions():
    seen = []

    def record(sender, *, event=None):
        seen.append(event.tournament_id)

    signals.tournament_completed.connect(record)
    yield seen
    signals.tournament_completed.disconnect(record)


def _winner_of(tournament):
    db.session.rollback()
    return tournament_repository.get_tournament(
        tournament.id, fresh=True
    ).winner_participant_id


def test_final_ends_while_third_place_is_live(world, completions):
    tournament, final, third = _bracket_with_third(world)
    world.to_server(third.id)
    session = world.play(third.id, 'JOIN')
    assert session.state == Tmt2State.LIVE

    _play_final(world, tournament, final)
    champion = _winner_of(tournament)
    session = world.reconcile(third.id)

    assert session.state == Tmt2State.LIVE
    assert session.tmt_match_id in world.running()

    world.play(third.id, 'MAP_B')

    world.assert_entered(tournament, third.id, (0, 13))
    assert _status_of(tournament) == TournamentStatus.COMPLETED
    assert _winner_of(tournament) == champion
    assert completions == [tournament.id]


def test_final_ends_while_third_place_is_in_the_veto(world, completions):
    tournament, final, third = _bracket_with_third(world)
    assert world.both_ready(third.id).state == Tmt2State.VETO

    _play_final(world, tournament, final)
    assert world.reconcile(third.id).state == Tmt2State.VETO

    world.veto(third.id)
    session = world.confirm(third.id, A)
    assert session.state == Tmt2State.READY_CHECK
    service.withdraw_ready(third.id, A, world.captain(third.id, A)).unwrap()
    session = world.confirm(third.id)
    assert session.state == Tmt2State.ASSIGNED
    world.win(third.id)

    world.assert_entered(tournament, third.id, (13, 0))
    assert completions == [tournament.id]


def test_third_place_waits_for_a_server_after_the_completion(world):
    tournament, final, third = _bracket_with_third(world)
    world.servers(1)
    world.to_server(final.id)
    world.both_ready(third.id)
    world.veto(third.id)
    assert world.confirm(third.id).state == Tmt2State.WAITING

    world.win(final.id)

    assert _status_of(tournament) == TournamentStatus.COMPLETED
    assert world.reconcile(third.id).state == Tmt2State.ASSIGNED


def test_paused_then_completed_keeps_the_games(world):
    tournament, final, third = _bracket_with_third(world)
    world.to_server(third.id)
    world.play(third.id, 'JOIN')
    world.to_server(final.id)
    world.play(final.id, 'JOIN')
    # A paused tournament can only be completed through a resume.
    world._status(tournament.id, TournamentStatus.PAUSED)
    world.queue.pump()
    world._status(tournament.id, TournamentStatus.ONGOING)

    _complete(tournament)
    world.queue.pump()

    assert world.reconcile(third.id).state == Tmt2State.LIVE
    assert world.reconcile(final.id).state == Tmt2State.LIVE
    world.play(final.id, 'MAP_A')
    world.assert_entered(tournament, final.id, (13, 0))
    world.play(third.id, 'MAP_A')
    world.assert_entered(tournament, third.id, (13, 0))


@pytest.mark.parametrize('answering', [True, False])
def test_completion_ends_other_games_only_with_an_answer(world, answering):
    tournament, final, third = _bracket_with_third(world)
    world.to_server(third.id)
    assigned = world.to_server(final.id)
    if not answering:
        _answer(world, SimAnswer.UNREACHABLE)

    _complete(tournament)
    world.queue.pump()

    session = world.reconcile(final.id)
    assert world.session(third.id).state == Tmt2State.ASSIGNED
    if answering:
        assert (session.state, session.closed_reason) == (
            Tmt2State.CLOSED,
            'stopped',
        )
        assert assigned.tmt_match_id not in world.running()
    else:
        assert session.state == Tmt2State.ASSIGNED
        assert not session.release_pending


# -- the connector is switched off --


def _switch(tournament, enabled):
    db.session.rollback()
    row = db.session.get(DbTournament, tournament.id)
    row.details = row.details | {'tmt2_enabled': enabled}
    db.session.commit()


def _answer(world, answer):
    settings_service.save_sim_answer(
        world.party.id, answer, initiator_id=world.bot.id
    ).unwrap()


def _in_state(world, match_id, state):
    if state == Tmt2State.VETO:
        world.both_ready(match_id)
    elif state == Tmt2State.READY_CHECK:
        world.both_ready(match_id)
        world.veto(match_id)
    elif state == Tmt2State.WAITING:
        world.servers(0)
        world.to_server(match_id)
    else:
        world.to_server(match_id)
        if state == Tmt2State.LIVE:
            world.play(match_id, 'JOIN')
    session = world.session(match_id)
    assert session.state == state
    return session


@pytest.mark.parametrize(
    'state',
    [
        Tmt2State.VETO,
        Tmt2State.READY_CHECK,
        Tmt2State.WAITING,
        Tmt2State.ASSIGNED,
    ],
)
def test_switched_off_closes_an_unplayed_session(world, mails, state):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    before = _in_state(world, match.id, state)
    _switch(tournament, False)
    mails.clear()

    if state != Tmt2State.ASSIGNED:
        refused = service.confirm_ready(match.id, A, world.captain(match.id, A))
        assert refused.unwrap_err() == service.NO_SESSION_ERROR
    session = world.reconcile(match.id)

    assert session.state == Tmt2State.CLOSED
    assert session.closed_reason == 'disabled'
    assert not session.release_pending
    assert before.tmt_match_id not in world.running()
    assert mails == []


def test_switched_off_lets_a_running_game_end(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    _in_state(world, match.id, Tmt2State.LIVE)
    _switch(tournament, False)

    assert world.reconcile(match.id).state == Tmt2State.LIVE
    world.play(match.id, 'MAP_A')

    world.assert_entered(tournament, match.id, (13, 0))


@pytest.mark.parametrize('state', [Tmt2State.FAILED, Tmt2State.NEEDS_ORGA])
def test_switched_off_keeps_a_problem_for_the_orga(world, state):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    _in_state(world, match.id, Tmt2State.ASSIGNED)
    world.patch(
        match.id, state=state.value, problem=Tmt2Problem.NO_SERVER.value
    )
    _switch(tournament, False)

    session = world.reconcile(match.id)

    assert session.state == state
    refused = service.restart_veto(session.id, world.orga.id)
    assert refused.unwrap_err() == service.NO_SESSION_ERROR
    service.dismiss(session.id, world.orga.id).unwrap()
    world.queue.pump()
    assert world.session(match.id).state == Tmt2State.CLOSED


def test_switched_on_again_starts_the_ready_match(world):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    first = _in_state(world, match.id, Tmt2State.VETO)
    _switch(tournament, False)
    world.reconcile(match.id)
    reconciler.tick(world.party.id)
    assert world.session(match.id).id == first.id

    _switch(tournament, True)
    reconciler.tick(world.party.id)
    world.queue.pump()

    session = world.session(match.id)
    assert session.id != first.id
    assert session.state == Tmt2State.VETO


# -- an outage hides whether a game has started --


@pytest.mark.parametrize('stop', ['pause', 'switch_off'])
@pytest.mark.parametrize('started', [True, False])
def test_outage_never_ends_a_game_that_may_run(world, stop, started):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    assigned = _in_state(world, match.id, Tmt2State.ASSIGNED)
    _answer(world, SimAnswer.UNREACHABLE)
    if started:
        tmt2_simulator.play(
            UUID(assigned.tmt_match_id),
            tmt2_simulator.SimAction.JOIN,
            RNG,
            party_id=world.party.id,
        ).unwrap()
        db.session.rollback()

    if stop == 'pause':
        world._status(tournament.id, TournamentStatus.PAUSED)
    else:
        _switch(tournament, False)
    world.reconcile(match.id)
    session = world.reconcile(match.id)

    assert session.state == Tmt2State.ASSIGNED
    assert not session.release_pending

    _answer(world, SimAnswer.NORMAL)
    session = world.reconcile(match.id)

    if started:
        assert session.state == Tmt2State.LIVE
        assert session.tmt_match_id in world.running()
    else:
        assert session.state == Tmt2State.CLOSED
        reason = 'paused' if stop == 'pause' else 'disabled'
        assert session.closed_reason == reason
        assert assigned.tmt_match_id not in world.running()


# -- a result on the server after a result by hand --


def test_conflicting_result_alerts_the_orgas_once(world, mails):
    tournament = world.tournament()
    match = world.playable(tournament)[0]
    session = _in_state(world, match.id, Tmt2State.LIVE)
    world.patch(
        match.id,
        state=Tmt2State.FINISHED.value,
        maps=[
            {
                'map_name': 'de_dust2',
                'score_a': 13,
                'score_b': 2,
                'state': 'FINISHED',
            }
        ],
    )
    rows = world.rows(match.id)
    scores = {
        r.participant_id: 0 if r.id == session.contestant_a_id else 13
        for r in rows
    }
    tournament_match_service.admin_set_and_confirm_match(
        match.id, world.orga.id, scores
    ).unwrap()
    world.queue.pump()
    before = {r.id: r.score for r in world.rows(match.id)}

    for _ in range(3):
        session = world.reconcile(match.id)

    assert session.state == Tmt2State.NEEDS_ORGA
    assert session.problem == Tmt2Problem.ALREADY_DECIDED
    assert session.alerted_at is not None
    assert [m for m in mails if m[0] == 'send_orga_needed'] == [
        ('send_orga_needed', match.id)
    ]
    assert len(world.audit(tournament, 'tmt2-problem')) == 1
    assert {r.id: r.score for r in world.rows(match.id)} == before
