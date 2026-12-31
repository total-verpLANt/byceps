"""
byceps.services.onsite.blueprints.admin.message_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

POST routes of the messages on the on-site page.
"""

from datetime import datetime
from uuid import UUID

from flask import abort, g, request
from flask_babel import gettext

from byceps.services.announcement import (
    announcement_repository,
    announcement_service,
)
from byceps.services.announcement.announcement_form_helpers import (
    CONFIRM_SENSITIVE_ERROR,
    INVALID_TIME_ERROR,
    parse_message_form,
    parse_pin_form,
    parse_update_form,
)
from byceps.services.announcement.models import (
    Announcement,
    AnnouncementID,
    Origin,
)
from byceps.services.party.models import Party
from byceps.util.framework.flash import flash_success
from byceps.util.views import permission_required, redirect_to

from .views import blueprint, get_party_or_404, refuse, render_page


@blueprint.post('/parties/<party_id>/messages')
@permission_required('announcement.publish')
def message_create(party_id):
    """Create a message."""
    party = get_party_or_404(party_id)
    now = datetime.utcnow()

    parsed = parse_message_form(
        request.form, existing=None, party=party, now=now
    )
    if parsed.is_err():
        return _refuse_dialog(party, 'new', None, parsed.unwrap_err())
    draft, _, action = parsed.unwrap()

    result = announcement_service.create_announcement(
        party.id, draft, initiator_id=g.user.id, module=Origin.onsite
    )
    if result.is_err():
        return _refuse_dialog(party, 'new', None, result.unwrap_err())

    return _done(party, _describe_saved(action, result.unwrap(), now))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/edit')
@permission_required('announcement.publish')
def message_edit(party_id, message_id):
    """Change a message."""
    party, a = _get_message_or_404(party_id, message_id)
    now = datetime.utcnow()

    parsed = parse_message_form(request.form, existing=a, party=party, now=now)
    if parsed.is_err():
        return _refuse_dialog(party, 'edit', a.id, parsed.unwrap_err())
    draft, revision, action = parsed.unwrap()

    result = announcement_service.edit_announcement(
        party.id,
        a.id,
        draft,
        revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'edit', a.id, result.unwrap_err())

    return _done(party, _describe_saved(action, result.unwrap(), now))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/update')
@permission_required('announcement.publish')
def message_update(party_id, message_id):
    """Add an update, or an addendum to a past message."""
    party, a = _get_message_or_404(party_id, message_id)
    dialog = 'update'

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, dialog, a.id, parsed.unwrap_err())
    form = parsed.unwrap()

    result = announcement_service.add_update(
        party.id,
        a.id,
        form.text,
        form.expected_revision,
        screen_text=form.screen_text,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, dialog, a.id, result.unwrap_err())

    return _done(party, gettext('Published.'))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/resolve')
@permission_required('announcement.publish')
def message_resolve(party_id, message_id):
    """Resolve a message."""
    party, a = _get_message_or_404(party_id, message_id)

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, 'resolve', a.id, parsed.unwrap_err())
    form = parsed.unwrap()

    result = announcement_service.resolve(
        party.id,
        a.id,
        form.text,
        form.expected_revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'resolve', a.id, result.unwrap_err())

    return _done(party, gettext('Published.'))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/reopen')
@permission_required('announcement.publish')
def message_reopen(party_id, message_id):
    """Reopen a resolved or expired message."""
    party, a = _get_message_or_404(party_id, message_id)

    parsed = parse_update_form(request.form, existing=a)
    if parsed.is_err():
        return _refuse_dialog(party, 'reopen', a.id, parsed.unwrap_err())
    form = parsed.unwrap()
    if form.expires_at is None:
        return _refuse_dialog(party, 'reopen', a.id, INVALID_TIME_ERROR)

    result = announcement_service.reopen(
        party.id,
        a.id,
        form.text,
        form.expires_at,
        form.expected_revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'reopen', a.id, result.unwrap_err())

    return _done(party, gettext('Published.'))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/pin')
