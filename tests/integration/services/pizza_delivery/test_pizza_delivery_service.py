import pytest
from sqlalchemy import event, update

from byceps.database import db
from byceps.services.party.models import Party
from byceps.services.pizza_delivery import pizza_delivery_service, signals
from byceps.services.pizza_delivery.dbmodels import DbPizzaDeliveryEntry
from byceps.services.pizza_delivery.errors import (
    DuplicateDeliveryNumberError,
    PizzaDeliveryEntryAlreadyClaimedError,
    PizzaDeliveryEntryAlreadyDeliveredError,
    PizzaDeliveryEntryNotClaimedByUserError,
    PizzaDeliveryEntryNotDeliveredError,
    PizzaDeliveryEntryNotFoundError,
    PizzaDeliveryNumberNotFoundError,
)
from byceps.services.pizza_delivery.models import PizzaDeliveryEntryID, PizzaDeliveryStatus
from byceps.services.user.models import User
from byceps.util.uuid import generate_uuid7


def test_create_entry(admin_app, party: Party, user: User) -> None:
    """Create a pizza delivery entry and verify fields match."""
    result = pizza_delivery_service.create_entry(
        party.id, 'A-001', None, user.id
    )
    assert result.is_ok()

    entry = result.unwrap()
    assert entry.party_id == party.id
    assert entry.number == 'A-001'
    assert entry.user_id is None
    assert entry.created_by_id == user.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_create_entry_with_user(
    admin_app, party: Party, user: User
) -> None:
    """Create an entry linked to a user."""
    result = pizza_delivery_service.create_entry(
        party.id, 'B-002', user.id, user.id
    )
    assert result.is_ok()

    entry = result.unwrap()
    assert entry.user_id == user.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_create_entry_duplicate_number_fails(
    admin_app, party: Party, user: User
) -> None:
    """Same party+number returns Err(DuplicateDeliveryNumberError)."""
    result1 = pizza_delivery_service.create_entry(
        party.id, 'DUP-001', None, user.id
    )
    assert result1.is_ok()

    result2 = pizza_delivery_service.create_entry(
        party.id, 'DUP-001', None, user.id
    )
    assert result2.is_err()
    error = result2.unwrap_err()
    assert isinstance(error, DuplicateDeliveryNumberError)
    assert error.party_id == party.id
    assert error.number == 'DUP-001'

    # Clean up.
    pizza_delivery_service.delete_entry(result1.unwrap().id)


def test_delete_entry(admin_app, party: Party, user: User) -> None:
    """Create then delete, verify gone."""
    result = pizza_delivery_service.create_entry(
        party.id, 'DEL-001', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()

    delete_result = pizza_delivery_service.delete_entry(entry.id)
    assert delete_result.is_ok()

    # Verify gone.
    assert pizza_delivery_service.find_entry(entry.id) is None


def test_delete_nonexistent_entry_fails(admin_app) -> None:
    """Returns Err(PizzaDeliveryEntryNotFoundError)."""
    fake_id = PizzaDeliveryEntryID(generate_uuid7())
    result = pizza_delivery_service.delete_entry(fake_id)
    assert result.is_err()
    error = result.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryNotFoundError)
    assert error.entry_id == fake_id


def test_get_entries_for_party(
    admin_app, party: Party, user: User
) -> None:
    """Create 3 entries, verify all returned ordered by created_at desc."""
    entries_created = []
    for i in range(3):
        result = pizza_delivery_service.create_entry(
            party.id, f'LIST-{i:03d}', None, user.id
        )
        assert result.is_ok()
        entries_created.append(result.unwrap())

    entries = pizza_delivery_service.get_entries_for_party(party.id)

    # Should contain at least the 3 we created.
    created_ids = {e.id for e in entries_created}
    returned_ids = {e.id for e in entries}
    assert created_ids.issubset(returned_ids)

    # Verify ordering is created_at desc (most recent first).
    for i in range(len(entries) - 1):
        assert entries[i].created_at >= entries[i + 1].created_at

    # Clean up.
    for entry in entries_created:
        pizza_delivery_service.delete_entry(entry.id)


def test_get_entries_empty_party(
    admin_app, party: Party
) -> None:
    """Empty party returns []."""
    from byceps.services.party.models import PartyID

    # Use a party ID that won't have any entries.
    entries = pizza_delivery_service.get_entries_for_party(
        PartyID('nonexistent-party-for-pizza-test')
    )
    assert entries == []


