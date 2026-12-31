"""
byceps.services.onsite.tournament_link_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The tournaments that timetable entries can point to. Reads only.
"""

from importlib import util as importlib_util
from uuid import UUID

from byceps.services.party.models import PartyID

from .models import LinkedTournament


def get_tournaments(party_id: PartyID) -> dict[UUID, LinkedTournament]:
    """Return the party's tournaments by ID, none without the module."""
    if importlib_util.find_spec('byceps.services.lan_tournament') is None:
        return {}

    from byceps.services.lan_tournament import tournament_service

    return {
        tournament.id: LinkedTournament(
            id=tournament.id,
            name=tournament.name,
            status_name=(
                tournament.tournament_status.name
                if tournament.tournament_status
                else None
            ),
            start_time=tournament.start_time,
        )
        for tournament in tournament_service.get_tournaments_for_party(party_id)
    }
