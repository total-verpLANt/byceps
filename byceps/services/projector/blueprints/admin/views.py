"""
byceps.services.projector.blueprints.admin.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime
from math import ceil
from typing import Any
from uuid import UUID

from flask import abort, current_app, g, render_template, request, url_for
from flask_babel import get_locale, gettext, lazy_gettext, ngettext

from byceps.services.announcement import (
    announcement_delivery_service,
    announcement_domain_service,
    announcement_log_service,
    announcement_purge_service,
    announcement_repository,
    announcement_template_service,
    display_name_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    build_log_rows,
    INVALID_INPUT_ERROR,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import (
    Announcement,
    AnnouncementID,
    AnnouncementPriority,
    AnnouncementStatus,
    AnnouncementTemplate,
    DisplayMode,
    Origin,
)
from byceps.services.more.blueprints.admin import item_service
from byceps.services.more.blueprints.admin.item_service import MoreItem
from byceps.services.party import party_service
from byceps.services.party.models import Party, PartyID
from byceps.services.projector import (
    projector_show_service,
    screen_source_service,
)
from byceps.services.projector.models import (
    Orientation,
    ProjectorShow,
    ProjectorShowID,
    ProjectorShowItem,
    ScreenKind,
    ScreenSource,
)
from byceps.services.site import site_service
from byceps.services.user import user_service
from byceps.util.framework.blueprint import create_blueprint
from byceps.util.framework.flash import flash_success
from byceps.util.views import permission_required, redirect_to


blueprint = create_blueprint('projector_admin', __name__)


def _resolve_name(key: NameKey, party: Party) -> str:
    return display_name_service.resolve_name(key, get_locale().language, party)


# --- Monkey-patch "More" party items to include the projector shows ---
if not getattr(item_service.get_party_items, '_projector_patched', False):
    _original_get_party_items = item_service.get_party_items

    def _get_party_items_with_projector(party):
        items = _original_get_party_items(party)
        items.append(
            MoreItem(
                label=_resolve_name(NameKey.projector_admin, party),
                icon='images',
                url=url_for('projector_admin.index', party_id=party.id),
                required_permission='projector.view',
            )
        )
        return items

    _get_party_items_with_projector._projector_patched = True  # type: ignore[attr-defined]
    item_service.get_party_items = _get_party_items_with_projector


KIND_LABELS = {
    ScreenKind.tournament: lazy_gettext('Tournaments'),
    ScreenKind.menu: lazy_gettext('Menu card'),
    ScreenKind.show: lazy_gettext('Combined show'),
}
KIND_FILTERS = (
    ('', lazy_gettext('All')),
    ('tournament', lazy_gettext('Tournaments')),
    ('menu', lazy_gettext('Menu cards')),
    ('show', lazy_gettext('Shows')),
)
ORIENTATION_LABELS = {
    Orientation.landscape: lazy_gettext('Landscape'),
    Orientation.portrait: lazy_gettext('Portrait'),
}
# Beside the name of a screen.
ORIENTATION_SHORT_LABELS = {
    Orientation.landscape: lazy_gettext('landscape'),
    Orientation.portrait: lazy_gettext('portrait'),
}
MODE_LABELS = {
    DisplayMode.banner: lazy_gettext('Banner'),
    DisplayMode.fullscreen: lazy_gettext('Fullscreen'),
    DisplayMode.rotation: lazy_gettext('Alternating'),
}
CAST_FILTERS = (
    ('', lazy_gettext('All')),
    ('active', lazy_gettext('Active')),
    ('scheduled', lazy_gettext('Scheduled')),
    ('draft', lazy_gettext('Draft')),
    ('ended', lazy_gettext('Ended')),
)
CAST_LABELS = dict(CAST_FILTERS[1:])
DEFAULT_SECONDS = 20


# -------------------------------------------------------------------- #
# page


@blueprint.get('/parties/<party_id>')
@permission_required('projector.view')
def index(party_id):
    """Show a tab of the party's projector page, maybe with a dialog."""
    party = _get_party_or_404(party_id)

    tab = request.args.get('tab')
    if tab not in TABS:
        tab = 'over'
    if tab == 'log' and not g.user.has_permission('announcement.view_log'):
        abort(403)

    return _render_page(party, tab, dialog=request.args.get('dialog'))


