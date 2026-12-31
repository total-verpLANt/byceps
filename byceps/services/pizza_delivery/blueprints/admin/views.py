from collections import defaultdict

from flask import abort, current_app, g, request, Response, url_for
from flask_babel import gettext

from byceps.services.brand import brand_service
from byceps.services.metrics import metrics_service
from byceps.services.more.blueprints.admin import item_service
from byceps.services.more.blueprints.admin.item_service import MoreItem
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.pizza_delivery import (
    pizza_delivery_email_service,
    pizza_delivery_metrics_service,
    pizza_delivery_service,
)
from byceps.services.pizza_delivery.errors import (
    PizzaDeliveryEntryAlreadyDeliveredError,
)
from byceps.services.pizza_delivery.models import (
    PizzaDeliveryEntryID,
    PizzaDeliveryStatus,
)
from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.util.framework.blueprint import create_blueprint
from byceps.util.framework.flash import flash_error, flash_notice, flash_success
from byceps.util.framework.templating import templated
from byceps.util.result import Err, Ok
from byceps.util.views import (
    permission_required,
    redirect_to,
    respond_no_content,
)

from .forms import UpdateEntryForm


blueprint = create_blueprint('pizza_delivery_admin', __name__)


# --- Monkey-patch "More" party items to include Pizza Delivery ---
if not getattr(item_service.get_party_items, '_pizza_delivery_patched', False):
    _original_get_party_items = item_service.get_party_items

    def _get_party_items_with_pizza_delivery(party):
        items = _original_get_party_items(party)
        items.append(
            MoreItem(
                label=gettext('Pizza Delivery'),
                icon='shipping',
                url=url_for(
                    'pizza_delivery_admin.index_for_party',
                    party_id=party.id,
                ),
                required_permission='ticketing.checkin',
            )
        )
        return items

    _get_party_items_with_pizza_delivery._pizza_delivery_patched = True
    item_service.get_party_items = _get_party_items_with_pizza_delivery


@blueprint.get('/parties/<party_id>')
@permission_required('ticketing.checkin')
@templated
def index_for_party(party_id, search=None, guest='', guest_error=None):
    """List pizza delivery entries for that party."""
    party = _get_party_or_404(party_id)

    entries = pizza_delivery_service.get_entries_for_party(party.id, limit=None)

    # Resolve usernames for linked entries.
    user_ids = [e.created_by_id for e in entries]
    user_ids.extend(e.user_id for e in entries if e.user_id is not None)
    ticket_user_ids = ticket_service.get_ticket_users_for_party(party.id)
    user_ids.extend(ticket_user_ids)
    users_by_id = user_service.get_users_indexed_by_id(
        set(user_ids), include_avatars=False
    )

    brand = brand_service.get_brand(party.brand_id)
    email_templates_configured = (
        pizza_delivery_email_service.email_templates_exist(brand)
    )

    if search is None:
        search = request.args.get('q', '').strip().upper()[:20]

    guests_by_entry_id = {
        entry.id: users_by_id[entry.user_id].screen_name or ''
        for entry in entries
        if entry.user_id in users_by_id
    }
    matching_ids = {
        entry.id
        for entry in entries
        if search in entry.number
        or search in guests_by_entry_id.get(entry.id, '').upper()
    }

    return {
        'party': party,
        'entries': entries,
        'pending_count': sum(
            entry.status == PizzaDeliveryStatus.PENDING for entry in entries
        ),
        'search': search,
        'matching_ids': matching_ids,
        'can_add': bool(search)
        and search not in {entry.number for entry in entries},
        'guest': guest,
        'guest_error': guest_error,
        'guests_by_entry_id': guests_by_entry_id,
        'users_by_id': users_by_id,
        'user_suggestions': _build_user_suggestions(
            entries, ticket_user_ids, users_by_id
        ),
        'email_templates_configured': email_templates_configured,
    }


