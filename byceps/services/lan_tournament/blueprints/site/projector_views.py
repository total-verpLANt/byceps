"""
byceps.services.lan_tournament.blueprints.site.projector_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from datetime import datetime, UTC

from flask import (
    abort,
    current_app,
    g,
    has_app_context,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_babel import force_locale, get_timezone, gettext

from byceps.services.lan_tournament import (
    tournament_orga_service,
    tournament_projector_service,
    tournament_projector_show_service,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_INVALID_NOTICE,
    get_dashboard_csrf_token,
    validate_dashboard_csrf,
)
from byceps.services.lan_tournament.models.projector_screen import (
    ProjectorScreen,
)
from byceps.services.lan_tournament.projector_form_helpers import (
    build_form_context,
    parse_settings_form,
)
from byceps.services.party.models import PartyID
from byceps.util.framework.flash import flash_success
from byceps.util.views import login_required

from .views import blueprint


# The page is `lang="de"`, whatever the viewer's account or browser asks for.
_LOCALE = 'de'

_TEMPLATES = 'site/lan_tournament/projector'


@blueprint.get('/screens/<slug>')
def projector_screen(slug):
    """Show a projector screen as a stand-alone page."""
    screen = _get_screen_or_404(slug)
    now = _now()

    with force_locale(_LOCALE):
        html = _render(
            'screen.html',
            screen_name=screen.name,
            party_title=g.party.title,
            pages=tournament_projector_show_service.build_pages(screen, now),
            seconds=screen.settings.seconds_per_view,
            state_url=url_for('.projector_screen_state', slug=screen.slug),
            now=now,
            time_zone=str(get_timezone()),
        )

    return _uncached(make_response(html))


@blueprint.get('/screens/<slug>/state')
def projector_screen_state(slug):
    """Return the pages of a projector screen as rendered HTML."""
    screen = _get_screen_or_404(slug)
    now = _now()

    with force_locale(_LOCALE):
        pages = [
            {
                'key': page.key,
                'html': _render(
                    '_page.html',
                    page=page,
                    party_title=g.party.title,
                    now=now,
                ),
            }
            for page in tournament_projector_show_service.build_pages(
                screen, now
            )
        ]

    return _uncached(
        jsonify(
            revision=screen.revision,
            seconds=screen.settings.seconds_per_view,
            now=now.strftime('%Y-%m-%dT%H:%M:%SZ'),
            pages=pages,
        )
    )


def may_change_projector_screens() -> bool:
    """Return `True` if the viewer may change the party's screen settings.

    Admins and everybody with an orga assignment in the party may.
    """
    # A template rendered on its own has no viewer: offer nothing.
    if not has_app_context():
        return False

    user = g.get('user')
    party = g.get('party')
    if user is None or party is None or not user.authenticated:
        return False

    return user.has_permission(
        'lan_tournament.administrate'
    ) or tournament_orga_service.has_orga_assignments_for_party(
        party.id, user.id
    )


class _ScreenAuthority:
    """Answer lazily whether to offer the link to the screen settings."""

    def __init__(self) -> None:
        self._answer: bool | None = None

    def __bool__(self) -> bool:
        if self._answer is None:
            self._answer = may_change_projector_screens()

        return self._answer


@blueprint.context_processor
def _provide_screen_authority():
    return {'may_change_projector_screens': _ScreenAuthority()}


@blueprint.get('/orga/screens')
@login_required
def orga_screens():
    """Show the settings of the party's first screen."""
    party_id = _require_screen_authority()
    screens = tournament_projector_service.get_screens_for_party(party_id)

    return _render_settings(party_id, screens[0] if screens else None)


@blueprint.get('/orga/screens/<slug>')
@login_required
def orga_screen(slug):
    """Show the settings of a screen."""
    party_id = _require_screen_authority()

    return _render_settings(party_id, _get_screen_or_404(slug))


@blueprint.post('/orga/screens/<slug>')
@login_required
def orga_change_screen_settings(slug):
    """Change the settings of a screen."""
    party_id = _require_screen_authority()
    token = request.form.get('csrf_token')
    csrf_valid = validate_dashboard_csrf(g.user, token).is_ok()
    screen = _get_screen_or_404(slug)

    def refuse(notice, status):
        return _render_settings(
            party_id,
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

    result = tournament_projector_service.change_settings(
        party_id,
        screen.id,
        sent.settings,
        expected_revision=sent.expected_revision,
        initiator_id=g.user.id,
    )
    if result.is_err():
        error = result.unwrap_err()
        if error == tournament_projector_service.SCREEN_NOT_FOUND_ERROR:
            abort(404)
        stale = error == tournament_projector_service.SCREEN_STALE_ERROR
        return refuse(gettext(error), 409 if stale else 400)

    flash_success(
        gettext(
            'Saved. “%(name)s” shows the change at the next switch.',
            name=result.unwrap().name,
        )
    )

    return redirect(url_for('.orga_screen', slug=screen.slug), code=303)


def _require_screen_authority() -> PartyID:
    """Return the site's party if the user may change its screens."""
    if not g.party:
        abort(404)

    if not may_change_projector_screens():
        abort(403)

    return g.party.id


def _render_settings(
    party_id: PartyID,
    screen: ProjectorScreen | None,
    *,
    submitted=None,
    notice: str | None = None,
    status: int = 200,
):
    projector_form = None
    public_url = None
    if screen is not None:
        projector_form = build_form_context(
            screen,
            tournament_projector_service.get_selectable_tournaments(party_id),
            submitted,
        ) | {'csrf_token': get_dashboard_csrf_token(g.user)}
        public_url = url_for(
            '.projector_screen',
            slug=screen.slug,
            _external=True,
            _scheme='https',
        )

    html = render_template(
        f'{_TEMPLATES}/settings.html',
        screens=tournament_projector_service.get_screens_for_party(party_id),
        screen=screen,
        projector_form=projector_form,
        public_url=public_url,
        notice=notice,
    )

    return make_response(html, status)


def _get_screen_or_404(slug: str) -> ProjectorScreen:
    """Return the screen of the current site's party."""
    if not g.party:
        abort(404)

    screen = tournament_projector_service.find_screen_by_slug(g.party.id, slug)
    if screen is None:
        abort(404)

    return screen


def _now() -> datetime:
    return datetime.now(UTC)


def _render(name: str, **context) -> str:
    """Render without context processors, which add per-viewer data."""
    template = current_app.jinja_env.get_template(f'{_TEMPLATES}/{name}')
    return template.render(context)


def _uncached(response):
    response.headers['Cache-Control'] = 'no-store'
    return response
