"""
byceps.services.onsite.onsite_access_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Who may see and who may edit the on-site page of a party.
"""

from byceps.services.authn.session.models import CurrentUser
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_service
from byceps.services.user.models import UserID


_VIEW_PERMISSIONS = ('onsite.view', 'onsite.manage', 'announcement.publish')


def may_view(user: CurrentUser, party_id: PartyID) -> bool:
    """Return whether the user has an on-site right or uses a ticket."""
    return any(
        map(user.has_permission, _VIEW_PERMISSIONS)
    ) or ticket_service.uses_any_ticket_for_party(user.id, party_id)


def is_checked_in(user_id: UserID, party_id: PartyID) -> bool:
    """Return whether the user of one of the tickets has checked in."""
    return any(
        ticket.user_checked_in
        for ticket in ticket_service.get_tickets_used_by_user(user_id, party_id)
    )


def may_see_strip(user: CurrentUser, party_id: PartyID) -> bool:
    """Return whether the user is an orga by permission or has checked in."""
    return any(map(user.has_permission, _VIEW_PERMISSIONS)) or is_checked_in(
        user.id, party_id
    )


def may_edit(user: CurrentUser) -> bool:
    """Return whether the user may edit the on-site page."""
    return user.has_permission('onsite.manage')


def may_edit_messages(user: CurrentUser) -> bool:
    """Return whether the user may edit messages on the on-site page."""
    return user.has_permission('announcement.publish')
