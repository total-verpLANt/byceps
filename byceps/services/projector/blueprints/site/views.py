"""
byceps.services.projector.blueprints.site.views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Public like the screens themselves: a screen has no login.
"""

from datetime import datetime
from math import ceil

from flask import (
    abort,
    g,
    jsonify,
    make_response,
    render_template,
    request,
    url_for,
)
from flask_babel import force_locale

from byceps.services.announcement import announcement_delivery_service
from byceps.services.announcement.announcement_form_helpers import (
    CATEGORY_LABELS,
)
from byceps.services.announcement.models import (
    AnnouncementCategory,
    AnnouncementID,
    ScreenMessage,
)
from byceps.services.projector import (
    projector_show_service,
    screen_source_service,
)
from byceps.services.projector.models import (
    ProjectorShow,
    ScreenKind,
    ScreenSource,
)
from byceps.util.framework.blueprint import create_blueprint


blueprint = create_blueprint('projector', __name__)


# The screens are German, whatever the browser of the device asks for.
_SCREEN_LOCALE = 'de'


@blueprint.app_template_global()
def projector_banner_url(screen_key: str) -> str:
    """Return the address of the messages of a screen."""
    return url_for('projector.messages', screen=screen_key)


@blueprint.get('/messages')
def messages():
    """Return the messages that a screen shows at the moment."""
    if not g.party:
        abort(404)

    screen_key = request.args.get('screen', '')
    if not screen_source_service.is_known_key(g.party.id, screen_key):
        abort(404)

    now = datetime.utcnow()
    screen_messages = announcement_delivery_service.get_screen_messages(
        g.party.id, screen_key, now
    )

    with force_locale(_SCREEN_LOCALE):
        response = jsonify(messages=[_to_json(m, now) for m in screen_messages])

    return _uncached(response)


# An unknown message is answered like one that is not on air, so that the
# address tells nothing about it.
@blueprint.get('/messages/<uuid:announcement_id>')
def message(announcement_id):
    """Show one fullscreen message as a stand-alone page."""
    if not g.party:
        abort(404)

    with force_locale(_SCREEN_LOCALE):
        html = render_template(
            'site/projector/message.html',
            state_url=url_for(
                '.message_state', announcement_id=announcement_id
            ),
        )

    return _uncached(make_response(html))


@blueprint.get('/messages/<uuid:announcement_id>/state')
def message_state(announcement_id):
    """Return the message if it is on air."""
    if not g.party:
        abort(404)

    now = datetime.utcnow()
    found = announcement_delivery_service.find_single_screen_message(
        g.party.id, AnnouncementID(announcement_id), now
    )

    with force_locale(_SCREEN_LOCALE):
        response = jsonify(message=_to_json(found, now) if found else None)

    return _uncached(response)


@blueprint.get('/shows/<slug>')
def show(slug):
    """Show a combined show as a stand-alone page for a screen."""
    found = _get_show_or_404(slug)

    with force_locale(_SCREEN_LOCALE):
        html = render_template(
            'site/projector/show.html',
            show=found,
            screen_key=f'show:{found.slug}',
            state_url=url_for('.show_state', slug=found.slug),
        )

    return _uncached(make_response(html))


@blueprint.get('/shows/<slug>/state')
def show_state(slug):
    """Return the revision and the present items of a show."""
    found = _get_show_or_404(slug)

    items = []
    if not found.announcements_only:
        items = [
            {'url': _screen_url(item.source), 'seconds': item.seconds}
            for item in projector_show_service.get_playable_items(found)
        ]

    return _uncached(
        jsonify(
            revision=found.revision,
            announcements_only=found.announcements_only,
            items=items,
        )
    )


def _get_show_or_404(slug: str) -> ProjectorShow:
    """Return the show of the current site's party."""
    if not g.party:
        abort(404)

    found = projector_show_service.find_show_by_slug(g.party.id, slug)
    if found is None:
        abort(404)

    return found


def _screen_url(source: ScreenSource) -> str:
    """Return the address of a tournament or menu screen."""
    if source.kind is ScreenKind.tournament:
        _, slug = source.key.split(':')
        return url_for('lan_tournament.projector_screen', slug=slug)

    _, slug, orientation = source.key.split(':')
    return url_for('menu_card.screen', slug=slug, orientation=orientation)


def _uncached(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def _to_json(message: ScreenMessage, now: datetime) -> dict:
    title = message.title
    if isinstance(title, AnnouncementCategory):
        title = str(CATEGORY_LABELS[title])

    return {
        'id': str(message.id),
        'revision': message.revision,
        'title': title,
        'highlight': message.highlight,
        'text': message.text,
        'accent': message.accent.value,
        'mode': message.display_mode.value,
        'at_top': message.at_top,
        'seconds': message.seconds,
        'seconds_left': max(0, ceil((message.ends_at - now).total_seconds())),
    }