@blueprint.get('/parties/<party_id>/shows/<uuid:show_id>')
@permission_required('projector.manage')
def show_edit(party_id, show_id):
    """Show the editor of a show."""
    party = _get_party_or_404(party_id)
    show = _get_show_or_404(party, show_id)

    return _render_page(
        party, 'screens', show=show, dialog=request.args.get('dialog')
    )


def _render_page(
    party: Party,
    tab: str,
    *,
    dialog: str | None = None,
    show: ProjectorShow | None = None,
    values: dict | None = None,
    error: str | None = None,
    editor: dict | None = None,
):
    """Render the page; after a refused POST with status 422."""
    context = _build_context(
        party,
        tab,
        dialog=dialog,
        show=show,
        values=values,
        error=error,
        editor=editor,
    )
    status = 422 if error else 200

    return render_template('admin/projector/index.html', **context), status


def _build_context(
    party: Party,
    tab: str,
    *,
    dialog: str | None,
    show: ProjectorShow | None,
    values: dict | None,
    error: str | None,
    editor: dict | None,
) -> dict:
    now = datetime.utcnow()

    if tab == 'log' and request.method == 'GET':
        announcement_log_service.record_due_transitions_and_commit(
            party.id, now
        )

    can_manage = g.user.has_permission('projector.manage')
    purge_url = None
    if (
        g.user.has_permission('announcement.purge_texts')
        and 'onsite_admin.purge_texts_form' in current_app.view_functions
    ):
        purge_url = url_for('onsite_admin.purge_texts_form', party_id=party.id)

    server_names = _get_server_names(party)
    sources = screen_source_service.get_sources(party.id)
    announcements = announcement_repository.get_announcements_for_party(
        party.id
    )

    context = {
        'party': party,
        'tab': tab,
        'tabs': [
            (key, label)
            for key, (label, _, _) in TABS.items()
            if key != 'log' or g.user.has_permission('announcement.view_log')
        ],
        'now': now,
        'page_title': _resolve_name(NameKey.projector_admin, party),
        'can_manage': can_manage,
        'can_publish': g.user.has_permission('announcement.publish'),
        'announcements': announcements,
        'on_air_count': sum(
            announcement_domain_service.is_on_air(a, now) for a in announcements
        ),
        'sources': sources,
        'urls': {s.key: _build_urls(server_names, s.path) for s in sources},
        'kind_labels': KIND_LABELS,
        'orientation_labels': ORIENTATION_LABELS,
        'orientation_short_labels': ORIENTATION_SHORT_LABELS,
        'mode_labels': MODE_LABELS,
        'edit_urls': _build_edit_urls(party, sources, can_manage),
        'purge_url': purge_url,
        'purge_overdue': announcement_purge_service.is_purge_overdue(
            party, now
        ),
        'show': None,
        'dialog': None,
        'error': error,
        'values': values,
        'editing': False,
        'preview_script': False,
    }

    _, build_tab, template = TABS[tab]
    if editor is not None:
        context['tab_template'] = 'admin/projector/broadcast_editor.html'
        context |= editor
        back_url = url_for('.index', party_id=party.id, tab=tab)
    elif show is None:
        context['tab_template'] = template
        context |= build_tab(party, context)
        kept: dict[str, Any] = {
            key: request.args[key]
            for key in ('screen', 'kind', 'status')
            if key in request.args
        }
        kept |= {'party_id': party.id, 'tab': tab}
        back_url = url_for('.index', **kept)
    else:
        context['tab_template'] = 'admin/projector/_show_editor.html'
        context |= _build_editor(party, show, sources, values, server_names)
        back_url = url_for('.show_edit', party_id=party.id, show_id=show.id)

    context['back_url'] = back_url

    if dialog in ('link', 'embed'):
        context |= _build_address_dialog(party, dialog, sources, server_names)
    elif dialog == 'new-show' and can_manage:
        context['dialog'] = dialog
        context['values'] = values or {
            'name': '',
            'orientation': Orientation.landscape.value,
        }
    elif dialog == 'delete-show' and show is not None:
        context['dialog'] = dialog
    elif dialog == 'end' and context['can_publish'] and editor is None:
        context |= _build_end_dialog(party, context)

    return context


