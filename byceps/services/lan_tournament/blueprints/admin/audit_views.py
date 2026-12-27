"""Admin routes for the audit log of a tournament."""

from flask import request
from flask_babel import ngettext

from byceps.services.lan_tournament import (
    audit_view_helpers,
    tournament_log_service,
)
from byceps.services.party import party_service
from byceps.util.framework.templating import templated
from byceps.util.views import permission_required

from .views import _get_tournament_or_404, blueprint


_PER_PAGE = 50
# A larger number would overflow the SQL offset.
_MAX_PAGE = 1_000_000


@blueprint.get('/tournaments/<tournament_id>/audit-log')
@permission_required('lan_tournament.administrate')
@templated
def audit_log(tournament_id):
    """Show the audit log of a tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    groups = audit_view_helpers.EVENT_GROUPS
    group = request.args.get('group') or None
    page = request.args.get('page', 1, type=int)
    if group is not None and group not in groups:
        group, page = None, 1
    if not 1 <= page <= _MAX_PAGE:
        page = 1

    prefixes = groups[group].event_types if group else ()
    pagination = _get_page(tournament.id, prefixes, page)
    if page > 1 and not pagination.items:
        pagination = _get_page(tournament.id, prefixes, 1)

    entries = pagination.items
    names = audit_view_helpers.build_audit_names(tournament, entries)

    return {
        'tournament': tournament,
        'party': party_service.get_party(tournament.party_id),
        'group': group,
        'group_options': [(key, g.label()) for key, g in groups.items()],
        'rows': [audit_view_helpers.describe(e, names) for e in entries],
        'pagination': pagination,
        'summary': _summary(pagination),
    }


def _get_page(tournament_id, prefixes, page):
    return tournament_log_service.get_page_for_tournament(
        tournament_id, prefixes=prefixes, page=page, per_page=_PER_PAGE
    )


def _summary(pagination) -> str | None:
    if not pagination.items:
        return None

    first = (pagination.page - 1) * pagination.per_page + 1
    return ngettext(
        '%(first)s to %(last)s of %(num)s entry',
        '%(first)s to %(last)s of %(num)s entries',
        pagination.total,
        first=first,
        last=first + len(pagination.items) - 1,
    )
