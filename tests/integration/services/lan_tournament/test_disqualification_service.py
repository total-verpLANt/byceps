"""
tests.integration.services.lan_tournament.test_disqualification_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811 -- the fixtures are imported

from dataclasses import dataclass, field
from datetime import datetime, timedelta, UTC
from itertools import count
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from byceps.database import db
from byceps.services.lan_tournament import (
    signals,
    tournament_disqualification_service,
    tournament_log_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
    tournament_ruling_repository,
    tournament_ruling_service,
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
from byceps.services.lan_tournament.models.match_ruling import (
    RulingKind,
    TournamentDisqualificationID,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.lan_tournament.tournament_operational_domain_service import (  # noqa: E501
    derive_due_match_ids,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)


pytestmark = pytest.mark.usefixtures('admin_app')

PARTY_ID = PartyID('lan-party-2024-disqualification')
service = tournament_disqualification_service

REASON = 'Used forbidden software.'
NOTE = 'Two witnesses.'

_names = count()


@pytest.fixture(scope='module')
def party(make_party, make_brand):
    brand = make_brand('disqualificationbrand', 'Disqualification')
    return make_party(brand, PARTY_ID, 'LAN Party 2024 Disqualification')


@pytest.fixture(scope='module')
def players(make_user):
    token = uuid4().hex[:8]
    return [make_user(f'Dq{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def orga(make_user):
    return make_user(f'DqOrga{uuid4().hex[:8]}')


@pytest.fixture
def created(party):
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def sent():
    """Record the names of the signals, in the order they are sent."""
    received: list[tuple[str, Any]] = []
    names = (
        'match_confirmed',
        'contestant_advanced',
        'tournament_completed',
        'team_member_left',
        'team_deleted',
        'participant_left',
    )
    handlers = []
    for name in names:

        def handler(sender, *, event=None, _name=name, **kwargs):
            received.append((_name, event))

        handlers.append((name, handler))
        getattr(signals, name).connect(handler)
    yield received
    for name, handler in handlers:
        getattr(signals, name).disconnect(handler)


@dataclass
class Setup:
    id: Any
    orga: Any
    users: list
    team_ids: list = field(default_factory=list)

    @property
    def tournament(self):
        db.session.rollback()
        return tournament_repository.get_tournament(self.id, fresh=True)

    @property
    def matches(self):
        db.session.rollback()
        return tournament_match_service.get_matches_for_tournament_ordered(
            self.id
        )

    def bracket_matches(self, bracket, round_):
        return [
            m
            for m in self.matches
            if m.bracket == bracket and m.round == round_
        ]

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
        db.session.rollback()
        return tournament_repository.find_match_fresh(match_id)

    def sides(self, match_id):
        db.session.rollback()
        return sorted(
            (
                c.team_id or c.participant_id
                for c in tournament_repository.get_contestants_for_match(
                    match_id
                )
            ),
            key=str,
        )

    def scores(self, match_id):
        db.session.rollback()
        return {
            c.team_id or c.participant_id: c.score
            for c in tournament_repository.get_contestants_for_match(match_id)
        }

    def play(self, match_id):
        first, second = self.sides(match_id)
        tournament_match_service.admin_set_and_confirm_match(
            match_id, self.orga.id, {first: 3, second: 1}
        ).unwrap()

    def participant(self, participant_id):
        db.session.rollback()
        return tournament_repository.find_participant_fresh(participant_id)

    def participants(self):
        db.session.rollback()
        return tournament_repository.get_participants_for_tournament(self.id)

    def team(self, team_id):
        db.session.rollback()
        return tournament_repository.find_team(team_id)

    def disqualifications(self):
        db.session.rollback()
        return tournament_ruling_repository.get_active_for_tournament(self.id)

    def entries(self, event_type):
        db.session.rollback()
        return [
            e
            for e in tournament_log_service.get_entries_for_tournament(self.id)
            if e.event_type == event_type
        ]

    def snapshot(self):
        """Return everything a disqualification could change."""
        rulings = db.session.scalar(
            select(func.count())
            .select_from(DbMatchRuling)
            .filter_by(tournament_id=self.id)
        )
        rows = db.session.scalar(
            select(func.count())
            .select_from(DbTournamentDisqualification)
            .filter_by(tournament_id=self.id)
        )
        return (
            self.tournament.tournament_status,
            self.tournament.winner_participant_id,
            sorted((str(p.id), str(p.team_id)) for p in self.participants()),
            [
                (m.id, m.confirmed_by, sorted(map(str, self.sides(m.id))))
                for m in self.matches
            ],
            rulings,
            rows,
            len(tournament_log_service.get_entries_for_tournament(self.id)),
        )


def _register(tournament_id, user, team_id=None):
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


def _create(created, orga, users, **settings):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    settings.setdefault('game_format', GameFormat.ONE_V_ONE)
    settings.setdefault('elimination_mode', EliminationMode.SINGLE_ELIMINATION)
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'Disqualification {next(_names)}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    ).unwrap()
    created.append(tournament.id)
    return Setup(tournament.id, orga, users)


def _solo(created, orga, users, *, count_=4, **settings):
    setup = _create(created, orga, users, **settings)
    for user in users[:count_]:
        _register(setup.id, user)
    return setup


def _team(created, orga, users, *, teams=4, size=2, **settings):
    """Create teams; the first member of each team is its captain."""
    setup = _create(
        created,
        orga,
        users,
        contestant_type=ContestantType.TEAM,
        min_players_in_team=1,
        max_players_in_team=size,
        **settings,
    )
    for index in range(teams):
        members = users[index * size : (index + 1) * size]
        team_id = TournamentTeamID(generate_uuid7())
        tournament_repository.create_team(
            TournamentTeam(
                id=team_id,
                tournament_id=setup.id,
                name=f'Dq team {index} {team_id}',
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
            _register(setup.id, user, team_id)
        setup.team_ids.append(team_id)
    return setup


def _generate(setup):
    mode = setup.tournament.elimination_mode
    generate = (
        tournament_match_service.generate_double_elimination_bracket
        if mode is EliminationMode.DOUBLE_ELIMINATION
        else tournament_match_service.generate_single_elimination_bracket
    )
    generate(setup.id, initiator_id=setup.orga.id).unwrap()


def _start(setup):
    tournament_service.change_status(
        setup.id, TournamentStatus.ONGOING, setup.orga.id
    ).unwrap()


def _started(setup):
    _generate(setup)
    _start(setup)
    return setup


def _disqualify(setup, **kwargs):
    kwargs.setdefault('public_text', REASON)
    return service.disqualify(setup.id, initiator=setup.orga, **kwargs)


def _assert_unlocked(setup):
    """A refusal leaves no lock on the tournament row."""
    with db.engine.connect() as connection:
        connection.exec_driver_sql(
            'SELECT 1 FROM lan_tournaments WHERE id = %(id)s FOR UPDATE NOWAIT',
            {'id': setup.id},
        )


def _assert_demand_is_current(setup):
    """The open due episodes are exactly the due matches."""
    tournament = setup.tournament
    matches = tournament_repository.get_matches_for_tournament_ordered_fresh(
        setup.id
    )
    contestants = tournament_repository.get_contestants_for_matches(
        [m.id for m in matches]
    )
    completed = frozenset(m.id for m in matches if m.occupied_since is not None)
    due = set(derive_due_match_ids(tournament, matches, contestants, completed))
    with db.engine.connect() as connection:
        open_ = {
            row.match_id
            for row in connection.exec_driver_sql(
                'SELECT match_id FROM lan_tournament_match_due_episodes'
                ' WHERE tournament_id = %(id)s AND closed_at IS NULL',
                {'id': setup.id},
            )
        }
    assert open_ == due


# -------------------------------------------------------------------- #
# from the participant list


def test_solo_player_is_disqualified_and_the_opponent_advances(
    party, created, orga, players, sent
):
    setup = _started(_solo(created, orga, players))
    match = setup.semis[0]
    loser_id, winner_id = setup.sides(match.id)
    loser = setup.participant(loser_id)

    result = _disqualify(
        setup,
        participant_id=loser_id,
        public_text='  Used forbidden software.  ',
        internal_note=f'  {NOTE}  ',
    )

    assert result.is_ok(), result.unwrap_err()
    assert setup.participant(loser_id).removed_at is not None
    assert setup.match(match.id).confirmed_by == orga.id
    assert setup.sides(match.id) == [winner_id]
    assert winner_id in setup.sides(setup.final.id)
    _assert_demand_is_current(setup)

    (row,) = setup.disqualifications()
    assert row.user_id == loser.user_id
    assert row.public_text == REASON
    assert row.internal_note == NOTE
    assert row.created_by == orga.id
    assert row.match_id is None
    assert row.team_name is None

    (entry,) = setup.entries('participant-disqualified')
    assert entry.initiator_id == orga.id
    assert entry.data == {
        'user_id': str(loser.user_id),
        'public_text': REASON,
        'internal_note': 'present',
    }
    assert NOTE not in str(entry.data)
    assert len(setup.entries('participant-removed')) == 1
    assert setup.entries('match-ruling-created') == []

    assert [name for name, _ in sent] == [
        'contestant_advanced',
        'match_confirmed',
        'participant_left',
    ]


def test_team_is_disqualified_with_every_active_member(
    party, created, orga, players, sent
):
    setup = _started(_team(created, orga, players, size=2))
    match = setup.semis[0]
    team_id, other_id = setup.sides(match.id)
    name = setup.team(team_id).name
    members = [p for p in setup.participants() if p.team_id == team_id]
    assert len(members) == 2

    result = _disqualify(setup, team_id=team_id)

    assert result.is_ok(), result.unwrap_err()
    # The team row and the member rows stay after the start.
    assert setup.team(team_id).removed_at is not None
    for member in members:
        row = setup.participant(member.id)
        assert row is not None and row.removed_at is not None
    assert setup.match(match.id).confirmed_by == orga.id
    assert setup.sides(match.id) == [other_id]
    assert other_id in setup.sides(setup.final.id)
    _assert_demand_is_current(setup)

    rows = setup.disqualifications()
    assert {r.user_id for r in rows} == {m.user_id for m in members}
    assert {r.team_name for r in rows} == {name}

    (entry,) = setup.entries('participant-disqualified')
    assert sorted(entry.data['user_ids']) == sorted(
        str(m.user_id) for m in members
    )
    assert entry.data['team_name'] == name
    assert 'user_id' not in entry.data
    removals = setup.entries('participant-removed')
    assert sorted(
        (e.data['roster_before'], e.data['roster_after']) for e in removals
    ) == [(7, 6), (8, 7)]

    assert [name_ for name_, _ in sent] == [
        'contestant_advanced',
        'match_confirmed',
        'team_member_left',
        'team_member_left',
        'team_deleted',
        'participant_left',
        'participant_left',
    ]


def test_team_member_alone_leaves_the_team_in_the_bracket(
    party, created, orga, players
):
    setup = _started(_team(created, orga, players, size=2))
    team_id = setup.team_ids[0]
    captain, mate = sorted(
        (p for p in setup.participants() if p.team_id == team_id),
        key=lambda p: p.created_at,
    )
    match = next(m for m in setup.semis if team_id in setup.sides(m.id))
    name = setup.team(team_id).name

    result = _disqualify(setup, participant_id=captain.id)

    assert result.is_ok(), result.unwrap_err()
    team = setup.team(team_id)
    assert team.removed_at is None
    assert team.captain_user_id == mate.user_id
    assert team_id in setup.sides(match.id)
    assert setup.match(match.id).confirmed_by is None
    (row,) = setup.disqualifications()
    assert (row.user_id, row.team_name) == (captain.user_id, name)
    (entry,) = setup.entries('participant-disqualified')
    assert entry.data['user_id'] == str(captain.user_id)
    assert entry.data['team_name'] == name


@pytest.mark.parametrize('generated', [False, True])
def test_before_the_start_the_row_keeps_user_and_team_name(
    party, created, orga, players, generated
):
    setup = _team(created, orga, players, size=1)
    if generated:
        _generate(setup)
    team_id = setup.team_ids[0]
    name = setup.team(team_id).name
    (member,) = [p for p in setup.participants() if p.team_id == team_id]

    result = _disqualify(setup, team_id=team_id)

    assert result.is_ok(), result.unwrap_err()
    # Before the start both rows go.
    assert setup.team(team_id) is None
    assert setup.participant(member.id) is None
    assert all(team_id not in setup.sides(m.id) for m in setup.matches)
    (row,) = setup.disqualifications()
    assert (row.user_id, row.team_name) == (member.user_id, name)


def test_before_the_start_a_solo_participant_row_goes(
    party, created, orga, players
):
    setup = _solo(created, orga, players)
    participant = setup.participants()[0]

    result = _disqualify(setup, participant_id=participant.id)

    assert result.is_ok(), result.unwrap_err()
    assert setup.participant(participant.id) is None
    (row,) = setup.disqualifications()
    assert row.user_id == participant.user_id
    assert row.team_name is None


def test_a_row_of_the_user_is_not_stored_twice(party, created, orga, players):
    setup = _solo(created, orga, players)
    participant = setup.participants()[0]
    tournament_ruling_repository.create_disqualification_flush(
        setup.id, participant.user_id, 'Earlier.', orga.id
    )
    db.session.commit()

    result = _disqualify(setup, participant_id=participant.id)

    assert result.is_ok(), result.unwrap_err()
    (row,) = setup.disqualifications()
    assert row.public_text == 'Earlier.'
    assert setup.participant(participant.id) is None


# -------------------------------------------------------------------- #
# from a match


def test_from_a_match_decides_and_removes_in_one_step(
    party, created, orga, players, sent
):
    setup = _started(_solo(created, orga, players))
    match = setup.semis[0]
    loser_id, winner_id = setup.sides(match.id)
    loser = setup.participant(loser_id)

    result = _disqualify(
        setup, participant_id=loser_id, match_id=match.id, internal_note=NOTE
    )

    assert result.is_ok(), result.unwrap_err()
    # The decided match keeps both sides and counts 1:0.
    assert setup.match(match.id).confirmed_by == orga.id
    assert setup.sides(match.id) == sorted([loser_id, winner_id], key=str)
    assert setup.scores(match.id) == {winner_id: 1, loser_id: 0}
    assert setup.sides(setup.final.id) == [winner_id]
    # The match for third place loses its new entry again.
    third_place = setup.match(match.id).loser_next_match_id
    assert setup.sides(third_place) == []
    assert setup.participant(loser_id).removed_at is not None
    _assert_demand_is_current(setup)

    public = tournament_ruling_repository.get_public_rulings_for_matches(
        [match.id]
    )[match.id].decision
    assert public.kind is RulingKind.DISQUALIFICATION
    assert public.public_text == REASON
    assert public.subject_participant_id == loser_id
    assert tournament_ruling_repository.find_internal_note(match.id) == NOTE
    (row,) = setup.disqualifications()
    assert (row.user_id, row.match_id) == (loser.user_id, match.id)
    (entry,) = setup.entries('participant-disqualified')
    assert entry.data == {
        'user_id': str(loser.user_id),
        'match_id': str(match.id),
        'public_text': REASON,
        'internal_note': 'present',
    }
    (ruled,) = setup.entries('match-ruling-created')
    assert ruled.data['match_id'] == str(match.id)

    # The events of the decision come before those of the removal.
    assert [name for name, _ in sent] == [
        'match_confirmed',
        'contestant_advanced',
        'contestant_advanced',
        'participant_left',
    ]


def test_from_a_match_samples_one_operation_time(
    party, created, orga, players, monkeypatch
):
    setup = _started(_solo(created, orga, players))
    match = setup.semis[0]
    loser_id, _ = setup.sides(match.id)
    readings = []
    real = tournament_repository.get_operation_time

    def clock():
        readings.append(real() + timedelta(seconds=len(readings)))
        return readings[-1]

    monkeypatch.setattr(tournament_repository, 'get_operation_time', clock)

    result = _disqualify(setup, participant_id=loser_id, match_id=match.id)

    assert result.is_ok(), result.unwrap_err()
    assert len(readings) == 1
    (row,) = setup.disqualifications()
    assert row.created_at == readings[0]
    _assert_demand_is_current(setup)


@pytest.mark.parametrize('order', ['opponent_waits', 'opponent_comes_later'])
def test_double_elimination_loser_gets_a_walkover_in_the_losers_bracket(
    party, created, orga, players, order
):
    setup = _started(
        _solo(
            created,
            orga,
            players,
            elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        )
    )
    first, second = setup.semis
    loser_id, winner_id = setup.sides(first.id)
    other_loser_id = setup.sides(second.id)[1]
    lb_first = setup.match(first.id).loser_next_match_id
    if order == 'opponent_waits':
        setup.play(second.id)

    result = _disqualify(setup, participant_id=loser_id, match_id=first.id)

    assert result.is_ok(), result.unwrap_err()
    if order == 'opponent_comes_later':
        setup.play(second.id)
    assert setup.sides(lb_first) == [other_loser_id]
    assert setup.match(lb_first).confirmed_by == orga.id
    lb_final = setup.match(lb_first).next_match_id
    assert other_loser_id in setup.sides(lb_final)
    assert winner_id in setup.sides(setup.match(first.id).next_match_id)
    _assert_demand_is_current(setup)


def test_final_disqualification_completes_and_keeps_the_team_rows(
    party, created, orga, players, sent
):
    setup = _started(_team(created, orga, players, size=2))
    for match in setup.semis:
        setup.play(match.id)
    final = setup.final
    loser_id, winner_id = setup.sides(final.id)
    members = [p for p in setup.participants() if p.team_id == loser_id]
    sent.clear()

    result = _disqualify(setup, team_id=loser_id, match_id=final.id)

    assert result.is_ok(), result.unwrap_err()
    tournament = setup.tournament
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert tournament.winner_team_id == winner_id
    # The bracket ran when the orga acted, so no result row may go.
    assert setup.sides(final.id) == sorted([loser_id, winner_id], key=str)
    for member in members:
        row = setup.participant(member.id)
        assert row is not None and row.removed_at is not None
    assert setup.team(loser_id).removed_at is not None
    assert len(setup.disqualifications()) == 2
    assert [name for name, _ in sent].count('tournament_completed') == 1


def test_final_disqualification_keeps_the_solo_row(
    party, created, orga, players
):
    setup = _started(_solo(created, orga, players))
    for match in setup.semis:
        setup.play(match.id)
    final = setup.final
    loser_id, winner_id = setup.sides(final.id)

    result = _disqualify(setup, participant_id=loser_id, match_id=final.id)

    assert result.is_ok(), result.unwrap_err()
    tournament = setup.tournament
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert tournament.winner_participant_id == winner_id
    assert setup.participant(loser_id).removed_at is not None


def test_bracket_reset_of_a_disqualified_player_is_walked_over(
    party, created, orga, players
):
    setup = _started(
        _solo(
            created,
            orga,
            players,
            elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
            use_bracket_reset=True,
        )
    )
    first, second = setup.semis
    for match in (first, second):
        setup.play(match.id)
    # Play until the grand final has both sides.
    for bracket, round_ in (
        (Bracket.LOSERS, 1),
        (Bracket.WINNERS, 1),
        (Bracket.LOSERS, 2),
    ):
        for match in setup.bracket_matches(bracket, round_):
            setup.play(match.id)
    (grand_final,) = [
        m for m in setup.matches if m.bracket == Bracket.GRAND_FINAL
    ]
    assert len(setup.sides(grand_final.id)) == 2
    champion_of_winners = setup.scores(
        setup.bracket_matches(Bracket.WINNERS, 1)[0].id
    )
    champion_of_winners = max(
        champion_of_winners, key=champion_of_winners.__getitem__
    )
    (other,) = [
        s for s in setup.sides(grand_final.id) if s != champion_of_winners
    ]

    result = _disqualify(
        setup, participant_id=champion_of_winners, match_id=grand_final.id
    )

    assert result.is_ok(), result.unwrap_err()
    tournament = setup.tournament
    assert tournament.tournament_status is TournamentStatus.COMPLETED
    assert tournament.winner_participant_id == other


def test_from_a_match_needs_a_side_of_that_match(party, created, orga, players):
    setup = _started(_solo(created, orga, players))
    first, second = setup.semis
    outsider = setup.sides(second.id)[0]
    before = setup.snapshot()

    result = _disqualify(setup, participant_id=outsider, match_id=first.id)

    assert result.unwrap_err() == tournament_ruling_service.SUBJECT_ERROR
    _assert_unlocked(setup)
    assert setup.snapshot() == before


def test_from_a_match_of_another_tournament_is_refused(
    party, created, orga, players
):
    setup = _started(_solo(created, orga, players))
    foreign = _started(_solo(created, orga, players))
    participant_id = setup.sides(setup.semis[0].id)[0]
    before = setup.snapshot()
    foreign_before = foreign.snapshot()

    result = _disqualify(
        setup, participant_id=participant_id, match_id=foreign.semis[0].id
    )

    assert result.unwrap_err() == 'Match not found.'
    assert setup.snapshot() == before
    assert foreign.snapshot() == foreign_before


def test_a_failure_after_the_decision_stores_nothing(
    party, created, orga, players, monkeypatch, sent
):
    setup = _started(_solo(created, orga, players))
    match = setup.semis[0]
    loser_id, _ = setup.sides(match.id)
    before = setup.snapshot()
    sent.clear()
    real = tournament_log_service.create_log_entry

    def fail_on_disqualification(event_type, *args, **kwargs):
        if event_type == 'participant-disqualified':
            raise RuntimeError('audit write failed')
        return real(event_type, *args, **kwargs)

    monkeypatch.setattr(
        tournament_log_service, 'create_log_entry', fail_on_disqualification
    )

    with pytest.raises(RuntimeError):
        _disqualify(setup, participant_id=loser_id, match_id=match.id)

    _assert_unlocked(setup)
    assert setup.snapshot() == before
    assert sent == []


# -------------------------------------------------------------------- #
# refusals


@pytest.mark.parametrize(
    'status', [TournamentStatus.COMPLETED, TournamentStatus.CANCELLED]
)
def test_refused_once_the_tournament_has_ended(
    party, created, orga, players, status
):
    setup = _started(_solo(created, orga, players, count_=2))
    (final,) = setup.matches
    if status is TournamentStatus.COMPLETED:
        setup.play(final.id)
    else:
        tournament_service.change_status(setup.id, status, orga.id).unwrap()
    assert setup.tournament.tournament_status is status
    before = setup.snapshot()

    result = _disqualify(setup, participant_id=setup.participants()[0].id)

    assert result.unwrap_err() == service.TOURNAMENT_ENDED_ERROR
    _assert_unlocked(setup)
    assert setup.snapshot() == before


@pytest.mark.parametrize(
    'kwargs, error',
    [
        ({'public_text': '   '}, 'A public text is required.'),
        (
            {'public_text': 'x' * 501},
            tournament_ruling_service.PUBLIC_TEXT_TOO_LONG_ERROR,
        ),
        (
            {'internal_note': 'x' * 1001},
            tournament_ruling_service.INTERNAL_NOTE_TOO_LONG_ERROR,
        ),
    ],
)
def test_texts_are_checked_first(party, created, orga, players, kwargs, error):
    setup = _solo(created, orga, players)
    before = setup.snapshot()

    result = _disqualify(
        setup, participant_id=setup.participants()[0].id, **kwargs
    )

    assert result.unwrap_err() == error
    assert setup.snapshot() == before


def test_only_a_participant_of_the_tournament_can_be_disqualified(
    party, created, orga, players
):
    setup = _started(_solo(created, orga, players))
    foreign = _started(_solo(created, orga, players))
    gone = setup.sides(setup.semis[0].id)[0]
    tournament_participant_service.admin_remove_participant(
        setup.id, gone, initiator=orga
    ).unwrap()
    before = setup.snapshot()

    for participant_id in (
        gone,
        foreign.participants()[0].id,
        TournamentParticipantID(generate_uuid7()),
    ):
        result = _disqualify(setup, participant_id=participant_id)

        assert result.unwrap_err() == 'Participant not found.'
    assert setup.snapshot() == before


def test_only_a_team_of_the_tournament_can_be_disqualified(
    party, created, orga, players
):
    setup = _team(created, orga, players, size=1)
    foreign = _team(created, orga, players, size=1)
    before = setup.snapshot()

    for team_id in (foreign.team_ids[0], TournamentTeamID(generate_uuid7())):
        result = _disqualify(setup, team_id=team_id)

        assert result.unwrap_err() == 'Team not found.'
    assert setup.snapshot() == before
    assert foreign.team(foreign.team_ids[0]) is not None


@pytest.mark.parametrize('both', [True, False])
def test_takes_exactly_one_side(party, created, orga, players, both):
    setup = _solo(created, orga, players)
    kwargs = (
        {
            'participant_id': setup.participants()[0].id,
            'team_id': TournamentTeamID(generate_uuid7()),
        }
        if both
        else {}
    )

    with pytest.raises(ValueError):
        _disqualify(setup, **kwargs)


# -------------------------------------------------------------------- #
# coins


@pytest.mark.parametrize('teams', [False, True])
def test_coin_overbooking_needs_an_acknowledgement(world, teams):
    w = rb._ffa_world(world, teams=teams)
    top = sorted(
        str(c.participant_id or c.team_id)
        for c in tournament_match_service.get_contestants_for_match(
            w.lobbies[0].id
        )
    )[0]
    first_cut = w.tied[0][1]
    side = (
        {'team_id': TournamentTeamID(UUID(top))}
        if teams
        else {'participant_id': TournamentParticipantID(UUID(top))}
    )

    def act(**kwargs):
        return service.disqualify(
            w.tournament.id,
            initiator=world.admin,
            public_text=REASON,
            **side,
            **kwargs,
        )

    def unchanged():
        assert rb._out(w.tournament) == dict.fromkeys(
            w.cut, rb.OutReason.FFA_CUT
        )
        assert (
            tournament_ruling_repository.get_disqualified_user_ids(
                w.tournament.id
            )
            == set()
        )

    def changed():
        assert first_cut not in rb._out(w.tournament)
        assert (
            len(
                tournament_ruling_repository.get_disqualified_user_ids(
                    w.tournament.id
                )
            )
            == 1
        )

    rb._check_gate(
        world,
        w,
        act,
        trigger='disqualify',
        unchanged=unchanged,
        changed=changed,
    )


# -------------------------------------------------------------------- #
# lift


def test_lift_changes_no_result_and_adds_nobody(party, created, orga, players):
    setup = _started(_solo(created, orga, players))
    match = setup.semis[0]
    loser_id, _ = setup.sides(match.id)
    loser = setup.participant(loser_id)
    _disqualify(
        setup, participant_id=loser_id, match_id=match.id, internal_note=NOTE
    ).unwrap()
    (row,) = setup.disqualifications()
    before = setup.scores(match.id)

    result = service.lift(row.id, orga.id)

    assert result.is_ok(), result.unwrap_err()
    assert setup.disqualifications() == []
    stored = tournament_ruling_repository.find_disqualification(row.id)
    assert stored.lifted_by == orga.id
    assert stored.lifted_at is not None
    assert setup.scores(match.id) == before
    assert setup.participant(loser_id).removed_at is not None
    assert not tournament_ruling_repository.is_disqualified(
        setup.id, loser.user_id
    )
    (entry,) = setup.entries('disqualification-lifted')
    assert entry.initiator_id == orga.id
    assert entry.data == {
        'user_id': str(loser.user_id),
        'match_id': str(match.id),
        'public_text': REASON,
    }

    again = service.lift(row.id, orga.id)

    assert again.unwrap_err() == service.ALREADY_LIFTED_ERROR
    assert len(setup.entries('disqualification-lifted')) == 1


def test_lift_refuses_an_unknown_disqualification(party, orga):
    result = service.lift(
        TournamentDisqualificationID(generate_uuid7()), orga.id
    )

    assert result.unwrap_err() == service.NOT_FOUND_ERROR