@blueprint.post('/parties/<party_id>')
@permission_required('ticketing.checkin')
def create(party_id):
    """Create a pizza delivery entry."""
    party = _get_party_or_404(party_id)

    number = _get_number_from_form()
    if number is None:
        return redirect_to('.index_for_party', party_id=party.id)

    username = request.form.get('username', '').strip()

    user_id = None
    if username:
        user = user_service.find_user_by_screen_name(username)
        if user is None:
            return index_for_party(
                party.id,
                search=number,
                guest=username,
                guest_error=gettext(
                    'User "%(username)s" not found.', username=username
                ),
            )
        user_id = user.id

    result = pizza_delivery_service.create_entry(
        party.id, number, user_id, g.user.id, initiator=g.user
    )

    if result.is_ok():
        flash_success(
            gettext(
                'Delivery number "%(number)s" has been registered.',
                number=number,
            )
        )
    else:
        flash_error(
            gettext(
                'Delivery number "%(number)s" already exists for this party.',
                number=number,
            )
        )

    return redirect_to('.index_for_party', party_id=party.id, q=number)


@blueprint.get('/entries/<uuid:entry_id>/edit')
@permission_required('ticketing.checkin')
@templated
def edit_form(entry_id, erroneous_form=None):
    """Show form to edit a pizza delivery entry."""
    entry = pizza_delivery_service.find_entry(PizzaDeliveryEntryID(entry_id))
    if entry is None:
        abort(404)

    party = _get_party_or_404(entry.party_id)

    if erroneous_form:
        form = erroneous_form
    else:
        # Pre-fill username if user is linked.
        username = None
        if entry.user_id is not None:
            user = user_service.find_user(entry.user_id)
            if user is not None:
                username = user.screen_name
        form = UpdateEntryForm(data={'username': username})

    entries = pizza_delivery_service.get_entries_for_party(party.id, limit=None)
    ticket_user_ids = ticket_service.get_ticket_users_for_party(party.id)
    users_by_id = user_service.get_users_indexed_by_id(
        ticket_user_ids, include_avatars=False
    )

    return {
        'party': party,
        'entry': entry,
        'form': form,
        'user_suggestions': _build_user_suggestions(
            entries, ticket_user_ids, users_by_id
        ),
    }


@blueprint.post('/entries/<uuid:entry_id>/update')
@permission_required('ticketing.checkin')
def update(entry_id):
    """Update a pizza delivery entry."""
    entry = pizza_delivery_service.find_entry(PizzaDeliveryEntryID(entry_id))
    if entry is None:
        abort(404)

    form = UpdateEntryForm(request.form)
    if not form.validate():
        return edit_form(entry_id, form)

    username = form.username.data.strip() if form.username.data else None

    user_id = None
    if username:
        user = user_service.find_user_by_screen_name(username)
        if user is None:
            flash_error(
                gettext('User "%(username)s" not found.', username=username)
            )
            return edit_form(entry_id, form)
        user_id = user.id

    result = pizza_delivery_service.update_entry_user(
        PizzaDeliveryEntryID(entry_id), user_id, initiator=g.user
    )

    if result.is_err():
        abort(404)

    flash_success(
        gettext(
            'Delivery number "%(number)s" has been updated.',
            number=entry.number,
        )
    )

    return redirect_to('.index_for_party', party_id=entry.party_id)


@blueprint.delete('/entries/<uuid:entry_id>')
@permission_required('ticketing.checkin')
@respond_no_content
def delete(entry_id):
    """Delete a pizza delivery entry."""
    result = pizza_delivery_service.delete_entry(
        PizzaDeliveryEntryID(entry_id), initiator=g.user
    )

    if result.is_err():
        abort(404)

    flash_success(gettext('Entry has been deleted.'))


@blueprint.post('/parties/<party_id>/deliver')
@permission_required('ticketing.checkin')
def deliver_by_number(party_id):
    """Mark the entry with that number as delivered."""
    party = _get_party_or_404(party_id)

    number = _get_number_from_form()
    if number is None:
        return redirect_to('.index_for_party', party_id=party.id)

    result = pizza_delivery_service.deliver_entry_by_number(
        party.id, number, initiator=g.user
    )

    match result:
        case Ok(_):
            _flash_delivered(number)
        case Err(PizzaDeliveryEntryAlreadyDeliveredError()):
            _flash_already_delivered(number)
        case Err(_):
            flash_error(
                gettext('No longer there: %(numbers)s', numbers=number)
            )
            return redirect_to('.index_for_party', party_id=party.id, q=number)

    return redirect_to('.index_for_party', party_id=party.id)


