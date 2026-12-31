"""
byceps.services.lan_tournament.blueprints.site.live_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

State checks that tell an open page whether it is out of date.
"""

from functools import wraps
import uuid

from flask import abort, after_this_request, g, jsonify, request, session

from byceps.services.lan_tournament import (
    tournament_live_service,
    tournament_match_service,
    tournament_tmt2_reconcile_service,
    tournament_tmt2_repository,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)

from .views import (
    _get_current_party_or_404,
    _get_tournament_or_404,
    blueprint,
)


def build_live_check(
    url: str, state: str, *, page_url: str | None = None, fast: bool = False
) -> dict:
    """Return what a page needs to check whether it is out of date."""
    return {
        'url': url,
        'state': state,
        'page_url': page_url or request.full_path.rstrip('?'),
        # The answer to a POST must not be reloaded: it would send again.
        'held': request.method != 'GET',
        'fast': fast,
    }


def _sends_no_session_cookie(view):
    """Keep the session cookie out of every answer, errors included."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        after_this_request(_leave_session_unsaved)
        return view(*args, **kwargs)

    return wrapper


def _leave_session_unsaved(response):
    # A late answer must not restore the cookie of before a logout.
    # Flask sends none for a session neither permanent nor modified.
    session.permanent = False
    session.modified = False

    return response


@blueprint.get('/matches/<match_id>/live')
@_sends_no_session_cookie
def match_live_state(match_id):
    """Return the state value of a match page."""
    try:
        match = tournament_match_service.get_match(
            TournamentMatchID(uuid.UUID(match_id))
        )
    except ValueError:
        abort(404)

    tournament = _get_visible_tournament_or_404(match.tournament_id)
    if _wants_tick(tournament, match.id):
        # Restart a lost tick chain; it decides itself whether one is due.
        tournament_tmt2_reconcile_service.ensure_tick(tournament.party_id)

    return _answer(
        tournament_live_service.get_match_state(tournament, match.id)
    )


def _wants_tick(tournament: Tournament, match_id: TournamentMatchID) -> bool:
    status = tournament.tournament_status
    if status in (TournamentStatus.ONGOING, TournamentStatus.PAUSED):
        if tournament.details.tmt2_enabled:
            return True
    elif status != TournamentStatus.COMPLETED:
        return False

    # A session can outlive the switch and the completion.
    return (
        tournament_tmt2_repository.find_open_session_for_match(match_id)
        is not None
    )


@blueprint.get('/<tournament_id>/live')
@_sends_no_session_cookie
def tournament_live_state(tournament_id):
    """Return the state value of a tournament's match overviews."""
    tournament = _get_visible_tournament_or_404(tournament_id)

    return _answer(tournament_live_service.get_tournament_state(tournament))


@blueprint.get('/mine/live')
@_sends_no_session_cookie
def own_live_state():
    """Return the state value of the user's own matches."""
    # No redirect to the login form: the caller is a script.
    if not g.user.authenticated:
        return _uncached({}, 401)

    party = _get_current_party_or_404()

    tournament_id = request.args.get('tournament_id')
    if tournament_id is not None:
        tournament_id = _get_visible_tournament_or_404(tournament_id).id

    return _answer(
        tournament_live_service.get_own_state(
            party.id, g.user.id, tournament_id
        )
    )


def _get_visible_tournament_or_404(tournament_id) -> Tournament:
    tournament = _get_tournament_or_404(tournament_id)
    if tournament.tournament_status == TournamentStatus.DRAFT:
        abort(404)

    return tournament


def _answer(state: str):
    return _uncached({'state': state})


def _uncached(body: dict, status: int = 200):
    response = jsonify(body)
    response.status_code = status
    response.headers['Cache-Control'] = 'private, no-store'

    return response
