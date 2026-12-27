"""Admin routes for disqualifications."""

from uuid import UUID

from flask import abort, g, request
from flask_babel import gettext

from byceps.services.lan_tournament import (
    tournament_disqualification_service,
    tournament_participant_service,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_substitute_repository,
    tournament_team_service,
)
from byceps.services.lan_tournament.models.match_ruling import (
    TournamentDisqualificationID,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.user import user_service
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.result import Err, Ok
from byceps.util.views import permission_required, redirect_to

from .views import (
    _coin_ack,
    _COIN_REFUSALS,
    _get_tournament_or_404,
    blueprint,
    participants_for_tournament,
)


_SCOPES = ('player', 'team')

# This form's text is shown in the admin area only, so it is not "public".
_REASON_ERRORS = {
    tournament_ruling_service.PUBLIC_TEXT_REQUIRED_ERROR: (
        'A reason is required.'
    ),
    tournament_ruling_service.PUBLIC_TEXT_TOO_LONG_ERROR: (
        'The reason cannot exceed 500 characters.'
    ),
}


@blueprint.post(
    '/tournaments/<tournament_id>/participants/<participant_id>/disqualify'
)
@permission_required('lan_tournament.administrate')
def disqualify_participant(tournament_id, participant_id):
    """Disqualify a player, or their whole team, from the tournament."""
    tournament = _get_tournament_or_404(tournament_id)
    participant = _get_participant_or_404(tournament, participant_id)

    scope = request.form.get('scope', 'player')
    if scope not in _SCOPES or (
        scope == 'team' and participant.team_id is None
    ):
        abort(400)

    # A stale form must not reach the team of somebody who left. Only a
    # substituted-out player can still be disqualified, and only alone.
    substituted_out = participant.removed_at is not None and participant.id in (
        tournament_substitute_repository.get_active_outgoing_participant_ids(
            [tournament.id]
        )
    )
    if substituted_out and scope == 'team':
        abort(400)
    if participant.removed_at is not None and not substituted_out:
        flash_error(
            gettext(
                'Could not disqualify: %(error)s',
                error=gettext('Participant not found.'),
            )
        )
        return redirect_to(
            '.participants_for_tournament', tournament_id=tournament.id
        )

    name = _side_name(participant, scope)

    coin_ack = _coin_ack(tournament.party_id)
    result = tournament_disqualification_service.disqualify(
        tournament.id,
        participant_id=participant.id if scope == 'player' else None,
        team_id=participant.team_id if scope == 'team' else None,
        public_text=request.form.get('public_text', ''),
        internal_note=request.form.get('internal_note'),
        initiator=g.user,
        ack_coin_overbook=coin_ack.acknowledged,
        coin_overbook_reason=coin_ack.reason,
    )

    if result.is_err():
        error_message = result.unwrap_err()
        flash_error(
            gettext(
                'Could not disqualify: %(error)s',
                error=gettext(
                    _REASON_ERRORS.get(error_message, error_message)
                ),
            )
        )
        # The form stays open with what was typed.
        return participants_for_tournament(
            tournament.id,
            disqualify_id=str(participant.id),
            disqualify_values=request.form,
            coin_disqualify=error_message in _COIN_REFUSALS
            or 'ack_coin_overbook' in request.form,
        )

    flash_success(
        gettext(
            '%(name)s has been disqualified from the tournament.', name=name
        )
    )
    return redirect_to(
        '.participants_for_tournament', tournament_id=tournament.id
    )


@blueprint.post(
    '/tournaments/<tournament_id>/disqualifications/<disqualification_id>/lift'
)
@permission_required('lan_tournament.administrate')
def lift_disqualification(tournament_id, disqualification_id):
    """Lift a disqualification; results stay and nobody is added again."""
    tournament = _get_tournament_or_404(tournament_id)

    try:
        disqualification_uuid = TournamentDisqualificationID(
            UUID(disqualification_id)
        )
    except ValueError:
        abort(404)

    # The service takes the ID alone, so check the tournament here.
    found = tournament_ruling_repository.find_disqualification(
        disqualification_uuid
    )
    if found is None or found.tournament_id != tournament.id:
        abort(404)

    match tournament_disqualification_service.lift(found.id, g.user.id):
        case Ok(_):
            flash_success(gettext('The disqualification has been lifted.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not lift the disqualification: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to(
        '.participants_for_tournament', tournament_id=tournament.id
    )


def _get_participant_or_404(
    tournament: Tournament, participant_id: str
) -> TournamentParticipant:
    try:
        participant_uuid = TournamentParticipantID(UUID(participant_id))
    except ValueError:
        abort(404)

    participant = tournament_participant_service.find_participant(
        participant_uuid
    )
    if participant is None or participant.tournament_id != tournament.id:
        abort(404)

    return participant


def _side_name(participant: TournamentParticipant, scope: str) -> str:
    """Return who is named in the flash message."""
    if scope == 'team' and participant.team_id is not None:
        team = tournament_team_service.find_team(participant.team_id)
        return team.name if team else str(participant.team_id)

    user = user_service.get_user(participant.user_id)
    return user.screen_name or str(user.id)
