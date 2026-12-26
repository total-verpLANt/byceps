"""
tests.integration.services.lan_tournament.test_elimination_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The loader that turns stored matches, lobby results, tie decisions and
the playoff release into the out state of each contestant.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, UTC
from uuid import uuid4

import pytest
from sqlalchemy import event

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_elimination_service,
    tournament_match_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_seeding_service,
    tournament_service,
    tournament_team_service,
)
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.util.uuid import generate_uuid7
from tests.integration.services.lan_tournament.match_ops import build_ffa_round


NOT_OUT = OutReason.NOT_OUT


@pytest.fixture(scope='module')
def token():
    return uuid4().hex[:8]


@pytest.fixture(scope='module')
def party(make_party, make_brand, token):
    brand = make_brand(f'elim{token}', f'Elimination Loader Brand {token}')
    return make_party(
        brand,
        PartyID(f'lan-party-elim-{token}'),
        f'LAN Party Elimination {token}',
    )


@pytest.fixture(scope='module')
def users(make_user, token):
    return [make_user(f'ElimUser{i}x{token}') for i in range(8)]


@pytest.fixture(scope='module')
def admin(make_user, token):
    return make_user(f'ElimAdmin{token}')


@pytest.fixture
def tournaments():
    created = []
    yield created
    db.session.rollback()
    for tournament in created:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


def _create(created, party, users, label, **settings):
    """Create a closed tournament and register the users, solo by default."""
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = tournament_service.create_tournament(
        party.id,
        f'Elim {label} {uuid4().hex[:8]}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    created.append(tournament)
    for user in users:
        tournament_repository.create_participant(
            TournamentParticipant(
                id=TournamentParticipantID(generate_uuid7()),
                user_id=user.id,
                tournament_id=tournament.id,
                substitute_player=False,
                team_id=None,
                created_at=datetime.now(UTC),
            )
        )
    db.session.commit()
    return tournament


def _start(tournament, admin):
    started = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    )
    assert started.is_ok(), started.unwrap_err()


def _participant_ids(tournament):
    return {
        str(p.id)
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }


def _out_states(tournament):
    return tournament_elimination_service.get_out_states(tournament.id)


def _out(states):
    """Return the contestants that are out, with their reasons."""
    return {cid: s for cid, s in states.items() if s is not NOT_OUT}


def _make_se(created, party, users, admin):
    tournament = _create(
        created,
        party,
        users,
        'SE',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)
    return tournament


def _play_1v1(match, admin):
    """Confirm the match for its first side; return winner and loser."""
    sides = tournament_match_service.get_contestants_for_match(match.id)
    first, second = (c.participant_id or c.team_id for c in sides)
    confirmed = tournament_match_service.admin_set_and_confirm_match(
        match.id, admin.id, {first: 2, second: 1}
    )
    assert confirmed.is_ok(), confirmed.unwrap_err()
    return str(first), str(second)


def test_out_states_se_bracket_end_to_end(tournaments, party, users, admin):
    tournament = _make_se(tournaments, party, users, admin)
    everyone = _participant_ids(tournament)
    assert len(everyone) == 8
    assert _out_states(tournament) == dict.fromkeys(everyone, NOT_OUT)

    matches = tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )
    quarters = [m for m in matches if m.round == 0]
    semis = [m for m in matches if m.round == 1]
    p3 = next(m for m in matches if m.bracket is Bracket.THIRD_PLACE)
    final = next(
        m
        for m in matches
        if m.round == p3.round and m.bracket is not Bracket.THIRD_PLACE
    )
    assert (len(quarters), len(semis)) == (4, 2)

    # A first-round loser has no way back.
    lost = {_play_1v1(m, admin)[1] for m in quarters}
    assert len(lost) == 4
    assert _out(_out_states(tournament)) == dict.fromkeys(
        lost, OutReason.BRACKET_LOSS
    )

    # A semifinal loser still plays the match for third place.
    semi_losers = {_play_1v1(m, admin)[1] for m in semis}
    assert _out(_out_states(tournament)) == dict.fromkeys(
        lost, OutReason.BRACKET_LOSS
    )

    third, fourth = _play_1v1(p3, admin)
    assert third in semi_losers and fourth in semi_losers
    lost.add(fourth)
    assert _out(_out_states(tournament)) == dict.fromkeys(
        lost, OutReason.BRACKET_LOSS
    )

    champion, runner_up = _play_1v1(final, admin)
    lost.add(runner_up)
    states = _out_states(tournament)
    assert _out(states) == dict.fromkeys(lost, OutReason.BRACKET_LOSS)
    assert states[champion] is NOT_OUT
    assert states[third] is NOT_OUT


def _make_ffa(created, party, users, admin):
    """Make a started FFA tournament of two lobbies that cut at 3.

    The table pays places 3 and 4 alike, so a lobby ties across the cut.
    """
    tournament = _create(
        created,
        party,
        users,
        'FFA',
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=16,
        group_size_min=2,
        group_size_max=6,
        advancement_count=3,
        point_table=[3, 2, 1, 1],
    )
    generated = build_ffa_round(
        tournament.id, initiator_id=admin.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)
    return tournament


def _lobbies(tournament):
    lobbies = sorted(
        tournament_repository.get_matches_for_tournament(tournament.id),
        key=lambda m: m.group_order or 0,
    )
    assert len(lobbies) == 2
    return lobbies


def _members(match):
    """Return the lobby's contestants by recorded placement, then ID."""
    sides = tournament_match_service.get_contestants_for_match(match.id)
    return [
        str(c.participant_id)
        for c in sorted(
            sides,
            key=lambda c: (
                c.placement is None,
                c.placement or 0,
                str(c.participant_id),
            ),
        )
    ]


