"""
byceps.services.announcement.announcement_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each writer returns the announcement as it is after the change; `delete`
returns it as it was before. `module` is the admin area of the change.
"""

from collections.abc import Callable
from dataclasses import fields, replace
from datetime import datetime, timedelta

from byceps.database import db
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import (
    announcement_domain_service as rules,
    announcement_log_service,
    announcement_repository,
)
from .models import (
    Announcement,
    AnnouncementDraft,
    AnnouncementID,
    AnnouncementStatus,
    AnnouncementUpdate,
    AnnouncementUpdateID,
    Origin,
    UpdateKind,
)


UNKNOWN_ANNOUNCEMENT_ERROR = 'The message does not exist.'
STALE_ERROR = 'The message has been changed in the meantime.'
NOT_ACTIVE_ERROR = 'The message is not active.'
NOT_CLOSED_ERROR = 'Only a resolved or expired message can be reopened.'
ALREADY_PUBLISHED_ERROR = 'The message is already published.'
NOT_WITHDRAWABLE_ERROR = 'The message cannot be withdrawn.'
NOT_WITHDRAWN_ERROR = 'The message is not withdrawn.'
TEXTS_DELETED_ERROR = 'The texts of this message have been deleted.'
NOT_DELETABLE_ERROR = (
    'Only drafts, scheduled and withdrawn messages can be deleted.'
)
END_NOT_IN_FUTURE_ERROR = 'The message must end in the future.'
PIN_NOT_IN_FUTURE_ERROR = 'The pin must end in the future.'
PARTY_END_ERROR = 'The message cannot be extended beyond the end of the party.'

_UNPUBLISHED = (AnnouncementStatus.draft, AnnouncementStatus.scheduled)
_CLOSED = (AnnouncementStatus.resolved, AnnouncementStatus.expired)

# A rule returns the new state (`None`: deleted) and the log operation.
_Change = Result[tuple[Announcement | None, str], str]
_Rule = Callable[[Announcement, datetime], _Change]


