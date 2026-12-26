"""
tests.unit.services.lan_tournament.match_ops
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Lock, flush and commit glue around the match service, for test setup.
"""

from byceps.services.lan_tournament import (
    tournament_match_service as engine,
    tournament_seeding_service as seeding,
)
from byceps.util.result import Ok


def build_ffa_round(
    tournament_id,
    round_number=None,
    contestant_ids=None,
    *,
    bracket=None,
    initiator_id=None,
):
    """Generate one FFA round and commit."""
    repository = engine.tournament_repository
    repository.lock_tournament_for_update(tournament_id)
    tournament = repository.get_tournament(tournament_id)
    changed_at = engine._operation_time_of(tournament)

    result = engine._generate_ffa_round_impl(
        tournament_id,
        round_number,
        contestant_ids,
        bracket=bracket,
        initiator_id=initiator_id,
        **engine._changed(changed_at),
    )
    if result.is_err():
        return result

    timing = engine._reconcile_timing_flush(tournament_id, changed_at)
    if timing.is_err():
        return timing

    repository.commit_session()
    return result


def play_ffa_advance(tournament_id, *, pool=None, initiator_id=None):
    """Create the round that follows the confirmed one, without a draft."""
    repository = engine.tournament_repository
    repository.lock_tournament_for_update(tournament_id)
    tournament = repository.get_tournament(tournament_id)
    changed_at = engine._operation_time_of(tournament)

    planned = engine.plan_ffa_advance(tournament, pool)
    if planned.is_err():
        return planned
    plan = planned.unwrap()
    if plan.grand_final_eligible:
        return Ok('grand_final_eligible')

    if engine.is_single_survivor(plan) and not engine.is_lone_losers_round(
        plan
    ):
        completed = seeding._complete_single_survivor_flush(
            tournament, plan, initiator_id
        )
        if completed.is_err():
            repository.rollback_session()
            return completed
        repository.commit_session()
        engine.tournament_completed.send(None, event=completed.unwrap())
        return Ok('completed')

    target = (
        engine.ffa_round_seeding_target(pool, plan.round_number)
        if engine.is_waiting_winners_round(plan)
        else None
    )
    created = engine._create_planned_ffa_rounds(
        tournament,
        plan,
        initiator_id=initiator_id,
        seeding_target=target,
        **engine._changed(changed_at),
    )
    if created.is_err():
        repository.rollback_session()
        return created

    timing = engine._reconcile_timing_flush(tournament_id, changed_at)
    if timing.is_err():
        return timing

    repository.commit_session()
    if pool is None:
        return created
    return Ok(
        'advanced_wb' if pool is engine.Bracket.WINNERS else 'advanced_lb'
    )


def write_score(match_id, contestant_id, score):
    """Write one contestant's score of an unconfirmed match and commit."""
    repository = engine.tournament_repository
    match = repository.get_match(match_id)
    repository.lock_tournament_for_update(match.tournament_id)
    contestant = repository.find_contestant_for_match(
        match_id, participant_id=contestant_id
    ) or repository.find_contestant_for_match(match_id, team_id=contestant_id)
    repository.update_contestant_scores({contestant.id: score})
    repository.commit_session()
    return Ok(None)
