"""
tests.integration.services.lan_tournament.test_ffa_per_lobby_cut
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A confirmed single-track or losers lobby cuts its own contestants. Its
sibling lobbies of the round never decide that cut.
"""

from datetime import datetime, UTC
from uuid import uuid4

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_routes import (  # noqa: F401
    _ack_box,
    _cells,
    _client,
    ADMIN,
    administrator,
    EN,
    extra,
    initiator,
    users,
    world,
)

from byceps.services.lan_tournament import (
    tournament_domain_service,
    tournament_elimination_service,
    tournament_match_service,
    tournament_repository,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    contestant_out_reason,
    OutReason,
)


NOT_OUT = OutReason.NOT_OUT
FFA_CUT = OutReason.FFA_CUT


def _lobby_contestants(lobby):
    return {
        str(c.participant_id or c.team_id)
        for c in tournament_match_service.get_contestants_for_match(lobby.id)
    }


def _unconfirm(scene, lobby, **kwargs):
    return tournament_match_service.unconfirm_match(
        lobby.id, scene.admin.id, reason='Typo in the lobby.', **kwargs
    )


def test_unconfirming_a_lobby_leaves_the_cut_of_its_sibling(world):  # noqa: F811
    w = rb._ffa_world(world, coins_on=False)
    cut_zero, cut_one = w.tied[0][1], w.tied[1][1]
    assert rb._out(w.tournament) == {cut_zero: FFA_CUT, cut_one: FFA_CUT}

    assert _unconfirm(world, w.lobbies[1]).is_ok()

    assert rb._out(w.tournament) == {cut_zero: FFA_CUT}
    assert rb._out_states(w.tournament)[cut_one] is NOT_OUT


def test_unconfirming_a_sibling_lobby_overbooks_nobody(world):  # noqa: F811
    w = rb._ffa_world(world)
    assert rb._free(world, w.victim) == rb.FREE_BEFORE

    unconfirmed = _unconfirm(world, w.lobbies[1])

    assert unconfirmed.is_ok(), unconfirmed.unwrap_err()
    assert rb._marked(w.tournament) == set()
    assert rb._free(world, w.victim) == rb.FREE_BEFORE
    assert tournament_repository.get_match(w.lobbies[0].id).confirmed_by
    assert w.tied[0][1] in rb._out(w.tournament)


def test_unconfirming_the_own_lobby_of_the_cut_contestant_is_gated(world):  # noqa: F811
    w = rb._ffa_world(world)

    refused = _unconfirm(world, w.lobbies[0])

    assert refused.is_err()
    assert rb._marked(w.tournament) == set()
    assert tournament_repository.get_match(w.lobbies[0].id).confirmed_by


def _losers_pool(*, confirmed):
    """Build a losers round of two lobbies, ranked by points, no database."""
    tournament = tournament_domain_service.create_tournament(
        'party',
        'Cup',
        tournament_status=TournamentStatus.ONGOING,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        advancement_count=2,
    )[0]
    now = datetime.now(UTC)
    matches, sides, names = [], {}, []
    for order, confirm in enumerate(confirmed):
        match = TournamentMatch(
            id=uuid4(),
            tournament_id=tournament.id,
            group_order=order,
            match_order=0,
            round=1,
            next_match_id=None,
            confirmed_by=uuid4() if confirm else None,
            created_at=now,
            bracket=Bracket.LOSERS,
            phase=1,
        )
        ids = [str(uuid4()) for _ in range(4)]
        names.append(ids)
        matches.append(match)
        sides[match.id] = [
            TournamentMatchToContestant(
                id=uuid4(),
                tournament_match_id=match.id,
                team_id=None,
                participant_id=cid,
                score=None,
                created_at=now,
                placement=place + 1,
                points=4 - place,
            )
            for place, cid in enumerate(ids)
        ]
    active = {cid for ids in names for cid in ids}
    lobbies = tournament_elimination_service._ffa_lobbies(
        tournament, matches, sides, active
    )
    verdicts = [
        {
            cid: contestant_out_reason(
                tournament, cid, matches, sides, ffa_lobbies=lobbies
            )
            for cid in ids
        }
        for ids in names
    ]
    return verdicts


