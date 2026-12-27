"""Admin routes for match decisions and disputes."""

from flask import g, request
from flask_babel import gettext
from werkzeug.datastructures import MultiDict

from byceps.services.lan_tournament import (
    ruling_view_helpers,
    tournament_match_service,
    tournament_ruling_repository,
)
from byceps.services.party.models import PartyID
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.views import permission_required

from .forms import CoinOverbookForm
from .views import (
    _coin_ack,
    _coin_stake,
    _get_match_or_404,
    _get_tournament_or_404,
    _redirect_to_match,
    _removal_boxes,
    blueprint,
    view_match,
)


@blueprint.app_template_global('lan_tournament_open_dispute_count')
def _count_open_disputes_for_nav(party_id) -> int:
    """Return the party's open disputes, for the dashboard tab."""
    if not g.user.has_permission('lan_tournament.administrate'):
        return 0

    return tournament_ruling_repository.count_open_disputes_for_scope(
        PartyID(party_id), None
    )


@blueprint.app_template_global('lan_tournament_decision_coin_box')
def _find_decision_coin_box(tournament, values):
    """Return the coin box of a disqualification, or `None` without coins.

    `values` is the input of a refused submit.
    """
    stake = _coin_stake(
        tournament, lambda: _removal_boxes(tournament, 'disqualify')
    )
    if stake is None:
        return None

    form = CoinOverbookForm(MultiDict(values)) if values else None
    return {'stake': stake, 'form': form}


@blueprint.app_template_global('lan_tournament_resolution_coin_form')
def _find_resolution_coin_form(values):
    """Return the coin fields of a refused dispute decision, or `None`."""
    return CoinOverbookForm(MultiDict(values)) if values else None


@blueprint.post('/matches/<match_id>/decide')
@permission_required('lan_tournament.administrate')
def decide_match(match_id):
    """Decide a match without a game."""
    match = _get_match_or_404(match_id)
    tournament = _get_tournament_or_404(match.tournament_id)

    parsed = ruling_view_helpers.parse_decision_form(
        request.form,
        tournament_match_service.get_contestants_for_match(match.id),
    )
    if parsed.is_err():
        ruling_view_helpers.keep_decision_input(match.id, request.form)
        flash_error(gettext(parsed.unwrap_err()))
        return view_match(str(match.id))

    coin_ack = _coin_ack(tournament.party_id)
    result = ruling_view_helpers.submit_decision(
        match,
        tournament,
        parsed.unwrap(),
        g.user,
        ack_coin_overbook=coin_ack.acknowledged,
        coin_overbook_reason=coin_ack.reason,
    )
    if result.is_err():
        ruling_view_helpers.keep_decision_input(match.id, request.form)
        flash_error(
            gettext(
                'Error deciding match: %(error)s',
                error=gettext(result.unwrap_err()),
            )
        )
        return view_match(str(match.id))

    flash_success(result.unwrap())

    return _redirect_to_match(match.id)


@blueprint.post('/matches/<match_id>/dispute/resolve')
@permission_required('lan_tournament.administrate')
def resolve_dispute(match_id):
    """Keep or correct a disputed result."""
    match = _get_match_or_404(match_id)
    tournament = _get_tournament_or_404(match.tournament_id)

    parsed = ruling_view_helpers.parse_resolution_form(
        request.form,
        tournament,
        tournament_match_service.get_contestants_for_match(match.id),
    )
    if parsed.is_err():
        ruling_view_helpers.keep_resolution_input(match.id, request.form)
        flash_error(parsed.unwrap_err())
        return view_match(str(match.id))

    coin_ack = _coin_ack(tournament.party_id)
    result = ruling_view_helpers.submit_resolution(
        match.id,
        parsed.unwrap(),
        g.user,
        ack_coin_overbook=coin_ack.acknowledged,
        coin_overbook_reason=coin_ack.reason,
    )
    if result.is_err():
        ruling_view_helpers.keep_resolution_input(match.id, request.form)
        flash_error(
            gettext(
                'Error deciding the dispute: %(error)s',
                error=gettext(result.unwrap_err()),
            )
        )
        return view_match(str(match.id))

    flash_success(result.unwrap())

    return _redirect_to_match(match.id)
