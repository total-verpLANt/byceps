"""Site routes for match decisions and disputes."""

from flask import g, request
from flask_babel import gettext

from byceps.services.lan_tournament import (
    ruling_view_helpers,
    tournament_dispute_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_ruling_repository,
)
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.views import login_required

from .authz import scoped_orga_required
from .views import (
    _get_orga_match_and_tournament_or_404,
    _orga_coin_error,
    _orga_results_editable,
    _redirect_to_match,
    blueprint,
    view_match,
)


@blueprint.app_template_global('lan_tournament_open_dispute_count')
def _count_open_disputes_for_nav() -> int:
    """Return the open disputes of the tournaments the viewer supervises.

    Ask only where the viewer may open the orga dashboard: anybody else
    supervises nothing, so the question would be a query for nothing.
    """
    if not g.user.authenticated or not g.party:
        return 0

    tournament_ids = tournament_orga_service.get_tournament_ids_for_orga(
        g.user.id
    )
    if not tournament_ids:
        return 0

    # The count itself keeps to the tournaments of this party.
    return tournament_ruling_repository.count_open_disputes_for_scope(
        g.party.id, tournament_ids
    )


@blueprint.app_template_global('lan_tournament_match_result')
def _find_match_result(tournament, match, contestants):
    """Return how the match is shown, for partials of the match page."""
    return ruling_view_helpers.build_result_displays(
        tournament, [match], {match.id: contestants}
    ).get(match.id)


@blueprint.app_template_global('lan_tournament_match_locks')
def _find_match_locks(tournament_id):
    """Return the matches that wait for the review of an earlier one."""
    return ruling_view_helpers.get_locks(tournament_id)


@blueprint.post('/orga/matches/<match_id>/decide')
@login_required
@scoped_orga_required
def orga_decide_match(match_id):
    """Decide a match without a game."""
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    if not _orga_results_editable(tournament):
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match.id)

    parsed = ruling_view_helpers.parse_decision_form(
        request.form,
        tournament_match_service.get_contestants_for_match(match.id),
    )
    if parsed.is_err():
        ruling_view_helpers.keep_decision_input(match.id, request.form)
        flash_error(gettext(parsed.unwrap_err()))
        return view_match(str(match.id))

    # An orga cannot confirm a coin overbooking, so none is passed on.
    result = ruling_view_helpers.submit_decision(
        match, tournament, parsed.unwrap(), g.user
    )
    if result.is_err():
        ruling_view_helpers.keep_decision_input(match.id, request.form)
        flash_error(
            gettext(
                'Error deciding match: %(error)s',
                error=gettext(_orga_coin_error(result.unwrap_err())),
            )
        )
        return view_match(str(match.id))

    flash_success(result.unwrap())

    return _redirect_to_match(match.id)


@blueprint.post('/matches/<match_id>/dispute')
@login_required
def send_dispute(match_id):
    """Dispute the reported result of a match."""
    match, _ = _get_orga_match_and_tournament_or_404(match_id)

    sent = tournament_dispute_service.send_dispute(
        match.id, g.user.id, request.form.get('reason', '')
    )
    if sent.is_err():
        ruling_view_helpers.keep_dispute_input(match.id, request.form)
        flash_error(gettext(sent.unwrap_err()))
        return view_match(str(match.id))

    flash_success(gettext('Your dispute has been sent.'))

    return _redirect_to_match(match.id)


@blueprint.post('/matches/<match_id>/dispute/withdraw')
@login_required
def withdraw_dispute(match_id):
    """Withdraw the dispute of the user's side."""
    match, _ = _get_orga_match_and_tournament_or_404(match_id)

    withdrawn = tournament_dispute_service.withdraw_dispute(match.id, g.user.id)
    if withdrawn.is_err():
        flash_error(gettext(withdrawn.unwrap_err()))
    else:
        flash_success(gettext('Your dispute has been withdrawn.'))

    return _redirect_to_match(match.id)


@blueprint.post('/orga/matches/<match_id>/dispute/resolve')
@login_required
@scoped_orga_required
def orga_resolve_dispute(match_id):
    """Keep or correct a disputed result.

    Open in any tournament status, so a completed tournament keeps no
    dispute that nobody can close.
    """
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    parsed = ruling_view_helpers.parse_resolution_form(
        request.form,
        tournament,
        tournament_match_service.get_contestants_for_match(match.id),
    )
    if parsed.is_err():
        ruling_view_helpers.keep_resolution_input(match.id, request.form)
        flash_error(parsed.unwrap_err())
        return view_match(str(match.id))

    # An orga cannot confirm a coin overbooking, so none is passed on.
    result = ruling_view_helpers.submit_resolution(
        match.id, parsed.unwrap(), g.user
    )
    if result.is_err():
        ruling_view_helpers.keep_resolution_input(match.id, request.form)
        flash_error(
            gettext(
                'Error deciding the dispute: %(error)s',
                error=gettext(_orga_coin_error(result.unwrap_err())),
            )
        )
        return view_match(str(match.id))

    flash_success(result.unwrap())

    return _redirect_to_match(match.id)