def test_deliver_entry(admin_app, party: Party, user: User) -> None:
    """Deliver an entry, verify status changes to 'delivered'."""
    result = pizza_delivery_service.create_entry(
        party.id, 'DELIV-001', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()
    assert entry.status == PizzaDeliveryStatus.PENDING

    deliver_result = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result.is_ok()
    delivered = deliver_result.unwrap()
    assert delivered.status == PizzaDeliveryStatus.DELIVERED

    # Verify persisted.
    found = pizza_delivery_service.find_entry(entry.id)
    assert found is not None
    assert found.status == PizzaDeliveryStatus.DELIVERED

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_deliver_already_delivered_fails(
    admin_app, party: Party, user: User
) -> None:
    """Delivering twice returns AlreadyDeliveredError."""
    result = pizza_delivery_service.create_entry(
        party.id, 'DELIV-002', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()

    deliver_result1 = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result1.is_ok()

    deliver_result2 = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result2.is_err()
    error = deliver_result2.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryAlreadyDeliveredError)

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_deliver_nonexistent_entry_fails(admin_app) -> None:
    """Delivering a bogus ID returns NotFoundError."""
    fake_id = PizzaDeliveryEntryID(generate_uuid7())
    result = pizza_delivery_service.deliver_entry(fake_id)
    assert result.is_err()
    error = result.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryNotFoundError)


