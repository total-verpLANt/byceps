"""
tests.integration.services.announcement.test_setup_log
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Log entries for message templates and display names.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.announcement import (
    announcement_log_service as log_service,
    announcement_purge_service as purge,
    announcement_template_service as templates,
    display_name_service,
)
from byceps.services.announcement.display_name_service import NameKey
from byceps.services.announcement.models import Accent, DisplayMode
from byceps.services.party import party_service, party_setting_service
from byceps.services.party.dbmodels import DbParty


VALUES = {
    'title': 'Car',
    'highlight': '',
    'body': 'Move it.',
    'accent': Accent.red,
    'display_mode': DisplayMode.banner,
    'minutes': 10,
    'sensitive': True,
}


def _entries(party_id):
    """Return all entries, oldest first."""
    page = log_service.get_entries_for_party(party_id, page=1)
    return list(reversed(page.items))


def _save(event, **overrides):
    return templates.save_template(
        event.party.id,
        initiator_id=event.orga.id,
        **(VALUES | overrides),
    )


def _delete(event, **kwargs):
    return templates.delete_template(
        event.party.id, initiator_id=event.orga.id, **kwargs
    )


def _set_name(event, value):
    return display_name_service.set_name(
        event.party.id,
        NameKey.guest_heading,
        'de',
        value,
        initiator_id=event.orga.id,
    )


def _assert_common(event, entry, operation, module):
    assert (entry.operation, entry.module) == (operation, module)
    assert (entry.party_id, entry.initiator_id) == (
        event.party.id,
        event.orga.id,
    )
    assert (entry.announcement_id, entry.revision) == (None, None)


def test_own_template_is_logged(event):
    template = _save(event).unwrap()
    _save(event, template_id=template.id, body='Move the car.').unwrap()
    _delete(event, template_id=template.id).unwrap()

    created, changed, deleted = _entries(event.party.id)

    _assert_common(event, created, 'template-created', 'projector')
    assert created.before is None
    assert (created.after['title'], created.after['body']) == (
        'Car',
        'Move it.',
    )
    _assert_common(event, changed, 'template-changed', 'projector')
    assert changed.before == {'title': 'Car', 'body': 'Move it.'}
    assert changed.after == {'title': 'Car', 'body': 'Move the car.'}
    _assert_common(event, deleted, 'template-deleted', 'projector')
    assert deleted.after is None
    assert deleted.before['body'] == 'Move the car.'


def test_builtin_template_change_hide_and_restore_are_logged(event):
    _save(event, builtin_key='move-car', title='Umparken').unwrap()
    _delete(event, builtin_key='move-car').unwrap()
    _save(event, builtin_key='move-car', title='Umparken').unwrap()

    changed, hidden, restored = _entries(event.party.id)

    _assert_common(event, changed, 'template-changed', 'projector')
    assert changed.before['title'] == 'Bitte umparken'
    assert changed.after['title'] == 'Umparken'
    _assert_common(event, hidden, 'template-hidden', 'projector')
    assert hidden.before['title'] == 'Umparken'
    assert hidden.after is None
    _assert_common(event, restored, 'template-restored', 'projector')
    assert restored.after['title'] == 'Umparken'


def test_unchanged_builtin_template_can_be_hidden(event):
    _delete(event, builtin_key='food-pickup').unwrap()

    [entry] = _entries(event.party.id)

    _assert_common(event, entry, 'template-hidden', 'projector')
    assert entry.before['title'] == 'Essensausgabe'


def test_refused_and_unchanged_templates_are_not_logged(event, other_event):
    template = _save(event).unwrap()
    _delete(event, builtin_key='food-pickup').unwrap()
    entries = _entries(event.party.id)

    assert _save(event, template_id=template.id).is_ok()
    assert _delete(event, builtin_key='food-pickup').is_ok()
    assert _save(event, title='').is_err()
    assert _save(event, builtin_key='nope').is_err()
    assert _delete(event, builtin_key='nope').is_err()
    assert _delete(other_event, template_id=template.id).is_err()

    assert _entries(event.party.id) == entries
    assert _entries(other_event.party.id) == []


def test_saving_an_unchanged_builtin_template_is_not_logged(event):
    builtin = templates.get_templates(event.party.id)[0]

    templates.save_template(
        event.party.id,
        builtin_key=builtin.builtin_key,
        title=builtin.title,
        highlight=builtin.highlight,
        body=builtin.body,
        accent=builtin.accent,
        display_mode=builtin.display_mode,
        minutes=builtin.minutes,
        sensitive=builtin.sensitive,
        initiator_id=event.orga.id,
    ).unwrap()

    assert _entries(event.party.id) == []


def test_template_change_and_entry_are_rolled_back_together(event, monkeypatch):
    def fail():
        raise RuntimeError('commit failed')

    before = templates.get_templates(event.party.id)
    monkeypatch.setattr(db.session, 'commit', fail)
    with pytest.raises(RuntimeError):
        _save(event)
    monkeypatch.undo()
    db.session.rollback()

    assert templates.get_templates(event.party.id) == before
    assert _entries(event.party.id) == []


def test_display_name_is_logged(event):
    _set_name(event, 'Halle').unwrap()
    _set_name(event, 'Saal').unwrap()
    _set_name(event, '').unwrap()

    first, second, removed = _entries(event.party.id)

    identity = {'name_key': 'guest_heading', 'locale': 'de'}
    _assert_common(event, first, 'name-changed', 'onsite')
    assert first.before == identity | {'value': ''}
    assert first.after == identity | {'value': 'Halle'}
    _assert_common(event, second, 'name-changed', 'onsite')
    assert second.before == identity | {'value': 'Halle'}
    assert second.after == identity | {'value': 'Saal'}
    _assert_common(event, removed, 'name-removed', 'onsite')
    assert removed.before == identity | {'value': 'Saal'}
    assert removed.after == identity | {'value': ''}


def test_refused_and_unchanged_names_are_not_logged(event):
    _set_name(event, '').unwrap()
    _set_name(event, 'Halle').unwrap()
    _set_name(event, ' Halle ').unwrap()
    assert _set_name(event, 'x' * 41).is_err()

    assert [e.operation for e in _entries(event.party.id)] == ['name-changed']


@pytest.mark.parametrize(
    ('function', 'value'),
    [('create_or_update_setting', 'Saal'), ('remove_setting', '')],
)
def test_failed_name_change_leaves_no_entry(
    event, monkeypatch, function, value
):
    _set_name(event, 'Halle').unwrap()
    entries = _entries(event.party.id)

    def fail(*args):
        raise RuntimeError('write failed')

    monkeypatch.setattr(party_setting_service, function, fail)
    with pytest.raises(RuntimeError):
        _set_name(event, value)
    monkeypatch.undo()

    # A later commit must not write a left-over entry.
    db.session.commit()
    assert _entries(event.party.id) == entries


def test_failed_entry_leaves_the_name_unchanged(event, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('log failed')

    monkeypatch.setattr(log_service, 'log_change', fail)
    with pytest.raises(RuntimeError):
        _set_name(event, 'Halle')

    assert (
        party_setting_service.find_setting_value(
            event.party.id, 'display_name.guest_heading.de'
        )
        is None
    )


def test_purge_leaves_no_template_text(event):
    template = _save(event, highlight='S3CR3T', body='S3CR3T').unwrap()
    _save(event, template_id=template.id, body='S3CR3T two').unwrap()
    _save(event, builtin_key='move-car', body='S3CR3T').unwrap()
    _delete(event, builtin_key='move-car').unwrap()
    _delete(event, template_id=template.id).unwrap()
    db.session.execute(
        update(DbParty)
        .filter_by(id=event.party.id)
        .values(ends_at=datetime.utcnow() - timedelta(minutes=1))
    )
    db.session.commit()

    purge.purge_texts(
        party_service.get_party(event.party.id), initiator_id=event.orga.id
    ).unwrap()

    entries = _entries(event.party.id)
    assert len(entries) == 6
    assert 'S3CR3T' not in str([(e.before, e.after) for e in entries])


def test_has_entry(event, other_event):
    _set_name(event, 'Halle').unwrap()

    assert log_service.has_entry(event.party.id, 'name-changed')
    assert not log_service.has_entry(event.party.id, 'texts-purged')
    assert not log_service.has_entry(other_event.party.id, 'name-changed')
