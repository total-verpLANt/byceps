from dataclasses import dataclass, replace
from datetime import datetime, UTC
import re
import uuid
from flask import (
    abort,
    g,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import (
    format_date,
    format_time,
    gettext,
    ngettext,
    to_user_timezone,
    to_utc,
)

from byceps.services.lan_tournament import (
    dashboard_view_helpers,
    match_feeder_labels,
    ruling_view_helpers,
    tmt2_view_helpers,
    tournament_checkin_service,
    tournament_coin_history_service,
    tournament_coin_service,
    tournament_dashboard_coordination_service,
    tournament_dashboard_repository,
    tournament_dashboard_service,
    tournament_dashboard_settings_service,
    tournament_details_domain_service,
    tournament_domain_service,
    tournament_live_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_qualification_repository,
    tournament_qualification_service,
    tournament_readiness_authorization_service,
    tournament_readiness_service,
    tournament_repository,
    tournament_personal_service,
    tournament_request_domain_service,
    tournament_request_service,
    tournament_ruling_repository,
    tournament_schedule_domain_service,
    tournament_schedule_service,
    tournament_score_service,
    tournament_seeding_service,
    tournament_service,
    tournament_start_check_service,
    tournament_substitute_repository,
    tournament_substitute_service,
    tournament_team_search_repository,
    tournament_team_search_service,
    tournament_team_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_INVALID_ERROR,
    get_dashboard_csrf_token,
    validate_dashboard_csrf,
)
from byceps.services.lan_tournament.blueprints.dashboard_forms import (
    DashboardAcknowledgementForm,
    DashboardPinForm,
    MAX_COMMENT_LENGTH,
)
from byceps.services.lan_tournament.blueprints.readiness_csrf import (
    get_readiness_csrf_token,
    validate_readiness_csrf_token,
)
from byceps.services.lan_tournament.dashboard_config import DEFAULT_PAGE_SIZE
from byceps.services.lan_tournament.models.score_submission import (
    ScoreSubmissionID,
)
from byceps.services.lan_tournament.models.match_readiness import (
    derive_match_readiness,
    real_contestants,
    side_for_contestant,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.team_search import (
    TeamInvitationID,
)
from byceps.services.lan_tournament.models.tournament import (
    Tournament,
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_dashboard import (
    DashboardPage,
    DashboardQuery,
    DashboardSettings,
)
from byceps.services.lan_tournament.models.tournament_match import (
    MatchSide,
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    NoShowRule,
)
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
)
from byceps.services.lan_tournament.models.substitution import (
    Substitution,
    SubstitutionID,
    SubstitutionSource,
    SubstitutionStatus,
)
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_match_comment import (
    MatchCommentContext,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_request import (
    TournamentRequest,
    TournamentRequestID,
    TournamentRequestStatus,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
    WaitlistEntry,
    WaitlistEntryID,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    _resolve_contestant_name,
    active_match_filter,
    build_contestant_name_lookups,
    build_ffa_standings,
    build_hover_lookups,
    build_live_scores,
    find_outdated_confirmation_ids,
    build_match_readiness_projections,
    build_match_label,
    build_round_robin_standings,
    add_removed_names,
    order_leaderboard,
    build_site_match_list_label,
    build_seat_lookup,
    compute_feed_counts,
    count_match_projections,
    filter_match_projections,
    contestant_names,
    ffa_elimination_mode,
    ffa_grand_final_offer,
    ffa_grand_final_refusal,
    ffa_phase,
    group_tournaments_by_category,
    is_walkover_match,
    match_display_sort_key,
    tournament_status_label,
    match_filter_options,
    match_uses_placements,
    parse_match_ids,
    parse_int,
    parse_seeding_action,
    parse_submitted_contestant_scores,
    parse_submitted_ffa_placements,
    participant_rankings,
    phase_match_labels,
    plain_round_robin_winner_tie,
    playoff_origin_labels,
    playoff_waiting_reason,
    ffa_cut_ties_payload,
    qualification_js_strings,
    qualification_strings,
    playoff_board,
    playoff_release_open,
    player_may_leave,
    generation_flash,
    score_entries_context,
    seeding_audit_context,
    start_gate,
    build_start_check,
    parse_missing_confirmation,
    parse_missing_user_ids,
    removal_messages,
    substitution_reason,
    COMPLETE_ACK_FIELD,
    START_COIN_ACK_FIELD,
    START_CONFIRM_FIELD,
    START_GENERATED_CODE_FIELD,
    substitution_approval_refusal,
    seeding_board_payload,
    leaderboard_submission_times,
    seeding_error_status,
    separation_message,
    serialize_bracket_json,
    serialize_qualification,
    wants_json,
    waitlist_skip_text,
)
from byceps.services.lan_tournament.tournament_dashboard_coordination_service import (
    DASHBOARD_ACK_COMMENT_INVALID_ERROR,
    DASHBOARD_MATCH_NOT_FOUND_ERROR,
)
from byceps.services.lan_tournament.tournament_dashboard_service import (
    DASHBOARD_FORBIDDEN_ERROR,
    DASHBOARD_QUERY_INVALID_ERROR,
    DASHBOARD_UNAUTHENTICATED_ERROR,
)
from byceps.services.lan_tournament.tournament_match_service import (
    acknowledgement_match_ids,
)
from byceps.services.lan_tournament.models.contestant_type import (
    ContestantType,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import (
    GameFormat,
)
from byceps.services.party import party_service
from byceps.services.party.models import PartyID
from byceps.services.global_setting import global_setting_service
from byceps.services.lan_tournament.tournament_overview_filters import (
    available_categories,
    parse_assignment,
    parse_category,
)
from byceps.services.ticketing import ticket_service
from byceps.services.user import user_service
from byceps.services.user.models import UserID
from byceps.util.authz import get_permissions_for_user
from byceps.util.framework.blueprint import (
    create_blueprint,
    register_blueprints,
)
from byceps.util.framework.flash import (
    flash_error,
    flash_notice,
    flash_success,
)
from byceps.util.framework.templating import templated
from byceps.util.result import Err, Ok
from byceps.util.views import login_required, redirect_to

from .authz import may_administrate_tournament, scoped_orga_required
from .forms import (
    HighscoreSubmitForm,
    MatchCommentForm,
    OrgaMatchCorrectionForm,
    OrgaMatchUnconfirmForm,
    OrgaWaitlistActionForm,
    MatchReadyRevokeForm,
    MatchReadyClaimForm,
    SiteTeamCreateForm,
    SiteTeamUpdateForm,
    SubstituteInsertForm,
    SubstituteOptionalReasonForm,
    SubstituteReasonForm,
    SubstituteRequestForm,
    TeamInviteForm,
    TeamSearchPostForm,
    TournamentProposeForm,
    elimination_mode_label,
    game_format_label,
    request_mode_label,
)


blueprint = create_blueprint('lan_tournament', __name__)
register_blueprints(
    blueprint, [('services.lan_tournament.blueprints.common', None)]
)


@blueprint.before_request
def repair_schedule_queue() -> None:
    """Notice lost jobs of planned actions."""
    tournament_schedule_service.repair_queue()


@blueprint.after_request
def record_coin_movements(response):
    """Record the coins that a write bound or released."""
    # Core answers a disabled site before it sets the globals.
    user = getattr(g, 'user', None)
    party = getattr(g, 'party', None)
    if (
        request.method not in {'GET', 'HEAD', 'OPTIONS'}
        and response.status_code < 400
        and user is not None
        and user.authenticated
        and party
    ):
        tournament_coin_history_service.record_party(party.id)
    return response


@blueprint.context_processor
def _overview_navigation():
    """Prepare party-scoped navigation once per rendered overview request."""
    has_assignments = False
    if (
        request.endpoint
        in {
            'lan_tournament.index',
            'lan_tournament.my_tournaments',
            'lan_tournament.supervised_tournaments',
        }
        and g.user.authenticated
        and g.party
    ):
        has_assignments = (
            tournament_orga_service.has_orga_assignments_for_party(
                g.party.id, g.user.id
            )
        )
    return {
        'has_orga_assignments': has_assignments,
        'find_own_match': _find_own_match,
    }


def _find_own_match(tournament_id=None):
    """Return the open match of the current user, only if a template asks."""
    if not g.user.authenticated or not g.party:
        return None
    return tournament_personal_service.get_own_match(
        g.party.id, g.user.id, g.user.screen_name, tournament_id
    )


def _serves_own_page() -> bool:
    """Tell if the page belongs to this blueprint, which has the checks."""
    return getattr(request, 'blueprint', None) == blueprint.name


def _own_live_check(party_id, tournament_id=None) -> dict | None:
    from .live_views import build_live_check

    if not _serves_own_page():
        return None

    return build_live_check(
        url_for('.own_live_state', tournament_id=tournament_id),
        tournament_live_service.get_own_state(
            party_id, g.user.id, tournament_id
        ),
    )


def _tournament_live_check(tournament, *, page_endpoint=None) -> dict | None:
    from .live_views import build_live_check

    if not _serves_own_page() or _is_over(tournament):
        return None

    page_url = (
        url_for(page_endpoint, tournament_id=tournament.id)
        if page_endpoint
        else None
    )
    return build_live_check(
        url_for('.tournament_live_state', tournament_id=tournament.id),
        tournament_live_service.get_tournament_state(tournament),
        page_url=page_url,
    )


def _match_live_check(tournament, match_id) -> dict | None:
    from .live_views import build_live_check

    if not _serves_own_page():
        return None

    return build_live_check(
        url_for('.match_live_state', match_id=match_id),
        tournament_live_service.get_match_state(tournament, match_id),
        page_url=url_for('.view_match', match_id=match_id, **_return_args()),
    )


@blueprint.app_template_global('lan_tournament_decides_second_place')
def _decides_second_place(match) -> bool:
    """Tell if the match is played for places 2 and 3."""
    return tournament_match_service.decides_second_place(match)


@blueprint.app_template_global('find_own_lan_tasks')
def _find_own_tasks():
    """Return the current tasks of the user, for pages outside this module."""
    if not g.user.authenticated or not g.party:
        return []
    return tournament_personal_service.get_own_tasks(
        g.party.id, g.user.id, g.user.screen_name
    )


@blueprint.get('/')
@templated
def index():
    """List all tournaments for the current party."""
    party = _get_current_party_or_404()
    category = _overview_category()
    live_check = (
        _own_live_check(party.id) if g.user.authenticated else None
    )

    tournaments = tournament_service.get_tournaments_for_party(party.id)

    # Hide drafts from site visitors.
    visible_tournaments = [
        t
        for t in tournaments
        if t.tournament_status and t.tournament_status != TournamentStatus.DRAFT
    ]

    # Sort by admin-defined position (data arrives pre-sorted from
    # get_tournaments_for_party, but re-sort the visible subset).
    visible_tournaments.sort(key=lambda t: t.position)
    categories = available_categories(visible_tournaments)
    # The category filter does not hide invitations.
    visible_tournaments_of_party = visible_tournaments
    total_count = len(visible_tournaments)
    visible_tournaments = [
        t
        for t in visible_tournaments
        if category is None or t.category == category
    ]

    tournament_ids = [t.id for t in visible_tournaments]
    participant_counts = tournament_service.get_participant_counts_for_tournaments(tournament_ids)
    team_counts = tournament_team_service.get_team_counts_for_tournaments(tournament_ids)
    waitlist_counts = (
        tournament_waitlist_repository.count_open_entries_for_tournaments(
            tournament_ids
        )
    )
    coins_enabled = tournament_coin_service.is_enabled(party.id)

    own_entries = (
        tournament_personal_service.get_own_entry_names(
            party.id, g.user.id, g.user.screen_name
        )
        if g.user.authenticated
        else {}
    )

    return {
        **_list_invitations(party.id, visible_tournaments_of_party),
        'overview_mode': 'all',
        'category_filter': category,
        'categories': categories,
        'category_filter_args': {},
        'total_count': total_count,
        'tournaments': visible_tournaments,
        'tournament_groups': group_tournaments_by_category(visible_tournaments),
        'participant_counts': participant_counts,
        'team_counts': team_counts,
        'own_entries_by_tournament_id': own_entries,
        'winner_names_by_tournament_id': tournament_service.get_winner_display_names(
            visible_tournaments
        ),
        'waitlist_counts': waitlist_counts,
        'coins_enabled': coins_enabled,
        **({'live_check': live_check} if live_check else {}),
    }


@blueprint.get('/mine')
@login_required
@templated
def my_tournaments():
    """Current solo and team participation, scoped to the logged-in user."""
    party = _get_current_party_or_404()
    category = _overview_category()
    live_check = _own_live_check(party.id)
    context = tournament_personal_service.get_personal_overview(
        party.id, g.user.id
    )
    own_entries = tournament_personal_service.entry_names(
        [e.participant for e in context['entries']],
        context['teams_by_id'],
        g.user.screen_name,
    )
    waitlist_entries = _get_personal_waitlist_entries(party.id, g.user.id)
    # A waiting team does not take part yet: show it on the waitlist only.
    waiting = {w.tournament.id for w in waitlist_entries if w.is_team}
    context['entries'] = [
        e for e in context['entries'] if e.tournament.id not in waiting
    ]
    context['personal_groups'] = {
        group: [e for e in entries if e.tournament.id not in waiting]
        for group, entries in context['personal_groups'].items()
    }
    tournament_ids = [e.tournament.id for e in context['entries']]
    coin_balance = (
        tournament_coin_service.get_balance(party.id, g.user.id)
        if tournament_coin_service.is_enabled(party.id)
        else None
    )
    context['total_count'] = len(context['entries']) + len(waitlist_entries)
    categories = available_categories(
        [e.tournament for e in context['entries']]
        + [w.tournament for w in waitlist_entries]
    )
    context['personal_groups'] = {
        group: [
            e
            for e in entries
            if category is None or e.tournament.category == category
        ]
        for group, entries in context['personal_groups'].items()
    }
    return {
        **context,
        **_list_invitations(
            party.id,
            [
                t
                for t in tournament_service.get_tournaments_for_party(party.id)
                if t.tournament_status not in (None, TournamentStatus.DRAFT)
            ],
            balance=coin_balance,
        ),
        'overview_mode': 'personal',
        'category_filter': category,
        'categories': categories,
        'category_filter_args': {},
        'match_label': build_match_label,
        'own_entries_by_tournament_id': own_entries,
        'winner_names_by_tournament_id': tournament_service.get_winner_display_names(
            [e.tournament for e in context['entries']]
        ),
        'participant_counts': tournament_service.get_participant_counts_for_tournaments(
            tournament_ids
        ),
        'team_counts': tournament_team_service.get_team_counts_for_tournaments(
            tournament_ids
        ),
        'waitlist_entries': [
            w
            for w in waitlist_entries
            if category is None or w.tournament.category == category
        ],
        'coin_balance': coin_balance,
        'live_check': live_check,
    }


@blueprint.get('/supervised')
@login_required
@templated('site/lan_tournament/my_tournaments')
def supervised_tournaments():
    """Explicit orga assignments; global admins may select all."""
    party = _get_current_party_or_404()
    category = _overview_category()
    try:
        assignment = parse_assignment(request.args.get('assignment', 'mine'))
    except ValueError:
        abort(400)
    can_view_all = g.user.has_permission('lan_tournament.administrate')
    if assignment == 'all' and not can_view_all:
        abort(403)
    context = tournament_personal_service.get_supervised_overview(
        party.id, g.user.id, include_all=assignment == 'all'
    )
    total = len(context['tournaments'])
    categories = available_categories(context['tournaments'])
    context['tournaments'] = [
        t
        for t in context['tournaments']
        if category is None or t.category == category
    ]
    admin_root = None
    if g.user.has_permission('admin.access') and g.user.has_permission(
        'lan_tournament.view'
    ):
        admin_root = global_setting_service.find_setting_value('admin_url_root')
    return {
        **context,
        'overview_mode': 'supervised',
        'total_count': total,
        'tournament_groups': group_tournaments_by_category(
            context['tournaments']
        ),
        'category_filter': category,
        'categories': categories,
        'category_filter_args': {'assignment': assignment},
        'assignment_filter': assignment,
        'can_view_all': can_view_all,
        'admin_url_root': admin_root,
    }


def _overview_category():
    try:
        return parse_category(request.args.get('category', 'ALL'))
    except ValueError:
        abort(400)


@dataclass(frozen=True)
class _PersonalWaitlistEntry:
    tournament: Tournament
    position: int
    is_team: bool = False


def _get_personal_waitlist_entries(party_id, user_id):
    """Return the open waitlist entries of the user and of the user's
    teams at the party, with places.
    """
    visible = {
        t.id: t
        for t in tournament_service.get_tournaments_for_party(party_id)
        if t.tournament_status not in (None, TournamentStatus.DRAFT)
    }
    repository = tournament_waitlist_repository
    entries = repository.get_open_entries_for_user(user_id, list(visible))
    entries += repository.get_open_team_entries_for_user(user_id, list(visible))
    queues = repository.get_open_entries_for_tournaments(
        {entry.tournament_id for entry in entries}
    )
    waitlist_entries = []
    for entry in entries:
        queue = queues[entry.tournament_id]
        is_team = entry.team_id is not None
        position = (
            _team_waitlist_position(queue, entry.team_id)
            if is_team
            else _waitlist_position(queue, user_id)
        )
        if position is not None:
            waitlist_entries.append(
                _PersonalWaitlistEntry(
                    tournament=visible[entry.tournament_id],
                    position=position,
                    is_team=is_team,
                )
            )
    waitlist_entries.sort(
        key=lambda w: (w.tournament.position, str(w.tournament.id))
    )
    return waitlist_entries


@dataclass(frozen=True)
class _OrgaWaitlistRow:
    entry: WaitlistEntry
    name: str
    joined: str
    skipped: str | None
    players: int | None = None
    captain: str | None = None


@dataclass(frozen=True)
class _OrgaWaitlistPanel:
    rows: list[_OrgaWaitlistRow]
    is_team: bool
    may_promote: bool
    reserved_places: int


def _get_orga_waitlist_panel(
    tournament, queue, teams, participants
) -> _OrgaWaitlistPanel | None:
    """Return the open entries with names and free places, or `None`.

    `teams` includes the waiting teams.
    """
    if not queue:
        return None

    teams_by_id = {team.id: team for team in teams}
    users_by_id = user_service.get_users_indexed_by_id(
        {entry.user_id for entry in queue}
        | {
            teams_by_id[e.team_id].captain_user_id
            for e in queue
            if e.team_id in teams_by_id
        }
    )

    def user_name(user_id):
        user = users_by_id.get(user_id)
        name = user.screen_name if user is not None else None
        return name or str(user_id)

    rows = []
    for entry in queue:
        team = teams_by_id.get(entry.team_id)
        players = captain = None
        if team is not None:
            players = _active_size(
                tournament, sum(p.team_id == team.id for p in participants)
            )
            captain = user_name(team.captain_user_id)
        rows.append(
            _OrgaWaitlistRow(
                entry=entry,
                name=team.name if team else user_name(entry.user_id),
                joined=(
                    f'{format_date(entry.created_at)}, '
                    f'{format_time(entry.created_at, "short")}'
                ),
                skipped=waitlist_skip_text(entry),
                players=players,
                captain=captain,
            )
        )

    is_team = tournament.contestant_type == ContestantType.TEAM
    if is_team:
        waiting = {entry.team_id for entry in queue}
        free = tournament_domain_service.free_team_slots(
            tournament, len(teams_by_id.keys() - waiting)
        )
    else:
        free = tournament_domain_service.free_slots(
            tournament, len(participants)
        )
    may_promote = free != 0 and tournament.tournament_status in (
        tournament_domain_service.WAITLIST_PROMOTION_STATES
    )

    return _OrgaWaitlistPanel(
        rows=rows,
        is_team=is_team,
        may_promote=may_promote,
        reserved_places=(
            free
            if may_promote
            and free
            and not tournament.details.waitlist_auto_promote
            else 0
        ),
    )


def _waitlist_position(queue, user_id) -> int | None:
    """Return the 1-based place of the user's open entry in the queue."""
    for place, entry in enumerate(queue, start=1):
        if entry.user_id == user_id:
            return place
    return None


def _team_waitlist_position(queue, team_id) -> int | None:
    """Return the 1-based place of the team among the waiting teams."""
    team_ids = [entry.team_id for entry in queue if entry.team_id is not None]
    return team_ids.index(team_id) + 1 if team_id in team_ids else None


@dataclass(frozen=True)
class _WaitingTeam:
    team: TournamentTeam
    position: int


def _split_teams(tournament_id, queue):
    """Return all teams, those taking part, and the waiting ones in queue
    order.
    """
    all_teams = tournament_team_service.get_teams_for_tournament(
        tournament_id, include_waiting=True
    )
    teams_by_id = {team.id: team for team in all_teams}
    waiting_ids = [e.team_id for e in queue if e.team_id is not None]
    waiting = [
        _WaitingTeam(team=teams_by_id[team_id], position=position)
        for position, team_id in enumerate(waiting_ids, start=1)
        if team_id in teams_by_id
    ]
    teams = [team for team in all_teams if team.id not in waiting_ids]
    return all_teams, teams, waiting


def _active_size(tournament, member_count: int) -> int:
    """Cap a member count at the active places; substitutes do not count."""
    size = tournament.max_players_in_team
    return min(member_count, size) if size else member_count


def _shown_member_counts(tournament) -> dict:
    counts = tournament_team_service.get_team_member_counts(tournament.id)
    return {
        team_id: _active_size(tournament, count)
        for team_id, count in counts.items()
    }


def _team_creation_offer(tournament) -> tuple[bool, bool, bool]:
    """Tell if the user can create a team, if that team would wait, and
    if only a lack of coins prevents it.
    """
    if not (g.user.authenticated and _registration_open(tournament)):
        return False, False, False

    check = tournament_team_service.check_team_creation(tournament, g.user.id)
    if check.is_err():
        coin_error = tournament_coin_service.COIN_INSUFFICIENT_ERROR
        return False, False, check.unwrap_err() == coin_error

    return True, check.unwrap(), False


def _lacks_ticket(tournament) -> bool:
    """Tell if the logged-in user has no ticket to sign up with."""
    return (
        g.user.authenticated
        and not ticket_service.uses_any_ticket_for_party(
            g.user.id, tournament.party_id
        )
    )


_CHECKIN_PANEL_STATUSES = (
    TournamentStatus.REGISTRATION_OPEN,
    TournamentStatus.REGISTRATION_CLOSED,
)
_SUBSTITUTION_RUNNING = (TournamentStatus.ONGOING, TournamentStatus.PAUSED)
_SUBSTITUTION_OPEN = (SubstitutionStatus.REQUESTED, SubstitutionStatus.ACCEPTED)


@dataclass(frozen=True)
class _SubstitutionRow:
    substitution: Substitution
    team_name: str
    outgoing: str
    candidate: str
    requested: str
    status_text: str
    status_tone: str
    note: str | None
    reason: str | None
    can_cancel: bool
    short_coins: bool = False
    return_blocked: bool = False


@dataclass(frozen=True)
class _SubstitutionOffer:
    substitution: Substitution
    team_name: str
    outgoing: str
    # (coin cost, free coins) if the user cannot bind the coins now
    coins_short: tuple[int, int] | None = None


@dataclass(frozen=True)
class _OrgaSubstitutionPanel:
    summary: str
    rows: list[_SubstitutionRow]
    insert_groups: list[tuple[str, list[tuple[TournamentParticipantID, str]]]]
    running: bool


def _substitution_stamp(status: SubstitutionStatus) -> tuple[str, str]:
    """Return the stamp word and tone of a substitution status."""
    match status:
        case SubstitutionStatus.REQUESTED:
            return gettext('Awaiting candidate'), 'info'
        case SubstitutionStatus.ACCEPTED:
            return gettext('Awaiting review'), 'info'
        case SubstitutionStatus.ACTIVE:
            return gettext('Active'), 'success'
        case SubstitutionStatus.RETURNED:
            return gettext('Returned'), 'success'
        case SubstitutionStatus.DECLINED:
            return gettext('Declined'), 'danger'
        case SubstitutionStatus.REJECTED:
            return gettext('Rejected'), 'danger'
        case SubstitutionStatus.CANCELLED:
            return gettext('Cancelled'), 'muted'


def _screen_names(user_ids, known_users=None) -> dict:
    """Return the screen name of every user, keyed by user ID."""
    users_by_id = dict(known_users or {})
    missing = set(user_ids) - users_by_id.keys()
    if missing:
        users_by_id.update(user_service.get_users_indexed_by_id(missing))

    names = {}
    for user_id in user_ids:
        user = users_by_id.get(user_id)
        names[user_id] = (
            user.screen_name if user is not None else None
        ) or str(user_id)
    return names


def _substitution_rows(
    substitutions,
    team_names,
    names,
    *,
    viewer_id=None,
    all_notes=False,
    disqualified_ids=None,
    member_ids=None,
) -> list[_SubstitutionRow]:
    """Return the substitutions with names and the status stamp.

    The note of an admin offer is the orga's reason; only the orga sees it.
    """
    if disqualified_ids is None:
        active = [
            s for s in substitutions if s.status == SubstitutionStatus.ACTIVE
        ]
        disqualified_ids = (
            tournament_ruling_repository.get_disqualified_user_ids(
                active[0].tournament_id
            )
            if active
            else set()
        )

    rows = []
    for substitution in substitutions:
        status_text, status_tone = _substitution_stamp(substitution.status)
        # The status stays `ACTIVE` when the substitute leaves the team.
        if substitution.status == SubstitutionStatus.ACTIVE:
            if substitution.candidate_user_id in disqualified_ids:
                status_text = gettext('Substitute disqualified')
                status_tone = 'danger'
            elif (
                member_ids is not None
                and str(substitution.substitute_participant_id)
                not in member_ids
            ):
                status_text = gettext('Substitute no longer in the team')
                status_tone = 'danger'
        rows.append(
            _SubstitutionRow(
                substitution=substitution,
                team_name=team_names.get(substitution.team_id) or '',
                outgoing=names[substitution.outgoing_user_id],
                candidate=names[substitution.candidate_user_id],
                requested=(
                    f'{format_date(substitution.requested_at)}, '
                    f'{format_time(substitution.requested_at, "short")}'
                ),
                status_text=status_text,
                status_tone=status_tone,
                note=(
                    substitution.note
                    if all_notes
                    or substitution.source == SubstitutionSource.REQUEST
                    else None
                ),
                reason=(
                    substitution_reason(
                        substitution.return_reason or substitution.review_reason
                    )
                    or substitution.decline_reason
                ),
                can_cancel=(
                    viewer_id is not None
                    and substitution.requested_by == viewer_id
                    and substitution.status in _SUBSTITUTION_OPEN
                ),
                return_blocked=(
                    substitution.status == SubstitutionStatus.ACTIVE
                    and substitution.outgoing_user_id in disqualified_ids
                ),
            )
        )
    return rows


def _blocked_substitution_participant_ids(substitutions) -> set:
    """Return the participants a new substitution cannot replace.

    Those are the outgoing members of an open or active substitution and
    the active substitutes (return the original first).
    """
    blocked = set()
    for substitution in substitutions:
        if substitution.status in _SUBSTITUTION_OPEN:
            blocked.add(substitution.outgoing_participant_id)
        elif substitution.status == SubstitutionStatus.ACTIVE:
            blocked.add(substitution.outgoing_participant_id)
            blocked.add(substitution.substitute_participant_id)
    return blocked


def _get_substitution_offers(
    party_id, tournaments, *, balance=None
) -> list[_SubstitutionOffer]:
    """Return the open offers the current user can accept in those
    tournaments, with team and player names.
    """
    if not g.user.authenticated:
        return []

    running = {
        t.id: t
        for t in tournaments
        if t.tournament_status in _SUBSTITUTION_RUNNING
    }
    found = tournament_substitute_repository.get_open_offers_for_candidate_in_tournaments(
        running.keys(), g.user.id
    )
    if not found or not ticket_service.uses_any_ticket_for_party(
        g.user.id, party_id
    ):
        return []

    # Only a user with a participant row can be held back by it.
    offers = [
        offer
        for offer, registered in found
        if not registered
        or tournament_substitute_service.is_eligible_candidate(
            running[offer.tournament_id],
            g.user.id,
            outgoing_team_id=offer.team_id,
        ).is_ok()
    ]
    teams = {
        team.id: team.name
        for team in tournament_repository.get_teams_by_ids(
            {offer.team_id for offer in offers}
        )
        if team.removed_at is None
    }
    offers = [offer for offer in offers if offer.team_id in teams]
    if not offers:
        return []

    if balance is None and tournament_coin_service.is_enabled(party_id):
        balance = tournament_coin_service.get_balance(party_id, g.user.id)

    names = _screen_names({offer.outgoing_user_id for offer in offers})
    result = []
    for offer in offers:
        tournament = running[offer.tournament_id]
        result.append(
            _SubstitutionOffer(
                substitution=offer,
                team_name=teams[offer.team_id],
                outgoing=names[offer.outgoing_user_id],
                coins_short=(
                    (tournament.coin_cost, balance.free)
                    if balance is not None
                    and tournament_coin_service.lacks_free_coins(
                        tournament, balance
                    )
                    else None
                ),
            )
        )
    return result


def _is_own_pending_request(row: _SubstitutionRow) -> bool:
    """Tell if the viewer may cancel the request before the answer."""
    return (
        row.can_cancel
        and row.substitution.status == SubstitutionStatus.REQUESTED
    )


def _get_team_substitutions(
    tournament, team, team_members, users_by_id, *, is_team_member, is_captain
):
    """Return the history the viewer may see and the members they may replace.

    The team and the orga see the whole history; anyone else only the rows
    they are part of. A captain may replace any member, a member only
    themselves.
    """
    if not g.user.authenticated:
        return [], []

    substitutions = tournament_substitute_repository.get_substitutions_for_team(
        team.id
    )
    whole_history = is_team_member or may_administrate_tournament(
        g.user, tournament.id
    )
    visible = [
        substitution
        for substitution in substitutions
        if whole_history
        or g.user.id
        in (
            substitution.outgoing_user_id,
            substitution.candidate_user_id,
            substitution.requested_by,
        )
    ]
    names = _screen_names(
        {
            user_id
            for substitution in visible
            for user_id in (
                substitution.outgoing_user_id,
                substitution.candidate_user_id,
            )
        }
        | {member.user_id for member in team_members},
        users_by_id,
    )
    rows = _substitution_rows(
        visible,
        {team.id: team.name},
        names,
        viewer_id=g.user.id,
        member_ids={str(member.id) for member in team_members},
    )

    options = []
    if is_team_member and tournament.tournament_status in _SUBSTITUTION_RUNNING:
        blocked = _blocked_substitution_participant_ids(substitutions)
        options = [
            (member.id, names[member.user_id])
            for member in team_members
            if member.id not in blocked
            and (is_captain or member.user_id == g.user.id)
        ]
    return rows, options


def _get_orga_substitution_panel(
    tournament, teams, participants, users_by_id
) -> _OrgaSubstitutionPanel | None:
    """Return the open and active substitutions and the insert choices."""
    running = tournament.tournament_status in _SUBSTITUTION_RUNNING

    open_rows = (
        tournament_substitute_repository.get_open_requests_for_tournament(
            tournament.id
        )
    )
    active_rows: list[Substitution] = []
    if running:
        team_order = {team.id: index for index, team in enumerate(teams)}
        repository = tournament_substitute_repository
        active = repository.get_active_substitutions_for_tournament(
            tournament.id
        )
        active_rows = sorted(
            (s for s in active if s.team_id in team_order),
            key=lambda s: team_order[s.team_id],
        )
    substitutions = [*open_rows, *active_rows]

    names = _screen_names(
        {
            user_id
            for substitution in substitutions
            for user_id in (
                substitution.outgoing_user_id,
                substitution.candidate_user_id,
            )
        }
        | {participant.user_id for participant in participants},
        users_by_id,
    )

    insert_groups = []
    if running:
        blocked = _blocked_substitution_participant_ids(substitutions)
        for team in teams:
            members = [
                (
                    participant.id,
                    gettext(
                        '%(name)s (substitute)', name=names[participant.user_id]
                    )
                    if participant.substitute_player
                    else names[participant.user_id],
                )
                for participant in participants
                if participant.team_id == team.id
                and participant.id not in blocked
            ]
            if members:
                insert_groups.append((team.name, members))

    if not substitutions and not insert_groups:
        return None

    awaiting_candidate = sum(
        1 for s in open_rows if s.status == SubstitutionStatus.REQUESTED
    )
    short = tournament_coin_service.get_short_balances(
        tournament, [s.candidate_user_id for s in open_rows]
    )

    disqualified_ids = (
        tournament_ruling_repository.get_disqualified_user_ids(tournament.id)
        if active_rows
        else set()
    )

    return _OrgaSubstitutionPanel(
        summary=gettext(
            '%(candidate)s awaiting the candidate, %(review)s awaiting review',
            candidate=awaiting_candidate,
            review=len(open_rows) - awaiting_candidate,
        ),
        rows=[
            replace(
                row,
                short_coins=row.substitution.status in _SUBSTITUTION_OPEN
                and row.substitution.candidate_user_id in short,
            )
            for row in _substitution_rows(
                substitutions,
                {team.id: team.name for team in teams},
                names,
                all_notes=True,
                disqualified_ids=disqualified_ids,
                member_ids={str(p.id) for p in participants},
            )
        ],
        insert_groups=insert_groups,
        running=running,
    )


@dataclass(frozen=True)
class _OrgaCoinRow:
    name: str
    total: int
    bound: int
    free: int
    overbooked: bool


def _get_orga_coin_conflicts(
    tournament, participants, users_by_id
) -> list[_OrgaCoinRow] | None:
    """Return the participants over their coin budget or marked as overbooked.

    `None` while the party runs no coins or nobody is affected.
    """
    if not tournament_coin_service.is_enabled(tournament.party_id):
        return None

    in_conflict = set(tournament_coin_service.has_conflicts(tournament))
    marked = {
        p.user_id for p in participants if p.coin_overbooked_at is not None
    }
    affected = in_conflict | marked
    if not affected:
        return None

    balances = tournament_coin_service.get_balances(
        tournament.party_id, sorted(affected, key=str)
    )
    names = _screen_names(affected, users_by_id)
    rows = [
        _OrgaCoinRow(
            name=names[user_id],
            total=balances[user_id].total,
            bound=balances[user_id].bound,
            free=balances[user_id].free,
            overbooked=user_id in marked,
        )
        for user_id in affected
    ]
    rows.sort(key=lambda row: (row.name.casefold(), row.name))
    return rows


def _start_layout_changed(tournament, gate) -> bool:
    """Tell whether a `confirm` start gate asks about a changed layout.

    A coin conflict makes the gate `confirm` too, with the layout intact.
    """
    return (
        gate is not None
        and gate.state == 'confirm'
        and tournament_seeding_service.peek_initial_generation_status(
            tournament.id
        )
        is tournament_seeding_service.GenerationStatus.DIFFERS
    )


def _orga_coin_error(error_message: str) -> str:
    """Return the msgid an orga sees for a refused gated action.

    Only an admin confirms an overbooking, so the orga is sent there.
    """
    if (
        error_message
        == tournament_coin_service.COIN_OVERBOOK_ACK_REQUIRED_ERROR
    ):
        return tournament_coin_service.COIN_OVERBOOK_ADMIN_REQUIRED_ERROR
    return error_message


def _registration_open(tournament) -> bool:
    """Tell if players may sign up, late sign-up included."""
    return tournament_participant_service.is_registration_open(tournament)


def _run_due_actions(tournament) -> Tournament:
    """Run overdue planned actions and return the current tournament."""
    tournament_participant_service.run_due_actions(tournament.id)
    return _get_tournament_or_404(tournament.id)


def _checkin_box(tournament, participants, teams, own) -> dict | None:
    """Return what the check-in box shows to the participant `own`."""
    if own is None or not tournament_schedule_domain_service.has_checkin(
        tournament
    ):
        return None

    refusal = tournament_schedule_domain_service.checkin_refusal(
        tournament, datetime.now(UTC)
    )
    details = tournament.details
    captain_mode = details.checkin_mode == CheckinMode.CAPTAIN
    team = next((t for t in teams if t.id == own.team_id), None)
    members = (
        [p for p in participants if p.team_id == team.id] if team else [own]
    )
    team_wide = captain_mode and team is not None
    is_captain = team is not None and team.captain_user_id == own.user_id
    may_set = refusal is None and (not team_wide or is_captain)
    selected = members if team_wide else [own]
    checked = [p.checked_in_at is not None for p in selected]
    state = {
        None: 'open',
        tournament_schedule_domain_service.CHECKIN_NOT_STARTED_ERROR: 'before',
        tournament_schedule_domain_service.CHECKIN_ENDED_ERROR: 'over',
    }.get(refusal, 'blocked')

    required = None
    if team and not captain_mode:
        required = max(tournament.min_players_in_team or len(members), 1)

    return {
        'state': state,
        'refusal': refusal,
        'opens_at': details.checkin_opens_at,
        'closes_at': details.checkin_closes_at,
        'team_wide': team_wide,
        'captain_does_it': team_wide and not is_captain,
        # One checked member is enough for a team in captain mode.
        'checked_in': any(checked),
        'team_checked': sum(p.checked_in_at is not None for p in members),
        'team_size': len(members) if team else None,
        'team_required': required,
        'can_check_in': may_set and not all(checked),
        'can_undo': may_set and any(checked),
        'removes_no_shows': details.no_show_rule == NoShowRule.REMOVE
        and details.checkin_closes_at is not None
        and state in ('before', 'open'),
        'warns_team_change': state == 'open'
        and tournament.contestant_type == ContestantType.TEAM,
    }


def _checkin_error(tournament, error_message) -> str:
    """Translate a refusal; name the absent members to the captain only."""
    if error_message != tournament_checkin_service.TEAM_NOT_ON_SITE_ERROR:
        return gettext(error_message)

    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    own = next((p for p in participants if p.user_id == g.user.id), None)
    team = (
        tournament_team_service.find_team(own.team_id)
        if own is not None and own.team_id is not None
        else None
    )
    if team is None or team.captain_user_id != g.user.id:
        return gettext(error_message)

    missing = tournament_checkin_service.get_missing_on_site(
        tournament.party_id,
        [
            p.user_id
            for p in participants
            if p.team_id == team.id and p.checked_in_at is None
        ],
    )
    if not missing:
        return gettext(error_message)

    return gettext(
        'Not all team members have been checked in at the party yet. '
        'Missing: %(names)s',
        names=', '.join(sorted(_screen_names(missing).values())),
    )


@dataclass(frozen=True)
class _OrgaCheckinRow:
    name: str
    participant_ids: list[TournamentParticipantID]
    checked: int
    is_team: bool
    counts: bool
    complete: bool = False


def _get_orga_checkin_panel(
    tournament, teams, participants, users_by_id
) -> list[_OrgaCheckinRow] | None:
    """Return one row per team and per player without one, or `None`."""
    if (
        not tournament_schedule_domain_service.has_checkin(tournament)
        or tournament.tournament_status not in _CHECKIN_PANEL_STATUSES
    ):
        return None

    members_by_team_id = {team.id: [] for team in teams}
    solo = []
    for p in participants:
        members_by_team_id.get(p.team_id, solo).append(p)

    captain_mode = tournament.details.checkin_mode == CheckinMode.CAPTAIN
    min_size = tournament.min_players_in_team or 1

    def make_row(name, members, is_team):
        checked = sum(p.checked_in_at is not None for p in members)
        # A captain checks in for the whole team.
        present = len(members) if captain_mode and checked else checked
        return _OrgaCheckinRow(
            complete=is_team and present >= min_size,
            name=name,
            participant_ids=[p.id for p in members],
            checked=checked,
            is_team=is_team,
            counts=tournament_schedule_domain_service.is_team_checked_in(
                tournament, members
            )
            if is_team
            else members[0].checked_in_at is not None,
        )

    rows = [
        make_row(team.name, members_by_team_id[team.id], True)
        for team in teams
        if members_by_team_id[team.id]
    ]
    for p in solo:
        user = users_by_id.get(p.user_id)
        name = user.screen_name if user is not None else None
        rows.append(make_row(name or str(p.user_id), [p], False))

    # Entries that still need a check-in come first.
    return (
        sorted(
            rows,
            key=lambda row: (
                row.checked == len(row.participant_ids),
                row.name.casefold(),
            ),
        )
        or None
    )


def _translate_public_details(tournament) -> list[dict]:
    return [
        {
            'label': gettext(entry.label),
            'value': (
                gettext(entry.value)
                if entry.kind in ('flag', 'choice')
                else entry.value
            ),
            'kind': entry.kind,
            'enforced': entry.enforced,
        }
        for entry in tournament_details_domain_service.build_public_details(
            tournament
        )
    ]


@blueprint.get('/<tournament_id>')
@templated
def view(tournament_id):
    """Show the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    may_administrate = may_administrate_tournament(g.user, tournament.id)
    live_check = None
    if may_administrate:
        # Their page counts open results of all matches.
        live_check = _tournament_live_check(tournament)
    elif g.user.authenticated and not _is_over(tournament):
        live_check = _own_live_check(tournament.party_id, tournament.id)
    if live_check:
        # The read for the access checks may be older than the state.
        tournament = _get_tournament_or_404(tournament.id)

    # Read before the matches: a regeneration in between then refuses the
    # start instead of passing unseen pairings.
    generated_code = None
    if (
        may_administrate
        and tournament.tournament_status is TournamentStatus.REGISTRATION_CLOSED
    ):
        generated_code = tournament_seeding_service.peek_generated_code(
            tournament.id
        )

    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    participant_count = len(participants)

    current_user_participant = None
    if g.user.authenticated:
        for p in participants:
            if p.user_id == g.user.id:
                current_user_participant = p
                break

    registration_open = _registration_open(tournament)
    is_team_tournament = tournament_participant_service.needs_team_to_sign_up(
        tournament
    )

    waitlist_queue = tournament_waitlist_repository.get_open_entries(
        tournament.id
    )
    waitlist_count = len(waitlist_queue)
    player_queue = [e for e in waitlist_queue if e.team_id is None]
    closed_for_newcomers = tournament_domain_service.is_closed_for_newcomers(
        tournament,
        free=tournament_domain_service.free_slots(
            tournament, participant_count
        ),
        open_entries=len(player_queue),
    )

    can_join = (
        g.user.authenticated
        and current_user_participant is None
        and registration_open
        and not is_team_tournament
        and not closed_for_newcomers
    )

    can_leave = (
        g.user.authenticated
        and current_user_participant is not None
        and player_may_leave(tournament)
    )

    current_user_waitlist_position = (
        _waitlist_position(player_queue, g.user.id)
        if g.user.authenticated
        else None
    )

    can_join_waitlist = (
        g.user.authenticated
        and current_user_participant is None
        and current_user_waitlist_position is None
        and registration_open
        and not is_team_tournament
        and tournament.details.waitlist_enabled
        and closed_for_newcomers
    )

    current_user_waitlist_expired = False
    if (
        g.user.authenticated
        and current_user_participant is None
        and current_user_waitlist_position is None
    ):
        closed_entry = (
            tournament_waitlist_repository.find_latest_closed_entry_by_user(
                tournament.id, g.user.id
            )
        )
        current_user_waitlist_expired = (
            closed_entry is not None
            and closed_entry.close_reason == WaitlistCloseReason.EXPIRED
        )

    coins_enabled = tournament_coin_service.is_enabled(tournament.party_id)
    coin_balance = (
        tournament_coin_service.get_balance(tournament.party_id, g.user.id)
        if coins_enabled and g.user.authenticated
        else None
    )
    coin_join_blocked = (
        can_join
        and coin_balance is not None
        and tournament.coin_cost > 0
        and coin_balance.free < tournament.coin_cost
    )

    # Team data for team tournaments
    all_teams = []
    teams = []
    waiting_teams = []
    team_count = 0
    member_counts = {}
    own_team = None
    can_create_team = team_will_wait = create_team_coin_blocked = False
    if is_team_tournament:
        all_teams, teams, waiting_teams = _split_teams(
            tournament.id, waitlist_queue
        )
        team_count = len(teams)
        member_counts = _shown_member_counts(tournament)
        if current_user_participant is not None:
            own_team = next(
                (
                    t
                    for t in all_teams
                    if t.id == current_user_participant.team_id
                ),
                None,
            )
        can_create_team, team_will_wait, create_team_coin_blocked = (
            _team_creation_offer(tournament)
        )

    ticket_required = (
        current_user_participant is None
        and registration_open
        and (can_join or can_join_waitlist or is_team_tournament)
        and _lacks_ticket(tournament)
    )
    if ticket_required:
        can_join = can_join_waitlist = can_create_team = False
        coin_join_blocked = False

    # Resolve user names
    user_ids = {p.user_id for p in participants}
    users_by_id = user_service.get_users_indexed_by_id(user_ids)

    # Build seat lookup
    seats_by_user_id = build_seat_lookup(user_ids, tournament.party_id)
    seat_links_by_user_id = (
        tournament_participant_service.get_seat_links_for_users(
            user_ids, tournament.party_id
        )
    )

    winner_name = tournament_service.resolve_winner_display_name(tournament)
    podium = tournament_service.resolve_podium_display_names(tournament)
    runner_up_name = podium.get('runner_up')
    bronze_name = podium.get('bronze')

    gate = (
        replace(start_gate(tournament), generated_code=generated_code)
        if may_administrate
        else None
    )

    # A waiting team does not check in: leave out it and its members.
    waiting_team_ids = {e.team_id for e in waitlist_queue if e.team_id}
    checkin_participants = [
        p for p in participants if p.team_id not in waiting_team_ids
    ]

    substitution_offers = (
        _get_substitution_offers(
            tournament.party_id, [tournament], balance=coin_balance
        )
        if is_team_tournament
        else []
    )

    orgas = tournament_orga_service.get_public_orgas_for_tournament(
        tournament.id
    )

    # Orga seats are shown to logged-in users only, as on the overview.
    orga_seats_by_user_id = (
        build_seat_lookup({o.user.id for o in orgas}, tournament.party_id)
        if orgas and g.user.authenticated
        else {}
    )

    return {
        'tournament': tournament,
        'participants': participants,
        'participant_count': participant_count,
        'is_team_tournament': is_team_tournament,
        'teams': teams,
        'team_count': team_count,
        'member_counts': member_counts,
        'waiting_teams': waiting_teams,
        'own_team': own_team,
        'own_team_size': (
            member_counts.get(own_team.id, 0) if own_team is not None else 0
        ),
        'own_team_waitlist_position': (
            _team_waitlist_position(waitlist_queue, own_team.id)
            if own_team is not None
            else None
        ),
        'can_create_team': can_create_team,
        'team_will_wait': team_will_wait,
        'create_team_coin_blocked': create_team_coin_blocked,
        'ticket_required': ticket_required,
        'waitlist_auto_promote': tournament.details.waitlist_auto_promote,
        'current_user_participant': current_user_participant,
        'can_join': can_join,
        'can_leave': can_leave,
        'registration_open': registration_open,
        'checkin_box': (
            _checkin_box(
                tournament, participants, all_teams, current_user_participant
            )
            if current_user_participant is None
            or current_user_participant.team_id not in waiting_team_ids
            else None
        ),
        'checkin_enabled': tournament_schedule_domain_service.has_checkin(
            tournament
        ),
        'checked_in_count': sum(
            p.checked_in_at is not None for p in checkin_participants
        ),
        'checkin_total': len(checkin_participants),
        'waitlist_count': waitlist_count,
        'current_user_waitlist_position': current_user_waitlist_position,
        'can_join_waitlist': can_join_waitlist,
        'current_user_waitlist_expired': current_user_waitlist_expired,
        'coins_enabled': coins_enabled,
        'coin_balance': coin_balance,
        'coin_join_blocked': coin_join_blocked,
        'coin_short': coin_balance is not None
        and tournament_coin_service.lacks_free_coins(tournament, coin_balance),
        'users_by_id': users_by_id,
        'seats_by_user_id': seats_by_user_id,
        'seat_links_by_user_id': seat_links_by_user_id,
        'winner_name': winner_name,
        'runner_up_name': runner_up_name,
        'bronze_name': bronze_name,
        'may_administrate': may_administrate,
        'checkin_panel': (
            _get_orga_checkin_panel(
                tournament, teams, checkin_participants, users_by_id
            )
            if may_administrate
            else None
        ),
        'checkin_open': request.args.get('checkin') == 'open',
        'waitlist_panel': (
            _get_orga_waitlist_panel(
                tournament, waitlist_queue, all_teams, participants
            )
            if may_administrate
            else None
        ),
        'substitution_offers': substitution_offers,
        'substitution_panel': (
            _get_orga_substitution_panel(
                tournament, all_teams, participants, users_by_id
            )
            if may_administrate and is_team_tournament
            else None
        ),
        'start_gate': gate,
        'unfinished_play': (
            tournament_service.find_unfinished_play(tournament)
            if may_administrate
            and tournament.tournament_status is TournamentStatus.ONGOING
            else None
        ),
        'start_layout_changed': _start_layout_changed(tournament, gate),
        'coin_conflicts': (
            _get_orga_coin_conflicts(tournament, participants, users_by_id)
            if may_administrate and coins_enabled
            else None
        ),
        'grand_final': (
            ffa_grand_final_offer(tournament) if may_administrate else None
        ),
        'winner_tie': (
            plain_round_robin_winner_tie(tournament)
            if may_administrate
            and tournament.tournament_status
            in (TournamentStatus.ONGOING, TournamentStatus.PAUSED)
            else None
        ),
        'orgas': orgas,
        'orga_seats_by_user_id': orga_seats_by_user_id,
        'public_details': _translate_public_details(tournament),
        'final_match_id': _final_match_id(tournament),
        'ffa_phase': ffa_phase(tournament),
        'elimination_mode_label': (
            request_mode_label(tournament.elimination_mode)
            if tournament.elimination_mode
            else None
        ),
        'dashboard_back_link': _dashboard_back_link(tournament),
        'own_invitations': _own_invitations(tournament),
        'active_tab': 'overview',
        'live_check': live_check,
    }


def _is_bracket_match(tournament, match) -> bool:
    """Return `True` if the match belongs to a SE/DE bracket."""
    return tournament_domain_service.elimination_mode_for_phase(
        tournament, match.phase
    ) in (
        EliminationMode.SINGLE_ELIMINATION,
        EliminationMode.DOUBLE_ELIMINATION,
    ) and (
        tournament_domain_service.game_format_for_phase(tournament, match.phase)
        != GameFormat.FREE_FOR_ALL
    )


def _final_match_id(tournament):
    """Return the ID of the match that decided a completed bracket."""
    if tournament.tournament_status != TournamentStatus.COMPLETED:
        return None

    finals = [
        match
        for match in tournament_match_service.get_matches_for_tournament_ordered(
            tournament.id
        )
        if _is_bracket_match(tournament, match)
        and match.confirmed_by is not None
        and tournament_match_service.is_final_match(match, tournament)
    ]
    if not finals:
        return None

    return max(
        finals,
        key=lambda m: (m.bracket == Bracket.GRAND_FINAL, m.round or 0),
    ).id


def _dashboard_back_link(tournament, match=None):
    """Return the link back to the dashboard list, or `None`.

    It needs a `return` value and the viewer's dashboard authority. The
    value is only parsed, never followed: the URL is rebuilt from the
    validated query, so no input reaches the page.
    """
    query = dashboard_view_helpers.parse_dashboard_return(
        request.args.get('return'),
        surface='site',
        # The URL has no page size, so the settings stay unread: a broken
        # dashboard configuration must not break a public page.
        per_page=DEFAULT_PAGE_SIZE,
    )
    if query is None or not may_view_orga_dashboard():
        return None

    return {
        'url': dashboard_view_helpers.build_dashboard_list_url(
            'site',
            tournament.party_id,
            query,
            anchor_match_id=None if match is None else match.id,
        ),
        'label': dashboard_view_helpers.dashboard_labels()['link_back'],
        'context': dashboard_view_helpers.describe_dashboard_return(query),
    }


def _return_args() -> dict[str, str]:
    """Return the `return` parameter to keep, rebuilt from the parsed value."""
    query = dashboard_view_helpers.parse_dashboard_return(
        request.args.get('return'),
        surface='site',
        per_page=DEFAULT_PAGE_SIZE,
    )
    if query is None:
        return {}

    value = dashboard_view_helpers.build_dashboard_return(query, surface='site')
    return {'return': value}


def _redirect_to_match(match_id):
    return redirect_to('.view_match', match_id=match_id, **_return_args())


_ORGA_DRAFT_KEY = 'lan_tournament_orga_draft'


def _keep_orga_input(match_id) -> None:
    """Keep what the orga typed, so a refusal does not lose it."""
    session[_ORGA_DRAFT_KEY] = {
        'match_id': str(match_id),
        'fields': {
            name: value[:1000]
            for name, value in request.form.items()
            if name == 'comment' or name.startswith(('score_', 'placement_'))
        },
    }


def _take_orga_input(match_id) -> dict[str, str]:
    draft = session.pop(_ORGA_DRAFT_KEY, None)
    if not draft or draft['match_id'] != str(match_id):
        return {}

    return draft['fields']


@blueprint.post('/<tournament_id>/join')
@login_required
def join(tournament_id):
    """Join the tournament."""
    tournament = _run_due_actions(_get_tournament_or_404(tournament_id))

    if not _registration_open(tournament):
        flash_error(gettext('Registration is not open.'))
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_participant_service.join_tournament(
        tournament.id, g.user.id
    ):
        case Ok((_participant, _event)):
            flash_success(
                gettext(
                    'You have joined the tournament "%(name)s".',
                    name=tournament.name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not join: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/leave')
@login_required
def leave(tournament_id):
    """Leave the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    # Find the current user's participation.
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    current_user_participant = None
    for p in participants:
        if p.user_id == g.user.id:
            current_user_participant = p
            break

    if current_user_participant is None:
        flash_error(gettext('You are not participating in this tournament.'))
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_participant_service.leave_tournament(
        tournament.id, current_user_participant.id
    ):
        case Ok(_event):
            flash_success(
                gettext(
                    'You have left the tournament "%(name)s".',
                    name=tournament.name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not leave: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/check-in')
@login_required
def check_in(tournament_id):
    """Check in for the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    match tournament_checkin_service.check_in(tournament.id, g.user.id):
        case Ok(_count):
            flash_success(gettext('Check-in saved.'))
        case Err(error_message):
            flash_error(_checkin_error(tournament, error_message))

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/check-in/undo')
@login_required
def check_in_undo(tournament_id):
    """Undo the check-in for the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    match tournament_checkin_service.undo_check_in(tournament.id, g.user.id):
        case Ok(_count):
            flash_success(gettext('The check-in has been undone.'))
        case Err(error_message):
            flash_error(_checkin_error(tournament, error_message))

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/orga/check-in')
@login_required
@scoped_orga_required
def orga_check_in(tournament_id):
    """Set or clear the check-in of participants as an orga."""
    tournament = _get_tournament_or_404(tournament_id)
    checked_in = request.form.get('checked_in')
    if checked_in not in ('0', '1'):
        abort(400)

    try:
        participant_ids = [
            TournamentParticipantID(uuid.UUID(value))
            for value in request.form.getlist('participant_id')
        ]
    except ValueError:
        participant_ids = []

    if participant_ids:
        result = tournament_checkin_service.set_by_orga(
            tournament.id, participant_ids, checked_in == '1', g.user.id
        )
    else:
        result = Err(tournament_checkin_service.FOREIGN_PARTICIPANT_ERROR)

    match result:
        case Ok(_count):
            flash_success(
                gettext('Check-in saved.')
                if checked_in == '1'
                else gettext('The check-in has been undone.')
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not save the check-in: %(error)s',
                    error=gettext(error_message),
                )
            )
            # Without the anchor: the message is at the top of the page.
            return redirect_to(
                '.view', tournament_id=tournament.id, checkin='open'
            )

    return redirect_to(
        '.view',
        tournament_id=tournament.id,
        checkin='open',
        _anchor='orga-checkin',
    )


@blueprint.post('/<tournament_id>/waitlist/join')
@login_required
def waitlist_join(tournament_id):
    """Join the waitlist of a full tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    match tournament_waitlist_service.join_waitlist(tournament.id, g.user.id):
        case Ok((_entry, _event)):
            flash_success(
                gettext(
                    'You are on the waitlist of the tournament "%(name)s".',
                    name=tournament.name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not join the waitlist: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/waitlist/leave')
@login_required
def waitlist_leave(tournament_id):
    """Leave the waitlist of a tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    match tournament_waitlist_service.leave_waitlist(tournament.id, g.user.id):
        case Ok(_):
            flash_success(
                gettext(
                    'You have left the waitlist of the tournament "%(name)s".',
                    name=tournament.name,
                )
            )
        case Err(error_message):
            # A promotion can overtake the click: never tell a user who
            # now holds a place that the entry is gone.
            if (
                tournament_repository.find_participant_by_user(
                    tournament.id, g.user.id
                )
                is not None
            ):
                flash_notice(gettext('You are registered for this tournament.'))
            else:
                flash_error(
                    gettext(
                        'Could not leave the waitlist: %(error)s',
                        error=gettext(error_message),
                    )
                )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.get('/<tournament_id>/teams')
@templated
def teams(tournament_id):
    """List all teams for the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    _require_team_tournament(tournament)

    queue = tournament_waitlist_repository.get_open_entries(tournament.id)
    _, teams, waiting_teams = _split_teams(tournament.id, queue)
    member_counts = _shown_member_counts(tournament)

    own_team_id = None
    if g.user.authenticated:
        own_team_id = next(
            (
                p.team_id
                for p in tournament_participant_service.get_participants_for_tournament(
                    tournament.id
                )
                if p.user_id == g.user.id
            ),
            None,
        )

    can_create_team, team_will_wait, create_team_coin_blocked = (
        _team_creation_offer(tournament)
    )
    ticket_required = (
        own_team_id is None
        and _registration_open(tournament)
        and _lacks_ticket(tournament)
    )

    return {
        'tournament': tournament,
        'ticket_required': ticket_required,
        'teams': teams,
        'waiting_teams': waiting_teams,
        'member_counts': member_counts,
        'own_team_id': own_team_id,
        'can_create_team': can_create_team,
        'team_will_wait': team_will_wait,
        'create_team_coin_blocked': create_team_coin_blocked,
        'next_waitlist_position': len(waiting_teams) + 1,
        'waitlist_auto_promote': tournament.details.waitlist_auto_promote,
        'own_invitations': _own_invitations(tournament),
        'substitution_offers': _get_substitution_offers(
            tournament.party_id, [tournament]
        ),
        'active_tab': 'teams',
    }


@blueprint.get('/<tournament_id>/teams/create')
@login_required
@templated
def create_team_form(tournament_id, erroneous_form=None):
    """Show form to create a team."""
    tournament = _get_tournament_or_404(tournament_id)

    _require_team_tournament(tournament)

    if not _registration_open(tournament):
        flash_error(gettext('Registration is not open.'))
        return redirect_to('.view', tournament_id=tournament.id)

    check = tournament_team_service.check_team_creation(tournament, g.user.id)
    if check.is_err():
        flash_error(gettext(check.unwrap_err()))
        return redirect_to('.view', tournament_id=tournament.id)

    form = erroneous_form if erroneous_form else SiteTeamCreateForm()
    queue = tournament_waitlist_repository.get_open_entries(tournament.id)

    places_taken = None
    if tournament.max_teams:
        _, teams, _ = _split_teams(tournament.id, queue)
        if len(teams) >= tournament.max_teams:
            places_taken = tournament.max_teams

    return {
        'tournament': tournament,
        'form': form,
        'places_taken': places_taken,
        'team_will_wait': check.unwrap(),
        'coins_enabled': tournament_coin_service.is_enabled(
            tournament.party_id
        ),
        'next_waitlist_position': sum(e.team_id is not None for e in queue) + 1,
        'waitlist_auto_promote': tournament.details.waitlist_auto_promote,
    }


@blueprint.post('/<tournament_id>/teams/create')
@login_required
def create_team(tournament_id):
    """Create a team."""
    tournament = _run_due_actions(_get_tournament_or_404(tournament_id))

    _require_team_tournament(tournament)

    if not _registration_open(tournament):
        flash_error(gettext('Registration is not open.'))
        return redirect_to('.view', tournament_id=tournament.id)

    form = SiteTeamCreateForm(request.form)
    if not form.validate():
        return create_team_form(tournament_id, form)

    name = form.name.data.strip()
    tag = form.tag.data.strip() if form.tag.data else None
    description = form.description.data.strip() if form.description.data else None
    join_code = form.join_code.data.strip() if form.join_code.data else None

    match tournament_team_service.create_team(
        tournament.id,
        name,
        g.user.id,
        tag=tag,
        description=description,
        join_code=join_code,
        by_player=True,
    ):
        case Ok((team, _event)):
            flash_success(
                gettext(
                    'Team "%(name)s" has been created.',
                    name=team.name,
                )
            )
            return redirect_to('.view_team', team_id=team.id)
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not create team: %(error)s',
                    error=gettext(error_message),
                )
            )
            # The form would refuse an ineligible user with a second flash.
            eligible = tournament_team_service.check_team_creation(
                tournament, g.user.id
            ).is_ok()
            if not eligible:
                return redirect_to('.view', tournament_id=tournament.id)
            return create_team_form(tournament.id, form)


@blueprint.get('/teams/<team_id>')
@templated
def view_team(team_id):
    """Show team details."""
    team = _get_team_or_404(team_id)
    tournament = _get_tournament_or_404(team.tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    _require_team_tournament(tournament)

    # Get all participants for this team.
    all_participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    team_members = [p for p in all_participants if p.team_id == team.id]

    current_user_participant = None
    if g.user.authenticated:
        for p in all_participants:
            if p.user_id == g.user.id:
                current_user_participant = p
                break

    is_team_member = (
        current_user_participant is not None
        and current_user_participant.team_id == team.id
    )

    roster = tournament.max_team_roster
    team_is_full = roster is not None and len(team_members) >= roster
    size = tournament.max_players_in_team
    join_as_substitute = bool(size) and len(team_members) >= size

    can_join_team = (
        g.user.authenticated
        and (
            current_user_participant is None
            or current_user_participant.team_id is None
        )
        and _registration_open(tournament)
        and not team_is_full
    )
    ticket_required = (
        can_join_team
        and current_user_participant is None
        and _lacks_ticket(tournament)
    )
    if ticket_required:
        can_join_team = False

    queue = tournament_waitlist_repository.get_open_entries(tournament.id)

    # A new player needs a free place; a registered one has a place already.
    no_free_place = (
        can_join_team
        and current_user_participant is None
        and tournament_participant_service.check_player_place(
            tournament
        ).is_err()
    )
    if no_free_place:
        can_join_team = False
    can_leave_team = (
        g.user.authenticated
        and is_team_member
        and player_may_leave(tournament)
    )

    # Resolve user names for team members
    user_ids = {m.user_id for m in team_members}
    user_ids.add(team.captain_user_id)
    users_by_id = user_service.get_users_indexed_by_id(user_ids)

    # Build seat lookup
    seats_by_user_id = build_seat_lookup(user_ids, tournament.party_id)

    # Captain management context for the template.
    is_captain = (
        g.user.authenticated
        and g.user.id == team.captain_user_id
    )
    can_manage_team = (
        is_captain
        and _is_captain_management_allowed(tournament)
    )
    can_transfer_captain = is_captain and _is_captain_transfer_allowed(
        tournament
    )

    is_own_team_bracket = is_team_member and any(
        _is_bracket_match(tournament, match)
        for match in tournament_match_service.get_matches_for_tournament_ordered(
            tournament.id
        )
    )

    substitution_rows, substitution_outgoing_options = (
        _get_team_substitutions(
            tournament,
            team,
            team_members,
            users_by_id,
            is_team_member=is_team_member,
            is_captain=is_captain,
        )
    )

    search_enabled = _team_search_enabled(tournament)
    sent_invitations = (
        tournament_team_search_repository.get_open_invitations_for_team(team.id)
        if search_enabled
        and is_captain
        and is_team_member
        and _registration_open(tournament)
        else []
    )

    return {
        'tournament': tournament,
        'team': team,
        'team_search_enabled': search_enabled,
        'coins_enabled': tournament_coin_service.is_enabled(
            tournament.party_id
        ),
        'sent_invitations': _sent_invitation_rows(sent_invitations),
        'team_members': team_members,
        'active_members': [m for m in team_members if not m.substitute_player],
        'substitute_members': [m for m in team_members if m.substitute_player],
        'shown_member_count': _active_size(tournament, len(team_members)),
        'join_as_substitute': join_as_substitute,
        'team_waitlist_position': _team_waitlist_position(queue, team.id),
        'waitlist_auto_promote': tournament.details.waitlist_auto_promote,
        'substitution_rows': [
            row
            for row in substitution_rows
            if not _is_own_pending_request(row)
        ],
        'pending_substitutions': [
            row for row in substitution_rows if _is_own_pending_request(row)
        ],
        'substitution_outgoing_options': substitution_outgoing_options,
        'current_user_participant': current_user_participant,
        'is_team_member': is_team_member,
        'is_own_team_bracket': is_own_team_bracket,
        'is_captain': is_captain,
        'can_manage_team': can_manage_team,
        'can_transfer_captain': can_transfer_captain,
        'can_join_team': can_join_team,
        'no_free_place': no_free_place,
        'ticket_required': ticket_required,
        'can_leave_team': can_leave_team,
        'users_by_id': users_by_id,
        'seats_by_user_id': seats_by_user_id,
        'active_tab': 'teams',
    }


@blueprint.post('/teams/<team_id>/join')
@login_required
def join_team(team_id):
    """Join a team."""
    team = _get_team_or_404(team_id)
    tournament = _run_due_actions(
        _get_tournament_or_404(team.tournament_id)
    )

    _require_team_tournament(tournament)

    if not _registration_open(tournament):
        flash_error(gettext('Registration is not open.'))
        return redirect_to('.view_team', team_id=team_id)

    # Find current user's participant record.
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    current_user_participant = None
    for p in participants:
        if p.user_id == g.user.id:
            current_user_participant = p
            break

    # Joining a team signs an unregistered user up.
    if (
        current_user_participant is not None
        and current_user_participant.team_id is not None
    ):
        flash_error(gettext('You are already in a team.'))
        return redirect_to('.view_team', team_id=team_id)

    # Get join code from form if team requires one.
    join_code = request.form.get('join_code', '').strip() or None

    match tournament_team_service.join_team_by_user(
        team.id, g.user.id, join_code
    ):
        case Ok(_event):
            flash_success(
                gettext(
                    'You have joined team "%(name)s".',
                    name=team.name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not join team: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view_team', team_id=team_id)


@blueprint.post('/teams/<team_id>/leave')
@login_required
def leave_team(team_id):
    """Leave a team."""
    team = _get_team_or_404(team_id)
    tournament = _get_tournament_or_404(team.tournament_id)

    _require_team_tournament(tournament)

    if not player_may_leave(tournament):
        flash_error(
            gettext(
                'Cannot leave team after tournament has started or completed.'
            )
        )
        return redirect_to('.view_team', team_id=team_id)

    # Find current user's participant record.
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )
    current_user_participant = None
    for p in participants:
        if p.user_id == g.user.id:
            current_user_participant = p
            break

    if current_user_participant is None:
        flash_error(gettext('You are not participating in this tournament.'))
        return redirect_to('.view', tournament_id=tournament.id)

    if current_user_participant.team_id != team.id:
        flash_error(gettext('You are not in this team.'))
        return redirect_to('.view_team', team_id=team_id)

    match tournament_team_service.leave_team(current_user_participant.id):
        case Ok(_event):
            flash_success(
                gettext(
                    'You have left team "%(name)s".',
                    name=team.name,
                )
            )
            # The last member who leaves dissolves the team.
            if tournament_team_service.find_team(team.id) is None:
                return redirect_to('.view', tournament_id=tournament.id)
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not leave team: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view_team', team_id=team_id)


# -------------------------------------------------------------------- #
# captain management helpers
# -------------------------------------------------------------------- #


def _require_team_tournament(tournament) -> None:
    """Abort with 404 if the tournament does not use teams.

    A missing `contestant_type` derives from team size rather than
    being treated as non-team outright, so a legacy tournament whose
    type was never set still gets the right gate.
    """
    contestant_type = tournament_domain_service.derive_contestant_type(
        tournament.contestant_type,
        tournament.max_players_in_team,
        tournament.min_players_in_team,
    )
    if contestant_type != ContestantType.TEAM:
        abort(404)


def _is_captain_management_allowed(tournament) -> bool:
    """Return True if the tournament status allows captain management.

    Captain management (update team, transfer captain, remove member) is
    permitted during REGISTRATION_OPEN and ONGOING, but blocked during
    DRAFT, COMPLETED, and other states.
    """
    return tournament.tournament_status in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.ONGOING,
    )


def _is_captain_transfer_allowed(tournament) -> bool:
    """Return True if the captain may hand over the role.

    Also after the registration closed, so that the captain can leave.
    """
    return (
        tournament.tournament_status == TournamentStatus.REGISTRATION_CLOSED
        or _is_captain_management_allowed(tournament)
    )


def _require_team_captain(tournament, team, *, is_allowed=None):
    """Abort with 403 if the current user is not the team captain.

    A captain whose participant row was removed no longer counts.
    Also aborts if captain management is not allowed for the current
    tournament status (flashes an error in that case).
    """
    if not g.user.authenticated:
        abort(403)

    if g.user.id != team.captain_user_id:
        abort(403)

    if g.user.id not in _get_team_member_user_ids(team.id):
        abort(403)

    is_allowed = is_allowed or _is_captain_management_allowed
    if not is_allowed(tournament):
        flash_error(gettext('Team management is not available at this time.'))
        abort(403)


def _get_team_member_user_ids(
    team_id,
) -> set:
    """Return active member user IDs for view-layer IDOR validation."""
    members = tournament_team_service.get_team_members(team_id)
    return {m.user_id for m in members}


# -------------------------------------------------------------------- #
# captain management routes
# -------------------------------------------------------------------- #


@blueprint.get('/<tournament_id>/teams/<team_id>/update')
@login_required
@templated
def update_team_form(tournament_id, team_id, erroneous_form=None):
    """Show form to update team name/description (captain only)."""
    tournament = _get_tournament_or_404(tournament_id)
    team = _get_team_or_404(team_id)

    _require_team_tournament(tournament)

    if team.tournament_id != tournament.id:
        abort(404)

    _require_team_captain(tournament, team)

    form = erroneous_form if erroneous_form else SiteTeamUpdateForm(obj=team)

    return {
        'tournament': tournament,
        'team': team,
        'form': form,
    }


@blueprint.post('/<tournament_id>/teams/<team_id>/update')
@login_required
def update_team(tournament_id, team_id):
    """Process team update form (captain only)."""
    tournament = _get_tournament_or_404(tournament_id)
    team = _get_team_or_404(team_id)

    _require_team_tournament(tournament)

    if team.tournament_id != tournament.id:
        abort(404)

    _require_team_captain(tournament, team)

    form = SiteTeamUpdateForm(request.form)
    if not form.validate():
        return update_team_form(tournament_id, team_id, form)

    name = form.name.data.strip()
    tag = form.tag.data.strip() if form.tag.data else None
    description = form.description.data.strip() if form.description.data else None
    join_code = form.join_code.data.strip() if form.join_code.data else None

    match tournament_team_service.update_team(
        team.id,
        name=name,
        tag=tag,
        description=description,
        image_url=team.image_url,
        join_code=join_code,
        current_user_id=g.user.id,
    ):
        case Ok(updated_team):
            flash_success(
                gettext(
                    'Team "%(name)s" has been updated.',
                    name=updated_team.name,
                )
            )
            return redirect_to('.view_team', team_id=team.id)
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not update team: %(error)s',
                    error=gettext(error_message),
                )
            )
            return update_team_form(tournament.id, team.id, form)


@blueprint.post('/<tournament_id>/teams/<team_id>/transfer_captain')
@login_required
def site_transfer_captain(tournament_id, team_id):
    """Transfer captain role to another team member (captain only)."""
    tournament = _get_tournament_or_404(tournament_id)
    team = _get_team_or_404(team_id)

    _require_team_tournament(tournament)

    if team.tournament_id != tournament.id:
        abort(404)

    _require_team_captain(
        tournament, team, is_allowed=_is_captain_transfer_allowed
    )

    new_captain_user_id = request.form.get('new_captain_id', '').strip()

    if not new_captain_user_id:
        flash_error(gettext('No user selected.'))
        return redirect_to('.view_team', team_id=team.id)

    try:
        new_captain_user_id = UserID(uuid.UUID(new_captain_user_id))
    except ValueError:
        flash_error(gettext('Invalid user selected.'))
        return redirect_to('.view_team', team_id=team.id)

    # View-layer IDOR guard: verify the target is a real team member.
    member_user_ids = _get_team_member_user_ids(team.id)
    if new_captain_user_id not in member_user_ids:
        flash_error(gettext('Selected user is not a team member.'))
        return redirect_to('.view_team', team_id=team.id)
    if new_captain_user_id == team.captain_user_id:
        flash_error(gettext('User is already the captain.'))
        return redirect_to('.view_team', team_id=team.id)

    match tournament_team_service.transfer_captain(
        team.id, new_captain_user_id, acting_captain_id=g.user.id
    ):
        case Ok(_updated_team):
            flash_success(
                gettext('Captain role has been transferred.')
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not transfer captain: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view_team', team_id=team.id)


@blueprint.post('/<tournament_id>/teams/<team_id>/remove_member')
@login_required
def site_remove_member(tournament_id, team_id):
    """Remove a non-captain member from the team (captain only)."""
    tournament = _get_tournament_or_404(tournament_id)
    team = _get_team_or_404(team_id)

    _require_team_tournament(tournament)

    if team.tournament_id != tournament.id:
        abort(404)

    _require_team_captain(tournament, team)

    user_id = request.form.get('user_id', '').strip()
    if not user_id:
        flash_error(gettext('No user selected.'))
        return redirect_to('.view_team', team_id=team.id)

    try:
        user_id = UserID(uuid.UUID(user_id))
    except ValueError:
        flash_error(gettext('Invalid user selected.'))
        return redirect_to('.view_team', team_id=team.id)

    # View-layer IDOR guard: verify the target is a real team member.
    member_user_ids = _get_team_member_user_ids(team.id)
    if user_id not in member_user_ids:
        flash_error(gettext('Selected user is not a team member.'))
        return redirect_to('.view_team', team_id=team.id)
    if user_id == team.captain_user_id:
        flash_error(gettext('Cannot remove the team captain.'))
        return redirect_to('.view_team', team_id=team.id)

    match tournament_team_service.remove_team_member(
        team.id,
        user_id,
        initiator_id=g.user.id,
        acting_captain_id=g.user.id,
    ):
        case Ok(_event):
            flash_success(
                gettext('Member has been removed from the team.')
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not remove member: %(error)s',
                    error=gettext(_orga_coin_error(error_message)),
                )
            )

    return redirect_to('.view_team', team_id=team.id)


# -------------------------------------------------------------------- #
# substitutes
# -------------------------------------------------------------------- #


@blueprint.post('/<tournament_id>/teams/<team_id>/substitutions/request')
@login_required
def substitution_request(tournament_id, team_id):
    """Ask a player to take the place of a team member."""
    tournament = _get_tournament_or_404(tournament_id)
    team = _get_team_or_404(team_id)

    _require_team_tournament(tournament)

    if team.tournament_id != tournament.id:
        abort(404)

    form = SubstituteRequestForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view_team', team_id=team.id)

    resolved = _resolve_substitution_target(form)
    if resolved.is_err():
        flash_error(
            gettext(
                'Could not request the substitute: %(error)s',
                error=gettext(resolved.unwrap_err()),
            )
        )
        return redirect_to('.view_team', team_id=team.id)
    outgoing_participant_id, candidate = resolved.unwrap()

    match tournament_substitute_service.request_substitute(
        tournament.id,
        outgoing_participant_id=outgoing_participant_id,
        candidate_user_id=candidate.id,
        note=form.note.data,
        requester=g.user,
    ):
        case Ok(_substitution):
            flash_success(
                gettext(
                    'A substitute request has been sent to %(name)s.',
                    name=candidate.screen_name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not request the substitute: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view_team', team_id=team.id)


@blueprint.post('/<tournament_id>/substitutions/<substitution_id>/accept')
@login_required
def substitution_accept(tournament_id, substitution_id):
    """Take an offered place (candidate only)."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)
    target = _substitution_return_url(tournament)

    match tournament_substitute_service.accept_substitution(
        tournament.id, substitution_uuid, candidate=g.user
    ):
        case Ok(substitution) if (
            substitution.status == SubstitutionStatus.ACTIVE
        ):
            flash_success(
                gettext('You accepted the offer and joined the team.')
            )
        case Ok(_substitution):
            flash_success(
                gettext(
                    'You accepted the offer. An orga reviews the request'
                    ' before you join the team.'
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not accept the offer: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect(target)


@blueprint.post('/<tournament_id>/substitutions/<substitution_id>/decline')
@login_required
def substitution_decline(tournament_id, substitution_id):
    """Turn an offered place down (candidate only)."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)
    target = _substitution_return_url(tournament)

    form = SubstituteOptionalReasonForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect(target)

    match tournament_substitute_service.decline_substitution(
        tournament.id,
        substitution_uuid,
        candidate=g.user,
        reason=(form.reason.data or '').strip() or None,
    ):
        case Ok(_substitution):
            flash_success(gettext('You declined the offer.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not decline the offer: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect(target)


@blueprint.post('/<tournament_id>/substitutions/<substitution_id>/cancel')
@login_required
def substitution_cancel(tournament_id, substitution_id):
    """Withdraw an open substitute request (requester only)."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)

    substitution = tournament_substitute_repository.find_substitution(
        tournament.id, substitution_uuid
    )
    if substitution is None:
        abort(404)

    match tournament_substitute_service.cancel_substitution_request(
        tournament.id, substitution.id, requester=g.user
    ):
        case Ok(_substitution):
            flash_success(gettext('The request has been cancelled.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not cancel the request: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view_team', team_id=substitution.team_id)


def _substitution_return_url(tournament) -> str:
    """Return the page the answer came from, the tournament by default."""
    if 'next' in request.form:
        return _invitation_return_url()
    return url_for('.view', tournament_id=tournament.id)


def _parse_substitution_id_or_404(substitution_id) -> SubstitutionID:
    try:
        return SubstitutionID(uuid.UUID(substitution_id))
    except ValueError:
        abort(404)


def _resolve_substitution_target(form):
    """Return the outgoing participant and the candidate user of a form.

    A screen name nobody carries gets the refusal of an ineligible player,
    so the form does not tell which names exist.
    """
    try:
        outgoing_participant_id = TournamentParticipantID(
            uuid.UUID(form.outgoing_participant_id.data.strip())
        )
    except ValueError:
        return Err(tournament_substitute_service.SUBSTITUTE_PARTICIPANT_ERROR)

    candidate = user_service.find_user_by_screen_name(
        form.screen_name.data.strip()
    )
    if candidate is None:
        return Err(tournament_substitute_service.SUBSTITUTE_NOT_ELIGIBLE_ERROR)

    return Ok((outgoing_participant_id, candidate))


def _flash_substitution_form_error(form) -> None:
    """Flash the first form error; a blank reason names the missing reason."""
    if 'reason' in form.errors and not (form.reason.data or '').strip():
        flash_error(
            gettext(
                tournament_substitute_service.SUBSTITUTE_REASON_REQUIRED_ERROR
            )
        )
        return

    for errors in form.errors.values():
        flash_error(str(errors[0]))
        return


def _get_current_party_or_404():
    if not g.party:
        abort(404)

    party = party_service.find_party(g.party.id)
    if party is None:
        abort(404)

    return party


def _get_tournament_or_404(tournament_id) -> Tournament:
    try:
        uuid.UUID(str(tournament_id))
    except ValueError:
        abort(404)

    tournament = tournament_service.find_tournament(tournament_id)

    if tournament is None:
        abort(404)

    # Cross-party isolation: tournament must belong to the current site's party.
    # Fail-closed — if g.party is missing the site is misconfigured; deny access.
    if not g.party or not g.party.id or tournament.party_id != g.party.id:
        abort(404)

    return tournament


def _get_team_or_404(team_id) -> TournamentTeam:
    try:
        uuid.UUID(str(team_id))
    except ValueError:
        abort(404)

    team = tournament_team_service.find_team(team_id)

    if team is None:
        abort(404)

    if team.removed_at is not None:
        abort(404)

    return team


# -------------------------------------------------------------------- #
# team search


@blueprint.get('/<tournament_id>/team-search')
@templated
def team_search(tournament_id):
    """Show players and teams that look for each other."""
    tournament = _run_due_actions(_get_tournament_or_404(tournament_id))

    if tournament.tournament_status == TournamentStatus.DRAFT:
        abort(404)
    if not _team_search_enabled(tournament):
        abort(404)

    board = None
    if g.user.authenticated and tournament_team_search_service.may_see_search(
        tournament, g.user.id
    ):
        board = tournament_team_search_service.get_board(tournament, g.user.id)

    registration_open = _registration_open(tournament)
    context = {
        'tournament': tournament,
        'board': board,
        'registration_open': registration_open,
        'own_invitations': _own_invitations(tournament),
        'substitution_offers': _get_substitution_offers(
            tournament.party_id, [tournament]
        ),
        'active_tab': 'team_search',
    }
    if board is None:
        return context

    captain_team = board.captain_team
    queue = tournament_waitlist_repository.get_open_entries(tournament.id)
    can_invite = False
    if captain_team is not None and registration_open:
        roster = tournament.max_team_roster
        members = tournament_team_service.get_team_members(captain_team.id)
        can_invite = roster is None or len(members) < roster

    own_participant = tournament_repository.find_participant_by_user(
        tournament.id, g.user.id
    )

    return context | {
        'sent_invitations': _sent_invitation_rows(
            board.sent_invitations if registration_open else ()
        ),
        'player_names': _screen_names({p.user_id for p in board.players}),
        'team_positions': {
            listed.team.id: _team_waitlist_position(queue, listed.team.id)
            for listed in board.teams
        },
        'can_invite': can_invite,
        'has_team': (
            own_participant is not None and own_participant.team_id is not None
        ),
    }


@blueprint.post('/<tournament_id>/team-search')
@login_required
def set_team_search_post(tournament_id):
    """List the current user as looking for a team."""
    tournament = _run_due_actions(_get_tournament_or_404(tournament_id))
    _require_team_tournament(tournament)

    form = TeamSearchPostForm(request.form)
    if not form.validate():
        _flash_first_form_error(form)
    else:
        match tournament_team_search_service.set_player_post(
            tournament.id, g.user.id, form.note.data or ''
        ):
            case Ok(_):
                flash_success(gettext('Your team search entry has been saved.'))
            case Err(error_message):
                flash_error(gettext(error_message))

    return redirect_to('.team_search', tournament_id=tournament.id)


@blueprint.post('/<tournament_id>/team-search/withdraw')
@login_required
def clear_team_search_post(tournament_id):
    """Take the current user's post off the list."""
    tournament = _run_due_actions(_get_tournament_or_404(tournament_id))
    _require_team_tournament(tournament)

    match tournament_team_search_service.clear_player_post(
        tournament.id, g.user.id
    ):
        case Ok(_):
            flash_success(gettext('Your team search entry has been removed.'))
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect_to('.team_search', tournament_id=tournament.id)


@blueprint.post('/teams/<team_id>/recruiting')
@login_required
def set_team_recruiting(team_id):
    """List the captain's team as looking for players, or take it off."""
    team, tournament = _get_team_of_party_or_404(team_id)

    form = TeamSearchPostForm(request.form)
    if 'stop' in request.form:
        match tournament_team_search_service.clear_team_post(
            team.id, g.user.id
        ):
            case Ok(_):
                flash_success(
                    gettext('The team search entry has been removed.')
                )
            case Err(error_message):
                flash_error(gettext(error_message))
    elif not form.validate():
        _flash_first_form_error(form)
    else:
        match tournament_team_search_service.set_team_post(
            team.id, g.user.id, form.note.data or ''
        ):
            case Ok(_):
                flash_success(gettext('The team search entry has been saved.'))
            case Err(error_message):
                flash_error(gettext(error_message))

    return redirect_to('.team_search', tournament_id=tournament.id)


@blueprint.post('/teams/<team_id>/invitations')
@login_required
def invite_player(team_id):
    """Invite a listed player into the captain's team."""
    team, tournament = _get_team_of_party_or_404(team_id)

    form = TeamInviteForm(request.form)
    if not form.validate():
        _flash_first_form_error(form)
    else:
        match tournament_team_search_service.invite(
            team.id, g.user.id, UserID(uuid.UUID(form.user_id.data))
        ):
            case Ok(_):
                flash_success(gettext('The invitation has been sent.'))
            case Err(error_message):
                flash_error(gettext(error_message))

    return redirect_to('.team_search', tournament_id=tournament.id)


@blueprint.post('/team-invitations/<invitation_id>/accept')
@login_required
def accept_invitation(invitation_id):
    """Join the inviting team."""
    invitation_id = _parse_invitation_id_or_404(invitation_id)
    party = _get_current_party_or_404()
    target = _invitation_return_url()

    match tournament_team_search_service.accept(
        invitation_id, g.user.id, party_id=party.id
    ):
        case Ok(event):
            team = tournament_team_service.get_team(event.team_id)
            flash_success(
                gettext('You have joined the team "%(name)s".', name=team.name)
            )
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect(target)


@blueprint.post('/team-invitations/<invitation_id>/decline')
@login_required
def decline_invitation(invitation_id):
    """Turn an invitation down."""
    invitation_id = _parse_invitation_id_or_404(invitation_id)
    party = _get_current_party_or_404()
    target = _invitation_return_url()

    match tournament_team_search_service.decline(
        invitation_id, g.user.id, party_id=party.id
    ):
        case Ok(_):
            flash_success(gettext('You have declined the invitation.'))
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect(target)


@blueprint.post('/team-invitations/<invitation_id>/withdraw')
@login_required
def withdraw_invitation(invitation_id):
    """Take back an invitation of the captain's team."""
    invitation_id = _parse_invitation_id_or_404(invitation_id)
    party = _get_current_party_or_404()
    target = _invitation_return_url()

    match tournament_team_search_service.withdraw(
        invitation_id, g.user.id, party_id=party.id
    ):
        case Ok(_):
            flash_success(gettext('The invitation has been withdrawn.'))
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect(target)


def _team_search_enabled(tournament) -> bool:
    return bool(tournament.details.team_search) and (
        tournament_domain_service.derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )


def _own_invitations(tournament) -> list[tuple]:
    """Return the current user's open invitations of this tournament as
    (invitation, team name).
    """
    if not g.user.authenticated or not _team_search_enabled(tournament):
        return []

    return _named_invitations(tournament.party_id, {tournament.id})


def _sent_invitation_rows(invitations) -> list[tuple]:
    """Return (invitation, screen name), with no name for a deleted account."""
    if not invitations:
        return []

    users_by_id = user_service.get_users_indexed_by_id(
        {i.user_id for i in invitations}
    )
    return [(i, users_by_id[i.user_id].screen_name) for i in invitations]


def _list_invitations(party_id, tournaments, *, balance=None) -> dict:
    """Return the context for the current user's invitations on a list
    of tournaments.
    """
    if not g.user.authenticated:
        return {}

    by_id = {t.id: t for t in tournaments}
    invitations = _named_invitations(party_id, by_id.keys())
    inviting_teams: dict = {}
    for invitation, team_name in invitations:
        inviting_teams.setdefault(invitation.tournament_id, []).append(
            team_name
        )
    offers = _get_substitution_offers(
        party_id, by_id.values(), balance=balance
    )
    substituting_teams: dict = {}
    for offer in offers:
        substituting_teams.setdefault(
            offer.substitution.tournament_id, []
        ).append(offer.team_name)
    return {
        'own_invitations': invitations,
        'invitation_tournaments': by_id,
        'inviting_teams_by_tournament_id': inviting_teams,
        'substitution_offers': offers,
        'substituting_teams_by_tournament_id': substituting_teams,
    }


def _named_invitations(party_id, tournament_ids) -> list[tuple]:
    invitations = [
        invitation
        for invitation in (
            tournament_team_search_service.get_open_invitations_for_user(
                party_id, g.user.id
            )
        )
        if invitation.tournament_id in tournament_ids
    ]
    names = {
        team.id: team.name
        for team in tournament_repository.get_teams_by_ids(
            {i.team_id for i in invitations}
        )
    }
    return [(i, names[i.team_id]) for i in invitations]


def _get_team_of_party_or_404(team_id) -> tuple[TournamentTeam, Tournament]:
    team = _get_team_or_404(team_id)
    tournament = _run_due_actions(_get_tournament_or_404(team.tournament_id))
    _require_team_tournament(tournament)
    return team, tournament


def _parse_invitation_id_or_404(invitation_id) -> TeamInvitationID:
    try:
        return TeamInvitationID(uuid.UUID(invitation_id))
    except ValueError:
        abort(404)


def _invitation_return_url() -> str:
    """Return the page to go back to, from a fixed set of names."""
    endpoint, key = {
        'overview': ('.view', 'tournament_id'),
        'teams': ('.teams', 'tournament_id'),
        'search': ('.team_search', 'tournament_id'),
        'team': ('.view_team', 'team_id'),
        'mine': ('.my_tournaments', None),
    }.get(request.form.get('next', ''), ('.index', None))
    if key is None:
        # The lists keep their category filter.
        try:
            category = parse_category(request.form.get('category', 'ALL'))
        except ValueError:
            category = None
        if category is None:
            return url_for(endpoint)
        return url_for(endpoint, category=category.value)

    try:
        value = uuid.UUID(request.form.get(key, ''))
    except ValueError:
        return url_for('.index')
    if key == 'team_id':
        return url_for(endpoint, team_id=value)
    return url_for(endpoint, tournament_id=value)


def _flash_first_form_error(form) -> None:
    flash_error(next(iter(form.errors.values()))[0])


# -------------------------------------------------------------------- #
# matches


def _site_match_projections(tournament):
    """Read matches, contestants and current pairs in fixed batches, without writes."""
    matches = sorted(
        tournament_match_service.get_matches_for_tournament_ordered(tournament.id),
        key=lambda match: match_display_sort_key(match, tournament=tournament),
    )
    contestants_by_match = tournament_match_service.get_contestants_for_tournament(tournament.id)
    readiness_by_match_id = build_match_readiness_projections(
        tournament, matches, contestants_by_match
    )
    results = ruling_view_helpers.build_result_displays(
        tournament, matches, contestants_by_match
    )
    return [
        {
            'match': match,
            'contestants': contestants_by_match.get(match.id, []),
            'readiness': readiness_by_match_id[match.id],
            'result': results.get(match.id),
        }
        for match in matches
    ], readiness_by_match_id


def _site_match_quantities(match_data):
    """Count every readiness bucket over all matches of the tournament."""
    return count_match_projections([entry['readiness'] for entry in match_data])


@blueprint.get('/<tournament_id>/matches')
@templated
def matches(tournament_id):
    """List all matches for the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    live_check = _tournament_live_check(tournament)

    match_data, readiness_by_match_id = _site_match_projections(tournament)
    # Feeders may be rows the filter removes.
    all_matches = [entry['match'] for entry in match_data]
    contestants_by_match = {
        entry['match'].id: entry['contestants'] for entry in match_data
    }

    # Fetch participants once, share across both helpers.
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )

    current_user_participant = None
    if g.user.authenticated:
        for p in participants:
            if p.user_id == g.user.id:
                current_user_participant = p
                break

    match_quantities = _site_match_quantities(match_data)
    filter_options = match_filter_options(match_quantities)
    only = active_match_filter(request.args.get('only', 'all'), filter_options)
    selected_ids = {
        projection.match_id for projection in filter_match_projections(
            [entry['readiness'] for entry in match_data], only=only
        )
    }
    match_data = [entry for entry in match_data if entry['match'].id in selected_ids]
    # Public context/lookup maps contain only the rows the filter selects.
    readiness_by_match_id = {
        entry['match'].id: entry['readiness'] for entry in match_data
    }
    match_labels = {
        str(entry['match'].id): build_site_match_list_label(
            entry['match'], tournament=tournament
        )
        for entry in match_data
    }
    all_contestants = [entry['contestants'] for entry in match_data]
    live_by_match_id = build_live_scores(
        [tournament], [entry['match'] for entry in match_data]
    )

    teams_by_id, participants_by_id = build_contestant_name_lookups(
        tournament.id, all_contestants, participants=participants
    )

    seats_by_user_id, team_members_by_team_id = build_hover_lookups(
        tournament, participants_by_id, teams_by_id, tournament.party_id,
        participants=participants,
    )

    open_slot_labels = {
        match_id: labels
        for match_id, labels in match_feeder_labels.open_slot_labels(
            all_matches,
            contestants_by_match,
            lambda m: build_site_match_list_label(m, tournament=tournament),
        ).items()
        if match_id in match_labels
    }
    unplayed_match_ids = (
        match_feeder_labels.unplayed_match_ids(
            all_matches, contestants_by_match
        )
        & selected_ids
        if _is_over(tournament)
        else set()
    )

    return {
        'tournament': tournament,
        'match_data': match_data,
        'match_labels': match_labels,
        'open_slot_labels': open_slot_labels,
        'live_by_match_id': live_by_match_id,
        'unplayed_match_ids': unplayed_match_ids,
        'only': only,
        'match_quantities': match_quantities,
        'match_filter_options': filter_options,
        'readiness_by_match_id': readiness_by_match_id,
        'teams_by_id': teams_by_id,
        'participants_by_id': participants_by_id,
        'seats_by_user_id': seats_by_user_id,
        'team_members_by_team_id': team_members_by_team_id,
        'current_user_participant': current_user_participant,
        'active_tab': 'matches',
        'live_check': live_check,
    }


def _match_position_context(
    tournament,
    match,
    contestants,
    participants_by_id,
    seats_by_user_id,
    team_members_by_team_id,
    teams_by_id,
) -> dict:
    """Return where the match sits, who plays it and what follows."""
    open_slot_labels, is_unplayed = _open_match_context(
        tournament, match, contestants
    )
    has_bracket = _is_bracket_match(tournament, match)
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
        if g.user.authenticated or teams_by_id
        else []
    )
    own_entrant_id = (
        _own_entrant_id(participants) if g.user.authenticated else None
    )
    return {
        'own_entrant_id': own_entrant_id,
        'match_long_label': build_site_match_list_label(
            match, tournament=tournament
        ),
        'open_slot_labels': open_slot_labels,
        'is_unplayed': is_unplayed,
        'has_bracket': has_bracket,
        'next_match_labels': _next_match_labels(
            tournament, match, has_bracket
        ),
        'lineups': _lineups(
            contestants,
            participants_by_id,
            seats_by_user_id,
            team_members_by_team_id,
        ),
        'lineup_rosters': _lineup_rosters(
            tournament,
            contestants,
            teams_by_id,
            participants,
            seats_by_user_id,
        ),
    }


def _own_entrant_id(participants) -> str | None:
    """Return the team or participant ID the current user plays as."""
    return next(
        (
            str(p.team_id or p.id)
            for p in participants
            if p.user_id == g.user.id
        ),
        None,
    )


def _is_over(tournament) -> bool:
    return tournament.tournament_status in (
        TournamentStatus.COMPLETED,
        TournamentStatus.CANCELLED,
    )


def _open_match_context(tournament, match, contestants):
    """Return the open-slot labels of the match, and if it stays unplayed."""
    if match.confirmed_by is not None:
        return [], False

    # With both entrants present, nothing is open and it is no bye.
    if sum(1 for c in contestants if c.team_id or c.participant_id) >= 2:
        return [], _is_over(tournament)

    matches = sorted(
        tournament_match_service.get_matches_for_tournament_ordered(
            tournament.id
        ),
        key=lambda m: match_display_sort_key(m, tournament=tournament),
    )
    contestants_by_match = (
        tournament_match_service.get_contestants_for_tournament(tournament.id)
    )
    labels = match_feeder_labels.open_slot_labels(
        matches,
        contestants_by_match,
        lambda m: build_site_match_list_label(m, tournament=tournament),
    ).get(str(match.id), [])
    is_unplayed = _is_over(
        tournament
    ) and match.id in match_feeder_labels.unplayed_match_ids(
        matches, contestants_by_match
    )
    return labels, is_unplayed


def _next_match_labels(tournament, match, has_bracket) -> dict:
    """Name the matches the winner and the loser go on to."""
    next_ids = {
        'winner': match.next_match_id if has_bracket else None,
        'loser': match.loser_next_match_id if has_bracket else None,
    }
    wanted = [match_id for match_id in next_ids.values() if match_id]
    found = (
        {m.id: m for m in tournament_match_service.get_matches_by_ids(wanted)}
        if wanted
        else {}
    )
    return {
        outcome: (
            build_site_match_list_label(
                found[match_id], tournament=tournament
            )
            if match_id in found
            else None
        )
        for outcome, match_id in next_ids.items()
    }


def _lineups(
    contestants, participants_by_id, seats_by_user_id, team_members_by_team_id
) -> dict:
    """Return the players of each side as `(screen name, seat)` rows."""
    lineups = {}
    for contestant in contestants:
        if contestant.team_id:
            lineups[contestant.id] = team_members_by_team_id.get(
                contestant.team_id, []
            )
        elif user := participants_by_id.get(contestant.participant_id):
            lineups[contestant.id] = [
                (
                    user.screen_name or gettext('Unknown'),
                    seats_by_user_id.get(user.id),
                )
            ]
    return lineups


def _lineup_rosters(
    tournament, contestants, teams_by_id, participants, seats_by_user_id
) -> dict:
    """Return the active players and substitutes of each team side."""
    if not teams_by_id:
        return {}

    users_by_id = user_service.get_users_indexed_by_id(
        {p.user_id for p in participants if p.team_id in teams_by_id}
    )

    rosters = {}
    for contestant in contestants:
        team = teams_by_id.get(contestant.team_id)
        if team is None:
            continue

        active, substitutes = [], []
        for p in participants:
            user = users_by_id.get(p.user_id)
            if p.team_id != team.id or user is None:
                continue

            (substitutes if p.substitute_player else active).append(
                (
                    user.screen_name or gettext('Unknown'),
                    seats_by_user_id.get(p.user_id),
                    p.user_id == team.captain_user_id,
                )
            )

        rosters[contestant.id] = {
            'active': active,
            'substitutes': substitutes,
            'size': tournament.max_players_in_team,
        }

    return rosters


def _outdated_comment_ids(match, comments) -> set:
    """Return the orga confirmations that no longer match the result."""
    confirmations = [
        c
        for c in comments
        if c.context == MatchCommentContext.ORGA_CONFIRMATION
    ]
    if not confirmations:
        return set()

    retracted_at = tournament_dashboard_repository.get_result_change_times(
        match.tournament_id, match.id
    )

    return find_outdated_confirmation_ids(
        confirmations,
        match_confirmed=match.confirmed_by is not None,
        retracted_at=retracted_at,
    )


@blueprint.get('/matches/<match_id>')
@templated
def view_match(match_id):
    """Show match details."""
    from byceps.services.lan_tournament.models.tournament_match import (
        TournamentMatchID,
    )

    try:
        match_id_obj = TournamentMatchID(uuid.UUID(match_id))
        match = tournament_match_service.get_match(match_id_obj)
    except ValueError:
        abort(404)
    tournament = _get_tournament_or_404(match.tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    live_check = _match_live_check(tournament, match.id)
    if live_check:
        # The read for the access checks may be older than the state.
        match = tournament_match_service.get_match(match_id_obj)

    contestants = tournament_match_service.get_contestants_for_match(
        match_id_obj
    )
    comments = tournament_match_service.get_comments_from_match(match_id_obj)

    teams_by_id, participants_by_id = build_contestant_name_lookups(
        tournament.id, [contestants]
    )

    seats_by_user_id, team_members_by_team_id = build_hover_lookups(
        tournament, participants_by_id, teams_by_id, tournament.party_id
    )
    seat_links_by_user_id = (
        tournament_participant_service.get_seat_links_for_users(
            {u.id for u in participants_by_id.values()}, tournament.party_id
        )
    )

    # Resolve comment author names
    comment_user_ids = {c.created_by for c in comments}
    comment_users_by_id = user_service.get_users_indexed_by_id(comment_user_ids)

    # Participant / loser detection for score submission & confirmation.
    if g.user.authenticated:
        role = tournament_match_service.get_user_match_role(
            match.tournament_id, g.user.id, contestants,
            match_confirmed=match.confirmed_by is not None,
        )
    else:
        role = tournament_match_service.MatchUserRole(contestant=None, is_loser=False, can_confirm=False, can_submit=False)
    current_user_contestant = role.contestant
    current_user_is_loser = role.is_loser
    current_user_can_confirm = role.can_confirm
    current_user_can_submit = role.can_submit

    may_administrate = may_administrate_tournament(g.user, tournament.id)

    # get_user_match_role() returns contestant=None for confirmed matches,
    # so resolve the user's own side separately with match_confirmed=False.
    own_contestant = current_user_contestant
    if g.user.authenticated and match.confirmed_by is not None:
        own_contestant = tournament_match_service.get_user_match_role(
            match.tournament_id, g.user.id, contestants,
            match_confirmed=False,
        ).contestant

    # Comment auth: tournament orgas in any status, match contestants
    # during ONGOING.
    is_contestant = (
        own_contestant is not None
        and tournament.tournament_status == TournamentStatus.ONGOING
    )
    current_user_can_comment = may_administrate or is_contestant
    comment_form = MatchCommentForm() if current_user_can_comment else None
    orga_draft = _take_orga_input(match.id) if may_administrate else {}
    if orga_draft and live_check:
        # Kept input is shown only once, so no reload by itself.
        live_check['held'] = True
    if comment_form is not None and 'comment' in orga_draft:
        comment_form.comment.data = orga_draft['comment']

    results_editable = _orga_results_editable(tournament)
    orga_confirm_available = (
        may_administrate
        and results_editable
        and match.confirmed_by is None
        and sum(1 for c in contestants if c.team_id or c.participant_id) >= 2
    )
    is_ffa = match_uses_placements(tournament, match)
    is_walkover = is_walkover_match(contestants)
    ffa_result_consumed = (
        is_ffa
        and may_administrate
        and results_editable
        and match.confirmed_by is not None
        and tournament_match_service.ffa_round_already_advanced(
            match, tournament
        )
    )

    # Show the orga what a correction would affect.
    correction_case = None
    affected_downstream_matches = []
    if (
        may_administrate
        and results_editable
        and not is_ffa
        and not is_walkover
        and match.confirmed_by is not None
    ):
        classification_result = (
            tournament_match_service.classify_result_correction(match.id)
        )
        if classification_result.is_ok():
            correction_case, affected_downstream_ids = (
                classification_result.unwrap()
            )
            # Batched fetch, then restore the service's order.
            fetched_by_id = {
                m.id: m
                for m in tournament_match_service.get_matches_by_ids(
                    affected_downstream_ids
                )
            }
            affected_downstream_matches = [
                fetched_by_id[downstream_id]
                for downstream_id in affected_downstream_ids
                if downstream_id in fetched_by_id
            ]

    ack_match_ids = (
        [
            str(ack_id)
            for ack_id in acknowledgement_match_ids(
                correction_case, affected_downstream_matches
            )
        ]
        if correction_case is not None
        else []
    )

    match_label = (
        phase_match_labels(
            tournament,
            tournament_match_service.get_matches_for_tournament_ordered(
                tournament.id
            ),
        ).get(str(match.id))
        if tournament.has_playoffs
        else None
    )

    # F-04 readiness display (shared derivation) + controls.
    effective_format = tournament_domain_service.game_format_for_phase(
        tournament, match.phase
    )
    readiness = build_match_readiness_projections(
        tournament, [match], {match.id: contestants}
    )[match.id]
    is_orga = g.user.authenticated and (
        'lan_tournament.administrate' in get_permissions_for_user(g.user.id)
        or tournament_orga_service.is_orga_for_tournament(g.user.id, tournament.id)
    )
    readiness_sides = set()
    readiness_contestants_by_side: dict[MatchSide, TournamentMatchToContestant] = {}
    if readiness.pairing_valid:
        pairing = tournament_repository.get_match_pairing(match.id)
        # Recheck the fetched snapshot's pointer, generation and full membership;
        # never use association-row order as logical readiness side identity.
        if derive_match_readiness(
            match, contestants, pairing=pairing,
            supports_readiness=effective_format == GameFormat.ONE_V_ONE,
        ).pairing_valid:
            readiness_contestants_by_side = {
                side_for_contestant(contestants, contestant.id, pairing=pairing): contestant
                for contestant in real_contestants(contestants)
            }
            if g.user.authenticated and readiness.mutation_available:
                sides_result = tournament_readiness_authorization_service.get_user_readiness_sides(
                    tournament.id, pairing, g.user.id
                )
                if sides_result.is_ok():
                    readiness_sides = set(sides_result.unwrap())
    controls_enabled = readiness.mutation_available and bool(readiness_sides)
    csrf_token = get_readiness_csrf_token(g.user.id) if g.user.authenticated else None
    form_data = {
        'csrf_token': csrf_token,
        'expected_pairing_generation': readiness.pairing_generation,
        'expected_readiness_revision': readiness.readiness_revision,
    }

    dashboard_back_link = _dashboard_back_link(tournament, match)
    ruling_panel = ruling_view_helpers.build_ruling_panel(
        match, tournament, g.user, is_orga=may_administrate
    )

    server_panel, server_hero = tmt2_view_helpers.load_match_server(
        match,
        tournament,
        contestants,
        teams_by_id,
        participants_by_id,
        user_id=g.user.id if g.user.authenticated else None,
        is_orga=may_administrate,
    )
    if live_check and server_panel:
        live_check['fast'] = server_panel.fast

    return {
        'tournament': tournament,
        'match': match,
        'match_label': match_label,
        'server_panel': server_panel,
        'server_hero': server_hero,
        'server_connector': tournament.details.tmt2_enabled
        or server_panel is not None,
        'ruling_panel': ruling_panel,
        'contestants': contestants,
        'comments': comments,
        'teams_by_id': teams_by_id,
        'participants_by_id': participants_by_id,
        'seats_by_user_id': seats_by_user_id,
        'seat_links_by_user_id': seat_links_by_user_id,
        'team_members_by_team_id': team_members_by_team_id,
        'comment_users_by_id': comment_users_by_id,
        'current_user_contestant': current_user_contestant,
        'own_contestant': own_contestant,
        'current_user_is_loser': current_user_is_loser,
        'current_user_can_confirm': current_user_can_confirm,
        'current_user_can_submit': current_user_can_submit,
        'current_user_can_comment': current_user_can_comment,
        'comment_form': comment_form,
        'orga_draft': orga_draft,
        'outdated_comment_ids': _outdated_comment_ids(match, comments),
        # Without dashboard authority the page does not depend on `return`.
        'return_args': _return_args() if dashboard_back_link else {},
        'may_administrate': may_administrate,
        'results_editable': results_editable,
        'orga_confirm_available': orga_confirm_available,
        'phase_lock': _phase_lock_of(tournament, match),
        'is_ffa': is_ffa,
        'is_walkover': is_walkover,
        'ffa_result_consumed': ffa_result_consumed,
        'correction_case': correction_case,
        'affected_downstream_matches': affected_downstream_matches,
        'ack_match_ids': ack_match_ids,
        'max_match_score': tournament_match_service.MAX_MATCH_SCORE,
        'readiness': readiness,
        'readiness_sides': readiness_sides,
        'readiness_contestants_by_side': readiness_contestants_by_side,
        'is_orga': is_orga,
        'readiness_controls_enabled': controls_enabled,
        'effective_match_format': effective_format,
        'readiness_csrf_token': csrf_token,
        'claim_form': MatchReadyClaimForm(data=form_data),
        'revoke_form': MatchReadyRevokeForm(data=form_data),
        'dashboard_back_link': dashboard_back_link,
        'active_tab': 'matches',
        'live_check': live_check,
        **_match_position_context(
            tournament,
            match,
            contestants,
            participants_by_id,
            seats_by_user_id,
            team_members_by_team_id,
            teams_by_id,
        ),
    }


@blueprint.post('/matches/<match_id>/set_score')
@login_required
def set_score(match_id):
    """Set scores for a match (proposed loser only)."""
    from byceps.services.lan_tournament.models.tournament_match import (
        TournamentMatchID,
    )

    try:
        match_id_obj = TournamentMatchID(uuid.UUID(match_id))
        match = tournament_match_service.get_match(match_id_obj)
    except ValueError:
        abort(404)

    # Enforce status guard — same pattern as join/create_team/join_team.
    tournament = _get_tournament_or_404(match.tournament_id)
    if tournament.tournament_status != TournamentStatus.ONGOING:
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match_id)

    contestant_ids = request.form.getlist('contestant_id')
    scores_raw = request.form.getlist('score')
    if not contestant_ids or len(contestant_ids) != len(scores_raw):
        flash_error(gettext('Invalid form data.'))
        return _redirect_to_match(match_id)

    try:
        scores = {
            uuid.UUID(cid): int(s)
            for cid, s in zip(contestant_ids, scores_raw)
        }
    except (ValueError, AttributeError):
        flash_error(gettext('Invalid score or contestant ID.'))
        return _redirect_to_match(match_id)

    # Defense-in-depth: reject obviously invalid scores before hitting the service.
    for s in scores.values():
        if s < 0 or s > 999_999_999:
            flash_error(gettext('Score must be between 0 and 999,999,999.'))
            return _redirect_to_match(match_id)

    result = tournament_match_service.set_match_scores(
        match_id_obj, g.user.id, scores
    )
    if result.is_err():
        # CAUTION: `match` and `tournament` are expired/detached after
        # set_match_scores rolls back the session on Err.  Only use
        # `match_id` (the URL string) for the redirect — do NOT access
        # attributes on the ORM objects fetched above.
        flash_error(gettext(result.unwrap_err()))
    else:
        flash_success(gettext('Match result submitted.'))
    return _redirect_to_match(match_id)


@blueprint.post('/matches/<match_id>/ready/claim')
@login_required
def claim_ready(match_id):
    """Claim readiness for one side of a match (player/captain/orga)."""
    return _mutate_readiness(match_id, revoke=False)


@blueprint.post('/matches/<match_id>/ready/revoke')
@login_required
def revoke_ready(match_id):
    """Withdraw per-side readiness."""
    return _mutate_readiness(match_id, revoke=True)


def _mutate_readiness(match_id, *, revoke):
    # Validate token and bounded fields before even looking up the subject.
    token_result = validate_readiness_csrf_token(
        request.form.get('csrf_token'), g.user.id
    )
    if token_result.is_err() or len(request.form.getlist('csrf_token')) != 1:
        abort(403)
    form = (MatchReadyRevokeForm if revoke else MatchReadyClaimForm)(request.form)
    if not form.validate() or len(request.form.getlist('side')) != 1:
        flash_error(gettext('Invalid form data.'))
        return _redirect_to_match(match_id)

    try:
        match_id_obj = TournamentMatchID(uuid.UUID(match_id))
        match = tournament_match_service.get_match(match_id_obj)
    except ValueError:
        abort(404)

    tournament = _get_tournament_or_404(match.tournament_id)
    if tournament.tournament_status == TournamentStatus.DRAFT:
        abort(404)
    if tournament.tournament_status != TournamentStatus.ONGOING:
        tournament_repository.rollback_session()
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match_id)

    revisions = {
        'expected_pairing_generation': form.expected_pairing_generation.data,
        'expected_readiness_revision': form.expected_readiness_revision.data,
    }
    try:
        if revoke:
            result = tournament_readiness_service.revoke_ready_flush(
                match_id_obj, MatchSide(form.side.data), g.user.id,
                **revisions,
            )
        else:
            result = tournament_readiness_service.claim_ready_flush(
                match_id_obj, MatchSide(form.side.data), g.user.id, **revisions,
            )
    except Exception:
        tournament_repository.rollback_session()
        raise
    if result.is_err():
        tournament_repository.rollback_session()
        if result.unwrap_err() == 'readiness_forbidden':
            abort(403)
        flash_error(gettext(result.unwrap_err()))
        return _redirect_to_match(match_id)
    change = result.unwrap()
    try:
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise
    # Dispatch errors cannot undo committed facts. The dispatcher logs failures.
    dispatch_result = tournament_readiness_service.dispatch_readiness_effects(change)
    if dispatch_result.is_err():
        flash_error(gettext(dispatch_result.unwrap_err()))
    if revoke:
        flash_success(gettext('Readiness revoked.'))
    else:
        flash_success(gettext('Readiness claimed.'))
    return _redirect_to_match(match_id)


@blueprint.post('/matches/<match_id>/add_comment')
@login_required
def add_comment(match_id):
    """Add a comment to a match (tournament orgas or contestants)."""
    from byceps.services.lan_tournament.models.tournament_match import (
        TournamentMatchID,
    )

    try:
        match_id_obj = TournamentMatchID(uuid.UUID(match_id))
        match = tournament_match_service.get_match(match_id_obj)
    except ValueError:
        abort(404)

    tournament = _get_tournament_or_404(match.tournament_id)

    # Authorization: orgas of this tournament in any status, match
    # contestants only while the tournament is ONGOING.
    if not may_administrate_tournament(g.user, tournament.id):
        contestants = tournament_match_service.get_contestants_for_match(
            match_id_obj
        )
        role = tournament_match_service.get_user_match_role(
            match.tournament_id, g.user.id, contestants,
            match_confirmed=False,
        )
        if role.contestant is None:
            abort(403)

        if tournament.tournament_status != TournamentStatus.ONGOING:
            flash_error(gettext('Tournament is not in progress.'))
            return _redirect_to_match(match_id)

    form = MatchCommentForm(request.form)
    if not form.validate():
        flash_error(gettext('Invalid comment.'))
        return _redirect_to_match(match_id)

    result = tournament_match_service.add_comment(
        match_id_obj, g.user.id, form.comment.data.strip()
    )
    if result.is_err():
        flash_error(gettext(result.unwrap_err()))
    else:
        flash_success(gettext('Comment added.'))
    return _redirect_to_match(match_id)


# -------------------------------------------------------------------- #
# orga actions


def _get_orga_match_and_tournament_or_404(match_id):
    """Return the match and its tournament, which must belong to the
    current site's party.
    """
    try:
        match_id_obj = TournamentMatchID(uuid.UUID(str(match_id)))
        match = tournament_match_service.get_match(match_id_obj)
    except ValueError:
        abort(404)

    tournament = _get_tournament_or_404(match.tournament_id)

    return match, tournament


def _phase_lock_of(tournament, match):
    """Return `'final'` once a playoff result ends the release's undo."""
    if not (
        tournament.has_playoffs is True
        and tournament.playoff_released_at is not None
        and match.phase == 1
    ):
        return None
    progress = tournament_qualification_service.get_phase_two_progress(
        tournament.id
    )
    return 'final' if progress.has_result else 'released'


def _orga_results_editable(tournament: Tournament) -> bool:
    """Return `True` if an orga may change match results now."""
    return tournament.tournament_status == TournamentStatus.ONGOING


@blueprint.post('/orga/matches/<match_id>/confirm_with_scores')
@login_required
@scoped_orga_required
def orga_confirm_match_with_scores(match_id):
    """Set scores for all contestants and confirm the match."""
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    if not _orga_results_editable(tournament):
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match.id)

    contestants = tournament_match_service.get_contestants_for_match(match.id)

    parse_result = parse_submitted_contestant_scores(
        contestants,
        tournament,
        request.form,
        field_prefix='score_',
        allow_all_blank=False,
    )
    if parse_result.is_err():
        _keep_orga_input(match_id)
        flash_error(parse_result.unwrap_err())
        return _redirect_to_match(match_id)

    scores = parse_result.unwrap()
    comment = request.form.get('comment', '')

    match tournament_match_service.admin_set_and_confirm_match(
        match.id, g.user.id, scores, confirmation_comment=comment
    ):
        case Ok(_):
            flash_success(gettext('Match has been confirmed.'))
        case Err(error_message):
            _keep_orga_input(match_id)
            flash_error(
                gettext(
                    'Error confirming match: %(error)s',
                    error=gettext(error_message),
                )
            )

    return _redirect_to_match(match_id)


@blueprint.post('/orga/matches/<match_id>/unconfirm')
@login_required
@scoped_orga_required
def orga_unconfirm_match(match_id):
    """Unconfirm a match result."""
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    if not _orga_results_editable(tournament):
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match.id)

    if not match_uses_placements(tournament, match):
        flash_error(
            gettext(
                'Bracket matches are retracted in the result '
                'correction panel, which requires acknowledging the '
                'impact on downstream matches.'
            )
        )
        return _redirect_to_match(match.id)

    form = OrgaMatchUnconfirmForm(request.form)
    if not form.validate():
        flash_error(gettext('Reason cannot be empty.'))
        return _redirect_to_match(match_id)

    reason = form.reason.data.strip()
    if not reason:
        flash_error(gettext('Reason cannot be empty.'))
        return _redirect_to_match(match_id)

    match tournament_match_service.unconfirm_match(
        match.id, g.user.id, reason=reason
    ):
        case Ok(_):
            flash_success(gettext('Match has been unconfirmed.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Error unconfirming match: %(error)s',
                    error=gettext(_orga_coin_error(error_message)),
                )
            )

    return _redirect_to_match(match_id)


@blueprint.post('/orga/matches/<match_id>/correct_result')
@login_required
@scoped_orga_required
def orga_correct_match_result(match_id):
    """Correct a match result: retract it and optionally re-enter scores."""
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    if not _orga_results_editable(tournament):
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match.id)

    if match_uses_placements(tournament, match):
        flash_error(
            gettext(
                'Free-for-all matches are corrected by unconfirming '
                'them and re-entering the placements.'
            )
        )
        return _redirect_to_match(match.id)

    form = OrgaMatchCorrectionForm(request.form)
    if not form.validate():
        ruling_view_helpers.keep_correction_input(match.id, request.form)
        flash_error(gettext('Invalid input.'))
        return view_match(str(match.id))

    reason = form.reason.data.strip()
    ack_critical = bool(form.ack_critical.data)
    acknowledged_match_ids = parse_match_ids(
        request.form.get('ack_match_ids', '')
    )

    contestants = tournament_match_service.get_contestants_for_match(match.id)

    parse_result = parse_submitted_contestant_scores(
        contestants,
        tournament,
        request.form,
        field_prefix='corrected_score_',
        allow_all_blank=True,
    )
    if parse_result.is_err():
        ruling_view_helpers.keep_correction_input(match.id, request.form)
        flash_error(parse_result.unwrap_err())
        return view_match(str(match.id))

    corrected_scores = parse_result.unwrap() or None

    result = tournament_match_service.correct_match_result(
        match.id,
        g.user.id,
        reason=reason,
        corrected_scores=corrected_scores,
        ack_critical=ack_critical,
        acknowledged_match_ids=acknowledged_match_ids,
    )

    match result:
        case Ok((_, True)):
            flash_success(
                gettext(
                    'Match result has been corrected and the new scores confirmed.'
                )
            )
        case Ok(_):
            flash_success(gettext('Match result has been corrected.'))
        case Err(error_message):
            ruling_view_helpers.keep_correction_input(match.id, request.form)
            flash_error(
                gettext(
                    'Error correcting match result: %(error)s Nothing '
                    'was changed; the original result remains '
                    'confirmed.',
                    error=gettext(_orga_coin_error(error_message)),
                )
            )
            return view_match(str(match.id))

    return _redirect_to_match(match.id)


@blueprint.post('/orga/matches/<match_id>/submit_ffa_result')
@login_required
@scoped_orga_required
def orga_submit_ffa_result(match_id):
    """Set the placements of an FFA match and confirm them atomically.

    The admin blueprint keeps the two steps separate; this is the
    site-side orga surface only.
    """
    match, tournament = _get_orga_match_and_tournament_or_404(match_id)

    if not _orga_results_editable(tournament):
        flash_error(gettext('Tournament is not in progress.'))
        return _redirect_to_match(match.id)

    if not match_uses_placements(tournament, match):
        flash_error(gettext('Placements apply only to free-for-all matches.'))
        return _redirect_to_match(match.id)

    parse_result = parse_submitted_ffa_placements(request.form)
    if parse_result.is_err():
        _keep_orga_input(match_id)
        flash_error(parse_result.unwrap_err())
        return _redirect_to_match(match.id)

    comment = request.form.get('comment', '')

    match tournament_match_service.set_and_confirm_ffa_match(
        match.id,
        parse_result.unwrap(),
        g.user.id,
        confirmation_comment=comment,
    ):
        case Ok(_):
            flash_success(gettext('FFA match has been confirmed.'))
        case Err(error_message):
            _keep_orga_input(match_id)
            flash_error(
                gettext(
                    'Error confirming FFA match: %(error)s',
                    error=gettext(error_message),
                )
            )

    return _redirect_to_match(match.id)


# Other transitions, such as cancelling, are reserved for global admins.
_ORGA_TOURNAMENT_STATUS_ACTIONS = {
    'start': TournamentStatus.ONGOING,
    'pause': TournamentStatus.PAUSED,
    'resume': TournamentStatus.ONGOING,
    'complete': TournamentStatus.COMPLETED,
}


@blueprint.post('/orga/tournaments/<tournament_id>/<action>')
@login_required
@scoped_orga_required
def orga_change_tournament_status(tournament_id, action):
    """Start, pause, resume, or complete the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    new_status = _ORGA_TOURNAMENT_STATUS_ACTIONS.get(action)
    if new_status is None:
        abort(404)

    # Reopening a completed tournament is an admin-only correction of
    # an orga's own mistake, so it must not be reachable from here.
    # Without this the `resume` action would be exactly that: it maps
    # to ONGOING, and COMPLETED -> ONGOING is now a valid transition
    # (see _VALID_STATUS_TRANSITIONS). The template only offers
    # Resume on a PAUSED tournament, but this route is a plain POST.
    if tournament.tournament_status == TournamentStatus.COMPLETED:
        flash_error(
            gettext(
                'A completed tournament can only be reopened by an '
                'administrator.'
            )
        )
        return redirect_to('.view', tournament_id=tournament.id)

    # A start sends what the page showed; other changes check nothing.
    start_checks = (
        {
            'expected_generated_code': request.form.get(
                START_GENERATED_CODE_FIELD, ''
            ),
            'missing_confirmation': parse_missing_confirmation(request.form),
        }
        if new_status is TournamentStatus.ONGOING
        else {}
    )

    match tournament_service.change_status(
        tournament.id,
        new_status,
        g.user.id,
        confirm_generated_layout=bool(request.form.get(START_CONFIRM_FIELD)),
        allow_completed_reopen=False,
        ack_coin_conflicts=bool(request.form.get(START_COIN_ACK_FIELD)),
        ack_open_matches=bool(request.form.get(COMPLETE_ACK_FIELD)),
        **start_checks,
    ):
        case Ok((_, _event)):
            flash_success(
                gettext(
                    'Tournament status has been changed to "%(status)s".',
                    status=tournament_status_label(new_status),
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Status change failed: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/remove_missing')
@login_required
@scoped_orga_required
def orga_remove_missing_players(tournament_id):
    """Remove the listed players who are still missing."""
    tournament = _get_tournament_or_404(tournament_id)

    user_ids = parse_missing_user_ids(request.form.getlist('user_id'))
    if user_ids is None:
        abort(400)

    flashes = {
        'success': flash_success,
        'notice': flash_notice,
        'error': flash_error,
    }
    match tournament_start_check_service.remove_missing(
        tournament.id, user_ids, g.user
    ):
        case Err(error_message):
            flash_error(gettext(error_message))
        case Ok(outcome):
            for category, message in removal_messages(outcome):
                flashes[category](message)

    return redirect_to(
        '.orga_seeding'
        if request.form.get('return_to') == 'seeding'
        else '.view',
        tournament_id=tournament.id,
    )


@blueprint.get('/orga/tournaments/<tournament_id>/seeding')
@login_required
@scoped_orga_required
@templated('site/lan_tournament/seeding')
def orga_seeding(tournament_id):
    """Show the seeding board of the tournament to its orgas."""
    tournament = _get_tournament_or_404(tournament_id)
    target = request.args.get(
        'target', tournament_seeding_service.INITIAL_TARGET
    )

    match tournament_seeding_service.get_board(
        tournament.id, target, initiator_id=g.user.id
    ):
        case Err(tournament_seeding_service.ERR_NOT_OPEN_YET) if (
            target == tournament_seeding_service.INITIAL_TARGET
        ):
            board = None
        case Err(error_message):
            flash_error(gettext(error_message))
            return redirect_to('.view', tournament_id=tournament.id)
        case Ok(board):
            pass

    return {
        'tournament': tournament,
        'board': seeding_board_payload(board) if board is not None else None,
        'start_check': build_start_check(tournament),
        **seeding_audit_context(tournament.id, contestant_names(tournament.id)),
    }


@blueprint.post('/orga/tournaments/<tournament_id>/seeding/actions')
@login_required
@scoped_orga_required
def orga_seeding_action(tournament_id):
    """Apply one seeding action; answer JSON or redirect."""
    tournament = _get_tournament_or_404(tournament_id)
    json_wanted = wants_json(request)
    target = request.form.get(
        'target', tournament_seeding_service.INITIAL_TARGET
    )

    parsed = parse_seeding_action(request.form)
    if parsed is None:
        return _seeding_error(
            tournament,
            target,
            tournament_seeding_service.ERR_INVALID_CHANGE,
            422,
            json_wanted,
        )
    expected_version, action = parsed

    match tournament_seeding_service.apply_action(
        tournament.id,
        target,
        action,
        expected_version=expected_version,
        initiator_id=g.user.id,
    ):
        case Err(error_message):
            return _seeding_error(
                tournament,
                target,
                error_message,
                seeding_error_status(error_message),
                json_wanted,
            )
        case Ok(board):
            if json_wanted:
                return jsonify(board=seeding_board_payload(board))

    return redirect_to(
        '.orga_seeding', tournament_id=tournament.id, target=target
    )


@blueprint.post('/orga/tournaments/<tournament_id>/seeding/generate')
@login_required
@scoped_orga_required
def orga_seeding_generate(tournament_id):
    """Generate the bracket, groups or lobbies from the seeding."""
    tournament = _get_tournament_or_404(tournament_id)
    target = request.form.get(
        'target', tournament_seeding_service.INITIAL_TARGET
    )

    version = parse_int(request.form.get('version'))
    if version is None:
        flash_error(gettext(tournament_seeding_service.ERR_INVALID_CHANGE))
        return redirect_to(
            '.orga_seeding', tournament_id=tournament.id, target=target
        )

    match tournament_seeding_service.generate_from_seeding(
        tournament.id,
        target,
        expected_version=version,
        initiator_id=g.user.id,
    ):
        case Ok('completed'):
            flash_success(gettext('The tournament is complete. The lone survivor wins.'))
            return redirect_to('.bracket', tournament_id=tournament.id)
        case Ok(tournament_seeding_service.GENERATION_UNCHANGED):
            flash_notice(gettext(tournament_seeding_service.MSG_UNCHANGED))
        case Ok(match_count):
            flash_success(generation_flash(tournament, target, match_count))
        case Err(error_message):
            flash_error(gettext(_orga_coin_error(error_message)))

    return redirect_to(
        '.orga_seeding', tournament_id=tournament.id, target=target
    )


def _seeding_error(tournament, target, error_message, status, json_wanted):
    message = gettext(error_message)
    if json_wanted:
        return jsonify(error=message), status
    flash_error(message)
    return redirect_to(
        '.orga_seeding', tournament_id=tournament.id, target=target
    )


def _orga_qualification_payload(tournament, state, names):
    decisions = (
        tournament_qualification_repository.get_decisions_for_tournament(
            tournament.id
        )
    )
    user_ids = {b.decided_by for d in decisions.values() for b in d.blocks}
    if state.released_by is not None:
        user_ids.add(state.released_by)
    return serialize_qualification(
        state,
        names,
        qualification_strings(),
        tournament=tournament,
        decisions=decisions,
        users=user_service.get_users_indexed_by_id(user_ids),
        submitted_at=leaderboard_submission_times(tournament.id, state),
    )


@blueprint.get('/orga/tournaments/<tournament_id>/qualification')
@login_required
@scoped_orga_required
@templated('site/lan_tournament/qualification')
def orga_qualification(tournament_id):
    """Show who qualifies for the playoffs, the ties and the release."""
    tournament = _get_tournament_or_404(tournament_id)

    match tournament_qualification_service.get_qualification(tournament.id):
        case Err(error_message):
            flash_error(gettext(error_message))
            return redirect_to('.view', tournament_id=tournament.id)
        case Ok(state):
            pass

    names = contestant_names(tournament.id)
    board = playoff_board(state)
    release_open = playoff_release_open(tournament, state)

    return {
        'tournament': tournament,
        'qualification': _orga_qualification_payload(tournament, state, names),
        'playoff_version': (
            board.version if board is not None and release_open else None
        ),
        'playoff_release_open': release_open,
        'playoff_board': (
            seeding_board_payload(board) if board is not None else None
        ),
        **seeding_audit_context(tournament.id, names),
        'js_strings': qualification_js_strings(),
    }


@blueprint.post('/orga/tournaments/<tournament_id>/qualification/draft')
@login_required
@scoped_orga_required
def orga_qualification_draft_action(tournament_id):
    """Apply one seeding action to the playoff draft; answer JSON or redirect."""
    tournament = _get_tournament_or_404(tournament_id)
    json_wanted = wants_json(request)
    target = tournament_seeding_service.PLAYOFF_TARGET

    parsed = parse_seeding_action(request.form)
    if parsed is None:
        return _qualification_draft_error(
            tournament,
            tournament_seeding_service.ERR_INVALID_CHANGE,
            422,
            json_wanted,
        )
    expected_version, action = parsed

    before = tournament_seeding_service.get_board(tournament.id, target)
    match tournament_seeding_service.apply_action(
        tournament.id,
        target,
        action,
        expected_version=expected_version,
        initiator_id=g.user.id,
    ):
        case Err(error_message):
            return _qualification_draft_error(
                tournament,
                error_message,
                seeding_error_status(error_message),
                json_wanted,
            )
        case Ok(board):
            if json_wanted:
                return jsonify(board=seeding_board_payload(board))
            if isinstance(action, tournament_seeding_service.Separate):
                flash_success(
                    separation_message(
                        before.unwrap() if before.is_ok() else None, board
                    )
                )

    return redirect_to('.orga_qualification', tournament_id=tournament.id)


def _qualification_draft_error(tournament, error_message, status, json_wanted):
    message = gettext(error_message)
    if json_wanted:
        return jsonify(error=message), status
    flash_error(message)
    return redirect_to('.orga_qualification', tournament_id=tournament.id)


def _orga_qualification_outcome(
    tournament,
    result,
    success_message,
    json_wanted,
    *,
    back='.orga_qualification',
):
    """Answer a qualification action: JSON state, or flash and redirect."""
    match result:
        case Err(error_message):
            status = seeding_error_status(error_message)
            message = gettext(_orga_coin_error(error_message))
            if json_wanted:
                return jsonify(error=message), status
            flash_error(message)
        case Ok(_):
            if json_wanted:
                state = tournament_qualification_service.get_qualification(
                    tournament.id
                )
                payload = (
                    _orga_qualification_payload(
                        _get_tournament_or_404(tournament.id),
                        state.unwrap(),
                        contestant_names(tournament.id),
                    )
                    if state.is_ok()
                    else None
                )
                return jsonify(qualification=payload)
            flash_success(success_message)
    return redirect_to(back, tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/qualification/decisions')
@login_required
@scoped_orga_required
def orga_qualification_decide(tournament_id):
    """Save or withdraw an orga decision on a tie."""
    tournament = _get_tournament_or_404(tournament_id)
    json_wanted = wants_json(request)
    scope = request.form.get('scope', '').strip()
    action = request.form.get('action', '')
    back = '.bracket' if scope.startswith('ffa:') else '.orga_qualification'

    if action == 'save':
        result = tournament_qualification_service.save_decision(
            tournament.id,
            scope,
            request.form.getlist('order'),
            reason=request.form.get('reason', ''),
            initiator_id=g.user.id,
        )
        message = gettext('Orga decision saved.')
    elif action == 'withdraw':
        result = tournament_qualification_service.withdraw_decision(
            tournament.id,
            scope,
            contestant_ids=request.form.getlist('order'),
            reason=request.form.get('reason', ''),
            initiator_id=g.user.id,
        )
        message = gettext('Decision withdrawn.')
    else:
        result = Err(tournament_seeding_service.ERR_INVALID_CHANGE)
        message = ''

    return _orga_qualification_outcome(
        tournament, result, message, json_wanted, back=back
    )


@blueprint.post(
    '/orga/tournaments/<tournament_id>/qualification/draft/create'
)
@login_required
@scoped_orga_required
def orga_qualification_draft_create(tournament_id):
    """Create the playoff draft once the qualification is ready."""
    tournament = _get_tournament_or_404(tournament_id)

    result = tournament_seeding_service.ensure_playoff_draft(
        tournament.id, g.user.id
    )

    return _orga_qualification_outcome(
        tournament,
        result,
        gettext('Playoff draft created.'),
        wants_json(request),
    )


@blueprint.post('/orga/tournaments/<tournament_id>/qualification/release')
@login_required
@scoped_orga_required
def orga_qualification_release(tournament_id):
    """Release the playoffs from the playoff draft."""
    tournament = _get_tournament_or_404(tournament_id)
    json_wanted = wants_json(request)

    version = parse_int(request.form.get('version'))
    if version is None:
        result = Err(tournament_seeding_service.ERR_INVALID_CHANGE)
    else:
        result = tournament_qualification_service.release_playoffs(
            tournament.id, expected_version=version, initiator_id=g.user.id
        )
    if result.is_ok():
        message = ngettext(
            'Playoffs released with %(count)d match.',
            'Playoffs released with %(count)d matches.',
            result.unwrap(),
            count=result.unwrap(),
        )
    else:
        message = ''

    return _orga_qualification_outcome(tournament, result, message, json_wanted)


@blueprint.post('/orga/tournaments/<tournament_id>/qualification/unrelease')
@login_required
@scoped_orga_required
def orga_qualification_unrelease(tournament_id):
    """Take the release of the playoffs back, with a reason."""
    tournament = _get_tournament_or_404(tournament_id)

    result = tournament_qualification_service.unrelease_playoffs(
        tournament.id,
        reason=request.form.get('reason', ''),
        initiator_id=g.user.id,
    )

    return _orga_qualification_outcome(
        tournament,
        result,
        gettext('Release undone.'),
        wants_json(request),
    )


@blueprint.post('/orga/tournaments/<tournament_id>/leaderboard/close')
@login_required
@scoped_orga_required
def orga_leaderboard_close(tournament_id):
    """End the score phase of a highscore tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    result = tournament_score_service.close_leaderboard(
        tournament.id, initiator_id=g.user.id
    )

    return _orga_qualification_outcome(
        tournament,
        result,
        gettext('Qualification closed.'),
        wants_json(request),
    )


@blueprint.post('/orga/tournaments/<tournament_id>/leaderboard/reopen')
@login_required
@scoped_orga_required
def orga_leaderboard_reopen(tournament_id):
    """Reopen the score phase of a highscore tournament."""
    tournament = _get_tournament_or_404(tournament_id)
    result = tournament_score_service.reopen_leaderboard(
        tournament.id,
        reason=request.form.get('reason', ''),
        initiator_id=g.user.id,
    )
    return _orga_qualification_outcome(
        tournament,
        result,
        gettext('Qualification reopened.'),
        wants_json(request),
    )


@blueprint.post(
    '/orga/tournaments/<tournament_id>'
    '/highscore/submissions/<submission_id>/void'
)
@login_required
@scoped_orga_required
def orga_highscore_submission_void(tournament_id, submission_id):
    """Void a single highscore entry."""
    tournament = _get_tournament_or_404(tournament_id)
    try:
        parsed_submission_id = uuid.UUID(submission_id)
    except ValueError:
        abort(404)

    match tournament_score_service.void_score_submission(
        tournament.id,
        ScoreSubmissionID(parsed_submission_id),
        initiator_id=g.user.id,
        reason=request.form.get('reason', ''),
    ):
        case Ok(_):
            flash_success(gettext('The score entry has been voided.'))
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect_to('.highscore', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/advance_ffa_round')
@login_required
@scoped_orga_required
def orga_advance_ffa_round(tournament_id):
    """Draft the next FFA round and send the orga to its seeding.

    For double elimination, the ``pool`` form field selects the pool to
    advance (``WB`` or ``LB``). The lobbies are generated from the draft,
    never here.
    """
    tournament = _get_tournament_or_404(tournament_id)

    elimination_mode = ffa_elimination_mode(tournament)
    if elimination_mode is None:
        flash_error(gettext('This tournament is not a Free-for-All format.'))
        return redirect_to('.view', tournament_id=tournament.id)

    pool = None
    if elimination_mode == EliminationMode.DOUBLE_ELIMINATION:
        pool_value = request.form.get('pool', '').strip()
        if pool_value == 'WB':
            pool = Bracket.WINNERS
        elif pool_value == 'LB':
            pool = Bracket.LOSERS
        else:
            flash_error(gettext('Invalid pool parameter. Use WB or LB.'))
            return redirect_to('.bracket', tournament_id=tournament.id)

    match tournament_seeding_service.prepare_ffa_round_draft(
        tournament.id, pool=pool, initiator_id=g.user.id
    ):
        case Ok('completed'):
            flash_success(gettext('The tournament is complete. The lone survivor wins.'))
            return redirect_to('.bracket', tournament_id=tournament.id)
        case Ok(target):
            return redirect_to(
                '.orga_seeding', tournament_id=tournament.id, target=target
            )
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect_to('.bracket', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/generate_ffa_grand_final')
@login_required
@scoped_orga_required
def orga_generate_ffa_grand_final(tournament_id):
    """Generate the grand final of a double-elimination FFA phase."""
    tournament = _get_tournament_or_404(tournament_id)

    refusal = ffa_grand_final_refusal(tournament)
    if refusal is not None:
        flash_error(gettext(refusal))
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_match_service.generate_ffa_grand_final(
        tournament.id, initiator_id=g.user.id
    ):
        case Ok(match_count):
            flash_success(
                gettext(
                    'Grand Final generated with %(count)d group(s).',
                    count=match_count,
                )
            )
            return redirect_to('.bracket', tournament_id=tournament.id)
        case Err(error_message):
            flash_error(
                gettext(
                    'Grand Final generation failed: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/waitlist/<entry_id>/promote')
@login_required
@scoped_orga_required
def orga_promote_waitlist_entry(tournament_id, entry_id):
    """Move a waitlist entry up into a free place."""
    tournament = _get_tournament_or_404(tournament_id)
    entry_uuid = _parse_waitlist_entry_id_or_404(entry_id)

    if (
        tournament_waitlist_repository.find_open_entry(
            tournament.id, entry_uuid
        )
        is None
    ):
        abort(404)

    # The reason is optional here, unlike for the other waitlist actions.
    form = SubstituteOptionalReasonForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_waitlist_service.admin_promote_entry(
        tournament.id,
        entry_uuid,
        reason=(form.reason.data or '').strip() or None,
        initiator=g.user,
    ):
        case Ok(_):
            flash_success(gettext('The entry has moved up from the waitlist.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not move the entry up: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post(
    '/orga/tournaments/<tournament_id>/waitlist/<entry_id>/prioritize'
)
@login_required
@scoped_orga_required
def orga_prioritize_waitlist_entry(tournament_id, entry_id):
    """Move a waitlist entry to the head of the queue."""
    tournament = _get_tournament_or_404(tournament_id)
    entry_uuid = _parse_waitlist_entry_id_or_404(entry_id)

    reason = _orga_waitlist_reason_or_flash(
        OrgaWaitlistActionForm(request.form)
    )
    if reason is None:
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_waitlist_service.admin_prioritize_entry(
        tournament.id, entry_uuid, reason=reason, initiator=g.user
    ):
        case Ok(entry) if entry.closed_at is not None:
            flash_success(
                gettext(
                    'Waitlist entry has been moved to the head of the queue'
                    ' and took a free place.'
                )
            )
        case Ok(_):
            flash_success(
                gettext(
                    'Waitlist entry has been moved to the head of the queue.'
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not move the waitlist entry: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/waitlist/<entry_id>/remove')
@login_required
@scoped_orga_required
def orga_remove_waitlist_entry(tournament_id, entry_id):
    """Remove a waitlist entry from the queue."""
    tournament = _get_tournament_or_404(tournament_id)
    entry_uuid = _parse_waitlist_entry_id_or_404(entry_id)

    reason = _orga_waitlist_reason_or_flash(
        OrgaWaitlistActionForm(request.form)
    )
    if reason is None:
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_waitlist_service.admin_remove_entry(
        tournament.id, entry_uuid, reason=reason, initiator=g.user
    ):
        case Ok(_):
            flash_success(gettext('Waitlist entry has been removed.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not remove the waitlist entry: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


def _parse_waitlist_entry_id_or_404(entry_id) -> WaitlistEntryID:
    try:
        return WaitlistEntryID(uuid.UUID(entry_id))
    except ValueError:
        abort(404)


def _orga_waitlist_reason_or_flash(form) -> str | None:
    """Return the stripped reason, or flash the form error."""
    if form.validate():
        return form.reason.data.strip()

    if not (form.reason.data or '').strip():
        flash_error(
            gettext(tournament_waitlist_service.WAITLIST_REASON_REQUIRED_ERROR)
        )
    else:
        flash_error(str(form.reason.errors[0]))
    return None


@blueprint.post(
    '/orga/tournaments/<tournament_id>/substitutions/<substitution_id>/approve'
)
@login_required
@scoped_orga_required
def orga_approve_substitution(tournament_id, substitution_id):
    """Approve an accepted substitute request."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)

    form = SubstituteOptionalReasonForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_substitute_service.approve_substitution(
        tournament.id,
        substitution_uuid,
        reviewer=g.user,
        reason=(form.reason.data or '').strip() or None,
    ):
        case Ok(_substitution):
            flash_success(gettext('The substitution has been approved.'))
        case Err(error_message):
            flash_error(
                substitution_approval_refusal(
                    tournament.id, substitution_uuid, error_message
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post(
    '/orga/tournaments/<tournament_id>/substitutions/<substitution_id>/reject'
)
@login_required
@scoped_orga_required
def orga_reject_substitution(tournament_id, substitution_id):
    """Reject an open substitute request or offer."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)

    form = SubstituteReasonForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_substitute_service.reject_substitution(
        tournament.id,
        substitution_uuid,
        reviewer=g.user,
        reason=form.reason.data.strip(),
    ):
        case Ok(_substitution):
            flash_success(gettext('The substitution has been rejected.'))
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not reject the substitution: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post(
    '/orga/tournaments/<tournament_id>/substitutions/<substitution_id>/return'
)
@login_required
@scoped_orga_required
def orga_return_original(tournament_id, substitution_id):
    """Bring the original player back into the team."""
    tournament = _get_tournament_or_404(tournament_id)
    substitution_uuid = _parse_substitution_id_or_404(substitution_id)

    form = SubstituteReasonForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view', tournament_id=tournament.id)

    match tournament_substitute_service.return_original(
        tournament.id,
        substitution_uuid,
        initiator=g.user,
        reason=form.reason.data.strip(),
    ):
        case Ok(_substitution):
            flash_success(
                gettext('The original player has returned to the team.')
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not return the original player: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.post('/orga/tournaments/<tournament_id>/substitutions/insert')
@login_required
@scoped_orga_required
def orga_insert_substitute(tournament_id):
    """Offer a team member's place to a player."""
    tournament = _get_tournament_or_404(tournament_id)

    form = SubstituteInsertForm(request.form)
    if not form.validate():
        _flash_substitution_form_error(form)
        return redirect_to('.view', tournament_id=tournament.id)

    resolved = _resolve_substitution_target(form)
    if resolved.is_err():
        flash_error(
            gettext(
                'Could not insert the substitute: %(error)s',
                error=gettext(resolved.unwrap_err()),
            )
        )
        return redirect_to('.view', tournament_id=tournament.id)
    outgoing_participant_id, candidate = resolved.unwrap()

    match tournament_substitute_service.admin_insert_substitute(
        tournament.id,
        outgoing_participant_id=outgoing_participant_id,
        candidate_user_id=candidate.id,
        initiator=g.user,
        reason=form.reason.data.strip(),
    ):
        case Ok(_substitution):
            flash_success(
                gettext(
                    'A substitute offer has been sent to %(name)s.',
                    name=candidate.screen_name,
                )
            )
        case Err(error_message):
            flash_error(
                gettext(
                    'Could not insert the substitute: %(error)s',
                    error=gettext(error_message),
                )
            )

    return redirect_to('.view', tournament_id=tournament.id)


@blueprint.get('/<tournament_id>/bracket')
@templated
def bracket(tournament_id):
    """Show tournament bracket visualization."""
    tournament = _get_tournament_or_404(tournament_id)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    live_check = _tournament_live_check(tournament)

    may_administrate = may_administrate_tournament(g.user, tournament.id)

    match_data, readiness_by_match_id = _site_match_projections(tournament)
    all_contestants = [entry['contestants'] for entry in match_data]
    live_by_match_id = build_live_scores(
        [tournament], [entry['match'] for entry in match_data]
    )

    # Fetch participants once, share across both helpers.
    participants = (
        tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    )

    teams_by_id, participants_by_id = build_contestant_name_lookups(
        tournament.id, all_contestants, participants=participants
    )

    seats_by_user_id, team_members_by_team_id = build_hover_lookups(
        tournament,
        participants_by_id,
        teams_by_id,
        tournament.party_id,
        participants=participants,
    )

    own_entrant_id = _own_entrant_id(participants)

    # Tag matches that have pending feeders so the noscript template
    # can distinguish them from true structural defwins (bye matches).
    feed_counts = compute_feed_counts(match_data)
    for entry in match_data:
        m = entry['match']
        entry['has_pending_feeder'] = (
            feed_counts.get(str(m.id), 0) > 0
            and len(entry['contestants']) <= 1
            and not m.confirmed_by
        )

    # Playoff tournaments: the phase switch, group tables and waiting
    # state. Only what a participant may see goes into this context.
    phase_view = None
    waiting_reason = None
    rankings = None
    origin_labels: dict[str, str] = {}
    playoff_match_data = []
    playoff_matches = []
    playoff_lobby_rounds = []
    if tournament.has_playoffs:
        match tournament_qualification_service.get_qualification(tournament.id):
            case Ok(state) if state.source in ('groups', 'leaderboard'):
                rankings = participant_rankings(
                    state,
                    contestant_names(tournament.id),
                    qualification_strings(),
                    tournament,
                )
                waiting_reason = playoff_waiting_reason(state, tournament)
                origin_labels = playoff_origin_labels(state)
                released = state.released_at is not None
                phase_view = {'1': 1, '2': 2}.get(
                    request.args.get('phase', ''), 2 if released else 1
                )
                playoff_match_data = [
                    entry for entry in match_data if entry['match'].phase == 2
                ]
            case _:
                pass

    # Bracket serialization for client-side rendering (SE/DE only).
    bracket_json = None
    if phase_view is not None:
        playoff_elimination_mode = tournament.playoff_elimination_mode
        if (
            playoff_match_data
            and tournament.playoff_game_format != GameFormat.FREE_FOR_ALL
            and playoff_elimination_mode
            in (
                EliminationMode.SINGLE_ELIMINATION,
                EliminationMode.DOUBLE_ELIMINATION,
            )
        ):
            from flask import url_for as flask_url_for

            bracket_json = serialize_bracket_json(
                tournament,
                playoff_match_data,
                teams_by_id,
                participants_by_id,
                seats_by_user_id,
                team_members_by_team_id,
                url_builder=lambda m: flask_url_for(
                    '.view_match',
                    tournament_id=tournament.id,
                    match_id=m.id,
                ),
                origin_labels=origin_labels,
                readiness_by_match_id=readiness_by_match_id,
                live_by_match_id=live_by_match_id,
            )
    elif tournament.elimination_mode in (
        EliminationMode.SINGLE_ELIMINATION,
        EliminationMode.DOUBLE_ELIMINATION,
    ):
        from flask import url_for as flask_url_for

        bracket_json = serialize_bracket_json(
            tournament,
            match_data,
            teams_by_id,
            participants_by_id,
            seats_by_user_id,
            team_members_by_team_id,
            url_builder=lambda m: flask_url_for(
                '.view_match',
                tournament_id=tournament.id,
                match_id=m.id,
            ),
            readiness_by_match_id=readiness_by_match_id,
            live_by_match_id=live_by_match_id,
        )

    # Round-robin: compute standings table.
    standings = None
    rr_disqualified_ids: set[str] = set()
    if (
        phase_view is None
        and tournament.elimination_mode == EliminationMode.ROUND_ROBIN
    ):
        rr_disqualified_ids = (
            tournament_service.get_disqualified_contestant_ids(tournament)
        )
        standings = build_round_robin_standings(
            match_data, disqualified_ids=rr_disqualified_ids
        )

    # FFA: compute cumulative standings with per-round breakdown.
    ffa_standings = None
    if phase_view is None and tournament.game_format == GameFormat.FREE_FOR_ALL:
        ffa_standings = build_ffa_standings(
            match_data,
            disqualified_ids=tournament_service.get_disqualified_contestant_ids(
                tournament
            ),
        )
    elif (
        phase_view == 2
        and tournament.playoff_game_format == GameFormat.FREE_FOR_ALL
    ):
        ffa_standings = build_ffa_standings(
            playoff_match_data,
            disqualified_ids=tournament_service.get_disqualified_contestant_ids(
                tournament
            ),
        )
        playoff_lobby_rounds = _playoff_lobby_rounds(
            playoff_match_data, teams_by_id, participants_by_id
        )

    if phase_view == 2 and bracket_json is not None:
        labels = phase_match_labels(
            tournament, [e['match'] for e in match_data]
        )
        playoff_matches = _playoff_match_rows(
            sorted(
                match_data,
                key=lambda e: (
                    e['match'].phase != 2,
                    e['match'].group_order or 0,
                ),
            ),
            labels,
            teams_by_id,
            participants_by_id,
        )

    return {
        'tournament': tournament,
        'match_data': match_data,
        'standings': standings,
        'rr_disqualified_ids': rr_disqualified_ids,
        'ffa_standings': ffa_standings,
        'bracket_json': bracket_json,
        'own_entrant_id': own_entrant_id,
        'entrants': _bracket_entrants(tournament, participants),
        'readiness_by_match_id': readiness_by_match_id,
        'teams_by_id': teams_by_id,
        'participants_by_id': participants_by_id,
        'seats_by_user_id': seats_by_user_id,
        'team_members_by_team_id': team_members_by_team_id,
        'phase_view': phase_view,
        'waiting_reason': waiting_reason,
        'rankings': rankings,
        'playoff_matches': playoff_matches,
        'playoff_lobby_rounds': playoff_lobby_rounds,
        'active_tab': 'bracket',
        'live_check': live_check,
        'ffa_cut_ties': (
            ffa_cut_ties_payload(tournament.id) if may_administrate else []
        ),
        'winner_tie': (
            plain_round_robin_winner_tie(tournament)
            if may_administrate
            and phase_view is None
            and tournament.tournament_status is TournamentStatus.ONGOING
            else None
        ),
        'js_strings': qualification_js_strings(),
    }


def _bracket_entrants(tournament, participants) -> list[dict]:
    """Return all entrants in sign-up order; only solo entrants have a seat."""
    contestant_type = tournament_domain_service.derive_contestant_type(
        tournament.contestant_type,
        tournament.max_players_in_team,
        tournament.min_players_in_team,
    )
    if contestant_type == ContestantType.TEAM:
        return [
            {'id': str(team.id), 'name': team.name, 'seat': None}
            for team in tournament_team_service.get_teams_for_tournament(
                tournament.id
            )
        ]

    if not participants:
        return []

    user_ids = {p.user_id for p in participants}
    users_by_id = user_service.get_users_indexed_by_id(user_ids)
    seats_by_user_id = build_seat_lookup(user_ids, tournament.party_id)
    return [
        {
            'id': str(p.id),
            'name': user.screen_name or gettext('Unknown'),
            'seat': seats_by_user_id.get(p.user_id),
        }
        for p in participants
        if (user := users_by_id.get(p.user_id))
    ]


def _contestant_names_of(contestants, teams_by_id, participants_by_id):
    return sorted(
        (
            _resolve_contestant_name(c, teams_by_id, participants_by_id)
            for c in contestants
            if c.team_id or c.participant_id
        ),
        key=str.casefold,
    )


_LOBBY_POOL_ORDER = {'WB': 0, 'LB': 1, 'GF': 2}


def _playoff_lobby_rounds(match_data, teams_by_id, participants_by_id):
    """Return the phase-2 FFA lobbies by pool and round, members by name.

    Names are sorted, so the order of a lobby never tells a seed. A
    double-elimination tournament has a section per pool and round; the
    grand final has no round number.
    """

    def pool_of(match):
        return match.bracket.value if match.bracket else None

    groups: dict[tuple[str | None, int], list[dict]] = {}
    for entry in sorted(
        match_data,
        key=lambda e: (
            _LOBBY_POOL_ORDER.get(pool_of(e['match']), 0),
            e['match'].round or 0,
            e['match'].group_order or 0,
        ),
    ):
        match = entry['match']
        groups.setdefault((pool_of(match), match.round or 0), []).append(
            {
                'names': _contestant_names_of(
                    entry['contestants'], teams_by_id, participants_by_id
                ),
                'confirmed': match.confirmed_by is not None,
                'match_id': match.id,
            }
        )

    pool_labels = {
        'WB': gettext('Winners Pool'),
        'LB': gettext('Losers Pool'),
        'GF': gettext('Grand Final'),
    }
    rounds_seen: dict[str | None, int] = {}
    sections = []
    for (pool, _round), lobbies in groups.items():
        rounds_seen[pool] = rounds_seen.get(pool, 0) + 1
        sections.append(
            {
                'pool': pool_labels.get(pool),
                'number': None if pool == 'GF' else rounds_seen[pool],
                'lobbies': lobbies,
            }
        )
    return sections


def _playoff_match_rows(match_data, labels, teams_by_id, participants_by_id):
    """Return one row per match with its phase label, for the list."""
    rows = []
    for entry in match_data:
        match = entry['match']
        contestants = entry['contestants']
        real = [c for c in contestants if c.team_id or c.participant_id]
        confirmed = match.confirmed_by is not None
        result = entry.get('result')
        rows.append(
            {
                'label': labels.get(str(match.id), ''),
                'names': [
                    _resolve_contestant_name(c, teams_by_id, participants_by_id)
                    for c in real
                ],
                'score': (
                    result.word
                    if result is not None and result.is_ruled
                    else ':'.join(str(c.score) for c in real)
                    if confirmed and len(real) == 2
                    else None
                ),
                'result_status': result.status if result is not None else None,
                'status': (
                    'confirmed'
                    if confirmed
                    else 'ready'
                    if len(real) >= 2
                    else 'pending'
                ),
                'match_id': match.id,
            }
        )
    return rows


# -------------------------------------------------------------------- #
# highscore


@blueprint.get('/<tournament_id>/highscore')
@templated
def highscore(tournament_id, erroneous_form=None):
    """Show highscore leaderboard for the tournament."""
    tournament = _get_tournament_or_404(tournament_id)

    # Only HIGHSCORE tournaments have a leaderboard.
    if tournament.game_format != GameFormat.HIGHSCORE:
        abort(404)

    # Hide drafts from site visitors.
    if (
        tournament.tournament_status
        and tournament.tournament_status == TournamentStatus.DRAFT
    ):
        abort(404)

    live_check = _tournament_live_check(
        tournament, page_endpoint='.highscore'
    )

    party = party_service.get_party(tournament.party_id)

    leaderboard = []
    result = tournament_score_service.get_leaderboard(tournament.id)
    match result:
        case Ok(entries):
            leaderboard = entries
        case Err(e):
            flash_error(gettext(e))

    # Build name lookups for contestants.
    teams_by_id = {}
    participants_by_id = {}

    if tournament.contestant_type == ContestantType.TEAM:
        teams = tournament_team_service.get_teams_for_tournament(tournament.id)
        teams_by_id = {t.id: t for t in teams}
    else:
        participants = (
            tournament_participant_service.get_participants_for_tournament(
                tournament.id
            )
        )
        user_ids = {p.user_id for p in participants}
        users_by_id = user_service.get_users_indexed_by_id(user_ids)
        participants_by_id = {
            p.id: users_by_id[p.user_id]
            for p in participants
            if p.user_id in users_by_id and p.removed_at is None
        }

    disqualified_ids = tournament_service.get_disqualified_contestant_ids(
        tournament
    )
    if disqualified_ids:
        leaderboard = order_leaderboard(leaderboard, disqualified_ids)
    teams_by_id, participants_by_id = add_removed_names(
        tournament.id, leaderboard, teams_by_id, participants_by_id
    )

    rankings = None
    playoff_lobby_rounds = []
    if tournament.has_playoffs:
        match tournament_qualification_service.get_qualification(tournament.id):
            case Ok(state) if state.source in ('groups', 'leaderboard'):
                rankings = participant_rankings(
                    state,
                    contestant_names(tournament.id),
                    qualification_strings(),
                    tournament,
                )
                if (
                    state.released_at is not None
                    and tournament.playoff_game_format
                    == GameFormat.FREE_FOR_ALL
                ):
                    playoff_lobby_rounds = _released_lobby_rounds(tournament)
            case _:
                pass

    form = erroneous_form if erroneous_form else HighscoreSubmitForm()

    return {
        'party': party,
        'tournament': tournament,
        'leaderboard': leaderboard,
        'disqualified_ids': disqualified_ids,
        'participants_by_id': participants_by_id,
        'teams_by_id': teams_by_id,
        'rankings': rankings,
        'playoff_lobby_rounds': playoff_lobby_rounds,
        'can_submit': g.user.authenticated
        and tournament_score_service.can_submit_score(tournament, g.user.id),
        'active_tab': 'highscore',
        'form': form,
        'live_check': live_check,
        **(
            score_entries_context(tournament)
            if may_administrate_tournament(g.user, tournament.id)
            else {}
        ),
    }


def _released_lobby_rounds(tournament):
    """Return the phase-2 FFA lobbies of a released tournament."""
    matches = tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )
    contestants_by_match = (
        tournament_match_service.get_contestants_for_tournament(tournament.id)
    )
    playoff_match_data = [
        {'match': m, 'contestants': contestants_by_match.get(m.id, [])}
        for m in matches
        if m.phase == 2
    ]
    teams_by_id, participants_by_id = build_contestant_name_lookups(
        tournament.id, [e['contestants'] for e in playoff_match_data]
    )
    return _playoff_lobby_rounds(
        playoff_match_data, teams_by_id, participants_by_id
    )


@blueprint.post('/<tournament_id>/highscore/submit')
@login_required
def highscore_submit(tournament_id):
    """Submit the current user's own score to the highscore leaderboard."""
    tournament = _get_tournament_or_404(tournament_id)
    if tournament.game_format != GameFormat.HIGHSCORE:
        abort(404)
    if tournament.tournament_status not in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.ONGOING,
    ):
        flash_error(gettext('Tournament is not accepting score submissions.'))
        return redirect_to('.highscore', tournament_id=tournament_id)

    form = HighscoreSubmitForm(request.form)
    if not form.validate():
        return highscore(tournament_id, form)

    score = form.score.data
    note = form.note.data.strip() if form.note.data else None

    result = tournament_score_service.submit_score_by_participant(
        tournament.id, g.user.id, score, note=note
    )
    match result:
        case Ok(_):
            flash_success(gettext('Score submitted.'))
        case Err(error_message):
            flash_error(gettext(error_message))
    return redirect_to('.highscore', tournament_id=tournament_id)


# -------------------------------------------------------------------- #
# tournament requests


@blueprint.get('/requests/propose')
@login_required
@templated
def propose_form(erroneous_form=None):
    """Show the form to propose a new tournament."""
    party = _get_current_party_or_404()

    form = erroneous_form if erroneous_form else TournamentProposeForm()
    form.set_format_choices()

    return {
        'mode': 'create',
        'form': form,
        'party': party,
        'party_capacity': party.max_ticket_quantity,
        'tournament_request': None,
        'history': None,
        'has_ticket': ticket_service.uses_any_ticket_for_party(
            g.user.id, party.id
        ),
    }


@blueprint.post('/requests/propose')
@login_required
def propose():
    """Submit a new tournament request."""
    party = _get_current_party_or_404()

    form = TournamentProposeForm(request.form)
    form.set_format_choices()

    has_ticket = ticket_service.uses_any_ticket_for_party(g.user.id, party.id)
    if not has_ticket:
        flash_error(
            gettext(
                'You must have a valid ticket for this party to propose '
                'a tournament.'
            )
        )
        return propose_form(form)

    if not form.validate():
        return propose_form(form)

    try:
        game_format = GameFormat(form.game_format.data)
        elimination_mode = EliminationMode(form.elimination_mode.data)
    except ValueError:
        flash_error(
            gettext('Invalid game format or elimination mode selected.')
        )
        return propose_form(form)

    special_rules = tournament_request_domain_service.normalize_optional_text(
        form.special_rules.data
    )
    notes = tournament_request_domain_service.normalize_optional_text(
        form.notes.data
    )
    desired_template = (
        tournament_request_domain_service.normalize_optional_text(
            form.desired_template.data
        )
    )

    match tournament_request_service.submit_request(
        party.id,
        g.user.id,
        party_capacity=party.max_ticket_quantity,
        name=form.name.data.strip(),
        game=form.game.data.strip(),
        game_format=game_format,
        elimination_mode=elimination_mode,
        team_size=form.team_size.data,
        participant_limit=form.participant_limit.data,
        preferred_start_time=to_utc(form.preferred_start_time.data),
        preferred_end_time=to_utc(form.preferred_end_time.data),
        description=form.description.data.strip(),
        special_rules=special_rules,
        notes=notes,
        desired_template=desired_template,
    ):
        case Ok((tournament_request, _event)):
            flash_success(
                gettext(
                    'Tournament request "%(name)s" has been submitted.',
                    name=tournament_request.name,
                )
            )
            return redirect_to('.my_requests')
        case Err(error_message):
            flash_error(gettext(error_message))
            return propose_form(form)


def _signup_counts(
    tournaments,
    participant_counts: dict[TournamentID, int],
    team_counts: dict[TournamentID, int],
) -> dict[TournamentID, tuple[int, int | None]]:
    """Map each tournament to its signup count and limit."""
    signup_counts = {}
    for tournament in tournaments:
        if tournament.contestant_type == ContestantType.TEAM:
            count = team_counts.get(tournament.id, 0)
            limit = tournament.max_teams
        else:
            count = participant_counts.get(tournament.id, 0)
            limit = tournament.max_players
        signup_counts[tournament.id] = (count, limit)
    return signup_counts


_REASON_LEAD_ABBREVIATIONS = (
    'z.',
    'u.',
    'z. B.',
    'z.B.',
    'u. a.',
    'u.a.',
    'd. h.',
    'ca.',
    'max.',
    'min.',
    'inkl.',
    'bzw.',
    'usw.',
    'Nr.',
    'evtl.',
    'ggf.',
)

# A sentence ends at `.!?` and whitespace before a capital, unless an ordinal
# or an abbreviation precedes it.
_REASON_LEAD_SPLIT = re.compile(
    r'(?<!\d\.)'
    + ''.join(
        rf'(?<!(?i:\b{re.escape(a)}))' for a in _REASON_LEAD_ABBREVIATIONS
    )
    + r'(?<=[.!?])\s+(?=["„»(]?[A-ZÄÖÜ])'
)


def _split_reason_lead(reason: str) -> tuple[str, bool]:
    """Return the first sentence of `reason` and whether more follows."""
    lead, *rest = _REASON_LEAD_SPLIT.split(reason.strip(), maxsplit=1)
    return lead, bool(rest)


@blueprint.get('/requests')
@login_required
@templated
def my_requests():
    """Show the current user's own tournament requests for this party."""
    party = _get_current_party_or_404()

    requests = tournament_request_service.get_visible_requests_for_user(
        party.id, g.user.id, is_admin=False
    )

    status_counts = {status.value: 0 for status in TournamentRequestStatus}
    for tournament_request in requests:
        status_counts[tournament_request.status.value] += 1

    open_requests = sorted(
        (
            r
            for r in requests
            if r.status
            in (
                TournamentRequestStatus.submitted,
                TournamentRequestStatus.accepted,
            )
        ),
        key=lambda r: (r.status != TournamentRequestStatus.submitted, r.number),
    )
    archived_requests = [
        r
        for r in requests
        if r.status
        in (
            TournamentRequestStatus.rejected,
            TournamentRequestStatus.withdrawn,
        )
    ]
    live_requests = [
        r
        for r in requests
        if r.status == TournamentRequestStatus.tournament_created
    ]

    tournaments_by_request_id = {}
    tournament_ids = []
    for tournament_request in live_requests:
        if tournament_request.created_tournament_id is None:
            continue
        tournament = tournament_service.find_tournament(
            tournament_request.created_tournament_id
        )
        if tournament is not None:
            tournaments_by_request_id[tournament_request.id] = tournament
            tournament_ids.append(tournament.id)

    participant_counts = (
        tournament_service.get_participant_counts_for_tournaments(
            tournament_ids
        )
    )
    team_counts = tournament_team_service.get_team_counts_for_tournaments(
        [
            tournament.id
            for tournament in tournaments_by_request_id.values()
            if tournament.contestant_type == ContestantType.TEAM
        ]
    )

    reason_leads_by_request_id = {
        tournament_request.id: _split_reason_lead(
            tournament_request.rejection_reason
        )
        for tournament_request in archived_requests
        if tournament_request.status == TournamentRequestStatus.rejected
        and tournament_request.rejection_reason
        and tournament_request.rejection_reason.strip()
    }

    # Site `view` 404s DRAFT tournaments for everyone, proposer included;
    # my_requests must not link to one it would only 404 on.
    draft_tournament_ids = {
        tournament.id
        for tournament in tournaments_by_request_id.values()
        if tournament.tournament_status == TournamentStatus.DRAFT
    }

    orga_tournament_ids = {
        tournament.id
        for tournament in tournaments_by_request_id.values()
        if tournament_orga_service.is_orga_for_tournament(
            g.user.id, tournament.id
        )
    }

    # The "waiting for the orga" hint needs an elapsed *calendar* day
    # count in the display timezone, not "under 24h" -- a request
    # submitted yesterday at 23:00 local and viewed today at 01:00
    # local is 1 day, not "today", even though under two hours have
    # passed. There is no such filter available to the plain-Jinja
    # template, so it is computed here instead.
    today_local = to_user_timezone(datetime.now(UTC)).date()
    waiting_days_by_request_id = {
        tournament_request.id: max(
            (
                today_local
                - to_user_timezone(
                    tournament_request_domain_service.normalize_datetime_to_utc(
                        tournament_request.created_at
                    )
                ).date()
            ).days,
            0,
        )
        for tournament_request in open_requests
        if tournament_request.status == TournamentRequestStatus.submitted
    }

    return {
        'requests': requests,
        'status_counts': status_counts,
        'open_requests': open_requests,
        'archived_requests': archived_requests,
        'live_requests': live_requests,
        'tournaments_by_request_id': tournaments_by_request_id,
        'participant_counts': participant_counts,
        'signup_counts': _signup_counts(
            tournaments_by_request_id.values(),
            participant_counts,
            team_counts,
        ),
        'reason_leads_by_request_id': reason_leads_by_request_id,
        'draft_tournament_ids': draft_tournament_ids,
        'orga_tournament_ids': orga_tournament_ids,
        'waiting_days_by_request_id': waiting_days_by_request_id,
    }


@blueprint.get('/requests/<request_id>/update')
@login_required
@templated('site/lan_tournament/propose_form')
def update_request_form(request_id, erroneous_form=None):
    """Show the form to edit an open tournament request.

    Renders the frozen, read-only variant instead once the request is
    no longer editable.
    """
    party = _get_current_party_or_404()
    tournament_request = _get_own_request_or_404(party, request_id)

    history = tournament_request_service.get_request_history(
        tournament_request.id
    )

    if not tournament_request.is_editable:
        created_tournament = None
        if tournament_request.created_tournament_id is not None:
            created_tournament = tournament_service.find_tournament(
                tournament_request.created_tournament_id
            )

        return {
            'mode': 'frozen',
            'tournament_request': tournament_request,
            'created_tournament': created_tournament,
            'elimination_mode_label': elimination_mode_label(
                tournament_request.elimination_mode
            ),
            'format_label': game_format_label(tournament_request.game_format),
            'request_mode_label': request_mode_label(
                tournament_request.elimination_mode
            ),
            'party': party,
            'party_capacity': party.max_ticket_quantity,
            'history': history,
            'form': None,
        }

    if erroneous_form is not None:
        form = erroneous_form
    else:
        form = TournamentProposeForm(
            data={
                'name': tournament_request.name,
                'game': tournament_request.game,
                'game_format': tournament_request.game_format.value,
                'elimination_mode': (
                    tournament_request.elimination_mode.value
                ),
                'team_size': tournament_request.team_size,
                'participant_limit': tournament_request.participant_limit,
                'preferred_start_time': to_user_timezone(
                    tournament_request.preferred_start_time
                ),
                'preferred_end_time': to_user_timezone(
                    tournament_request.preferred_end_time
                ),
                'description': tournament_request.description,
                'special_rules': tournament_request.special_rules or '',
                'notes': tournament_request.notes or '',
                'desired_template': (
                    tournament_request.desired_template or ''
                ),
            }
        )
    form.set_format_choices()

    return {
        'mode': 'edit',
        'tournament_request': tournament_request,
        'form': form,
        'party': party,
        'party_capacity': party.max_ticket_quantity,
        'history': history,
        'latest_changes': _latest_request_changes(history),
    }


_REQUEST_DATETIME_FIELDS = frozenset(
    {'preferred_start_time', 'preferred_end_time'}
)


def _latest_request_changes(history) -> dict[str, str]:
    """Map each field of the newest edit to its previous display value."""
    for entry in reversed(history):
        if entry.event_type != 'tournament-request-edited':
            continue

        previous_values = (entry.data or {}).get('previous_values')
        if not isinstance(previous_values, dict):
            return {}

        return {
            field: _previous_value_label(field, value)
            for field, value in previous_values.items()
        }

    return {}


def _previous_value_label(field: str, value: object) -> str:
    """Return a logged previous value the way the edit form shows it."""
    if value is None:
        return '\N{EM DASH}'

    if isinstance(value, str):
        try:
            if field in _REQUEST_DATETIME_FIELDS:
                moment = to_user_timezone(datetime.fromisoformat(value))
                return moment.strftime('%d.%m. %H:%M')
            if field == 'game_format':
                return game_format_label(GameFormat[value])
            if field == 'elimination_mode':
                return request_mode_label(EliminationMode[value])
        except (KeyError, ValueError):
            pass

    return str(value)


@blueprint.post('/requests/<request_id>/update')
@login_required
def update_request(request_id):
    """Update an open tournament request."""
    party = _get_current_party_or_404()
    tournament_request = _get_own_request_or_404(party, request_id)

    if not tournament_request.is_editable:
        flash_error(gettext('This request can no longer be edited.'))
        return redirect_to('.my_requests')

    form = TournamentProposeForm(request.form)
    form.set_format_choices()

    if not form.validate():
        return update_request_form(request_id, form)

    try:
        game_format = GameFormat(form.game_format.data)
        elimination_mode = EliminationMode(form.elimination_mode.data)
    except ValueError:
        flash_error(
            gettext('Invalid game format or elimination mode selected.')
        )
        return update_request_form(request_id, form)

    special_rules = tournament_request_domain_service.normalize_optional_text(
        form.special_rules.data
    )
    notes = tournament_request_domain_service.normalize_optional_text(
        form.notes.data
    )
    desired_template = (
        tournament_request_domain_service.normalize_optional_text(
            form.desired_template.data
        )
    )

    match tournament_request_service.update_request(
        TournamentRequestID(request_id),
        g.user.id,
        party_capacity=party.max_ticket_quantity,
        name=form.name.data.strip(),
        game=form.game.data.strip(),
        game_format=game_format,
        elimination_mode=elimination_mode,
        team_size=form.team_size.data,
        participant_limit=form.participant_limit.data,
        preferred_start_time=to_utc(form.preferred_start_time.data),
        preferred_end_time=to_utc(form.preferred_end_time.data),
        description=form.description.data.strip(),
        special_rules=special_rules,
        notes=notes,
        desired_template=desired_template,
    ):
        case Ok(_):
            flash_success(gettext('Tournament request has been updated.'))
            return redirect_to('.my_requests')
        case Err(error_message):
            flash_error(gettext(error_message))
            return update_request_form(request_id, form)


@blueprint.post('/requests/<request_id>/withdraw')
@login_required
def withdraw_request(request_id):
    """Withdraw an open tournament request."""
    party = _get_current_party_or_404()
    _get_own_request_or_404(party, request_id)

    match tournament_request_service.withdraw_request(
        TournamentRequestID(request_id), g.user.id
    ):
        case Ok(_):
            flash_success(gettext('Tournament request has been withdrawn.'))
        case Err(error_message):
            flash_error(gettext(error_message))

    return redirect_to('.my_requests')


def _get_own_request_or_404(party, request_id) -> TournamentRequest:
    """Return the request, or abort with 404 if it is not this user's own.

    `get_visible_requests_for_user` with `is_admin=False` already scopes
    to both the current party and the current user; a request that
    fails to show up there is either someone else's, some other
    party's, or does not exist at all -- all three are indistinguishable
    404s here, so the client-supplied ID is never trusted on its own.
    """
    try:
        uuid.UUID(str(request_id))
    except ValueError:
        abort(404)

    visible_requests = tournament_request_service.get_visible_requests_for_user(
        party.id, g.user.id, is_admin=False
    )
    for tournament_request in visible_requests:
        if str(tournament_request.id) == str(request_id):
            return tournament_request

    abort(404)


# -------------------------------------------------------------------- #
# orga dashboard


_DASHBOARD_TEMPLATE = 'site/lan_tournament/dashboard.html'
_DASHBOARD_PANEL_TEMPLATE = 'common/lan_tournament/_dashboard_panel.html'


@dataclass(frozen=True)
class _DashboardSnapshot:
    """One authorized, consistent read of the dashboard."""

    settings: DashboardSettings
    query: DashboardQuery
    page: DashboardPage
    dashboard: dict[str, object]


@dataclass(frozen=True)
class _DashboardAction:
    """A pin or acknowledgement request, as far as it has been checked."""

    kind: str
    party_id: PartyID
    match_id: str | None
    form: DashboardPinForm | DashboardAcknowledgementForm
    json_mode: bool


def _resolve_orga_collection(party_id):
    """Return the viewer's assigned tournaments of the current party.

    The site dashboard needs at least one assignment here; a global
    permission alone is not enough. Without one there is no collection to
    show, so the answer is a refusal, never an empty page.
    """
    scope_result = tournament_dashboard_service.resolve_dashboard_scope(
        g.user, party_id, 'assigned'
    )
    if scope_result.is_ok() and not scope_result.unwrap().tournament_ids:
        return Err(DASHBOARD_FORBIDDEN_ERROR)

    return scope_result


def may_view_orga_dashboard() -> bool:
    """Return `True` if the viewer may open the site's orga dashboard.

    This is the check of the dashboard routes themselves, so a link and the
    route behind it cannot disagree.
    """
    if not g.user.authenticated or not g.party:
        return False

    return _resolve_orga_collection(g.party.id).is_ok()


class _OrgaDashboardAuthority:
    """Answer lazily whether to offer the link to the orga dashboard.

    A page that never asks costs no statement.
    """

    def __init__(self) -> None:
        self._answer: bool | None = None

    def __bool__(self) -> bool:
        if self._answer is None:
            self._answer = may_view_orga_dashboard()

        return self._answer


@blueprint.context_processor
def _provide_orga_dashboard_authority():
    return {'may_view_orga_dashboard': _OrgaDashboardAuthority()}


@blueprint.get('/orga-dashboard')
@login_required
def orga_dashboard():
    """Show the due matches of the viewer's assigned tournaments."""
    party = _get_current_party_or_404()

    snapshot_result = _read_orga_dashboard(party.id, args=request.args)
    if snapshot_result.is_err():
        return _dashboard_access_failure(
            snapshot_result.unwrap_err(), json_mode=False
        )

    return _dashboard_page(snapshot_result.unwrap(), party)


@blueprint.get('/orga-dashboard/poll')
def orga_dashboard_poll():
    """Answer the rendered panel with its snapshot time, as JSON."""
    if not g.user.authenticated:
        return _dashboard_access_failure(
            DASHBOARD_UNAUTHENTICATED_ERROR, json_mode=True
        )

    party_id = _dashboard_party_id()
    if party_id is None:
        return _dashboard_access_failure(
            DASHBOARD_FORBIDDEN_ERROR, json_mode=True
        )

    snapshot_result = _read_orga_dashboard(party_id, args=request.args)
    if snapshot_result.is_err():
        return _dashboard_access_failure(
            snapshot_result.unwrap_err(), json_mode=True
        )

    return _dashboard_json(_panel_fragment(snapshot_result.unwrap()))


@blueprint.post('/orga-dashboard/matches/<match_id>/pin')
def orga_dashboard_pin(match_id):
    """Pin or unpin a match for the orga team."""
    return _handle_dashboard_action('pin', match_id)


@blueprint.post('/orga-dashboard/matches/<match_id>/ack')
def orga_dashboard_ack(match_id):
    """Record that a delayed match has been checked."""
    return _handle_dashboard_action('ack', match_id)


def _handle_dashboard_action(kind, match_id):
    """Check a dashboard POST step by step, then call the service.

    The party is the current site's, the authority is the viewer's
    assignments, and the match comes from the URL alone. The order is
    fixed: session, collection, CSRF, match, form, service. No step tells
    a missing match from one the viewer may not see.
    """
    json_mode = wants_json(request)

    if not g.user.authenticated:
        return _dashboard_access_failure(
            DASHBOARD_UNAUTHENTICATED_ERROR, json_mode=json_mode
        )

    party_id = _dashboard_party_id()
    if party_id is None:
        return _dashboard_access_failure(
            DASHBOARD_FORBIDDEN_ERROR, json_mode=json_mode
        )

    scope_result = _resolve_orga_collection(party_id)
    if scope_result.is_err():
        return _dashboard_access_failure(
            scope_result.unwrap_err(), json_mode=json_mode
        )

    form_class = (
        DashboardPinForm if kind == 'pin' else DashboardAcknowledgementForm
    )
    action = _DashboardAction(
        kind=kind,
        party_id=party_id,
        match_id=_uuid_text(match_id),
        form=form_class(request.form),
        json_mode=json_mode,
    )

    if validate_dashboard_csrf(g.user, action.form.csrf_token.data).is_err():
        return _refuse_dashboard_action(action, CSRF_INVALID_ERROR)

    if not _is_dashboard_match(match_id, scope_result.unwrap()):
        return _dashboard_unavailable(action)

    if not action.form.validate():
        return _refuse_invalid_dashboard_form(action)

    # End the reads: the service takes its locks in a transaction of its own.
    tournament_repository.rollback_session()

    result = _perform_dashboard_action(action)
    if result.is_err():
        return _refuse_dashboard_service_error(action, result.unwrap_err())

    return _answer_dashboard_success(action, result.unwrap())


def _perform_dashboard_action(action):
    form = action.form
    match_id = TournamentMatchID(uuid.UUID(action.match_id))

    if action.kind == 'pin':
        return tournament_dashboard_coordination_service.set_match_pin(
            g.user,
            action.party_id,
            match_id,
            pinned=form.pinned.data,
            expected_revision=form.revision.data,
        )

    return tournament_dashboard_coordination_service.acknowledge_match(
        g.user,
        action.party_id,
        match_id,
        expected_episode_id=form.episode.data,
        expected_ack_revision=form.revision.data,
        comment=form.comment.data,
    )


def _is_dashboard_match(match_id, scope) -> bool:
    """Tell if the match belongs to a tournament the viewer is assigned to.

    A malformed ID, a missing match, a match of another party and a match
    of a tournament outside the assignments all give the same answer.
    """
    match_id_text = _uuid_text(match_id)
    if match_id_text is None:
        return False

    found = tournament_match_service.find_match(
        TournamentMatchID(uuid.UUID(match_id_text))
    )
    if found is None:
        return False

    return str(found.tournament_id) in {
        str(tournament_id) for tournament_id in scope.tournament_ids
    }


def _uuid_text(raw) -> str | None:
    try:
        return str(uuid.UUID(str(raw)))
    except ValueError:
        return None


def _dashboard_party_id():
    """Return the current site's party. It never comes from the request."""
    return g.party.id if g.party else None


def _get_dashboard_settings(party_id) -> DashboardSettings:
    settings_result = (
        tournament_dashboard_settings_service.get_effective_dashboard_settings(
            party_id
        )
    )
    if settings_result.is_err():
        # A broken deployment configuration is for the operator to fix.
        raise RuntimeError(
            f'Invalid orga dashboard settings: {settings_result.unwrap_err()}'
        )

    return settings_result.unwrap()


def _read_orga_dashboard(party_id, *, args=None, return_value=None):
    """Read one page of the dashboard for the viewer, in one snapshot.

    The query comes from the request's arguments, or from the validated
    `return` value of a form. The scope is resolved afresh every time.
    """
    scope_result = _resolve_orga_collection(party_id)
    if scope_result.is_err():
        return Err(scope_result.unwrap_err())
    scope = scope_result.unwrap()

    settings = _get_dashboard_settings(party_id)

    errors: dict[str, str] = {}
    if args is not None:
        query, errors = dashboard_view_helpers.parse_dashboard_query(
            args,
            surface='site',
            per_page=settings.page_size,
            scope_tournament_ids=scope.tournament_ids,
        )
    else:
        query = dashboard_view_helpers.parse_dashboard_return(
            return_value, surface='site', per_page=settings.page_size
        ) or DashboardQuery(per_page=settings.page_size)

    page_result = tournament_dashboard_service.get_dashboard_page(
        g.user, party_id, query, settings=settings
    )
    if page_result.is_err():
        return Err(page_result.unwrap_err())
    page = page_result.unwrap()

    dashboard = dashboard_view_helpers.build_dashboard_context(
        page,
        query,
        settings,
        surface='site',
        csrf_token=get_dashboard_csrf_token(g.user),
        query_errors=errors,
    )

    return Ok(
        _DashboardSnapshot(
            settings=settings, query=query, page=page, dashboard=dashboard
        )
    )


def _find_dashboard_row(dashboard, match_id_text):
    """Return the context of the row of that match, if it is on the page."""
    for row in dashboard['rows']:
        if row['match_id'] == match_id_text:
            return row

    return None


def _dashboard_page(snapshot, party, *, action=None, status=200):
    html = render_template(
        _DASHBOARD_TEMPLATE,
        dashboard=snapshot.dashboard,
        party=party,
        action=action,
        unavailable=None,
    )

    return _dashboard_response(make_response(html), status)


def _panel_fragment(snapshot):
    html = render_template(
        _DASHBOARD_PANEL_TEMPLATE, dashboard=snapshot.dashboard, action=None
    )

    return dashboard_view_helpers.serialize_dashboard_fragment(
        html,
        as_of=snapshot.page.as_of,
        poll_seconds=snapshot.settings.poll_seconds,
    )


def _dashboard_response(response, status=200):
    response.status_code = status
    response.headers['Cache-Control'] = 'private, no-store'

    return response


def _dashboard_json(body, status=200):
    return _dashboard_response(jsonify(body), status)


def _dashboard_json_error(error):
    body, status = dashboard_view_helpers.serialize_dashboard_error(error)

    return _dashboard_json(body, status)


@login_required
def _log_in_first():
    """Pass a viewer who has logged in; send anyone else to the login form."""


def _dashboard_access_failure(error, *, json_mode):
    """Answer a viewer without a session or without authority.

    A script gets a JSON answer with a stable code, never the login
    redirect. A browser keeps the redirect for a lost session.
    """
    if json_mode:
        return _dashboard_json_error(error)

    if error == DASHBOARD_UNAUTHENTICATED_ERROR:
        login_redirect = _log_in_first()
        if login_redirect is not None:
            return login_redirect

    abort(dashboard_view_helpers.TRANSPORT_ERRORS[error][1])


def _dashboard_unavailable(action):
    """Answer for a match that is missing or hidden: one answer for both."""
    if action.json_mode:
        return _dashboard_json_error(DASHBOARD_MATCH_NOT_FOUND_ERROR)

    settings = _get_dashboard_settings(action.party_id)
    query = dashboard_view_helpers.parse_dashboard_return(
        action.form.return_to.data,
        surface='site',
        per_page=settings.page_size,
    ) or DashboardQuery(per_page=settings.page_size)
    labels = dashboard_view_helpers.dashboard_labels()
    html = render_template(
        _DASHBOARD_TEMPLATE,
        dashboard=None,
        party=_get_current_party_or_404(),
        action=None,
        unavailable={
            'heading': labels['missing_heading'],
            'detail': labels['missing_detail'],
            'back_label': labels['link_back_plain'],
            'back_url': dashboard_view_helpers.build_dashboard_list_url(
                'site', action.party_id, query
            ),
        },
    )

    return _dashboard_response(make_response(html), 404)


def _refuse_invalid_dashboard_form(action):
    """Refuse a form with a field error, the comment's first."""
    errors = action.form.errors
    field = 'comment' if 'comment' in errors else next(iter(errors))

    return _refuse_dashboard_action(
        action,
        DASHBOARD_QUERY_INVALID_ERROR,
        field=field,
        field_text=str(errors[field][0]),
    )


def _refuse_dashboard_service_error(action, error):
    if error in (DASHBOARD_UNAUTHENTICATED_ERROR, DASHBOARD_FORBIDDEN_ERROR):
        return _dashboard_access_failure(error, json_mode=action.json_mode)

    if error == DASHBOARD_MATCH_NOT_FOUND_ERROR:
        return _dashboard_unavailable(action)

    if error == DASHBOARD_ACK_COMMENT_INVALID_ERROR:
        return _refuse_dashboard_action(
            action, error, field='comment', field_text=gettext(error)
        )

    return _refuse_dashboard_action(action, error)


def _refuse_dashboard_action(action, error, *, field=None, field_text=None):
    """Answer a refused action with the whole list, read once, afresh.

    The list may have moved on (a refused row may have left the view, and
    tiles, counts and pages with it), so a script gets the whole panel and
    `draft_target`, whether the target row is still there with the action
    offered. A browser gets the list again with the form of that row open
    and the draft kept, or, if the row is gone, the draft as a note.
    """
    if action.json_mode and error == CSRF_INVALID_ERROR:
        return _dashboard_json_error(error)

    snapshot_result = _read_orga_dashboard(
        action.party_id, return_value=action.form.return_to.data
    )
    if snapshot_result.is_err():
        return _dashboard_access_failure(
            snapshot_result.unwrap_err(), json_mode=action.json_mode
        )
    snapshot = snapshot_result.unwrap()

    row = _find_dashboard_row(snapshot.dashboard, action.match_id)
    draft_target = row is not None and bool(row[action.kind]['offered'])

    body, status = dashboard_view_helpers.serialize_dashboard_error(
        error,
        fragment=_panel_fragment(snapshot) if action.json_mode else None,
        draft_target=draft_target,
    )
    if field_text is not None:
        body['message'] = field_text

    code = body['error']
    if action.json_mode:
        detail = _json_refusal_detail(action.kind, code, row)
        if detail is not None:
            body['detail'] = detail

        return _dashboard_json(body, status)

    labels = dashboard_view_helpers.dashboard_labels()
    comment = action.form.comment.data if action.kind == 'ack' else None
    if draft_target and action.kind == 'ack':
        _reopen_acknowledgement_form(
            row, comment, field_text if field == 'comment' else None
        )

    return _dashboard_page(
        snapshot,
        _get_current_party_or_404(),
        action={
            'kind': action.kind,
            'match_id': action.match_id if row is not None else None,
            'error': code,
            'message': _refusal_message(action.kind, code, body, labels),
            'detail': _refusal_detail(action.kind, code, row, labels),
            'draft': comment,
            'draft_target': draft_target,
            'field_error': (
                {'field': field, 'text': field_text}
                if field is not None
                else None
            ),
        },
        status=status,
    )


def _reopen_acknowledgement_form(row, comment, error_text) -> None:
    """Put the draft back into the row's form, on the server's state."""
    text = comment or ''
    form = row['ack']['form']
    form['open'] = True
    form['draft'] = text
    form['counter_text'] = dashboard_view_helpers.format_comment_counter(
        len(text)
    )
    form['is_over'] = len(text) > MAX_COMMENT_LENGTH
    form['error_text'] = error_text


def _refusal_message(kind, code, body, labels) -> str:
    """Return the headline of a refusal; a refused check names its reason."""
    if kind == 'ack' and code == dashboard_view_helpers.TRANSPORT_ERROR_REFUSED:
        return labels['ack_refused_template'] % {'reason': body['message']}

    return body['message']


def _json_refusal_detail(kind, code, row) -> str | None:
    """Return the sentence a script shows under a stale check, if any.

    It is the sentence of the browser page, from the same re-read row, so
    both name the other orga's record or neither does.
    """
    if code != dashboard_view_helpers.TRANSPORT_ERROR_STALE:
        return None

    return _refusal_detail(
        kind, code, row, dashboard_view_helpers.dashboard_labels()
    )


def _refusal_detail(kind, code, row, labels) -> str | None:
    """Return the sentence under the headline of a refused check."""
    if kind != 'ack':
        return None

    if code == dashboard_view_helpers.TRANSPORT_ERROR_REFUSED:
        return labels['ack_refused_detail']

    if code == dashboard_view_helpers.TRANSPORT_ERROR_STALE and row:
        record = row['ack']['record']
        if record is not None:
            return labels['ack_stale_detail_template'] % {
                'actor': record['actor'],
                'time': record['time'],
            }

    return None


def _answer_dashboard_success(action, outcome):
    """Answer an accepted action, after the commit, from a fresh read."""
    snapshot_result = _read_orga_dashboard(
        action.party_id, return_value=action.form.return_to.data
    )
    if snapshot_result.is_err():
        return _dashboard_access_failure(
            snapshot_result.unwrap_err(), json_mode=action.json_mode
        )
    snapshot = snapshot_result.unwrap()

    if action.json_mode:
        if action.kind == 'ack':
            committed_at = outcome.occurred_at
        else:
            committed_at = (
                outcome.updated_at if outcome else snapshot.page.as_of
            )

        return _dashboard_json(
            dashboard_view_helpers.serialize_dashboard_success(
                committed_at=committed_at,
                fragment=_panel_fragment(snapshot),
            )
        )

    _flash_dashboard_success(action, snapshot)

    return redirect(
        dashboard_view_helpers.build_dashboard_list_url(
            'site',
            action.party_id,
            snapshot.query,
            anchor_match_id=action.match_id,
        ),
        303,
    )


def _flash_dashboard_success(action, snapshot) -> None:
    if action.kind == 'pin':
        flash_success(
            gettext('Match pinned for the orga team.')
            if action.form.pinned.data
            else gettext('Pin removed.')
        )
        return

    row = _find_dashboard_row(snapshot.dashboard, action.match_id)
    if row is None:
        flash_success(gettext('Check recorded.'))
        return

    flash_success(
        gettext(
            'Check recorded: %(match)s.',
            match=f'{row["tournament"]["name"]} · {row["location"]}',
        )
    )


# Route modules that register on `blueprint`.
from . import live_views  # noqa: E402, F401
from . import projector_views  # noqa: E402, F401
from . import ruling_views  # noqa: E402, F401
from . import server_views  # noqa: E402, F401