def test_claim_entry_by_number(
    admin_app, party: Party, user: User
) -> None:
    """Claim an entry by number, verify user_id is set."""
    result = pizza_delivery_service.create_entry(
        party.id, 'CLAIM-001', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()
    assert entry.user_id is None

    claim_result = pizza_delivery_service.claim_entry_by_number(
        party.id, 'CLAIM-001', user.id
    )
    assert claim_result.is_ok()
    claimed = claim_result.unwrap()
    assert claimed.user_id == user.id

    # Verify persisted.
    found = pizza_delivery_service.find_entry(entry.id)
    assert found is not None
    assert found.user_id == user.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_claim_already_claimed_fails(
    admin_app, party: Party, user: User, make_user
) -> None:
    """Claiming an already-claimed entry returns AlreadyClaimedError."""
    result = pizza_delivery_service.create_entry(
        party.id, 'CLAIM-002', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()

    # First claim succeeds.
    claim_result1 = pizza_delivery_service.claim_entry_by_number(
        party.id, 'CLAIM-002', user.id
    )
    assert claim_result1.is_ok()

    # Second claim by another user fails.
    other_user = make_user()
    claim_result2 = pizza_delivery_service.claim_entry_by_number(
        party.id, 'CLAIM-002', other_user.id
    )
    assert claim_result2.is_err()
    error = claim_result2.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryAlreadyClaimedError)

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_claim_nonexistent_number_fails(
    admin_app, party: Party, user: User
) -> None:
    """Claiming a bogus number returns NumberNotFoundError."""
    result = pizza_delivery_service.claim_entry_by_number(
        party.id, 'NONEXISTENT-999', user.id
    )
    assert result.is_err()
    error = result.unwrap_err()
    assert isinstance(error, PizzaDeliveryNumberNotFoundError)


def test_get_entries_for_party_with_status_filter(
    admin_app, party: Party, user: User
) -> None:
    """Status filter returns only matching entries."""
    # Create 2 entries, deliver one.
    r1 = pizza_delivery_service.create_entry(
        party.id, 'FILT-001', None, user.id
    )
    r2 = pizza_delivery_service.create_entry(
        party.id, 'FILT-002', None, user.id
    )
    assert r1.is_ok() and r2.is_ok()
    e1 = r1.unwrap()
    e2 = r2.unwrap()

    pizza_delivery_service.deliver_entry(e1.id)

    delivered = pizza_delivery_service.get_entries_for_party(
        party.id, status=PizzaDeliveryStatus.DELIVERED
    )
    registered = pizza_delivery_service.get_entries_for_party(
        party.id, status=PizzaDeliveryStatus.PENDING
    )

    delivered_ids = {e.id for e in delivered}
    registered_ids = {e.id for e in registered}

    assert e1.id in delivered_ids
    assert e2.id in registered_ids
    assert e1.id not in registered_ids
    assert e2.id not in delivered_ids

    # Clean up.
    pizza_delivery_service.delete_entry(e1.id)
    pizza_delivery_service.delete_entry(e2.id)


def test_get_claimed_entries_for_user(
    admin_app, party: Party, user: User
) -> None:
    """Claimed entries for user returns only that user's entries."""
    r1 = pizza_delivery_service.create_entry(
        party.id, 'MY-001', None, user.id
    )
    r2 = pizza_delivery_service.create_entry(
        party.id, 'MY-002', None, user.id
    )
    assert r1.is_ok() and r2.is_ok()
    e1 = r1.unwrap()
    e2 = r2.unwrap()

    # Claim only the first one.
    pizza_delivery_service.claim_entry_by_number(
        party.id, 'MY-001', user.id
    )

    claimed = pizza_delivery_service.get_claimed_entries_for_user(
        user.id, party.id
    )
    claimed_ids = {e.id for e in claimed}
    assert e1.id in claimed_ids
    assert e2.id not in claimed_ids

    # Clean up.
    pizza_delivery_service.delete_entry(e1.id)
    pizza_delivery_service.delete_entry(e2.id)


def test_undeliver_entry(admin_app, party: Party, user: User) -> None:
    """Create → deliver → undeliver → verify status reverts to PENDING."""
    result = pizza_delivery_service.create_entry(
        party.id, 'UNDEL-001', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()
    assert entry.status == PizzaDeliveryStatus.PENDING

    deliver_result = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result.is_ok()
    assert deliver_result.unwrap().status == PizzaDeliveryStatus.DELIVERED

    undeliver_result = pizza_delivery_service.undeliver_entry(entry.id)
    assert undeliver_result.is_ok()
    undelivered = undeliver_result.unwrap()
    assert undelivered.status == PizzaDeliveryStatus.PENDING

    # Verify persisted.
    found = pizza_delivery_service.find_entry(entry.id)
    assert found is not None
    assert found.status == PizzaDeliveryStatus.PENDING

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_undeliver_not_delivered_fails(
    admin_app, party: Party, user: User
) -> None:
    """Undelivering a pending entry returns NotDeliveredError."""
    result = pizza_delivery_service.create_entry(
        party.id, 'UNDEL-002', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()
    assert entry.status == PizzaDeliveryStatus.PENDING

    undeliver_result = pizza_delivery_service.undeliver_entry(entry.id)
    assert undeliver_result.is_err()
    error = undeliver_result.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryNotDeliveredError)
    assert error.entry_id == entry.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_undeliver_nonexistent_entry_fails(admin_app) -> None:
    """Undelivering a bogus ID returns NotFoundError."""
    fake_id = PizzaDeliveryEntryID(generate_uuid7())
    result = pizza_delivery_service.undeliver_entry(fake_id)
    assert result.is_err()
    error = result.unwrap_err()
    assert isinstance(error, PizzaDeliveryEntryNotFoundError)
    assert error.entry_id == fake_id


def test_deliver_then_undeliver_then_deliver_again(
    admin_app, party: Party, user: User
) -> None:
    """Full round-trip: pending → delivered → pending → delivered."""
    result = pizza_delivery_service.create_entry(
        party.id, 'UNDEL-003', None, user.id
    )
    assert result.is_ok()
    entry = result.unwrap()
    assert entry.status == PizzaDeliveryStatus.PENDING

    # First deliver.
    deliver_result1 = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result1.is_ok()
    assert deliver_result1.unwrap().status == PizzaDeliveryStatus.DELIVERED

    # Undeliver back to pending.
    undeliver_result = pizza_delivery_service.undeliver_entry(entry.id)
    assert undeliver_result.is_ok()
    assert undeliver_result.unwrap().status == PizzaDeliveryStatus.PENDING

    # Re-deliver.
    deliver_result2 = pizza_delivery_service.deliver_entry(entry.id)
    assert deliver_result2.is_ok()
    assert deliver_result2.unwrap().status == PizzaDeliveryStatus.DELIVERED

    # Verify final persisted state.
    found = pizza_delivery_service.find_entry(entry.id)
    assert found is not None
    assert found.status == PizzaDeliveryStatus.DELIVERED

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_deliver_sets_delivered_at_and_undeliver_clears_it(
    admin_app, party: Party, user: User
) -> None:
    """The call time is stored on delivery and dropped on revert."""
    entry = pizza_delivery_service.create_entry(
        party.id, 'CALLED-AT-01', None, user.id
    ).unwrap()
    assert entry.delivered_at is None

    delivered = pizza_delivery_service.deliver_entry(entry.id).unwrap()
    assert delivered.delivered_at is not None
    assert delivered.delivered_at == delivered.updated_at

    reverted = pizza_delivery_service.undeliver_entry(entry.id).unwrap()
    assert reverted.delivered_at is None

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_delivered_entries_come_newest_call_first(
    admin_app, make_party, brand, user: User
) -> None:
    """Delivered entries are ordered by call time, not creation time."""
    party = make_party(brand, title='Newest call first')

    numbers = ['ORD-A', 'ORD-B', 'ORD-C']
    entries = [
        pizza_delivery_service.create_entry(
            party.id, number, None, user.id
        ).unwrap()
        for number in numbers
    ]

    # Called in reverse order of creation.
    for entry in reversed(entries):
        pizza_delivery_service.deliver_entry(entry.id).unwrap()

    delivered = pizza_delivery_service.get_entries_for_party(
        party.id, status=PizzaDeliveryStatus.DELIVERED
    )
    assert [entry.number for entry in delivered] == ['ORD-A', 'ORD-B', 'ORD-C']

    # Clean up.
    for entry in entries:
        pizza_delivery_service.delete_entry(entry.id)


def test_count_entries_for_party(
    admin_app, make_party, brand, user: User
) -> None:
    """The count covers every entry, optionally of one status."""
    party = make_party(brand, title='Count entries')

    entries = [
        pizza_delivery_service.create_entry(
            party.id, f'CNT-{i}', None, user.id
        ).unwrap()
        for i in range(3)
    ]
    pizza_delivery_service.deliver_entry(entries[0].id).unwrap()

    assert pizza_delivery_service.count_entries_for_party(party.id) == 3
    assert (
        pizza_delivery_service.count_entries_for_party(
            party.id, status=PizzaDeliveryStatus.DELIVERED
        )
        == 1
    )
    assert (
        pizza_delivery_service.count_entries_for_party(
            party.id, status=PizzaDeliveryStatus.PENDING
        )
        == 2
    )

    # Clean up.
    for entry in entries:
        pizza_delivery_service.delete_entry(entry.id)


def test_get_entries_for_party_without_limit(
    admin_app, make_party, brand, user: User
) -> None:
    """Only `limit=None` returns more than 200 entries."""
    party = make_party(brand, title='No limit')
    entries = [
        pizza_delivery_service.create_entry(
            party.id, f'MANY-{i:03d}', None, user.id
        ).unwrap()
        for i in range(201)
    ]

    limited = pizza_delivery_service.get_entries_for_party(party.id)
    unlimited = pizza_delivery_service.get_entries_for_party(
        party.id, limit=None
    )

    assert len(limited) == 200
    assert {e.id for e in unlimited} == {e.id for e in entries}

    # Clean up.
    for entry in entries:
        pizza_delivery_service.delete_entry(entry.id)


def test_deliver_entry_locks_row(
    admin_app, party: Party, user: User
) -> None:
    """Delivery and revert read the row with a lock."""
    entry = pizza_delivery_service.create_entry(
        party.id, 'LOCK-001', None, user.id
    ).unwrap()

    deliver_statements = _capture_statements(
        lambda: pizza_delivery_service.deliver_entry(entry.id).unwrap()
    )
    undeliver_statements = _capture_statements(
        lambda: pizza_delivery_service.undeliver_entry(entry.id).unwrap()
    )

    assert any('FOR UPDATE' in s for s in deliver_statements)
    assert any('FOR UPDATE' in s for s in undeliver_statements)

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_deliver_entry_with_stale_object_sends_no_second_signal(
    admin_app, party: Party, user: User
) -> None:
    """A delivery committed elsewhere is seen despite a loaded object."""
    entry = pizza_delivery_service.create_entry(
        party.id, 'STALE-001', None, user.id
    ).unwrap()
    db_entry = db.session.get(DbPizzaDeliveryEntry, entry.id)
    assert db_entry.status == PizzaDeliveryStatus.PENDING

    with db.engine.begin() as connection:
        connection.execute(
            update(DbPizzaDeliveryEntry)
            .where(DbPizzaDeliveryEntry.id == entry.id)
            .values(status=PizzaDeliveryStatus.DELIVERED)
        )

    sent = []

    def record(sender, *, event) -> None:
        sent.append(event)

    with signals.entry_delivered.connected_to(record):
        result = pizza_delivery_service.deliver_entry(entry.id)

    assert result.is_err()
    assert isinstance(
        result.unwrap_err(), PizzaDeliveryEntryAlreadyDeliveredError
    )
    assert sent == []

    # Clean up.
    db.session.rollback()
    pizza_delivery_service.delete_entry(entry.id)


def test_deliver_entry_by_number(
    admin_app, make_party, brand, user: User
) -> None:
    """Delivery by number ignores case and spaces, within one party."""
    party = make_party(brand, title='Deliver by number')
    other_party = make_party(brand, title='Deliver by number, other')
    entry = pizza_delivery_service.create_entry(
        party.id, 'NUM-A1', None, user.id
    ).unwrap()
    foreign = pizza_delivery_service.create_entry(
        other_party.id, 'NUM-B2', None, user.id
    ).unwrap()

    for number in ['NUM-ZZ', 'NUM-B2']:
        result = pizza_delivery_service.deliver_entry_by_number(
            party.id, number
        )
        error = result.unwrap_err()
        assert isinstance(error, PizzaDeliveryNumberNotFoundError)
        assert error.number == number

    delivered = pizza_delivery_service.deliver_entry_by_number(
        party.id, '  num-a1 '
    ).unwrap()
    assert delivered.id == entry.id
    assert delivered.status == PizzaDeliveryStatus.DELIVERED

    again = pizza_delivery_service.deliver_entry_by_number(party.id, 'NUM-A1')
    assert isinstance(
        again.unwrap_err(), PizzaDeliveryEntryAlreadyDeliveredError
    )

    found = pizza_delivery_service.find_entry(foreign.id)
    assert found.status == PizzaDeliveryStatus.PENDING

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)
    pizza_delivery_service.delete_entry(foreign.id)


@pytest.mark.parametrize('delivered', [False, True])
def test_release_entry(
    admin_app, party: Party, user: User, make_user, delivered: bool
) -> None:
    """The owner gives up a number; status and call time stay."""
    number = f'REL-{int(delivered)}'
    entry = pizza_delivery_service.create_entry(
        party.id, number, user.id, user.id
    ).unwrap()
    if delivered:
        entry = pizza_delivery_service.deliver_entry(entry.id).unwrap()

    before = pizza_delivery_service.find_entry(entry.id)
    sent = []

    def record(sender, *, event) -> None:
        sent.append(event)

    with signals.entry_updated.connected_to(record):
        statements = _capture_statements(
            lambda: pizza_delivery_service.release_entry(
                entry.id, party.id, user.id
            ).unwrap()
        )

    assert any('FOR UPDATE' in s for s in statements)
    assert [(e.entry_id, e.user_id) for e in sent] == [(entry.id, None)]

    released = pizza_delivery_service.find_entry(entry.id)
    assert released.user_id is None
    assert released.status == before.status
    assert released.delivered_at == before.delivered_at
    assert released.updated_at > before.updated_at

    other_user = make_user()
    claimed = pizza_delivery_service.claim_entry_by_number(
        party.id, number, other_user.id
    )
    assert claimed.unwrap().user_id == other_user.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)