def _build_overview(party: Party, context: dict) -> dict:
    now = context['now']
    sources = context['sources']
    announcements = context['announcements']
    on_screen = _select_by_screen(announcements, sources, now)

    wanted = request.args.get('screen')
    selected = next(
        (s for s in sources if s.key == wanted),
        sources[0] if sources else None,
    )

    active = sorted(
        (
            a
            for a in announcements
            if announcement_domain_service.is_on_air(a, now)
        ),
        key=lambda a: (
            a.priority is AnnouncementPriority.urgent,
            a.publish_at,
        ),
        reverse=True,
    )

    return {
        'selected': selected,
        'counts': {key: len(items) for key, items in on_screen.items()},
        'playing': (
            _describe_playing(selected, on_screen[selected.key])
            if selected
            else None
        ),
        'active': _build_cast_rows(party, context, active),
        'onsite_name': _resolve_name(NameKey.onsite_admin, party),
        'strip': announcement_delivery_service.get_strip(party.id, now),
        'nav_name': _resolve_name(NameKey.guest_navigation, party),
        'web_checked_in': request.args.get('web') != 'out',
        'web_phone': request.args.get('phone') == '1',
    }


def _build_screens(party: Party, context: dict) -> dict:
    now = context['now']
    announcements = context['announcements']
    on_screen = _select_by_screen(announcements, context['sources'], now)

    kind = request.args.get('kind', '')
    if kind not in dict(KIND_FILTERS):
        kind = ''

    # A purged message has no title and offers nothing.
    fullscreen = [
        (a, announcement_domain_service.status_at(a, now).value)
        for a in announcements
        if a.display_mode is DisplayMode.fullscreen and a.title
    ]

    return {
        'kind': kind,
        'kind_filters': KIND_FILTERS,
        'listed': [
            s for s in context['sources'] if not kind or s.kind.value == kind
        ],
        'counts': {key: len(items) for key, items in on_screen.items()},
        'item_counts': {
            f'show:{s.slug}': len(s.items)
            for s in projector_show_service.get_shows_for_party(party.id)
        },
        'fullscreen': fullscreen,
    }


def _build_log(party: Party, context: dict) -> dict:
    page = request.args.get('page', default=1, type=int)
    pagination = announcement_log_service.get_entries_for_party(
        party.id, page=max(page, 1)
    )
    user_ids = {e.initiator_id for e in pagination.items if e.initiator_id}
    announcements = context['announcements']

    return {
        'rows': build_log_rows(
            pagination.items, {a.id: a.title for a in announcements}
        ),
        'pagination': pagination,
        'users': user_service.get_users_indexed_by_id(user_ids),
        'area_names': {
            'onsite': _resolve_name(NameKey.onsite_admin, party),
            'projector': context['page_title'],
        },
    }


def _build_broadcasts(party: Party, context: dict) -> dict:
    now = context['now']
    status = request.args.get('status', '')
    if status not in dict(CAST_FILTERS):
        status = ''

    # Messages of this area, and those of Vor Ort that reach the screens.
    casts = sorted(
        (
            a
            for a in context['announcements']
            if a.origin is Origin.projector
            or a.pinned_until is not None
            or announcement_domain_service.is_on_air(a, now)
        ),
        key=lambda a: (
            announcement_domain_service.is_on_air(a, now),
            a.publish_at,
        ),
        reverse=True,
    )
    rows = [
        row
        for row in _build_cast_rows(party, context, casts)
        if not status or row['cast'] == status
    ]

    return {
        'status': status,
        'cast_filters': CAST_FILTERS,
        'rows': rows,
        'count_label': ngettext(
            '%(num)s announcement', '%(num)s announcements', len(rows)
        ),
        'onsite_name': _resolve_name(NameKey.onsite_admin, party),
    }


def _build_templates(party: Party, context: dict) -> dict:
    return {
        'templates': announcement_template_service.get_templates(party.id),
        'template_ref': get_template_ref,
        'mode_labels': MODE_LABELS,
    }


def get_template_ref(template: AnnouncementTemplate) -> str:
    """Return what identifies a template in an address."""
    if template.id is None:
        return f'builtin:{template.builtin_key}'
    return str(template.id)