@permission_required('announcement.publish')
def message_pin(party_id, message_id):
    """Pin a message."""
    party, a = _get_message_or_404(party_id, message_id)

    parsed = parse_pin_form(request.form, existing=a, now=datetime.utcnow())
    if parsed.is_err():
        return _refuse_dialog(party, 'pin', a.id, parsed.unwrap_err())
    pinned_until, revision = parsed.unwrap()

    result = announcement_service.pin(
        party.id,
        a.id,
        pinned_until,
        revision,
        initiator_id=g.user.id,
        module=Origin.onsite,
    )
    if result.is_err():
        return _refuse_dialog(party, 'pin', a.id, result.unwrap_err())

    return _done(party, gettext('Pinned on all targets.'))


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/unpin')
@permission_required('announcement.publish')
def message_unpin(party_id, message_id):
    """Unpin a message."""
    return _change(
        party_id,
        message_id,
        announcement_service.unpin,
        gettext('Unpinned. The message stays on the guest page.'),
    )


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/withdraw')
@permission_required('announcement.publish')
def message_withdraw(party_id, message_id):
    """Hide a message from guests."""
    return _change(
        party_id,
        message_id,
        announcement_service.withdraw,
        gettext('Guests no longer see the message.'),
        dialog='withdraw',
    )


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/restore')
@permission_required('announcement.publish')
def message_restore(party_id, message_id):
    """Show a withdrawn message again."""
    return _change(
        party_id,
        message_id,
        announcement_service.restore,
        gettext('Visible again, not pinned.'),
    )


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/publish')
@permission_required('announcement.publish')
def message_publish(party_id, message_id):
    """Publish a draft or scheduled message now."""
    party, a = _get_message_or_404(party_id, message_id)

    # The service does not check the confirmation; the editor does.
    if a.is_draft and a.sensitive and a.in_guest_feed:
        # The button sends no fields: show the editor with the stored ones.
        return render_page(
            party,
            'news',
            dialog='edit',
            item_id=a.id,
            error=CONFIRM_SENSITIVE_ERROR,
        )

    return _change(
        party_id,
        message_id,
        announcement_service.publish,
        gettext('Published.'),
    )


@blueprint.post('/parties/<party_id>/messages/<uuid:message_id>/delete')
@permission_required('announcement.publish')
def message_delete(party_id, message_id):
    """Delete a message."""
    return _change(
        party_id,
        message_id,
        announcement_service.delete,
        gettext('Deleted.'),
        dialog='delete',
    )


def _change(
    party_id: str,
    message_id: UUID,
    writer,
    success: str,
    *,
    dialog: str | None = None,
):
    """Call a writer that needs nothing but the expected revision."""
    party, a = _get_message_or_404(party_id, message_id)

    revision = request.form.get('expected_revision', type=int)
    if revision is None:
        error = announcement_service.STALE_ERROR
    else:
        result = writer(
            party.id,
            a.id,
            revision,
            initiator_id=g.user.id,
            module=Origin.onsite,
        )
        if result.is_ok():
            return _done(party, success)
        error = result.unwrap_err()

    if dialog:
        return _refuse_dialog(party, dialog, a.id, error)
    return refuse(party, 'news', error)


def _get_message_or_404(
    party_id: str, message_id: UUID
) -> tuple[Party, Announcement]:
    party = get_party_or_404(party_id)
    a = announcement_repository.find_announcement(
        party.id, AnnouncementID(message_id)
    )
    if a is None:
        abort(404)
    return party, a


def _refuse_dialog(
    party: Party, dialog: str, message_id: UUID | None, error: str
):
    return render_page(
        party,
        'news',
        dialog=dialog,
        item_id=message_id,
        values=request.form,
        error=error,
    )


def _describe_saved(action: str, a: Announcement, now: datetime) -> str:
    if action == 'draft':
        return gettext('Draft saved.')
    if action == 'publish' and a.publish_at > now:
        return gettext('Scheduled.')
    if action == 'publish':
        return gettext('Published.')
    return gettext('Saved.')


def _done(party: Party, message: str):
    flash_success(message)
    return redirect_to('.index', party_id=party.id, tab='news')
