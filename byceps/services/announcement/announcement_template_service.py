"""
byceps.services.announcement.announcement_template_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The built-in templates exist in code only. A row with the same
`builtin_key` replaces or hides one for a party.
"""

from datetime import datetime
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from byceps.database import db
from byceps.services.party.models import PartyID
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result
from byceps.util.uuid import generate_uuid7

from . import announcement_domain_service as rules, announcement_log_service
from .dbmodels import DbAnnouncementTemplate
from .models import (
    Accent,
    AnnouncementTemplate,
    AnnouncementTemplateID,
    DisplayMode,
    Origin,
)


MAX_TITLE_LENGTH = 32
MAX_HIGHLIGHT_LENGTH = 32
MAX_BODY_LENGTH = 125
MIN_MINUTES = 1
MAX_MINUTES = 720

UNKNOWN_TEMPLATE_ERROR = 'The template does not exist.'
TITLE_LENGTH_ERROR = 'The title must have 1 to 32 characters.'
HIGHLIGHT_LENGTH_ERROR = 'The highlight can have at most 32 characters.'
BODY_LENGTH_ERROR = 'The text can have at most 125 characters.'
MINUTES_ERROR = 'The duration must be 1 to 720 minutes.'


class _Builtin(NamedTuple):
    title: str
    body: str
    accent: Accent
    display_mode: DisplayMode
    minutes: int
    sensitive: bool


# Fixed content in German, not msgids.
_BUILTINS = {
    'move-car': _Builtin(
        'Bitte umparken',
        'Bitte die Zufahrt am Seiteneingang freihalten.',
        Accent.orange,
        DisplayMode.fullscreen,
        15,
        True,
    ),
    'tournament-start': _Builtin(
        'Turnierstart',
        'Bitte am Orga-Tisch einchecken.',
        Accent.blue,
        DisplayMode.banner,
        30,
        False,
    ),
    'lost-and-found': _Builtin(
        'Fundsache',
        'Bitte am Infopoint abholen.',
        Accent.green,
        DisplayMode.rotation,
        45,
        False,
    ),
    'food-pickup': _Builtin(
        'Essensausgabe',
        'Die Bestellung kann jetzt abgeholt werden.',
        Accent.red,
        DisplayMode.banner,
        10,
        False,
    ),
}


def get_templates(party_id: PartyID) -> list[AnnouncementTemplate]:
    """Return the built-in templates of the party, then its own ones."""
    db_templates = db.session.scalars(
        select(DbAnnouncementTemplate)
        .filter_by(party_id=party_id)
        .order_by(DbAnnouncementTemplate.id)
    ).all()
    changed = {t.builtin_key: t for t in db_templates if t.builtin_key}

    templates = []
    for key in _BUILTINS:
        db_template = changed.get(key)
        if db_template is None:
            templates.append(_to_builtin_template(party_id, key))
        elif not db_template.hidden:
            templates.append(_to_template(db_template))

    templates.extend(
        _to_template(t) for t in db_templates if t.builtin_key is None
    )

    return templates


def save_template(
    party_id: PartyID,
    *,
    template_id: AnnouncementTemplateID | None = None,
    builtin_key: str | None = None,
    title: str,
    highlight: str,
    body: str,
    accent: Accent,
    display_mode: DisplayMode,
    minutes: int,
    sensitive: bool,
    initiator_id: UserID,
) -> Result[AnnouncementTemplate, str]:
    """Create a template, or change an existing or built-in one."""
    title = title.strip()
    highlight = highlight.strip()
    body = body.strip()

    if (
        rules.has_forbidden_character(title)
        or rules.has_forbidden_character(highlight)
        or rules.has_forbidden_character(body, allow_newline=True)
    ):
        return Err(rules.FORBIDDEN_CHARACTER_ERROR)
    if not 1 <= len(title) <= MAX_TITLE_LENGTH:
        return Err(TITLE_LENGTH_ERROR)
    if len(highlight) > MAX_HIGHLIGHT_LENGTH:
        return Err(HIGHLIGHT_LENGTH_ERROR)
    if len(body) > MAX_BODY_LENGTH:
        return Err(BODY_LENGTH_ERROR)
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        return Err(MINUTES_ERROR)

    values: dict[str, Any] = {
        'title': title,
        'highlight': highlight,
        'body': body,
        'accent': accent.value,
        'display_mode': display_mode.value,
        'minutes': minutes,
        'sensitive': sensitive,
        'hidden': False,
    }

    before = None
    operation = 'template-created'
    if template_id is not None:
        db_template = _lock_template(party_id, template_id)
        if db_template is None or (
            builtin_key is not None and db_template.builtin_key != builtin_key
        ):
            return Err(UNKNOWN_TEMPLATE_ERROR)

        if db_template.hidden:
            operation = 'template-restored'
        else:
            before = _to_template(db_template)
            operation = 'template-changed'

        for name, value in values.items():
            setattr(db_template, name, value)
    elif builtin_key is not None:
        if builtin_key not in _BUILTINS:
            return Err(UNKNOWN_TEMPLATE_ERROR)

        db_old = _lock_builtin(party_id, builtin_key)
        if db_old is not None and db_old.hidden:
            operation = 'template-restored'
        else:
            before = (
                _to_template(db_old)
                if db_old is not None
                else _to_builtin_template(party_id, builtin_key)
            )
            operation = 'template-changed'

        template_id = _upsert_builtin(party_id, builtin_key, values, values)
        db_template = db.session.get_one(
            DbAnnouncementTemplate, template_id, populate_existing=True
        )
    else:
        db_template = DbAnnouncementTemplate(
            AnnouncementTemplateID(generate_uuid7()),
            party_id,
            None,
            **values,
        )
        db.session.add(db_template)

    template = _to_template(db_template)
    _log(before, template, operation, initiator_id)
    db.session.commit()

    return Ok(template)