# Key: label, context builder, template.
TABS = {
    'over': (
        lazy_gettext('Overview'),
        _build_overview,
        'admin/projector/_overview.html',
    ),
    'screens': (
        lazy_gettext('Screens'),
        _build_screens,
        'admin/projector/_screens.html',
    ),
    'news': (
        lazy_gettext('Screen announcements'),
        _build_broadcasts,
        'admin/projector/broadcasts.html',
    ),
    'tpl': (
        lazy_gettext('Templates'),
        _build_templates,
        'admin/projector/_templates.html',
    ),
    'log': (lazy_gettext('Log'), _build_log, 'admin/projector/_log.html'),
}


def _select_by_screen(
    announcements: list[Announcement],
    sources: list[ScreenSource],
    now: datetime,
) -> dict[str, list[Announcement]]:
    return {
        s.key: announcement_domain_service.select_for_screen(
            announcements, s.key, now
        )
        for s in sources
    }


def _describe_playing(
    source: ScreenSource, messages: list[Announcement]
) -> str:
    if not messages:
        if source.announcements_only:
            return gettext('Pause picture')
        return gettext('No announcement')

    message = next(
        (m for m in messages if m.display_mode is DisplayMode.fullscreen),
        messages[0],
    )
    mode = (
        DisplayMode.fullscreen
        if source.announcements_only
        else message.display_mode
    )
    title = ' · '.join(filter(None, (message.title, message.highlight)))
    return f'{MODE_LABELS[mode]} · {title}'


def _build_cast_rows(
    party: Party, context: dict, announcements: list[Announcement]
) -> list[dict]:
    now = context['now']
    screen_names = {s.key: s.title for s in context['sources']}
    onsite_url_allowed = (
        context['can_publish']
        and g.user.has_permission('onsite.view')
        and 'onsite_admin.index' in current_app.view_functions
    )

    rows = []
    for a in announcements:
        row = _build_cast_row(a, screen_names, now)

        url = None
        if a.title and a.origin is Origin.projector:
            if context['can_publish']:
                url = url_for(
                    'projector_admin.broadcast_edit',
                    party_id=party.id,
                    message_id=a.id,
                )
        elif a.title and onsite_url_allowed:
            url = url_for(
                'onsite_admin.index',
                party_id=party.id,
                tab='news',
                dialog='edit',
                id=a.id,
            )
        row['url'] = url
        rows.append(row)

    return rows


def _build_cast_row(
    a: Announcement, screen_names: dict[str, str], now: datetime
) -> dict:
    status = announcement_domain_service.status_at(a, now)
    if announcement_domain_service.is_on_air(a, now):
        cast = 'active'
    elif status in (AnnouncementStatus.draft, AnnouncementStatus.scheduled):
        cast = status.value
    else:
        cast = 'ended'

    pinned = announcement_domain_service.is_pinned_at(a, now)
    if cast == 'ended':
        where = ''
    elif pinned or a.all_screens or a.pinned_until is not None:
        where = gettext('All screens')
    else:
        where = ', '.join(
            screen_names[key] for key in a.screen_keys if key in screen_names
        ) or gettext('No screens')

    if cast == 'ended':
        website = (
            gettext('Guest page')
            if announcement_domain_service.is_visible_to_guests(a, now)
            else '–'
        )
    elif a.pinned_until is not None and (pinned or cast != 'active'):
        website = gettext('Pinned: strip and guest page')
    elif a.in_guest_feed:
        website = gettext('Guest page')
    else:
        website = gettext('Screens only')

    ends_at = announcement_domain_service.air_ends_at(a)

    return {
        'a': a,
        'cast': cast,
        'label': CAST_LABELS[cast],
        'from_onsite': a.origin is Origin.onsite,
        'pinned': pinned,
        'where': where,
        'website': website,
        'ends_at': ends_at,
        'minutes_left': max(0, ceil((ends_at - now).total_seconds() / 60)),
    }


def _build_end_dialog(party: Party, context: dict) -> dict:
    try:
        message_id = AnnouncementID(UUID(request.args.get('message', '')))
    except ValueError:
        abort(404)

    found = announcement_repository.find_announcement(party.id, message_id)
    if found is None:
        abort(404)
    if not announcement_domain_service.is_on_air(found, context['now']):
        return {}

    return {
        'dialog': 'end',
        'ending': found,
        'ending_pinned': announcement_domain_service.is_pinned_at(
            found, context['now']
        ),
        'nav_name': _resolve_name(NameKey.guest_navigation, party),
    }