def _play_ffa(match, admin):
    """Place the lobby in its natural order and confirm it."""
    placed = tournament_match_service.set_ffa_placements(
        match.id, {cid: i + 1 for i, cid in enumerate(_members(match))}
    )
    assert placed.is_ok(), placed.unwrap_err()
    confirmed = tournament_match_service.confirm_ffa_match(match.id, admin.id)
    assert confirmed.is_ok(), confirmed.unwrap_err()
    return _members(match)[2:]


def _decide(tournament, lobby, tied, admin):
    saved = tournament_qualification_service.save_decision(
        tournament.id,
        tournament_match_service.ffa_lobby_scope(lobby),
        tied,
        reason='Decided at the table.',
        initiator_id=admin.id,
    )
    assert saved.is_ok(), saved.unwrap_err()


def test_out_states_ffa_uses_orga_tie_decision(
    tournaments, party, users, admin
):
    tournament = _make_ffa(tournaments, party, users, admin)
    everyone = _participant_ids(tournament)
    first, second = _lobbies(tournament)
    assert _out_states(tournament) == dict.fromkeys(everyone, NOT_OUT)

    # Places 3 and 4 tie across the cut of 3.
    first_tied = _play_ffa(first, admin)
    _decide(tournament, first, first_tied, admin)
    kept, cut = first_tied

    # A confirmed lobby cuts on its own, the other lobby is still open.
    assert _out(_out_states(tournament)) == {cut: OutReason.FFA_CUT}

    second_tied = _play_ffa(second, admin)
    states = _out_states(tournament)
    assert _out(states) == {cut: OutReason.FFA_CUT}
    assert states[kept] is NOT_OUT

    # An undecided tie across the cut keeps both of its members in.
    assert all(states[cid] is NOT_OUT for cid in second_tied)

    _decide(tournament, second, second_tied, admin)
    assert _out(_out_states(tournament)) == {
        cut: OutReason.FFA_CUT,
        second_tied[1]: OutReason.FFA_CUT,
    }

    withdrawn = tournament_qualification_service.withdraw_decision(
        tournament.id,
        tournament_match_service.ffa_lobby_scope(first),
        contestant_ids=first_tied,
        reason='Withdrawn at the table.',
        initiator_id=admin.id,
    )
    assert withdrawn.is_ok(), withdrawn.unwrap_err()
    assert _out(_out_states(tournament)) == {second_tied[1]: OutReason.FFA_CUT}


