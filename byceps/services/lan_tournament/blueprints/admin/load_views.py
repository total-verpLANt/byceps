"""Admin routes for the load overview of the players."""

from datetime import datetime, UTC

from flask import (
    g,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import format_date, gettext, lazy_gettext

from byceps.services.lan_tournament import tournament_load_service
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_INVALID_NOTICE,
    get_dashboard_csrf_token,
    validate_dashboard_csrf,
)
from byceps.services.lan_tournament.dashboard_view_helpers import (
    TRANSPORT_ERROR_CSRF_INVALID,
    TRANSPORT_ERROR_INVALID,
    TRANSPORT_ERROR_STALE,
)
from byceps.services.lan_tournament.models.tournament_load import PlayerLoad
from byceps.services.user import user_service
from byceps.util.framework.flash import flash_success
from byceps.util.framework.templating import templated
from byceps.util.views import permission_required

from . import server_views
from .views import (
    _dashboard_thresholds_card,
    _get_party_or_404,
    _maintenance_rows,
    _parse_threshold_minutes,
    _parse_threshold_version,
    _single_form_value,
    _THRESHOLD_ACTIONS,
    _THRESHOLD_ECHO_LENGTH,
    _threshold_notice,
    blueprint,
)


_SEARCH_LENGTH = 64

_COLUMNS = (
    ('name', lazy_gettext('Player')),
    ('registered', lazy_gettext('Signed up')),
    ('active', lazy_gettext('Active')),
    ('finished', lazy_gettext('Finished')),
    ('open', lazy_gettext('Open matches at the same time')),
)

_SORT_VALUES = {
    'name': lambda p: (p.screen_name or '').casefold(),
    'registered': lambda p: p.registered,
    'active': lambda p: p.active,
    'finished': lambda p: p.finished,
    'open': lambda p: p.open_matches,
}


@blueprint.get('/for_party/<party_id>/load')
@permission_required('lan_tournament.view')
@templated
def load(party_id):
    """Show in how many tournaments each player of the party is."""
    party = _get_party_or_404(party_id)

    sort = request.args.get('sort')
    if sort not in _SORT_VALUES:
        sort = 'active'
    direction = request.args.get('dir')
    if direction not in ('asc', 'desc'):
        direction = 'asc' if sort == 'name' else 'desc'
    show = 'flagged' if request.args.get('show') == 'flagged' else 'all'
    search = request.args.get('q', '')[:_SEARCH_LENGTH].strip()

    yellow, red = tournament_load_service.get_effective_load_thresholds(
        party.id
    )
    loads = tournament_load_service.get_load(party.id)

    shown = _select_loads(
        loads,
        search=search,
        min_active=yellow if show == 'flagged' else 0,
        sort=sort,
        descending=direction == 'desc',
    )

    def column(key, label):
        is_current = key == sort
        next_direction = 'asc' if key == 'name' else 'desc'
        if is_current:
            next_direction = 'asc' if direction == 'desc' else 'desc'
        return {
            'label': label,
            'is_number': key != 'name',
            'sorted': direction if is_current else None,
            'url': url_for(
                '.load',
                party_id=party.id,
                sort=key,
                dir=next_direction,
                show=show if show == 'flagged' else None,
                q=search or None,
            ),
        }

    return {
        'party': party,
        'columns': [column(key, label) for key, label in _COLUMNS],
        'rows': [_load_row(entry, yellow, red) for entry in shown],
        'total_count': len(loads),
        'yellow': yellow,
        'red': red,
        'sort': sort,
        'direction': direction,
        'show': show,
        'search': search,
        'loaded_at': datetime.now(UTC),
    }


def _select_loads(
    loads: list[PlayerLoad],
    *,
    search: str,
    min_active: int,
    sort: str,
    descending: bool,
) -> list[PlayerLoad]:
    """Filter by screen name and level, then sort.

    Equal values keep the most active player first, then the most
    signed up, then the name.
    """
    needle = search.casefold()
    selected = sorted(
        (
            p
            for p in loads
            if p.active >= min_active
            and needle in (p.screen_name or '').casefold()
        ),
        key=lambda p: (
            -p.active,
            -p.registered,
            (p.screen_name or '').casefold(),
            str(p.user_id),
        ),
    )
    selected.sort(key=_SORT_VALUES[sort], reverse=descending)
    return selected


def _load_row(entry: PlayerLoad, yellow: int, red: int) -> dict:
    if entry.active >= red:
        level = 'r'
    elif entry.active >= yellow:
        level = 'y'
    else:
        level = ''

    return {
        'name': entry.screen_name or gettext('Deleted user'),
        'tournament_names': entry.active_tournament_names,
        'registered': entry.registered,
        'active': entry.active,
        'finished': entry.finished,
        'open_matches': entry.open_matches,
        'level': level,
    }


# -------------------------------------------------------------------- #
# warning thresholds, a card of the maintenance tab
# -------------------------------------------------------------------- #