def test_release_entry_of_other_user_or_party_fails(
    admin_app, make_party, brand, user: User, make_user
) -> None:
    """Only the owner, in the entry's party, releases a number."""
    party = make_party(brand, title='Release refused')
    other_party = make_party(brand, title='Release refused, other')
    other_user = make_user()
    entry = pizza_delivery_service.create_entry(
        party.id, 'REL-NO', user.id, user.id
    ).unwrap()
    unclaimed = pizza_delivery_service.create_entry(
        party.id, 'REL-FREE', None, user.id
    ).unwrap()
    fake_id = PizzaDeliveryEntryID(generate_uuid7())

    sent = []

    def record(sender, *, event) -> None:
        sent.append(event)

    with signals.entry_updated.connected_to(record):
        for entry_id, user_id in [
            (entry.id, other_user.id),
            (unclaimed.id, user.id),
        ]:
            error = pizza_delivery_service.release_entry(
                entry_id, party.id, user_id
            ).unwrap_err()
            assert isinstance(error, PizzaDeliveryEntryNotClaimedByUserError)
            assert (error.entry_id, error.user_id) == (entry_id, user_id)

        for entry_id, party_id in [
            (entry.id, other_party.id),
            (fake_id, party.id),
        ]:
            error = pizza_delivery_service.release_entry(
                entry_id, party_id, user.id
            ).unwrap_err()
            assert isinstance(error, PizzaDeliveryEntryNotFoundError)

    assert sent == []
    assert pizza_delivery_service.find_entry(entry.id).user_id == user.id

    # Clean up.
    pizza_delivery_service.delete_entry(entry.id)
    pizza_delivery_service.delete_entry(unclaimed.id)


def _capture_statements(action) -> list[str]:
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        action()
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)

    return statements
