"""
byceps.services.onsite.onsite_access_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Who may see and who may edit the on-site page of a party.
"""

from byceps.services.authn.session.models import CurrentUser
from byceps.services.orga_team import orga_team_service
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_service
from byceps.services.user.models import UserID


def may_view(user_id: UserID, party_id: PartyID) -> bool:
    """Return whether the user uses a ticket or organizes the party."""
    return ticket_service.uses_any_ticket_for_party(
        user_id, party_id
    ) or orga_team_service.is_orga_for_party(user_id, party_id)


def is_checked_in(user_id: UserID, party_id: PartyID) -> bool:
    """Return whether the user of one of the tickets has checked in."""
    return any(
        ticket.user_checked_in
        for ticket in ticket_service.get_tickets_used_by_user(user_id, party_id)
    )


def may_edit(user: CurrentUser, party_id: PartyID) -> bool:
    """Return whether the user may edit the on-site page."""
    return _is_permitted_orga(user, 'onsite.manage', party_id)


def may_edit_messages(user: CurrentUser, party_id: PartyID) -> bool:
    """Return whether the user may edit messages on the on-site page."""
    return _is_permitted_orga(user, 'announcement.publish', party_id)


def _is_permitted_orga(
    user: CurrentUser, permission: str, party_id: PartyID
) -> bool:
    return user.has_permission(permission) and (
        orga_team_service.is_orga_for_party(user.id, party_id)
    )