def create_announcement(
    party_id: PartyID,
    draft: AnnouncementDraft,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Create a draft, or publish or schedule a new announcement."""
    now = datetime.utcnow()
    draft = _clean(draft)
    if not draft.is_draft and draft.publish_at <= now:
        draft = replace(draft, publish_at=now)

    validation = rules.validate_draft(draft, now)
    if validation.is_err():
        return Err(validation.unwrap_err())

    announcement = Announcement(
        id=AnnouncementID(generate_uuid7()),
        party_id=party_id,
        screen_text_revision=1,
        resolved_at=None,
        withdrawn_at=None,
        text_revision=1,
        revision=1,
        created_at=now,
        created_by=initiator_id,
        updates=(),
        **_draft_values(draft),
    )

    if announcement.is_draft:
        operation = 'draft-created'
    else:
        operation = 'published' if draft.publish_at == now else 'scheduled'

    announcement_log_service.record_due_transitions(party_id, now)
    announcement_repository.add_announcement(announcement)
    announcement_log_service.log(
        None, announcement, operation, module, initiator_id, now
    )
    db.session.commit()

    return Ok(announcement)


def edit_announcement(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    draft: AnnouncementDraft,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Change the fields. The origin never changes."""

    def rule(a: Announcement, now: datetime) -> _Change:
        status = rules.status_at(a, now)
        changed = replace(draft, origin=a.origin)
        operation = 'edited'

        if status in _UNPUBLISHED:
            if changed.is_draft:
                operation = 'draft-edited'
            elif changed.publish_at <= now:
                changed = replace(changed, publish_at=now)
                operation = 'published'
            elif status is AnnouncementStatus.draft:
                operation = 'scheduled'
        elif status is AnnouncementStatus.active:
            # It went live while the editor was open.
            if changed.is_draft or changed.publish_at > now:
                return Err(ALREADY_PUBLISHED_ERROR)
            changed = replace(changed, publish_at=a.publish_at)
            if changed.expires_at <= now:
                return Err(END_NOT_IN_FUTURE_ERROR)
            pinned_until = changed.pinned_until
            if pinned_until is not None and pinned_until <= now:
                if pinned_until != a.pinned_until:
                    return Err(PIN_NOT_IN_FUTURE_ERROR)
                changed = replace(changed, pinned_until=None)
        else:
            # New times would need the message to be active again.
            if (
                changed.is_draft
                or changed.expires_at != a.expires_at
                or changed.pinned_until not in (None, a.pinned_until)
            ):
                return Err(NOT_ACTIVE_ERROR)
            changed = replace(
                changed, publish_at=a.publish_at, pinned_until=None
            )
        # Only now, as a pin that was dropped above has no effect.
        changed = _clean(changed)

        validation = rules.validate_draft(changed, now, stored_title=a.title)
        if validation.is_err():
            return Err(validation.unwrap_err())

        text_changed = (changed.title, changed.highlight, changed.body) != (
            a.title,
            a.highlight,
            a.body,
        )
        text_revision = a.text_revision + int(text_changed)

        # An outdated screen text that the editor left as it was stays so.
        screen_text_saved = (
            changed.screen_text != a.screen_text
            or a.screen_text_revision == a.text_revision
        )

        after = replace(
            a,
            text_revision=text_revision,
            screen_text_revision=(
                text_revision if screen_text_saved else a.screen_text_revision
            ),
            **_draft_values(changed),
        )
        return Ok((after, operation))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def add_update(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    text: str,
    expected_revision: int,
    *,
    screen_text: str | None = None,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Add an update, or an addendum to a resolved or expired message."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if not a.title:
            return Err(TEXTS_DELETED_ERROR)

        status = rules.status_at(a, now)
        if status is AnnouncementStatus.active:
            kind, operation = UpdateKind.update, 'updated'
        elif status in _CLOSED:
            kind, operation = UpdateKind.addendum, 'addendum-added'
        else:
            return Err(NOT_ACTIVE_ERROR)

        appended = _append_update(a, kind, text, now, initiator_id)
        if appended.is_err():
            return Err(appended.unwrap_err())
        after = appended.unwrap()

        if screen_text is not None:
            cleaned = _clean_text(screen_text)
            validation = rules.validate_draft(
                replace(_to_draft(a), screen_text=cleaned, is_draft=True),
                now,
                stored_title=a.title,
            )
            if validation.is_err():
                return Err(validation.unwrap_err())
            after = replace(
                after,
                screen_text=cleaned,
                screen_text_revision=after.text_revision,
            )

        return Ok((after, operation))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def resolve(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    text: str,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Mark an active announcement as resolved and remove its pin."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) is not AnnouncementStatus.active:
            return Err(NOT_ACTIVE_ERROR)

        appended = _append_update(
            a, UpdateKind.resolved, text, now, initiator_id
        )
        if appended.is_err():
            return Err(appended.unwrap_err())

        after = replace(appended.unwrap(), resolved_at=now, pinned_until=None)
        return Ok((after, 'resolved'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def reopen(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    text: str,
    expires_at: datetime,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Activate a resolved or expired announcement again, unpinned."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if not a.title:
            return Err(TEXTS_DELETED_ERROR)
        if rules.status_at(a, now) not in _CLOSED:
            return Err(NOT_CLOSED_ERROR)
        if expires_at <= now:
            return Err(END_NOT_IN_FUTURE_ERROR)

        appended = _append_update(
            a, UpdateKind.reopened, text, now, initiator_id
        )
        if appended.is_err():
            return Err(appended.unwrap_err())

        after = replace(
            appended.unwrap(),
            expires_at=expires_at,
            resolved_at=None,
            pinned_until=None,
        )
        return Ok((after, 'reopened'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def pin(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    pinned_until: datetime,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Pin an active announcement; other pins stay."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) is not AnnouncementStatus.active:
            return Err(NOT_ACTIVE_ERROR)
        if pinned_until <= now:
            return Err(PIN_NOT_IN_FUTURE_ERROR)

        after = replace(
            a,
            pinned_until=pinned_until,
            in_guest_feed=True,
            screen_keys=(),
            all_screens=False,
        )
        return Ok((after, 'pinned'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def unpin(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Remove the pin of an active announcement."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) is not AnnouncementStatus.active:
            return Err(NOT_ACTIVE_ERROR)

        return Ok((replace(a, pinned_until=None), 'unpinned'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def withdraw(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Hide a published or scheduled announcement and remove its pin."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) in (
            AnnouncementStatus.draft,
            AnnouncementStatus.withdrawn,
        ):
            return Err(NOT_WITHDRAWABLE_ERROR)

        after = replace(a, withdrawn_at=now, pinned_until=None)
        return Ok((after, 'withdrawn'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def restore(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Make a withdrawn announcement visible again, not pinned."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if not a.title:
            return Err(TEXTS_DELETED_ERROR)
        if a.withdrawn_at is None:
            return Err(NOT_WITHDRAWN_ERROR)

        # A release that fell into the withdrawal happens now.
        publish_at = a.publish_at
        if a.withdrawn_at < publish_at <= now < a.expires_at:
            publish_at = now

        after = replace(
            a, withdrawn_at=None, pinned_until=None, publish_at=publish_at
        )
        return Ok((after, 'restored'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def publish(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Publish a draft or scheduled announcement now."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) not in _UNPUBLISHED:
            return Err(ALREADY_PUBLISHED_ERROR)

        expires_at = a.expires_at
        if a.origin is Origin.projector:
            expires_at = now + (a.expires_at - a.publish_at)

        # The pin lasts as long as planned, too.
        pinned_until = rules.move_pin_end(a, now, expires_at)
        if pinned_until is not None and pinned_until <= now:
            pinned_until = None

        after = replace(
            a,
            is_draft=False,
            publish_at=now,
            expires_at=expires_at,
            pinned_until=pinned_until,
        )

        # A draft can be incomplete.
        validation = rules.validate_draft(
            _to_draft(after), now, stored_title=a.title
        )
        if validation.is_err():
            return Err(validation.unwrap_err())

        return Ok((after, 'published'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def extend(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    minutes: int = 5,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Move the end of the pin or message, at most to the party's end."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) is not AnnouncementStatus.active:
            return Err(NOT_ACTIVE_ERROR)

        party_ends_at = party_service.get_party(party_id).ends_at
        pinned = rules.is_pinned_at(a, now)
        end = (rules.pin_ends_at(a) if pinned else None) or a.expires_at
        new_end = min(end + timedelta(minutes=minutes), party_ends_at)
        if new_end <= end:
            return Err(PARTY_END_ERROR)

        after = replace(
            a,
            pinned_until=new_end if pinned else a.pinned_until,
            expires_at=max(a.expires_at, new_end),
        )
        return Ok((after, 'extended'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def end_broadcast(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Take an active announcement off all screens."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) is not AnnouncementStatus.active:
            return Err(NOT_ACTIVE_ERROR)

        after = replace(
            a,
            pinned_until=None,
            screen_keys=(),
            all_screens=False,
            expires_at=a.expires_at if a.in_guest_feed else now,
        )
        return Ok((after, 'broadcast-ended'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def delete(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Delete a draft, scheduled or withdrawn announcement."""

    def rule(a: Announcement, now: datetime) -> _Change:
        if rules.status_at(a, now) not in (
            *_UNPUBLISHED,
            AnnouncementStatus.withdrawn,
        ):
            return Err(NOT_DELETABLE_ERROR)

        return Ok((None, 'deleted'))

    return _change(
        party_id,
        announcement_id,
        expected_revision,
        rule,
        initiator_id=initiator_id,
        module=module,
    )


def _change(
    party_id: PartyID,
    announcement_id: AnnouncementID,
    expected_revision: int,
    rule: _Rule,
    *,
    initiator_id: UserID,
    module: Origin,
) -> Result[Announcement, str]:
    """Lock the announcement, apply the rule, store and log, commit."""
    now = datetime.utcnow()

    before = announcement_repository.lock_announcement(
        party_id, announcement_id
    )
    if before is None:
        db.session.rollback()
        return Err(UNKNOWN_ANNOUNCEMENT_ERROR)

    # Before the change, so that the old deadlines count.
    announcement_log_service.record_due_transitions(party_id, now)

    if before.revision != expected_revision:
        db.session.rollback()
        return Err(STALE_ERROR)

    change = rule(before, now)
    if change.is_err():
        db.session.rollback()
        return Err(change.unwrap_err())
    after, operation = change.unwrap()

    if after is None:
        announcement_repository.delete_announcement(before.id)
    else:
        after = replace(after, revision=before.revision + 1)
        announcement_repository.update_announcement(after)
        known_ids = {u.id for u in before.updates}
        for update in after.updates:
            if update.id not in known_ids:
                announcement_repository.add_update(after.id, update)

    announcement_log_service.log(
        before, after, operation, module, initiator_id, now
    )
    db.session.commit()

    return Ok(after or before)


def _append_update(
    a: Announcement,
    kind: UpdateKind,
    text: str,
    now: datetime,
    initiator_id: UserID,
) -> Result[Announcement, str]:
    text = _clean_text(text)
    validation = rules.validate_update_text(text)
    if validation.is_err():
        return Err(validation.unwrap_err())

    update = AnnouncementUpdate(
        id=AnnouncementUpdateID(generate_uuid7()),
        kind=kind,
        text=text,
        created_at=now,
        created_by=initiator_id,
    )

    return Ok(
        replace(
            a,
            updates=(*a.updates, update),
            text_revision=a.text_revision + 1,
        )
    )


def _clean(draft: AnnouncementDraft) -> AnnouncementDraft:
    """Normalize texts and apply what a pin and "all screens" imply."""
    pinned = draft.pinned_until is not None
    all_screens = draft.all_screens and not pinned

    return replace(
        draft,
        title=_clean_text(draft.title),
        highlight=_clean_text(draft.highlight),
        body=_clean_text(draft.body),
        screen_text=_clean_text(draft.screen_text),
        in_guest_feed=draft.in_guest_feed or pinned,
        screen_keys=() if pinned or all_screens else tuple(draft.screen_keys),
        all_screens=all_screens,
    )


def _clean_text(text: str) -> str:
    return text.replace('\r\n', '\n').strip()


def _draft_values(draft: AnnouncementDraft) -> dict:
    return {f.name: getattr(draft, f.name) for f in fields(draft)}


def _to_draft(a: Announcement) -> AnnouncementDraft:
    return AnnouncementDraft(
        **{f.name: getattr(a, f.name) for f in fields(AnnouncementDraft)}
    )
