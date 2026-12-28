"""
byceps.services.lan_tournament.blueprints.admin.projector_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Admin routes for the projector screens of a party.
"""

import re
from uuid import UUID

from flask import (
    abort,
    g,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import gettext, lazy_gettext

from byceps.services.lan_tournament import (
    audit_view_helpers,
    tournament_projector_service as projector_service,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_INVALID_NOTICE,
    get_dashboard_csrf_token,
    validate_dashboard_csrf,
)
from byceps.services.lan_tournament.models.projector_screen import (
    MAX_NAME_LENGTH,
    ProjectorScreen,
    ProjectorScreenID,
    ScreenMode,
)
from byceps.services.lan_tournament.projector_form_helpers import (
    build_form_context,
    parse_settings_form,
)
from byceps.services.party.models import Party
from byceps.services.site import site_service
from byceps.util.framework.flash import flash_success
from byceps.util.views import permission_required

from .views import _get_party_or_404, blueprint


_TEMPLATE = 'admin/lan_tournament/projector_screens.html'
_REVISION_PATTERN = re.compile(r'[1-9][0-9]{0,8}')
_NAME_ECHO_LENGTH = 2 * MAX_NAME_LENGTH

_MODE_LABELS = {
    ScreenMode.SHOW: lazy_gettext('Rotating show'),
    ScreenMode.MATCHES: lazy_gettext('Matches'),
    ScreenMode.BRACKET: lazy_gettext('Bracket'),
}


@blueprint.get('/for_party/<party_id>/screens')
@permission_required('lan_tournament.administrate')
def screens_for_party(party_id):
    """Show the projector screens of the party and the selected one."""
    party = _get_party_or_404(party_id)
    screens = projector_service.get_screens_for_party(party.id)

    selected_id = request.args.get('screen')
    if selected_id is not None:
        screen = _get_screen_or_404(party, _parse_uuid_or_404(selected_id))
    else:
        screen = screens[0] if screens else None

    return _render_page(party, screen)


@blueprint.post('/for_party/<party_id>/screens')
@permission_required('lan_tournament.administrate')
def create_screen(party_id):
    """Create a screen."""
    party = _get_party_or_404(party_id)
    name = request.form.get('name', '')

    if not _is_csrf_valid():
        return _render_page(
            party,
            _find_first_screen(party),
            new_name=name,
            open_dialog='create',
            notice=str(CSRF_INVALID_NOTICE),
            status=403,
        )

    result = projector_service.create_screen(
        party.id, name, initiator_id=g.user.id
    )
    if result.is_err():
        return _render_page(
            party,
            _find_first_screen(party),
            new_name=name,
            open_dialog='create',
            notice=gettext(result.unwrap_err()),
            status=400,
        )

    screen = result.unwrap()
    flash_success(
        gettext('The screen “%(name)s” has been created.', name=screen.name)
    )

    return _redirect_to_screen(party, screen)


@blueprint.post('/for_party/<party_id>/screens/<uuid:screen_id>/settings')
@permission_required('lan_tournament.administrate')
def change_screen_settings(party_id, screen_id):
    """Change the settings of a screen."""
    party = _get_party_or_404(party_id)
    csrf_valid = _is_csrf_valid()
    screen = _get_screen_or_404(party, screen_id)

    def refuse(notice, status):
        return _render_page(
            party,
            screen,
            submitted=request.form,
            notice=notice,
            status=status,
        )

    if not csrf_valid:
        return refuse(str(CSRF_INVALID_NOTICE), 403)

    parsed = parse_settings_form(request.form)
    if parsed.is_err():
        return refuse(gettext(parsed.unwrap_err()), 400)
    sent = parsed.unwrap()

    result = projector_service.change_settings(
        party.id,
        screen.id,
        sent.settings,
        expected_revision=sent.expected_revision,
        initiator_id=g.user.id,
    )
    if result.is_err():
        error = result.unwrap_err()
        _abort_if_not_found(error)
        return refuse(gettext(error), _get_refusal_status(error))

    flash_success(
        gettext(
            'Saved. “%(name)s” shows the change at the next switch.',
            name=result.unwrap().name,
        )
    )

    return _redirect_to_screen(party, screen)


@blueprint.post('/for_party/<party_id>/screens/<uuid:screen_id>/rename')
@permission_required('lan_tournament.administrate')
def rename_screen(party_id, screen_id):
    """Rename a screen; its address stays."""
    party = _get_party_or_404(party_id)
    csrf_valid = _is_csrf_valid()
    screen = _get_screen_or_404(party, screen_id)
    name = request.form.get('name', '')
    revision = request.form.get('expected_revision', '')

    def refuse(notice, status):
        return _render_page(
            party,
            screen,
            sent_name=name,
            sent_revision=revision,
            open_dialog='rename',
            notice=notice,
            status=status,
        )

    if not csrf_valid:
        return refuse(str(CSRF_INVALID_NOTICE), 403)

    if not _REVISION_PATTERN.fullmatch(revision):
        return refuse(gettext(projector_service.SCREEN_STALE_ERROR), 409)

    result = projector_service.rename_screen(
        party.id,
        screen.id,
        name,
        expected_revision=int(revision),
        initiator_id=g.user.id,
    )
    if result.is_err():
        error = result.unwrap_err()
        _abort_if_not_found(error)
        return refuse(gettext(error), _get_refusal_status(error))

    flash_success(
        gettext(
            'The screen “%(name)s” has been renamed.',
            name=result.unwrap().name,
        )
    )

    return _redirect_to_screen(party, screen)


@blueprint.post('/for_party/<party_id>/screens/<uuid:screen_id>/delete')
@permission_required('lan_tournament.administrate')
def delete_screen(party_id, screen_id):
    """Delete a screen."""
    party = _get_party_or_404(party_id)
    csrf_valid = _is_csrf_valid()
    screen = _get_screen_or_404(party, screen_id)

    if not csrf_valid:
        return _render_page(
            party, screen, notice=str(CSRF_INVALID_NOTICE), status=403
        )

    result = projector_service.delete_screen(
        party.id, screen.id, initiator_id=g.user.id
    )
    if result.is_err():
        error = result.unwrap_err()
        _abort_if_not_found(error)
        return _render_page(party, screen, notice=gettext(error), status=400)

    flash_success(
        gettext('The screen “%(name)s” has been deleted.', name=screen.name)
    )

    return redirect(url_for('.screens_for_party', party_id=party.id), code=303)


def _is_csrf_valid() -> bool:
    token = request.form.get('csrf_token')
    return validate_dashboard_csrf(g.user, token).is_ok()


def _parse_uuid_or_404(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        abort(404)


def _get_screen_or_404(party: Party, screen_id: UUID) -> ProjectorScreen:
    screen = projector_service.find_screen(
        party.id, ProjectorScreenID(screen_id)
    )

    if screen is None:
        abort(404)

    return screen


def _find_first_screen(party: Party) -> ProjectorScreen | None:
    screens = projector_service.get_screens_for_party(party.id)
    return screens[0] if screens else None


def _abort_if_not_found(error: str) -> None:
    if error == projector_service.SCREEN_NOT_FOUND_ERROR:
        abort(404)


def _get_refusal_status(error: str) -> int:
    return 409 if error == projector_service.SCREEN_STALE_ERROR else 400


def _redirect_to_screen(party: Party, screen: ProjectorScreen):
    url = url_for('.screens_for_party', party_id=party.id, screen=screen.id)
    return redirect(url, code=303)


def _get_server_names(party: Party) -> list[str]:
    """Return the host names of the sites that serve this party."""
    return sorted(
        site.server_name
        for site in site_service.get_sites_for_brand(party.brand_id)
        if site.party_id == party.id
    )


def _render_page(
    party: Party,
    screen: ProjectorScreen | None,
    *,
    submitted=None,
    sent_name: str | None = None,
    sent_revision: str | None = None,
    new_name: str = '',
    open_dialog: str | None = None,
    notice: str | None = None,
    status: int = 200,
):
    server_names = _get_server_names(party)
    csrf_token = get_dashboard_csrf_token(g.user)
    entries = projector_service.get_latest_changes(party.id)
    names = audit_view_helpers.build_audit_names(None, entries)

    rows = [
        {
            'id': s.id,
            'name': s.name,
            'mode_label': _MODE_LABELS[s.settings.mode],
            'urls': [
                f'https://{server_name}/lan-tournaments/screens/{s.slug}'
                for server_name in server_names
            ],
        }
        for s in projector_service.get_screens_for_party(party.id)
    ]

    projector_form = None
    revision = None
    if screen is not None:
        projector_form = build_form_context(
            screen,
            projector_service.get_selectable_tournaments(party.id),
            submitted,
        ) | {'csrf_token': csrf_token}

        # A refused stale rename stays stale until the page is reloaded.
        revision = str(screen.revision)
        if sent_revision and _REVISION_PATTERN.fullmatch(sent_revision):
            revision = sent_revision

    html = render_template(
        _TEMPLATE,
        party=party,
        rows=rows,
        changes=[audit_view_helpers.describe(e, names) for e in entries],
        screen=screen,
        projector_form=projector_form,
        csrf_token=csrf_token,
        revision=revision,
        rename_name=(
            screen.name
            if screen is not None and sent_name is None
            else (sent_name or '')[:_NAME_ECHO_LENGTH]
        ),
        new_name=new_name[:_NAME_ECHO_LENGTH],
        max_name_length=MAX_NAME_LENGTH,
        has_unsaved_changes=submitted is not None,
        open_dialog=open_dialog,
        notice=notice,
    )

    return make_response(html, status)