def _build_edit_urls(
    party: Party, sources: list[ScreenSource], can_manage: bool
) -> dict[str, str]:
    """Return where each screen is edited, if the user may do that."""
    areas = {
        ScreenKind.tournament: (
            'lan_tournament_admin.screens_for_party',
            'lan_tournament.administrate',
        ),
        ScreenKind.menu: (
            'menu_card_admin.index_for_party',
            'menu_card.administrate',
        ),
    }
    area_urls = {
        kind: url_for(endpoint, party_id=party.id)
        for kind, (endpoint, permission) in areas.items()
        if endpoint in current_app.view_functions
        and g.user.has_permission(permission)
    }
    edit_urls = {
        s.key: area_urls[s.kind] for s in sources if s.kind in area_urls
    }

    if can_manage:
        for show in projector_show_service.get_shows_for_party(party.id):
            edit_urls[f'show:{show.slug}'] = url_for(
                '.show_edit', party_id=party.id, show_id=show.id
            )

    return edit_urls


def _build_address_dialog(
    party: Party,
    dialog: str,
    sources: list[ScreenSource],
    server_names: list[str],
) -> dict:
    if 'message' in request.args:
        path = _get_message_path(party, request.args['message'])
    else:
        key = request.args.get('source')
        source = next((s for s in sources if s.key == key), None)
        if source is None:
            abort(404)
        path = source.path

    addresses = _build_urls(server_names, path)
    if dialog == 'embed':
        addresses = [
            f'<iframe src="{url}" width="100%" height="100%" '
            'allowfullscreen></iframe>'
            for url in addresses
        ]

    return {'dialog': dialog, 'addresses': '\n'.join(addresses)}


def _get_message_path(party: Party, value: str) -> str:
    """Return the path of a single fullscreen message, or abort."""
    try:
        message_id = AnnouncementID(UUID(value))
    except ValueError:
        abort(404)

    found = announcement_repository.find_announcement(party.id, message_id)
    if found is None or found.display_mode is not DisplayMode.fullscreen:
        abort(404)

    return f'/projector/messages/{found.id}'


def _get_server_names(party: Party) -> list[str]:
    """Return the host names of the sites that serve this party."""
    return sorted(
        site.server_name
        for site in site_service.get_sites_for_brand(party.brand_id)
        if site.party_id == party.id
    )


def _build_urls(server_names: list[str], path: str) -> list[str]:
    return [f'https://{server_name}{path}' for server_name in server_names]


# -------------------------------------------------------------------- #
# show editor


def _build_editor(
    party: Party,
    show: ProjectorShow,
    sources: list[ScreenSource],
    values: dict | None,
    server_names: list[str],
) -> dict:
    if values is None:
        values = {
            'name': show.name,
            'orientation': show.orientation.value,
            'content': (
                'announcements' if show.announcements_only else 'screens'
            ),
            'items': [(i.source_key, str(i.seconds)) for i in show.items],
            'add_key': '',
            'expected_revision': str(show.revision),
        }

    by_key = {s.key: s for s in sources}
    items = [
        {
            'key': key,
            'seconds': seconds,
            'source': by_key.get(key),
            'kind': key.split(':')[0],
            'slug': key.partition(':')[2],
        }
        for key, seconds in values['items']
    ]
    total = sum(
        int(i['seconds'])
        for i in items
        if i['source'] and i['seconds'].isdecimal() and len(i['seconds']) < 6
    )

    return {
        'show': show,
        'values': values,
        'items': items,
        'duration': f'{total // 60}:{total % 60:02}',
        'addable': [s for s in sources if s.kind is not ScreenKind.show],
        'show_key': f'show:{show.slug}',
        'show_urls': _build_urls(server_names, f'/projector/shows/{show.slug}'),
    }


def _read_show_form() -> dict:
    keys = request.form.getlist('item_key')
    seconds = request.form.getlist('item_seconds')
    if len(keys) != len(seconds):
        abort(400)

    return {
        'name': request.form.get('name', ''),
        'orientation': request.form.get('orientation', ''),
        'content': request.form.get('content', ''),
        'items': list(zip(keys, seconds, strict=True)),
        'add_key': request.form.get('add_key', ''),
        'expected_revision': request.form.get('expected_revision', ''),
    }