@blueprint.post('/for_party/<party_id>/maintenance/load-thresholds')
@permission_required('lan_tournament.maintain')
def update_load_thresholds(party_id):
    """Save or reset the load thresholds of the party.

    The party comes from the URL. Every field is untrusted, the hidden
    version included: one that does not parse is stale, never an error page.
    """
    party = _get_party_or_404(party_id)
    submitted = _submitted_load_thresholds()

    csrf_result = validate_dashboard_csrf(
        g.user, _single_form_value('csrf_token')
    )
    if csrf_result.is_err():
        return _load_thresholds_page(
            party,
            submitted,
            403,
            notice=_threshold_notice(
                TRANSPORT_ERROR_CSRF_INVALID, str(CSRF_INVALID_NOTICE)
            ),
        )

    action = _single_form_value('action')
    if action not in _THRESHOLD_ACTIONS:
        return _load_thresholds_page(
            party,
            submitted,
            422,
            notice=_threshold_notice(
                TRANSPORT_ERROR_INVALID, gettext('Invalid form data.')
            ),
        )

    version = _parse_threshold_version(
        _single_form_value('expected_revision'),
        _single_form_value('expected_updated_at'),
    )
    if version is None:
        return _load_thresholds_stale_page(party, submitted)
    expected_revision, expected_updated_at = version

    if action == 'reset':
        result = tournament_load_service.reset_party_load_thresholds(
            party.id,
            expected_revision=expected_revision,
            expected_updated_at=expected_updated_at,
            initiator_id=g.user.id,
        )
        done_text = gettext('The load thresholds were reset to the default.')
    else:
        yellow = _parse_threshold_minutes(_single_form_value('yellow_count'))
        red = _parse_threshold_minutes(_single_form_value('red_count'))
        if yellow is None or red is None:
            errors = {}
            if yellow is None:
                errors['yellow'] = gettext(
                    tournament_load_service.INVALID_YELLOW_COUNT_ERROR
                )
            if red is None:
                errors['red'] = gettext(
                    tournament_load_service.INVALID_RED_COUNT_ERROR
                )
            return _load_thresholds_page(party, submitted, 422, errors=errors)

        result = tournament_load_service.set_party_load_thresholds(
            party.id,
            yellow_count=yellow,
            red_count=red,
            expected_revision=expected_revision,
            expected_updated_at=expected_updated_at,
            initiator_id=g.user.id,
        )
        done_text = gettext('The load thresholds were saved.')

    if result.is_err():
        error = result.unwrap_err()
        if error == tournament_load_service.LOAD_THRESHOLDS_STALE_ERROR:
            return _load_thresholds_stale_page(party, submitted)

        field = (
            'yellow'
            if error == tournament_load_service.INVALID_YELLOW_COUNT_ERROR
            else 'red'
        )
        errors = {field: gettext(error)}
        # The service reports only the first field out of range.
        if (
            action == 'save'
            and field == 'yellow'
            and not 1 <= red <= tournament_load_service.MAX_THRESHOLD_COUNT
        ):
            errors['red'] = gettext(
                tournament_load_service.INVALID_RED_COUNT_ERROR
            )
        return _load_thresholds_page(party, submitted, 422, errors=errors)

    flash_success(done_text)

    return redirect(url_for('.maintenance', party_id=party.id), code=303)


def _submitted_load_thresholds() -> dict[str, str]:
    """Return what the card sent, bounded, to show it again."""
    return {
        key: request.form.get(name, '')[:_THRESHOLD_ECHO_LENGTH]
        for key, name in (
            ('yellow', 'yellow_count'),
            ('red', 'red_count'),
            ('revision', 'expected_revision'),
            ('updated_at', 'expected_updated_at'),
        )
    }


def _load_thresholds_stale_page(party, submitted):
    return _load_thresholds_page(
        party,
        submitted,
        409,
        notice=_threshold_notice(
            TRANSPORT_ERROR_STALE,
            gettext(
                'The thresholds were changed in the meantime. Please reload.'
            ),
        ),
    )


def _load_thresholds_page(
    party, submitted, status, *, notice=None, errors=None
):
    """Render the tab again, with what the card sent and why it was refused."""
    html = render_template(
        'admin/lan_tournament/maintenance.html',
        party=party,
        rows=_maintenance_rows(party),
        thresholds=_dashboard_thresholds_card(party),
        load_thresholds=_load_thresholds_card(
            party, submitted=submitted, notice=notice, errors=errors
        ),
        server_health=server_views.server_health_context(party),
    )

    return make_response(html, status)


@blueprint.app_template_global('lan_tournament_load_thresholds_card')
def _load_thresholds_card(
    party, *, submitted=None, notice=None, errors=None
) -> dict:
    """Return the maintenance card of the load thresholds.

    The values, the source line and the version come from one read of the
    override. A refused card shows what it sent, version included.
    """
    override = tournament_load_service.get_party_load_thresholds(party.id)
    if override is None:
        yellow = tournament_load_service.DEFAULT_YELLOW_COUNT
        red = tournament_load_service.DEFAULT_RED_COUNT
        source = 'deployment'
        source_line = gettext(
            'Default: %(yellow)d and %(red)d active tournaments',
            yellow=yellow,
            red=red,
        )
        revision, updated_at = '0', ''
    else:
        yellow, red = override.yellow_count, override.red_count
        source = 'party'
        actor = user_service.find_user(override.updated_by)
        source_line = gettext(
            'Set for this party by %(actor)s on %(date)s',
            actor=(actor.screen_name if actor else None)
            or gettext('Deleted orga'),
            date=format_date(override.updated_at, format='medium'),
        )
        revision = str(override.revision)
        updated_at = override.updated_at.isoformat(timespec='microseconds')

    sent = submitted or {
        'yellow': str(yellow),
        'red': str(red),
        'revision': revision,
        'updated_at': updated_at,
    }

    return {
        'action_url': url_for('.update_load_thresholds', party_id=party.id),
        'csrf_token': get_dashboard_csrf_token(g.user),
        'source': source,
        'source_line': source_line,
        'yellow': sent['yellow'],
        'red': sent['red'],
        'revision': sent['revision'],
        'updated_at': sent['updated_at'],
        'notice': notice,
        'errors': errors or {},
    }
