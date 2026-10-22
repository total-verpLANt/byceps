from datetime import datetime, UTC
from uuid import UUID, uuid4

import pytest

from byceps.services.lan_tournament import (
    tournament_coin_service as coin_service,
    tournament_domain_service,
)
from byceps.services.lan_tournament.models.coin import CoinBinding
from byceps.services.lan_tournament.models.contestant_type import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)


NOT_OUT = OutReason.NOT_OUT

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def tournament(**kwargs):
    return tournament_domain_service.create_tournament(
        'party',
        'Cup',
        **{
            'tournament_status': TournamentStatus.ONGOING,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
            **kwargs,
        },
    )[0]


def team_tournament(**kwargs):
    return tournament(contestant_type=ContestantType.TEAM, **kwargs)


def participant(t, *, cost=5, team_id=None, user_id=None, **kwargs):
    return TournamentParticipant(
        id=uuid4(),
        user_id=user_id or uuid4(),
        tournament_id=t.id,
        substitute_player=False,
        team_id=team_id,
        created_at=BASE,
        coin_cost_bound=cost,
        **kwargs,
    )


def binding(t, p, name='Cup'):
    return CoinBinding(
        tournament_id=t.id,
        tournament_name=name,
        cost=p.coin_cost_bound,
        participant_id=p.id,
    )


def bound_costs(rows, tournaments, out_states=None):
    """Return the held cost per user."""
    by_user = coin_service._bindings_by_user(
        rows, {t.id: t for t in tournaments}, out_states or {}
    )
    return {u: sum(b.cost for b in held) for u, held in by_user.items()}


# fmt: off
@pytest.mark.parametrize(
    'default_coins,adjustment,total',
    [
        pytest.param( 10,      0,  10, id='default_only'),
        pytest.param( 10,      4,  14, id='grant'),
        pytest.param( 10,     -4,   6, id='withdrawal'),
        pytest.param(  0,      7,   7, id='adjustment_without_default'),
        pytest.param(  3,    -10,  -7, id='total_may_be_negative'),
        pytest.param(  0,      0,   0, id='nothing'),
    ],
)
# fmt: on
def test_total_is_default_plus_adjustment(default_coins, adjustment, total):
    t = tournament()
    p = participant(t, cost=4)

    balance = coin_service._balance_of(
        p.user_id,
        default_coins=default_coins,
        adjustment=adjustment,
        bindings=[binding(t, p)],
    )

    assert coin_service._total(default_coins, adjustment) == total
    assert balance.user_id == p.user_id
    assert balance.total == total
    assert balance.bound == 4
    assert balance.free == total - 4
    assert balance.bindings == (binding(t, p),)


# fmt: off
@pytest.mark.parametrize(
    'status',
    [
        pytest.param(TournamentStatus.COMPLETED, id='completed'),
        pytest.param(TournamentStatus.CANCELLED, id='cancelled'),
    ],
)
# fmt: on
def test_released_bindings_not_counted_in_a_finished_tournament(status):
    t = tournament(tournament_status=status)
    p = participant(t)

    assert bound_costs([(p, status, 'Cup')], [t], {t.id: {str(p.id): NOT_OUT}}) == {}


# fmt: off
@pytest.mark.parametrize(
    'out,counted',
    [
        pytest.param(OutReason.NOT_OUT,       True,  id='not_out'),
        pytest.param(OutReason.BRACKET_LOSS,  False, id='bracket_loss'),
        pytest.param(OutReason.FFA_CUT,       False, id='ffa_cut'),
        pytest.param(OutReason.NOT_QUALIFIED, False, id='not_qualified'),
        pytest.param(OutReason.NOT_ON_ROSTER, False, id='not_on_roster'),
    ],
)
# fmt: on
def test_released_bindings_not_counted(out, counted):
    t = tournament()
    p = participant(t, cost=5)

    held = bound_costs(
        [(p, TournamentStatus.ONGOING, 'Cup')], [t], {t.id: {str(p.id): out}}
    )

    assert held == ({p.user_id: 5} if counted else {})


def test_a_missing_verdict_does_not_release_the_coins():
    t = tournament()
    p = participant(t, cost=5)

    held = bound_costs([(p, TournamentStatus.ONGOING, 'Cup')], [t], {})

    assert held == {p.user_id: 5}


def test_released_bindings_are_judged_per_team_in_a_team_tournament():
    t = team_tournament()
    out_team, live_team = uuid4(), uuid4()
    out = participant(t, cost=3, team_id=out_team)
    live = participant(t, cost=4, team_id=live_team)
    rows = [(out, t.tournament_status, 'Cup'), (live, t.tournament_status, 'Cup')]
    states = {
        t.id: {
            str(out_team): OutReason.BRACKET_LOSS,
            str(live_team): NOT_OUT,
            # A verdict keyed by participant would be ignored here.
            str(out.id): NOT_OUT,
        }
    }

    assert bound_costs(rows, [t], states) == {live.user_id: 4}


