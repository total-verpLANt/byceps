"""Admin routes for the audit log of a tournament."""

from flask import request, url_for
from flask_babel import gettext, ngettext

from byceps.services.lan_tournament import (
    audit_view_helpers,
    tournament_log_service,
)
from byceps.services.lan_tournament.table_view_helpers import (
    build_headers,
    build_suggestions,
    find_named,
    is_default_sort,
    parse_search,
    parse_sort,
    SortColumn,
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
    search = parse_search(request.args.get('q'))
    columns = _columns()
    sort = parse_sort(
        request.args.get('sort'), request.args.get('dir'), columns
    )
    ranks = _ranks(tournament.id, sort.key)
    persons = tournament_log_service.get_persons(tournament.id)
    named = find_named(search, ((i, name) for i, name, _ in persons))

    def get_page(number):
        return tournament_log_service.get_page_for_tournament(
            tournament.id,
            prefixes=prefixes,
            page=number,
            per_page=_PER_PAGE,
            person=search,
            person_ids=named,
            sort=sort.key,
            descending=sort.descending,
            ranks=ranks,
        )

    pagination = get_page(page)
    if page > 1 and not pagination.items:
        pagination = get_page(1)

    def url(sort, **args) -> str:
        sort_args = (
            {}
            if is_default_sort(sort, columns)
            else {'sort': sort.key, 'dir': sort.direction}
        )
        return url_for(
            '.audit_log',
            tournament_id=tournament.id,
            group=group,
            q=search or None,
            **sort_args,
            **args,
        )

    entries = pagination.items
    names = audit_view_helpers.build_audit_names(tournament, entries)

    return {
        'tournament': tournament,
        'party': party_service.get_party(tournament.party_id),
        'group': group,
        'group_options': [(key, g.label()) for key, g in groups.items()],
        'search': search,
        'suggestions': build_suggestions(
            (name, ngettext('%(num)s entry', '%(num)s entries', count))
            for _, name, count in persons
        ),
        'sort': sort,
        'is_default_sort': is_default_sort(sort, columns),
        'headers': build_headers(columns, sort, url),
        'prev_url': (
            url(sort, page=pagination.prev_num) if pagination.has_prev else None
        ),
        'next_url': (
            url(sort, page=pagination.next_num) if pagination.has_next else None
        ),
        'rows': [audit_view_helpers.describe(e, names) for e in entries],
        'summary': _summary(pagination),
    }


def _columns() -> tuple[SortColumn, ...]:
    return (
        SortColumn(
            key='time', label=gettext('Logged at'), starts_descending=True
        ),
        SortColumn(key='area', label=gettext('Area')),
        SortColumn(key='action', label=gettext('Action')),
        SortColumn(key='person', label=gettext('Person')),
    )


def _ranks(tournament_id, sort_key) -> dict[str, int] | None:
    """Return the order of the translated texts, which SQL cannot know."""
    if sort_key == 'area':
        return audit_view_helpers.rank_areas()
    if sort_key == 'action':
        return audit_view_helpers.rank_actions(
            tournament_log_service.get_label_samples(tournament_id)
        )
    return None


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
