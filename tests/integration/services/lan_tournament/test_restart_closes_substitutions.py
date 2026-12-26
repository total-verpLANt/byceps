"""
tests.integration.services.lan_tournament.test_restart_closes_substitutions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A restart closes the open and active substitutions, so that nobody
stays held as an original.
"""

# ruff: noqa: F811 -- the fixtures are imported

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_participant_service as participant_service,
    tournament_restart_service as restart_service,
    tournament_substitute_repository,
    tournament_team_service as team_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.substitution import (
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.util.uuid import generate_uuid7

from tests.integration.services.lan_tournament.test_substitute_service import (  # noqa: F401
    CANDIDATE,
    CAPTAIN_A,
    CAPTAIN_B,
    MEMBER_A1,
    MEMBER_A2,
    MEMBER_B,
    OTHER_CANDIDATE,
    TEAMLESS,
    THIRD_CANDIDATE,
    TICKETLESS,
    _accepted,
    _activated,
    _ok,
    _request,
    _row,
    _set_status,
    enqueue,
    users,
    world,
)

REASON = 'The tournament was restarted.'
RETURNED = SubstitutionStatus.RETURNED
REJECTED = SubstitutionStatus.REJECTED


def _restart(w, captain=TEAMLESS):
    return restart_service.create_team_with_restart(
        w.tournament.id,
        f'Late team {generate_uuid7()}',
        w.users[captain].id,
        reason='A late team joins',
        confirm_restart=True,
        initiator_id=w.users[TICKETLESS].id,
    )


def _substitutions(w, team):
    return {
        s.id: s
        for s in tournament_substitute_repository.get_substitutions_for_team(
            team.id
        )
    }


def test_restart_closes_every_open_and_active_substitution(world):
    w = world()
    active = _activated(w, MEMBER_A1, CANDIDATE)
    accepted = _accepted(w, MEMBER_A2, OTHER_CANDIDATE)
    requested = _ok(_request(w, MEMBER_B, THIRD_CANDIDATE, requester=CAPTAIN_B))

    _ok(_restart(w))

    found = {**_substitutions(w, w.team_a), **_substitutions(w, w.team_b)}
    assert found[active.id].status is RETURNED
    assert found[active.id].return_reason == REASON
    assert found[accepted.id].status is REJECTED
    assert found[requested.id].status is REJECTED
    assert found[requested.id].review_reason == REASON
    closing = [
        (e.event_type, e.data['substitution_id'])
        for e in tournament_log_service.get_entries_for_tournament(
            w.tournament.id
        )
        if e.data.get('reason') == REASON and 'substitution_id' in e.data
    ]
    assert sorted(closing) == sorted(
        [
            ('participant-substitute-returned', str(active.id)),
            ('participant-substitute-rejected', str(accepted.id)),
            ('participant-substitute-rejected', str(requested.id)),
        ]
    )
    # Nobody is reactivated, and the substitute keeps the place.
    assert _row(w, MEMBER_A1) is None
    assert _row(w, CANDIDATE).team_id == w.team_a.id


def test_the_original_can_sign_up_again_after_a_restart(world):
    w = world()
    _activated(w, MEMBER_A1, CANDIDATE)
    _activated(w, MEMBER_B, OTHER_CANDIDATE, requester=CAPTAIN_B)

    _ok(_restart(w))

    added = participant_service.admin_add_participant(
        w.tournament.id,
        w.users[MEMBER_B].id,
        initiator=w.users[TICKETLESS],
    )
    assert added.is_ok(), added.unwrap_err()

    _set_status(w.tournament.id, TournamentStatus.REGISTRATION_OPEN)
    seated = team_service.join_team_by_user(w.team_b.id, w.users[MEMBER_A1].id)
    assert seated.is_ok(), seated.unwrap_err()


def _set_max_players(w, value):
    db.session.get(DbTournament, w.tournament.id).max_players = value
    db.session.commit()


def test_restart_for_a_new_captain_ignores_max_players(world):
    w = world()
    _set_max_players(w, 6)

    created = _restart(w, captain=CANDIDATE)

    assert created.is_ok(), created.unwrap_err()
    assert _row(w, CANDIDATE).team_id == created.unwrap()[0].id