def _advance(tournament, admin):
    """Draft the next FFA round and build its lobbies."""
    target = tournament_seeding_service.prepare_ffa_round_draft(
        tournament.id, initiator_id=admin.id
    ).unwrap()
    board = tournament_seeding_service.get_board(tournament.id, target).unwrap()
    generated = tournament_seeding_service.generate_from_seeding(
        tournament.id,
        target,
        expected_version=board.version,
        initiator_id=admin.id,
    )
    assert generated.is_ok(), generated.unwrap_err()


def test_out_states_ffa_next_round_keeps_the_earlier_cut(
    tournaments, party, users, admin
):
    tournament = _make_ffa(tournaments, party, users, admin)
    first, second = _lobbies(tournament)
    cut = set()
    for lobby in (first, second):
        tied = _play_ffa(lobby, admin)
        _decide(tournament, lobby, tied, admin)
        cut.add(tied[1])
    assert _out(_out_states(tournament)) == dict.fromkeys(
        cut, OutReason.FFA_CUT
    )

    # The lobby of the next round is open: no survivor is out yet.
    _advance(tournament, admin)
    (lobby,) = [
        m
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
        if m.round == 1
    ]
    assert len(_members(lobby)) == 6
    assert _out(_out_states(tournament)) == dict.fromkeys(
        cut, OutReason.FFA_CUT
    )

    # Places 5 and 6 sit below the open tie across the cut, places 3 and 4
    # inside of it.
    placed = _members(lobby)
    _play_ffa(lobby, admin)
    states = _out_states(tournament)
    assert _out(states) == dict.fromkeys(
        cut | set(placed[4:]), OutReason.FFA_CUT
    )
    assert all(states[cid] is NOT_OUT for cid in placed[:4])


def test_out_states_are_keyed_by_team_in_a_team_tournament(
    tournaments, party, users, admin
):
    tournament = _create(
        tournaments,
        party,
        users,
        'Teams',
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    members = tournament_repository.get_participants_for_tournament(
        tournament.id
    )
    teams = []
    for i in range(0, 8, 2):
        team, _ = tournament_team_service.create_team(
            tournament.id, f'ElimTeam{i}x{uuid4().hex[:8]}', members[i].user_id
        ).unwrap()
        teams.append(team)
        tournament_repository.update_participant(
            replace(members[i + 1], team_id=team.id)
        )
    db.session.commit()
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)
    team_ids = {str(t.id) for t in teams}
    assert _out_states(tournament) == dict.fromkeys(team_ids, NOT_OUT)

    matches = tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )
    semis = [m for m in matches if m.round == 0]
    p3 = next(m for m in matches if m.bracket is Bracket.THIRD_PLACE)
    semi_losers = {_play_1v1(m, admin)[1] for m in semis}
    assert semi_losers < team_ids
    assert _out(_out_states(tournament)) == {}

    _, fourth = _play_1v1(p3, admin)
    assert _out(_out_states(tournament)) == {fourth: OutReason.BRACKET_LOSS}


def _make_playoff_tournament(created, party, users, admin):
    tournament = _create(
        created,
        party,
        users,
        'Playoffs',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    generated = tournament_match_service.generate_round_robin_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)
    return tournament


def _play_groups(tournament, admin):
    """Play every group match; the lower ID always wins.

    The winner of group 0 wins by a wide margin, so no two group
    winners share a record and no seed band stays open.
    """
    matches = tournament_repository.get_matches_for_tournament(tournament.id)
    sides = tournament_repository.get_contestants_for_tournament(tournament.id)
    members: dict[int, list] = {}
    for match in matches:
        members.setdefault(match.group_order, []).extend(
            c.participant_id for c in sides[match.id]
        )
    for match in matches:
        group_top = min(members[match.group_order], key=str)
        ids = [c.participant_id for c in sides[match.id]]
        low, high = sorted(ids, key=str)
        margin = 10 if match.group_order == 0 and low == group_top else 1
        confirmed = tournament_match_service.admin_set_and_confirm_match(
            match.id, admin.id, {low: margin, high: 0}
        )
        assert confirmed.is_ok(), confirmed.unwrap_err()