@blueprint.post('/parties/<party_id>/deliver_selected')
@permission_required('ticketing.checkin')
def deliver_selected(party_id):
    """Mark all selected entries as delivered."""
    party = _get_party_or_404(party_id)

    # Sorted, so overlapping selections lock rows in the same order.
    numbers = sorted(set(request.form.getlist('number')))
    if not numbers:
        flash_notice(gettext('No pizzas selected.'))

    delivered = []
    skipped = []
    missing = []
    for number in numbers:
        result = pizza_delivery_service.deliver_entry_by_number(
            party.id, number, initiator=g.user
        )
        match result:
            case Ok(_):
                delivered.append(number)
            case Err(PizzaDeliveryEntryAlreadyDeliveredError()):
                skipped.append(number)
            case Err(_):
                missing.append(number)

    if delivered:
        flash_success(
            gettext(
                'Marked as delivered: %(numbers)s',
                numbers=_format_numbers(delivered),
            )
        )
    if skipped:
        flash_notice(
            gettext(
                'Already delivered, skipped: %(numbers)s',
                numbers=_format_numbers(skipped),
            )
        )
    if missing:
        flash_error(
            gettext(
                'No longer there: %(numbers)s',
                numbers=_format_numbers(missing),
            )
        )

    return redirect_to('.index_for_party', party_id=party.id)


@blueprint.post('/entries/<uuid:entry_id>/undeliver')
@permission_required('ticketing.checkin')
@respond_no_content
def undeliver(entry_id):
    """Revert a pizza delivery entry to pending."""
    result = pizza_delivery_service.undeliver_entry(
        PizzaDeliveryEntryID(entry_id), initiator=g.user
    )

    if result.is_err():
        flash_error(gettext('Could not revert entry.'))
        return

    entry = result.unwrap()
    flash_success(
        gettext(
            'Pizza #%(number)s reverted to pending.',
            number=entry.number,
        )
    )


@blueprint.post('/parties/<party_id>/setup_email_templates')
@permission_required('ticketing.checkin')
def setup_email_templates(party_id):
    """Create default pizza delivery email snippets for the party's brand."""
    party = _get_party_or_404(party_id)
    brand = brand_service.get_brand(party.brand_id)
    current_user = g.user

    created = pizza_delivery_email_service.create_pizza_delivery_email_snippets(
        brand, current_user,
    )
    if created:
        flash_success(
            gettext('Pizza delivery email templates created.')
        )
    else:
        flash_notice(
            gettext('Pizza delivery email templates already exist.')
        )

    return redirect_to('.index_for_party', party_id=party.id)


def _get_number_from_form() -> str | None:
    """Return the normalized number, or `None` after flashing an error."""
    number = request.form.get('number', '').strip().upper()

    if not number:
        flash_error(gettext('Please enter a pizza number.'))
        return None

    if len(number) > 20:
        flash_error(gettext('Pizza number is too long.'))
        return None

    return number


def _flash_delivered(number: str) -> None:
    flash_success(
        gettext('Pizza #%(number)s marked as delivered.', number=number)
    )


def _flash_already_delivered(number: str) -> None:
    flash_notice(
        gettext('Pizza #%(number)s is already delivered.', number=number)
    )


def _format_numbers(numbers: list[str], limit: int = 20) -> str:
    """Join the first `limit` numbers and count the rest."""
    text = ', '.join(numbers[:limit])

    hidden = len(numbers) - limit
    if hidden > 0:
        text += f', +{hidden}'

    return text


def _build_user_suggestions(entries, user_ids, users_by_id):
    """Return name and linked numbers of those users, sorted by name."""
    numbers_by_user_id = defaultdict(list)
    for entry in entries:
        if entry.user_id is not None:
            numbers_by_user_id[entry.user_id].append(f'#{entry.number}')

    suggestions = [
        {
            'name': users_by_id[user_id].screen_name,
            'meta': _format_numbers(
                sorted(numbers_by_user_id.get(user_id, [])), limit=3
            ),
        }
        for user_id in user_ids
        if user_id in users_by_id and users_by_id[user_id].screen_name
    ]
    return sorted(suggestions, key=lambda s: (s['name'].casefold(), s['name']))


def _get_party_or_404(party_id):
    party = party_service.find_party(PartyID(party_id))
    if party is None:
        abort(404)
    return party


@blueprint.get('/metrics/')
def metrics():
    """Return Prometheus metrics for pizza deliveries of active parties."""
    if not current_app.byceps_feature_states.get('metrics', False):
        abort(404)

    metrics = pizza_delivery_metrics_service.collect_metrics()
    lines = list(metrics_service.serialize(metrics))

    return Response(lines, status=200, mimetype='text/plain; version=0.0.4')