# fmt: off
@pytest.mark.parametrize(
    'status,counted',
    [
        pytest.param(TournamentStatus.REGISTRATION_OPEN,   True,  id='open'),
        pytest.param(TournamentStatus.REGISTRATION_CLOSED, True,  id='closed'),
        pytest.param(TournamentStatus.ONGOING,             False, id='ongoing'),
        pytest.param(TournamentStatus.PAUSED,              False, id='paused'),
    ],
)
# fmt: on
def test_teamless_participant_is_released_once_a_team_tournament_started(
    status, counted
):
    t = team_tournament(tournament_status=status)
    p = participant(t, cost=5, team_id=None)

    held = bound_costs([(p, status, 'Cup')], [t], {t.id: {}})

    assert held == ({p.user_id: 5} if counted else {})


def test_teamless_participant_of_a_solo_tournament_stays_bound():
    t = tournament(contestant_type=ContestantType.SOLO)
    p = participant(t, cost=5, team_id=None)

    held = bound_costs(
        [(p, TournamentStatus.ONGOING, 'Cup')], [t], {t.id: {str(p.id): NOT_OUT}}
    )

    assert held == {p.user_id: 5}


def test_substitution_outgoing_stays_bound():
    t = team_tournament()
    team = uuid4()
    outgoing = participant(
        t, cost=6, team_id=team, removed_at=BASE
    )
    substitute = participant(t, cost=2, team_id=team)
    rows = [
        (outgoing, TournamentStatus.ONGOING, 'Cup'),
        (substitute, TournamentStatus.ONGOING, 'Cup'),
    ]

    held = bound_costs(rows, [t], {t.id: {str(team): NOT_OUT}})

    assert held == {outgoing.user_id: 6, substitute.user_id: 2}


def test_substitution_outgoing_is_released_with_its_team():
    t = team_tournament()
    team = uuid4()
    outgoing = participant(t, cost=6, team_id=team, removed_at=BASE)
    rows = [(outgoing, TournamentStatus.ONGOING, 'Cup')]

    held = bound_costs(rows, [t], {t.id: {str(team): OutReason.BRACKET_LOSS}})

    assert held == {}


def test_bindings_of_several_tournaments_add_up_per_user():
    a, b = tournament(), tournament()
    user = uuid4()
    pa = participant(a, cost=3, user_id=user)
    pb = participant(b, cost=4, user_id=user)
    other = participant(a, cost=9)
    rows = [
        (pa, TournamentStatus.ONGOING, 'A'),
        (pb, TournamentStatus.ONGOING, 'B'),
        (other, TournamentStatus.ONGOING, 'A'),
    ]

    by_user = coin_service._bindings_by_user(rows, {a.id: a, b.id: b}, {})

    assert [x.tournament_name for x in by_user[user]] == ['A', 'B']
    assert sum(x.cost for x in by_user[user]) == 7
    assert sum(x.cost for x in by_user[other.user_id]) == 9


# fmt: off
@pytest.mark.parametrize(
    'before,after,overbooked',
    [
        pytest.param(  5,  -1, True,  id='fell_below_zero'),
        pytest.param(  0,  -1, True,  id='from_zero_below_zero'),
        pytest.param(  5,   0, False, id='fell_to_zero_only'),
        pytest.param(  5,   3, False, id='dropped_but_still_free'),
        pytest.param(  5,   5, False, id='unchanged'),
        pytest.param( -2,  -2, False, id='already_below_zero_and_did_not_drop'),
        pytest.param( -2,  -1, False, id='below_zero_but_recovered'),
        pytest.param( -2,  -3, True,  id='already_below_zero_and_dropped_further'),
        pytest.param(  1,  10, False, id='gained_coins'),
        pytest.param(None,  -1, True, id='no_budget_before_now_below_zero'),
        pytest.param(None,   0, False, id='no_budget_before_now_exactly_zero'),
        pytest.param(None,   4, False, id='no_budget_before_now_free'),
    ],
)
# fmt: on
def test_overbook_detected_only_when_free_drops_below_zero(
    before, after, overbooked
):
    assert coin_service._is_overbooked(before, after) is overbooked


def test_overbooked_users_are_picked_from_the_snapshot_and_the_result():
    gained, dropped_more, already_below, kept, fell = (
        UUID(int=i) for i in range(5, 0, -1)
    )
    before = {gained: 0, dropped_more: -2, already_below: -2, kept: 5, fell: 5}
    after = {gained: 3, dropped_more: -4, already_below: -2, kept: 2, fell: -1}

    overbooked = coin_service._overbooked_user_ids(before, after)

    # Ascending by ID, whatever the order of the snapshot.
    assert overbooked == (fell, dropped_more)


def test_a_user_missing_from_the_result_is_not_overbooked():
    user = uuid4()

    assert coin_service._overbooked_user_ids({user: 5}, {}) == ()


# fmt: off
@pytest.mark.parametrize(
    'bound,free,conflict',
    [
        pytest.param(5, -1, True,  id='holds_more_than_owned'),
        pytest.param(5,  0, False, id='holds_exactly_what_is_owned'),
        pytest.param(5,  3, False, id='within_budget'),
        pytest.param(0, -4, False, id='holds_nothing'),
    ],
)
# fmt: on
def test_conflict_is_holding_coins_one_does_not_own(bound, free, conflict):
    balance = coin_service._balance_of(
        uuid4(),
        default_coins=0,
        adjustment=bound + free,
        bindings=[
            CoinBinding(
                tournament_id=uuid4(),
                tournament_name='Cup',
                cost=bound,
                participant_id=uuid4(),
            )
        ],
    )

    assert balance.free == free
    assert coin_service._in_conflict(balance) is conflict