def _apply_operation(
    items: list[tuple[str, str]], operation: str
) -> list[tuple[str, str]]:
    """Move or remove one item, as `up:2`, `down:0` or `remove:1` say."""
    name, _, raw_index = operation.partition(':')
    items = list(items)
    if not raw_index.isdecimal() or len(raw_index) > 3:
        return items

    index = int(raw_index)
    if index >= len(items):
        return items

    if name == 'remove':
        del items[index]
    elif name in ('up', 'down'):
        other = index - 1 if name == 'up' else index + 1
        if 0 <= other < len(items):
            items[index], items[other] = items[other], items[index]

    return items


@blueprint.post('/parties/<party_id>/shows')
@permission_required('projector.manage')
def show_create(party_id):
    """Create an empty show."""
    party = _get_party_or_404(party_id)
    values = {
        'name': request.form.get('name', ''),
        'orientation': request.form.get('orientation', ''),
    }

    def refused(error: str):
        return _render_page(
            party, 'screens', dialog='new-show', values=values, error=error
        )

    try:
        orientation = Orientation(values['orientation'])
    except ValueError:
        return refused(INVALID_INPUT_ERROR)

    result = projector_show_service.create_show(
        party.id,
        values['name'],
        orientation=orientation,
        initiator_id=g.user.id,
    )
    if result.is_err():
        return refused(result.unwrap_err())

    flash_success(gettext('Show created.'))
    return redirect_to(
        '.show_edit', party_id=party.id, show_id=result.unwrap().id
    )


@blueprint.post('/parties/<party_id>/shows/<uuid:show_id>')
@permission_required('projector.manage')
def show_update(party_id, show_id):
    """Save a show, maybe after moving, removing or adding an item."""
    party = _get_party_or_404(party_id)
    show = _get_show_or_404(party, show_id)
    values = _read_show_form()

    def refused(error: str):
        return _render_page(
            party, 'screens', show=show, values=values, error=error
        )

    try:
        orientation = Orientation(values['orientation'])
        expected_revision = int(values['expected_revision'])
    except ValueError:
        return refused(INVALID_INPUT_ERROR)

    pairs = _apply_operation(values['items'], request.form.get('op', ''))
    if values['add_key']:
        pairs.append((values['add_key'], str(DEFAULT_SECONDS)))

    items = []
    for key, raw_seconds in pairs:
        try:
            seconds = int(raw_seconds)
        except ValueError:
            return refused(projector_show_service.SECONDS_OUT_OF_RANGE_ERROR)
        items.append(ProjectorShowItem(source_key=key, seconds=seconds))

    result = projector_show_service.update_show(
        party.id,
        show.id,
        name=values['name'],
        orientation=orientation,
        announcements_only=values['content'] == 'announcements',
        items=items,
        expected_revision=expected_revision,
        initiator_id=g.user.id,
    )
    if result.is_err():
        return refused(result.unwrap_err())

    flash_success(gettext('Saved.'))
    return redirect_to('.show_edit', party_id=party.id, show_id=show.id)


@blueprint.post('/parties/<party_id>/shows/<uuid:show_id>/delete')
@permission_required('projector.manage')
def show_delete(party_id, show_id):
    """Delete a show."""
    party = _get_party_or_404(party_id)
    show = _get_show_or_404(party, show_id)

    result = projector_show_service.delete_show(
        party.id, show.id, initiator_id=g.user.id
    )
    if result.is_err():
        return _render_page(
            party,
            'screens',
            show=show,
            dialog='delete-show',
            error=result.unwrap_err(),
        )

    flash_success(gettext('Show deleted.'))
    return redirect_to('.index', party_id=party.id, tab='screens')


# -------------------------------------------------------------------- #
# lookups


def _get_party_or_404(party_id: str) -> Party:
    # PostgreSQL rejects NUL characters with an error.
    if '\x00' in party_id:
        abort(404)

    party = party_service.find_party(PartyID(party_id))
    if party is None:
        abort(404)
    g.announcement_party = party
    return party


def _get_show_or_404(party: Party, show_id: UUID) -> ProjectorShow:
    show = projector_show_service.find_show(party.id, ProjectorShowID(show_id))
    if show is None:
        abort(404)
    return show


# Registers the message and template routes on `blueprint`.
from . import broadcast_views  # noqa: E402, F401