def delete_template(
    party_id: PartyID,
    *,
    template_id: AnnouncementTemplateID | None = None,
    builtin_key: str | None = None,
    initiator_id: UserID,
) -> Result[None, str]:
    """Delete an own template, or hide a built-in one."""
    if template_id is not None:
        db_template = _lock_template(party_id, template_id)
        if db_template is None or (
            builtin_key is not None and db_template.builtin_key != builtin_key
        ):
            return Err(UNKNOWN_TEMPLATE_ERROR)

        template = _to_template(db_template)
        if db_template.builtin_key is None:
            db.session.delete(db_template)
            _log(template, None, 'template-deleted', initiator_id)
        elif not db_template.hidden:
            db_template.hidden = True
            _log(template, None, 'template-hidden', initiator_id)
    else:
        if builtin_key is None or builtin_key not in _BUILTINS:
            return Err(UNKNOWN_TEMPLATE_ERROR)

        builtin = _BUILTINS[builtin_key]
        db_old = _lock_builtin(party_id, builtin_key)
        if db_old is None:
            template = _to_builtin_template(party_id, builtin_key)
            _log(template, None, 'template-hidden', initiator_id)
        elif not db_old.hidden:
            _log(_to_template(db_old), None, 'template-hidden', initiator_id)

        values = builtin._asdict() | {
            'highlight': '',
            'accent': builtin.accent.value,
            'display_mode': builtin.display_mode.value,
            'hidden': True,
        }
        _upsert_builtin(party_id, builtin_key, values, {'hidden': True})

    db.session.commit()

    return Ok(None)


def _log(
    before: AnnouncementTemplate | None,
    after: AnnouncementTemplate | None,
    operation: str,
    initiator_id: UserID,
) -> None:
    announcement_log_service.log_change(
        before,
        after,
        operation,
        Origin.projector,
        initiator_id,
        datetime.utcnow(),
        subject_fields=('title',),
    )


def _upsert_builtin(
    party_id: PartyID,
    builtin_key: str,
    values: dict[str, Any],
    changes: dict[str, Any],
) -> AnnouncementTemplateID:
    """Insert the party's row for a built-in template, or change it."""
    return db.session.execute(
        insert(DbAnnouncementTemplate)
        .values(
            id=generate_uuid7(),
            party_id=party_id,
            builtin_key=builtin_key,
            **values,
        )
        .on_conflict_do_update(
            constraint='uq_announcement_templates_builtin', set_=changes
        )
        .returning(DbAnnouncementTemplate.id)
    ).scalar_one()


def _lock_template(
    party_id: PartyID, template_id: AnnouncementTemplateID
) -> DbAnnouncementTemplate | None:
    return db.session.scalars(
        select(DbAnnouncementTemplate)
        .filter_by(id=template_id, party_id=party_id)
        .with_for_update()
    ).one_or_none()


def _lock_builtin(
    party_id: PartyID, builtin_key: str
) -> DbAnnouncementTemplate | None:
    return db.session.scalars(
        select(DbAnnouncementTemplate)
        .filter_by(party_id=party_id, builtin_key=builtin_key)
        .with_for_update()
    ).one_or_none()


def _to_builtin_template(
    party_id: PartyID, builtin_key: str
) -> AnnouncementTemplate:
    return AnnouncementTemplate(
        id=None,
        party_id=party_id,
        builtin_key=builtin_key,
        highlight='',
        **_BUILTINS[builtin_key]._asdict(),
    )


def _to_template(
    db_template: DbAnnouncementTemplate,
) -> AnnouncementTemplate:
    return AnnouncementTemplate(
        id=db_template.id,
        party_id=db_template.party_id,
        builtin_key=db_template.builtin_key,
        title=db_template.title,
        highlight=db_template.highlight,
        body=db_template.body,
        accent=Accent(db_template.accent),
        display_mode=DisplayMode(db_template.display_mode),
        minutes=db_template.minutes,
        sensitive=db_template.sensitive,
    )
