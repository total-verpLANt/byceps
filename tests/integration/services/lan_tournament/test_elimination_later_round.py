from uuid import UUID

from tests.integration.services.lan_tournament import (
    test_coin_rebind_paths as rb,
)
from tests.integration.services.lan_tournament.test_coin_rebind_paths import (  # noqa: F401
    admin,
    extra,
    users,
    world,
)

from byceps.services.lan_tournament import (
    tournament_elimination_service,
    tournament_match_service,
    tournament_participant_service,
    tournament_repository,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from tests.integration.services.lan_tournament.match_ops import play_ffa_advance


def test_removing_an_advanced_contestant_keeps_the_cut_one_out(
    world,  # noqa: F811
):
    w = rb._ffa_world(world, coins_on=False)
    victim_cid = w.tied[0][1]
    assert rb._out(w.tournament)[victim_cid] == OutReason.FFA_CUT

    advanced = play_ffa_advance(
        w.tournament.id, initiator_id=world.admin.id
    )
    assert advanced.is_ok(), advanced.unwrap_err()
    round_two = [
        m
        for m in tournament_repository.get_matches_for_tournament(
            w.tournament.id
        )
        if (m.round or 0) == 1
    ]
    assert round_two
    in_round_two = {
        str(c.participant_id)
        for m in round_two
        for c in tournament_match_service.get_contestants_for_match(m.id)
    }
    assert victim_cid not in in_round_two

    first_place = sorted(
        str(c.participant_id)
        for c in tournament_match_service.get_contestants_for_match(
            w.lobbies[0].id
        )
    )[0]
    removed = tournament_participant_service.admin_remove_participant(
        w.tournament.id,
        TournamentParticipantID(UUID(first_place)),
        initiator=world.admin,
    )
    assert removed.is_ok(), removed.unwrap_err()

    states = tournament_elimination_service.get_out_states(w.tournament.id)
    assert states[victim_cid] == OutReason.FFA_CUT
