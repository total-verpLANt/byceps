"""
tests.integration.services.announcement.test_authorization
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import pytest

from byceps.services.announcement import (
    announcement_repository as repository,
    announcement_service as service,
)

from .conftest import act, user_operations, WRITERS


@pytest.mark.parametrize('name', WRITERS)
def test_message_of_another_party_is_unknown(event, other_event, name):
    writer = WRITERS[name]
    a = writer.prepare(event)
    a = repository.find_announcement(event.party.id, a.id)

    result = act(writer.writer, other_event, a, *writer.args())

    assert result.unwrap_err() == service.UNKNOWN_ANNOUNCEMENT_ERROR
    assert repository.find_announcement(event.party.id, a.id) == a
    assert repository.find_announcement(other_event.party.id, a.id) is None
    assert user_operations(other_event.party.id) == []