def test_losers_lobby_cuts_without_waiting_for_its_sibling():
    first, second = _losers_pool(confirmed=[True, False])

    assert [v is FFA_CUT for v in first.values()] == [False, False, True, True]
    assert set(second.values()) == {NOT_OUT}


def test_losers_pool_cuts_both_lobbies_once_both_are_confirmed():
    first, second = _losers_pool(confirmed=[True, True])

    for verdicts in (first, second):
        assert [v is FFA_CUT for v in verdicts.values()] == [
            False,
            False,
            True,
            True,
        ]


def test_winners_lobby_is_never_out(world):  # noqa: F811
    # The lone lobby of a winners pool drops somebody to the losers pool,
    # but nobody is out of the tournament.
    tournament = tournament_domain_service.create_tournament(
        'party',
        'Cup',
        tournament_status=TournamentStatus.ONGOING,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.DOUBLE_ELIMINATION,
        advancement_count=2,
    )[0]
    now = datetime.now(UTC)
    match = TournamentMatch(
        id=uuid4(),
        tournament_id=tournament.id,
        group_order=0,
        match_order=0,
        round=0,
        next_match_id=None,
        confirmed_by=uuid4(),
        created_at=now,
        bracket=Bracket.WINNERS,
        phase=1,
    )
    ids = [str(uuid4()) for _ in range(4)]
    sides = {
        match.id: [
            TournamentMatchToContestant(
                id=uuid4(),
                tournament_match_id=match.id,
                team_id=None,
                participant_id=cid,
                score=None,
                created_at=now,
                placement=place + 1,
                points=4 - place,
            )
            for place, cid in enumerate(ids)
        ]
    }
    lobbies = tournament_elimination_service._ffa_lobbies(
        tournament, [match], sides, set(ids)
    )

    assert {
        contestant_out_reason(
            tournament, cid, [match], sides, ffa_lobbies=lobbies
        )
        for cid in ids
    } == {NOT_OUT}


def test_ack_box_of_a_lobby_lists_the_contestants_of_that_lobby(
    world,  # noqa: F811
    admin_app,
    administrator,  # noqa: F811
):
    w = rb._ffa_world(world)
    lobby = w.lobbies[1]
    owners = {u.id: u for u in world.users}
    expected = {
        owners[p.user_id].screen_name
        for p in tournament_repository.get_participants_for_tournament(
            w.tournament.id
        )
        if str(p.id) in _lobby_contestants(lobby)
    }
    assert len(expected) == 4

    client = _client(admin_app, administrator)
    page = client.get(f'{ADMIN}/matches/{lobby.id}', headers=EN)

    assert page.status_code == 200
    rows = _cells(_ack_box(page.get_data(as_text=True)))
    assert {row[0] for row in rows} == expected


def test_ack_box_of_a_completed_tournament_lists_the_roster(
    world,  # noqa: F811
    admin_app,
    administrator,  # noqa: F811
):
    tournament = rb._tournament(
        world,
        'Completed',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=4,
    )
    roster = world.users[:4]
    for user in roster:
        rb._join(tournament, user)
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    rb._start(world, tournament)
    first, second = rb._round_zero(tournament)[:2]
    rb._play_1v1(first, world.admin)
    rb._play_1v1(second, world.admin)
    (final,) = [
        m
        for m in tournament_repository.get_matches_for_tournament(tournament.id)
        if m.round == 1 and m.bracket is None
    ]
    rb._play_1v1(final, world.admin)
    assert (
        tournament_repository.get_tournament(
            tournament.id, fresh=True
        ).tournament_status
        is TournamentStatus.COMPLETED
    )
    rb._enable(world)

    client = _client(admin_app, administrator)
    page = client.get(f'{ADMIN}/matches/{final.id}', headers=EN)

    assert page.status_code == 200
    rows = _cells(_ack_box(page.get_data(as_text=True)))
    assert {row[0] for row in rows} == {u.screen_name for u in roster}