def _release(tournament, admin):
    board = tournament_seeding_service.ensure_playoff_draft(
        tournament.id
    ).unwrap()
    released = tournament_qualification_service.release_playoffs(
        tournament.id, expected_version=board.version, initiator_id=admin.id
    )
    assert released.is_ok(), released.unwrap_err()


def test_out_states_unrelease_brings_non_qualifiers_back(
    tournaments, party, users, admin
):
    tournament = _make_playoff_tournament(tournaments, party, users, admin)
    everyone = _participant_ids(tournament)
    _play_groups(tournament, admin)
    qualifiers = {
        q.contestant_id
        for q in tournament_qualification_service.get_qualification(
            tournament.id
        )
        .unwrap()
        .qualifiers
    }
    assert len(qualifiers) == 4
    left_out = everyone - qualifiers
    assert len(left_out) == 4

    # Nobody is out before the release.
    assert _out_states(tournament) == dict.fromkeys(everyone, NOT_OUT)

    _release(tournament, admin)
    states = _out_states(tournament)
    assert _out(states) == dict.fromkeys(left_out, OutReason.NOT_QUALIFIED)
    assert all(states[cid] is NOT_OUT for cid in qualifiers)

    undone = tournament_qualification_service.unrelease_playoffs(
        tournament.id,
        reason='The seeding was wrong.',
        initiator_id=admin.id,
    )
    assert undone.is_ok(), undone.unwrap_err()
    assert _out_states(tournament) == dict.fromkeys(everyone, NOT_OUT)


def test_out_states_release_without_phase_two_matches_fails_nobody(
    tournaments, party, users, admin
):
    tournament = _make_playoff_tournament(tournaments, party, users, admin)
    everyone = _participant_ids(tournament)
    _play_groups(tournament, admin)
    _release(tournament, admin)
    assert OutReason.NOT_QUALIFIED in _out_states(tournament).values()

    # No match is left to say who qualified.
    tournament_repository.delete_contestants_for_tournament(tournament.id)
    tournament_repository.delete_matches_for_tournament(tournament.id)
    released = tournament_repository.get_tournament(tournament.id)
    assert released.playoff_released_at is not None
    assert _out_states(tournament) == dict.fromkeys(everyone, NOT_OUT)


@contextmanager
def _recorded_statements():
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)


def test_out_states_batch_loads_matches_and_sides_once(
    tournaments, party, users, admin
):
    started = [_make_se(tournaments, party, users, admin) for _ in range(3)]
    first_round = [
        m
        for m in tournament_repository.get_matches_for_tournament(started[0].id)
        if m.round == 0
    ]
    lost = _play_1v1(first_round[0], admin)[1]
    ids = [t.id for t in started]
    db.session.commit()
    db.session.expire_all()

    with _recorded_statements() as statements:
        batch = tournament_elimination_service.get_out_states_for_tournaments(
            ids
        )

    assert set(batch) == set(ids)
    assert _out(batch[ids[0]]) == {lost: OutReason.BRACKET_LOSS}
    assert _out(batch[ids[1]]) == _out(batch[ids[2]]) == {}
    assert all(len(states) == 8 for states in batch.values())
    matches = [s for s in statements if 'FROM lan_tournament_matches' in s]
    sides = [
        s for s in statements if 'FROM lan_tournament_match_contestants' in s
    ]
    assert (len(matches), len(sides)) == (1, 1)
    # Only a free-for-all phase needs the tie decisions.
    assert not [
        s
        for s in statements
        if 'FROM lan_tournament_qualification_decisions' in s
    ]
    for tournament in started:
        assert (
            tournament_elimination_service.get_out_states(tournament.id)
            == batch[tournament.id]
        )


def test_out_states_of_an_unknown_tournament_are_empty():
    unknown = generate_uuid7()
    assert tournament_elimination_service.get_out_states(unknown) == {}
    assert (
        tournament_elimination_service.get_out_states_for_tournaments([unknown])
        == {}
    )
