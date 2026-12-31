"""
byceps.services.lan_tournament.blueprints.admin.server_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Admin routes for the CS2 servers of a party, its TMT2 settings and the
simulator, and the connector section of the maintenance tab.
"""

from dataclasses import replace
from datetime import datetime, UTC
from random import Random
import re
from uuid import UUID

from flask import abort, g, redirect, render_template, request, url_for
from flask_babel import (
    format_datetime,
    format_decimal,
    format_time,
    gettext,
    lazy_pgettext,
    ngettext,
    to_user_timezone,
)
import httpx

from byceps.services.lan_tournament import (
    tmt2_gateway,
    tmt2_simulator,
    tournament_config_domain_service,
    tournament_repository,
    tournament_tmt2_reconcile_service,
    tournament_tmt2_repository,
    tournament_tmt2_session_service,
    tournament_tmt2_settings_service,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_INVALID_NOTICE,
    get_dashboard_csrf_token,
    validate_dashboard_csrf,
)
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    build_contestant_name_lookups,
    build_match_label,
)
from byceps.services.lan_tournament.models.tmt2 import (
    Tmt2GameServer,
    Tmt2Mode,
    SimAnswer,
    Tmt2PartySettings,
    Tmt2Problem,
    Tmt2Health,
    Tmt2LogEntry,
    Tmt2Session,
    Tmt2SessionID,
    Tmt2SimMatch,
    Tmt2State,
)
from byceps.services.lan_tournament.tournament_tmt2_domain_service import (
    maps_score,
)
from byceps.services.lan_tournament.tournament_tmt2_mail_service import (
    _map_label,
    _PROBLEM_TEXTS,
)
from byceps.services.party.models import Party
from byceps.services.user import user_service
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.views import permission_required

from .views import _get_party_or_404, blueprint


_PAGE_TIMEOUT = httpx.Timeout(3.0)
# The errors filter counts up to this many and then says "99+".
_ERROR_COUNT_LIMIT = 100
_KIND_WEBHOOK = 'webhook'
_WEBHOOK_REFUSED = 'refused'
_EVENT_TYPE_PATTERN = re.compile(r'[A-Z]+(?:_[A-Z]+)*')
_SCORE_PATTERN = re.compile(r'([0-9]+):([0-9]+)')
_SCREEN_NAME_MAX_LENGTH = 100

_SESSION_ACTIONS = {
    'retry': tournament_tmt2_session_service.retry,
    'release': tournament_tmt2_session_service.release,
}

# Rows that need an orga come first, then in this order.
_STATE_RANKS = {
    Tmt2State.FAILED: 0,
    Tmt2State.NEEDS_ORGA: 0,
    Tmt2State.LIVE: 1,
    Tmt2State.ASSIGNED: 2,
    Tmt2State.FINISHED: 3,
    Tmt2State.WAITING: 4,
    Tmt2State.READY_CHECK: 5,
    Tmt2State.VETO: 6,
}


_KIND_LABELS = {
    tmt2_gateway.KIND_CREATE: lazy_pgettext('server log', 'Create match'),
    tmt2_gateway.KIND_GET: lazy_pgettext('server log', 'Query score'),
    tmt2_gateway.KIND_FIND: lazy_pgettext('server log', 'Look up match'),
    tmt2_gateway.KIND_DELETE: lazy_pgettext('server log', 'Release server'),
    tmt2_gateway.KIND_PASSWORD: lazy_pgettext(
        'server log', 'Read server password'
    ),
    tmt2_gateway.KIND_LIST: lazy_pgettext('server log', 'Query servers'),
    tmt2_gateway.KIND_PUT_BACK: lazy_pgettext('server log', 'Unlock server'),
    tournament_tmt2_reconcile_service.EVENT_STATE: lazy_pgettext(
        'server log', 'State changed'
    ),
    tournament_tmt2_reconcile_service.EVENT_PROBLEM: lazy_pgettext(
        'server log', 'Orga needed'
    ),
    tournament_tmt2_reconcile_service.EVENT_RESULT: lazy_pgettext(
        'server log', 'Result entered'
    ),
    _KIND_WEBHOOK: lazy_pgettext('server log', 'Webhook'),
}

# The state lines of the log name the state that was reached.
_STATE_EVENT_LABELS = {
    Tmt2State.VETO.value: lazy_pgettext('server log', 'Map veto'),
    Tmt2State.READY_CHECK.value: lazy_pgettext('server log', 'Ready check'),
    Tmt2State.WAITING.value: lazy_pgettext('server log', 'Waiting for server'),
    Tmt2State.ASSIGNED.value: lazy_pgettext('server log', 'Server assigned'),
    Tmt2State.LIVE.value: lazy_pgettext('server log', 'Match started'),
    Tmt2State.FINISHED.value: lazy_pgettext('server log', 'Match finished'),
    Tmt2State.CLOSED.value: lazy_pgettext('server log', 'Closed'),
    Tmt2State.FAILED.value: lazy_pgettext('server log', 'Failed'),
    Tmt2State.NEEDS_ORGA.value: lazy_pgettext('server log', 'Orga needed'),
}

_OPEN_MATCHES_LABEL = lazy_pgettext('server health', 'Open matches')
_WEBHOOK_ACCEPTED_TEXT = lazy_pgettext('server log', 'Accepted')
_WEBHOOK_REFUSED_TEXT = lazy_pgettext('server log', 'Refused, wrong key')

_RELEASED_LABEL = lazy_pgettext('server log', 'Server released')


@blueprint.get('/for_party/<party_id>/servers')
@permission_required('lan_tournament.administrate')
def servers_for_party(party_id):
    """Show the CS2 servers of the party and the matches that use them."""
    party = _get_party_or_404(party_id)
    tournament_tmt2_reconcile_service.ensure_tick(party.id)

    settings = tournament_tmt2_settings_service.get_settings(party.id)
    servers: tuple[Tmt2GameServer, ...] | None = None
    list_error = None
    if settings is not None:
        listed = tmt2_gateway.for_party(settings).list_game_servers(
            timeout=_PAGE_TIMEOUT
        )
        if listed.is_ok():
            servers = listed.unwrap()
        else:
            list_error = gettext(listed.unwrap_err().value)

    rows = _session_rows(party)
    rows_by_remote_id = {
        row['tmt_match_id']: row for row in rows if row['tmt_match_id']
    }
    server_rows = [
        _server_row(server, rows_by_remote_id) for server in servers or ()
    ]

    is_simulator = _is_simulator(settings)
    tmt2_url = None
    if settings is not None and not is_simulator:
        tmt2_url = settings.base_url

    return render_template(
        'admin/lan_tournament/servers.html',
        party=party,
        is_configured=settings is not None,
        is_simulator=is_simulator,
        tmt2_url=tmt2_url,
        servers=None if servers is None else server_rows,
        counts={
            state: sum(1 for s in server_rows if s['state'] == state)
            for state in ('free', 'busy', 'locked')
        },
        waiting_count=sum(1 for row in rows if row['state'] == 'WAITING'),
        list_error=list_error,
        rows=rows,
        csrf_token=get_dashboard_csrf_token(g.user),
    )


@blueprint.post('/for_party/<party_id>/servers/put_back')
@permission_required('lan_tournament.administrate')
def put_back_server(party_id):
    """Mark a server that TMT2 has locked as usable again."""
    party = _get_party_or_404(party_id)
    if not _is_csrf_valid():
        return _refuse_csrf(party)

    settings = tournament_tmt2_settings_service.get_settings(party.id)
    if settings is None:
        abort(404)

    gateway = tmt2_gateway.for_party(settings)
    listed = gateway.list_game_servers(timeout=_PAGE_TIMEOUT)
    if listed.is_err():
        flash_error(gettext(listed.unwrap_err().value))
        return _to_servers(party)

    ip = request.form.get('ip', '')
    port = request.form.get('port', '')
    # Only an address that the backend itself lists reaches its URL.
    server = next(
        (s for s in listed.unwrap() if s.ip == ip and str(s.port) == port),
        None,
    )
    if server is None:
        abort(404)

    result = gateway.put_back_game_server(server.ip, server.port)
    if result.is_err():
        flash_error(gettext(result.unwrap_err().value))
    else:
        flash_success(
            gettext(
                'The server %(address)s is released again.',
                address=f'{server.ip}:{server.port}',
            )
        )

    return _to_servers(party)


@blueprint.post('/for_party/<party_id>/servers/sessions/<session_id>/<action>')
@permission_required('lan_tournament.administrate')
def server_session_action(party_id, session_id, action):
    """Try again, or take the server or queue place away from a match."""
    party = _get_party_or_404(party_id)
    run = _SESSION_ACTIONS.get(action)
    if run is None:
        abort(404)
    if not _is_csrf_valid():
        return _refuse_csrf(party)

    try:
        parsed_id = Tmt2SessionID(UUID(session_id))
    except ValueError:
        abort(404)
    session = tournament_tmt2_repository.find_session(parsed_id)
    if session is None or session.party_id != party.id:
        abort(404)

    result = run(session.id, g.user.id)
    if result.is_err():
        flash_error(gettext(result.unwrap_err()))
    elif action == 'retry':
        flash_success(gettext('The server step is being tried again.'))
    else:
        flash_success(gettext('The match is back in the ready check.'))

    return _to_servers(party)


@blueprint.get('/for_party/<party_id>/servers/settings')
@permission_required('lan_tournament.administrate')
def server_settings(party_id):
    """Show the TMT2 settings of the party."""
    party = _get_party_or_404(party_id)
    return _render_settings(party)


@blueprint.post('/for_party/<party_id>/servers/settings')
@permission_required('lan_tournament.administrate')
def save_server_settings(party_id):
    """Store the TMT2 settings of the party."""
    party = _get_party_or_404(party_id)
    if not _is_csrf_valid():
        return _render_settings(party, error=str(CSRF_INVALID_NOTICE)), 403

    form = request.form
    try:
        mode = Tmt2Mode(form.get('mode', ''))
    except ValueError:
        abort(400)

    screen_name = form.get('bot_user', '').strip()[:_SCREEN_NAME_MAX_LENGTH]
    bot_user = None
    if screen_name and not (
        tournament_config_domain_service.has_unstorable_character(screen_name)
    ):
        bot_user = user_service.find_user_by_screen_name(screen_name)

    error = tournament_tmt2_settings_service.BOT_USER_ERROR
    if bot_user is not None:
        saved = tournament_tmt2_settings_service.save_settings(
            party.id,
            mode=mode,
            base_url=form.get('base_url', ''),
            access_token=form.get('access_token', ''),
            webhook_base_url=form.get('webhook_base_url', ''),
            log_address=form.get('log_address', ''),
            bot_user_id=bot_user.id,
            expected_revision=_parse_revision(form.get('revision', '')),
            initiator_id=g.user.id,
        )
        if saved.is_ok():
            flash_success(gettext('The TMT2 settings have been saved.'))
            return redirect(
                url_for('.server_settings', party_id=party.id), code=303
            )
        error = saved.unwrap_err()

    return _render_settings(party, submitted=form, error=gettext(error)), 422


@blueprint.post('/for_party/<party_id>/servers/settings/test')
@permission_required('lan_tournament.administrate')
def check_server_connection(party_id):
    """Ask the stored backend for its servers."""
    party = _get_party_or_404(party_id)
    if not _is_csrf_valid():
        return _render_settings(party, error=str(CSRF_INVALID_NOTICE)), 403

    tested = tournament_tmt2_settings_service.test_connection(party.id)
    if tested.is_err():
        return _render_settings(party, error=gettext(tested.unwrap_err()))

    _, total = tested.unwrap()
    notice = gettext(
        'The connection works and the token is accepted. '
        'Servers found: %(count)d.',
        count=total,
    )
    return _render_settings(party, notice=notice)


@blueprint.get('/for_party/<party_id>/servers/simulator')
@permission_required('lan_tournament.administrate')
def server_simulator(party_id):
    """Show the simulator and the matches it plays."""
    party, settings = _get_simulator(party_id)
    tournament_tmt2_reconcile_service.ensure_tick(party.id)

    return render_template(
        'admin/lan_tournament/server_simulator.html',
        party=party,
        answer=settings.sim_answer.value,
        server_count=settings.sim_server_count,
        is_auto=settings.sim_auto,
        rows=_simulator_rows(party, settings),
        csrf_token=get_dashboard_csrf_token(g.user),
    )


@blueprint.post('/for_party/<party_id>/servers/simulator/answer')
@permission_required('lan_tournament.administrate')
def save_simulator_answer(party_id):
    """Set how the simulator answers from now on."""
    party, _ = _get_simulator(party_id)
    if not _is_csrf_valid():
        return _refuse_simulator_csrf(party)

    try:
        answer = SimAnswer(request.form.get('answer', ''))
    except ValueError:
        abort(400)

    saved = tournament_tmt2_settings_service.save_sim_answer(
        party.id, answer, initiator_id=g.user.id
    )
    if saved.is_err():
        flash_error(gettext(saved.unwrap_err()))
    else:
        flash_success(gettext('The simulator has been changed.'))

    return _to_simulator(party)


@blueprint.post('/for_party/<party_id>/servers/simulator/flow')
@permission_required('lan_tournament.administrate')
def save_simulator_flow(party_id):
    """Set the number of simulated servers and who plays new matches."""
    party, _ = _get_simulator(party_id)
    if not _is_csrf_valid():
        return _refuse_simulator_csrf(party)

    try:
        server_count = int(request.form.get('server_count', ''))
    except ValueError:
        server_count = -1
    auto = request.form.get('auto')
    if auto not in ('0', '1'):
        abort(400)

    saved = tournament_tmt2_settings_service.save_sim_flow(
        party.id,
        server_count=server_count,
        auto=auto == '1',
        initiator_id=g.user.id,
    )
    if saved.is_err():
        flash_error(gettext(saved.unwrap_err()))
    else:
        flash_success(gettext('The simulator has been changed.'))

    return _to_simulator(party)


@blueprint.post(
    '/for_party/<party_id>/servers/simulator/matches/<sim_match_id>/<action>'
)
@permission_required('lan_tournament.administrate')
def play_simulator_match(party_id, sim_match_id, action):
    """Do to a simulated match what players and servers would do."""
    party, _ = _get_simulator(party_id)
    try:
        parsed_id = UUID(sim_match_id)
        sim_action = tmt2_simulator.SimAction(action)
    except ValueError:
        abort(404)
    if not _is_csrf_valid():
        return _refuse_simulator_csrf(party)

    played = tmt2_simulator.play(
        parsed_id,
        sim_action,
        Random(),  # noqa: S311
        party_id=party.id,
    )
    if played.is_err():
        if played.unwrap_err() == tmt2_simulator.MATCH_NOT_FOUND_ERROR:
            abort(404)
        flash_error(gettext(played.unwrap_err()))
    else:
        _reconcile_passthrough(party, played.unwrap().passthrough)

    return _to_simulator(party)


@blueprint.post('/for_party/<party_id>/maintenance/server-check')
@permission_required('lan_tournament.administrate')
def check_server_health(party_id):
    """Ask the backend for its servers, which refreshes the health values."""
    party = _get_party_or_404(party_id)
    if not _is_csrf_valid():
        flash_error(str(CSRF_INVALID_NOTICE))
        return _to_server_health(party)

    settings = tournament_tmt2_settings_service.get_settings(party.id)
    if settings is None:
        flash_error(
            gettext(tournament_tmt2_settings_service.NOT_CONFIGURED_ERROR)
        )
        return _to_server_health(party)

    listed = tmt2_gateway.for_party(settings).list_game_servers(
        timeout=_PAGE_TIMEOUT
    )
    if listed.is_err():
        flash_error(gettext(listed.unwrap_err().value))
    elif _is_simulator(settings):
        flash_success(
            gettext(
                'The simulator answers. No real TMT2 was asked. '
                'Simulated servers: %(count)d.',
                count=len(listed.unwrap()),
            )
        )
    else:
        flash_success(
            gettext(
                'The connection works and the token is accepted. '
                'Servers found: %(count)d.',
                count=len(listed.unwrap()),
            )
        )

    return _to_server_health(party)


def server_health_context(party: Party) -> dict | None:
    """Return the connector section of the maintenance tab, or `None` for
    users who may not administrate.

    All values come from the database; no backend is called.
    """
    if not g.user.has_permission('lan_tournament.administrate'):
        return None

    settings = tournament_tmt2_settings_service.get_settings(party.id)
    errors_only = request.args.get('server_log') == 'errors'
    try:
        before = UUID(request.args.get('before', ''))
    except ValueError:
        before = None

    page_size = tournament_tmt2_repository.EVENT_PAGE_SIZE
    entries = tournament_tmt2_repository.get_event_page(
        party.id,
        errors_only=errors_only,
        before=before,
        limit=page_size + 1,
    )
    error_count = len(
        tournament_tmt2_repository.get_event_page(
            party.id, errors_only=True, limit=_ERROR_COUNT_LIMIT
        )
    )
    shown = entries[:page_size]

    older_url = None
    if len(entries) > page_size:
        older_url = _server_log_url(party, errors_only, before=shown[-1].id)

    return {
        'is_configured': settings is not None,
        'is_simulator': _is_simulator(settings),
        'tiles': _health_tiles(party, settings),
        'rows': _log_rows(party, shown),
        'errors_only': errors_only,
        'error_count': (
            f'{_ERROR_COUNT_LIMIT - 1}+'
            if error_count == _ERROR_COUNT_LIMIT
            else str(error_count)
        ),
        'all_url': _server_log_url(party, False),
        'errors_url': _server_log_url(party, True),
        'older_url': older_url,
        'csrf_token': get_dashboard_csrf_token(g.user),
    }


def _server_log_url(party: Party, errors_only: bool, *, before=None) -> str:
    return url_for(
        '.maintenance',
        party_id=party.id,
        server_log='errors' if errors_only else None,
        before=before,
        _anchor='server-log',
    )


def _to_server_health(party: Party):
    url = url_for('.maintenance', party_id=party.id, _anchor='server-health')
    return redirect(url, code=303)


def _health_tiles(
    party: Party, settings: Tmt2PartySettings | None
) -> list[dict]:
    health = tournament_tmt2_repository.find_health(party.id)
    sessions = tournament_tmt2_repository.get_open_sessions_for_party(party.id)
    backend_tiles = (
        _simulator_tiles(health)
        if _is_simulator(settings)
        else [
            _connection_tile(health),
            _token_tile(health),
            _servers_tile(health),
            _webhook_tile(health, settings),
        ]
    )
    return [
        *backend_tiles,
        _job_tile(health, bool(sessions)),
        _open_matches_tile(sessions),
    ]


def _tile(label: str, value: str, note: str = '', level: str = '') -> dict:
    return {'label': label, 'value': value, 'note': note, 'level': level}


def _is_simulator(settings: Tmt2PartySettings | None) -> bool:
    return settings is not None and settings.mode == Tmt2Mode.SIMULATOR


def _simulator_tiles(health: Tmt2Health | None) -> list[dict]:
    """Return the backend tiles, so that none looks like a real TMT2.

    A disturbance that the simulator plays stays visible.
    """
    simulated = gettext('Simulated')
    connection = _connection_tile(health)
    token = _token_tile(health)
    servers = _servers_tile(health)

    if connection['level'] == 'warn':
        connection['note'] = simulated
    else:
        connection = _tile(
            connection['label'], simulated, gettext('No real TMT2 connected')
        )

    if token['level'] == 'warn':
        token['note'] = simulated
    else:
        token = _tile(token['label'], gettext('Not needed'))

    if health is not None and health.servers_total is not None:
        servers['value'] = gettext(
            '%(count)d simulated', count=health.servers_total
        )
    if servers['level'] == 'ok':
        servers['level'] = ''

    webhook = _tile(gettext('Webhook'), gettext('Not needed'))

    return [connection, token, servers, webhook]


def _connection_tile(health: Tmt2Health | None) -> dict:
    label = gettext('Connection')
    contact = None if health is None else _naive_utc(health.last_contact_at)
    failed = None if health is None else _naive_utc(health.last_error_at)
    is_down = (
        health is not None
        and health.last_error == tmt2_gateway.Tmt2Error.UNREACHABLE.value
        and failed is not None
        and (contact is None or failed >= contact)
    )

    if is_down:
        note = (
            gettext('Never reached')
            if contact is None
            else gettext('last reached %(time)s', time=_format_moment(contact))
        )
        return _tile(label, gettext('Not reachable'), note, 'warn')

    if contact is None:
        return _tile(label, gettext('Never reached'))

    note = gettext('last %(time)s', time=_format_moment(contact))
    if health is not None and health.last_duration_ms is not None:
        note = f'{note}, {_format_duration(health.last_duration_ms)}'
    return _tile(label, gettext('Reachable'), note, 'ok')


def _token_tile(health: Tmt2Health | None) -> dict:
    label = gettext('Token')
    if health is None or health.token_ok is None:
        return _tile(label, gettext('Not checked yet'))

    note = ''
    if health.token_checked_at is not None:
        note = gettext(
            'checked %(time)s', time=_format_moment(health.token_checked_at)
        )
    if health.token_ok:
        return _tile(label, gettext('Is accepted'), note, 'ok')
    return _tile(label, gettext('Is refused'), note, 'warn')


def _servers_tile(health: Tmt2Health | None) -> dict:
    label = gettext('Server')
    if health is None or health.servers_total is None:
        return _tile(label, gettext('Not queried yet'))

    free = health.servers_free or 0
    disabled = health.servers_disabled or 0
    return _tile(
        label,
        gettext('%(count)d found', count=health.servers_total),
        gettext('%(free)d free, %(locked)d locked', free=free, locked=disabled),
        'ok' if free and not disabled else 'warn',
    )


def _webhook_tile(
    health: Tmt2Health | None, settings: Tmt2PartySettings | None
) -> dict:
    label = gettext('Webhook')
    if settings is None:
        return _tile(label, gettext('Not set up'))

    if not settings.webhook_base_url:
        return _tile(
            label,
            gettext('Not set up'),
            gettext('The background job asks TMT2 by itself.'),
        )

    if health is None or health.webhook_at is None:
        return _tile(label, gettext('None has arrived yet'))

    note = gettext('last %(time)s', time=_format_moment(health.webhook_at))
    return _tile(label, gettext('Arrives'), note, 'ok')


def _job_tile(health: Tmt2Health | None, has_open_sessions: bool) -> dict:
    label = gettext('Background job')
    due = None if health is None else _naive_utc(health.tick_due_at)
    last = None if health is None else _naive_utc(health.tick_at)
    overdue = _now() - tournament_tmt2_reconcile_service.TICK_OVERDUE
    last_note = (
        gettext('has never run')
        if last is None
        else gettext('last run %(time)s', time=_format_moment(last))
    )

    if due is not None:
        if due < overdue:
            return _tile(label, gettext('Stopped'), last_note, 'warn')
        note = gettext('next run %(time)s', time=_format_moment(due))
        return _tile(label, gettext('Running'), note, 'ok')

    # A job that is at work right now has given up its slot.
    if last is not None and last >= overdue:
        return _tile(label, gettext('Running'), last_note, 'ok')

    if has_open_sessions:
        return _tile(label, gettext('Stopped'), last_note, 'warn')

    note = gettext('No match needs it right now.')
    return _tile(label, gettext('Idle'), note)


def _open_matches_tile(sessions: list[Tmt2Session]) -> dict:
    waiting = sum(1 for s in sessions if s.state == Tmt2State.WAITING)
    stuck = sum(1 for s in sessions if _needs_orga(s))
    note = ''
    if sessions:
        note = ', '.join(
            (
                ngettext('%(num)d is waiting', '%(num)d are waiting', waiting),
                ngettext('%(num)d needs help', '%(num)d need help', stuck),
            )
        )
    return _tile(
        str(_OPEN_MATCHES_LABEL),
        str(len(sessions)),
        note,
        'warn' if waiting or stuck else '',
    )


def _log_rows(party: Party, entries: list[Tmt2LogEntry]) -> list[dict]:
    titles = _log_match_titles(party, entries)
    return [
        {
            'time': _format_moment(entry.occurred_at),
            'event': _event_label(entry),
            'match_id': entry.match_id if entry.id in titles else None,
            'match_title': titles.get(entry.id),
            # A line that names a match, or a webhook, ought to have one.
            'is_unknown': entry.match_id is not None
            or entry.kind == _KIND_WEBHOOK,
            'result': _result_text(entry),
            'is_error': entry.is_error,
            'duration': (
                ''
                if entry.duration_ms is None
                else _format_duration(entry.duration_ms)
            ),
        }
        for entry in entries
    ]


def _log_match_titles(party: Party, entries: list[Tmt2LogEntry]) -> dict:
    """Return "A vs. B" for each line whose match still exists."""
    match_ids = [e.match_id for e in entries if e.match_id is not None]
    if not match_ids:
        return {}

    matches = tournament_repository.get_matches_by_ids(match_ids)
    contestants = tournament_repository.get_contestants_for_matches(match_ids)
    party_tournament_ids = {
        t.id for t in tournament_repository.get_tournaments_for_party(party.id)
    }

    sides_by_match_id = {}
    for tournament_id in {m.tournament_id for m in matches}:
        if tournament_id not in party_tournament_ids:
            continue
        own = [m for m in matches if m.tournament_id == tournament_id]
        names = _names_by_contestant_id(
            tournament_id, [contestants.get(m.id, []) for m in own]
        )
        for match in own:
            sides_by_match_id[match.id] = [
                (c.id, names.get(c.id) or '–')
                for c in contestants.get(match.id, [])
            ]

    session_ids = {e.session_id for e in entries if e.session_id is not None}
    sessions = {
        i: tournament_tmt2_repository.find_session(i) for i in session_ids
    }

    titles = {}
    for entry in entries:
        if entry.match_id is None or entry.match_id not in sides_by_match_id:
            continue
        sides = sides_by_match_id[entry.match_id]
        session = (
            None if entry.session_id is None else sessions.get(entry.session_id)
        )
        if session is not None:
            # A score is written as side A, then side B of the session.
            sides = sorted(sides, key=lambda s: s[0] == session.contestant_b_id)
        a, b = [name for _, name in sides] + ['–'] * (2 - len(sides))
        titles[entry.id] = gettext('%(a)s vs. %(b)s', a=a, b=b)

    return titles


def _event_label(entry: Tmt2LogEntry) -> str:
    """Return the label of the line; an unknown kind stays as it is."""
    if entry.kind == tournament_tmt2_reconcile_service.EVENT_STATE:
        label = _STATE_EVENT_LABELS.get(entry.message)
        if label is not None:
            return str(label)
    if entry.kind == _KIND_WEBHOOK and _is_accepted_webhook(entry):
        return f'{_KIND_LABELS[_KIND_WEBHOOK]} {entry.message}'
    if entry.kind == tmt2_gateway.KIND_DELETE and not entry.is_error:
        return str(_RELEASED_LABEL)
    return str(_KIND_LABELS.get(entry.kind, entry.kind))


def _result_text(entry: Tmt2LogEntry) -> str:
    """Return what came of the line; an unknown message stays as it is."""
    if entry.kind == _KIND_WEBHOOK:
        if _is_accepted_webhook(entry):
            return str(_WEBHOOK_ACCEPTED_TEXT)
        if entry.message == _WEBHOOK_REFUSED:
            return str(_WEBHOOK_REFUSED_TEXT)
        return entry.message
    if entry.kind == tournament_tmt2_reconcile_service.EVENT_RESULT:
        score = _SCORE_PATTERN.fullmatch(entry.message)
        return f'{score[1]} : {score[2]}' if score else entry.message
    if entry.kind == tournament_tmt2_reconcile_service.EVENT_STATE:
        if entry.message in _STATE_EVENT_LABELS:
            return gettext(tmt2_gateway.OK_MESSAGE)
        return entry.message
    if entry.kind == tournament_tmt2_reconcile_service.EVENT_PROBLEM:
        try:
            return str(_PROBLEM_TEXTS[Tmt2Problem(entry.message)])
        except ValueError:
            return entry.message
    if entry.message == tmt2_gateway.OK_MESSAGE or entry.message in set(
        tmt2_gateway.Tmt2Error
    ):
        return gettext(entry.message)
    return entry.message


def _is_accepted_webhook(entry: Tmt2LogEntry) -> bool:
    """Tell if the message is the event type of a webhook that was taken."""
    return (
        not entry.is_error
        and _EVENT_TYPE_PATTERN.fullmatch(entry.message) is not None
    )


def _format_moment(moment: datetime) -> str:
    """Return the time of day, with the date unless it is today."""
    if to_user_timezone(moment).date() == to_user_timezone(_now()).date():
        return format_time(moment, 'HH:mm:ss')
    return format_datetime(moment, 'dd.MM. HH:mm:ss')


def _format_duration(milliseconds: int) -> str:
    return f'{format_decimal(milliseconds)} ms'


def _naive_utc(moment: datetime | None) -> datetime | None:
    if moment is None or moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _get_simulator(party_id) -> tuple[Party, Tmt2PartySettings]:
    """Return the party and its settings; 404 unless it is simulated."""
    party = _get_party_or_404(party_id)
    settings = tournament_tmt2_settings_service.get_settings(party.id)
    if settings is None or settings.mode != Tmt2Mode.SIMULATOR:
        abort(404)

    return party, settings


def _reconcile_passthrough(party: Party, passthrough: str) -> None:
    """Have the session of a simulated match look at it now."""
    try:
        session_id = Tmt2SessionID(UUID(passthrough.removeprefix('lt:')))
    except ValueError:
        return

    session = tournament_tmt2_repository.find_session(session_id)
    if session is not None and session.party_id == party.id:
        tournament_tmt2_reconcile_service.request_reconcile(session.id)


def _simulator_rows(party: Party, settings: Tmt2PartySettings) -> list[dict]:
    """Return the running simulator matches and the waiting ones."""
    running = [
        m
        for m in tmt2_simulator.get_matches(party.id)
        if not m.is_stopped and m.state != 'FINISHED'
    ]
    sessions = {
        f'lt:{s.id}': s
        for s in tournament_tmt2_repository.get_open_sessions_for_party(
            party.id
        )
    }
    waiting = tournament_tmt2_repository.get_waiting_sessions(party.id)

    shown = [
        sessions[m.passthrough] for m in running if m.passthrough in sessions
    ]
    links = _match_links(party, [*shown, *waiting])

    rows = [
        _running_row(
            m,
            links.get(sessions[m.passthrough].id)
            if m.passthrough in sessions
            else None,
        )
        for m in running
    ]
    rows.sort(key=lambda r: r['state'] != 'live')

    if waiting:
        has_free_server = _has_free_server(settings)
        for place, session in enumerate(waiting, 1):
            link = links.get(session.id)
            if link is not None:
                rows.append(
                    link
                    | {
                        'state': 'waiting',
                        'detail': gettext('Place %(place)d', place=place),
                        'has_free_server': has_free_server,
                    }
                )

    return rows


def _running_row(match: Tmt2SimMatch, link: dict | None) -> dict:
    is_joined = any(m.state != 'NEXT' for m in match.maps)
    detail = gettext('Waiting for players')
    if is_joined:
        current = next(
            (m for m in match.maps if m.state != 'FINISHED'), match.maps[-1]
        )
        detail = (
            f'{_map_label(current.map_name)} '
            f'{current.score_a} : {current.score_b}'
        )
        if len(match.maps) > 1:
            maps_a, maps_b = maps_score(match.maps)
            score = gettext('Maps %(a)d : %(b)d', a=maps_a, b=maps_b)
            detail = f'{score}, {detail}'

    if link is None:
        # The session is gone; the names TMT2 got are all there is.
        link = {
            'match_id': None,
            'title': gettext(
                '%(a)s vs. %(b)s', a=match.team_a_name, b=match.team_b_name
            ),
            'subtitle': '',
        }

    return link | {
        'sim_match_id': match.id,
        'state': 'live' if is_joined else 'ready',
        'detail': detail,
    }


def _has_free_server(settings: Tmt2PartySettings) -> bool:
    # Ask past the simulated answer, which is about TMT2, not the servers.
    backend = tmt2_simulator.SimulatorBackend(
        replace(settings, sim_answer=SimAnswer.NORMAL)
    )
    return any(
        s.usable and s.tmt_match_id is None
        for s in backend.list_game_servers().unwrap()
    )


def _match_links(
    party: Party, sessions: list[Tmt2Session]
) -> dict[Tmt2SessionID, dict]:
    """Return title, place in the tournament and ID of each session's match."""
    match_ids = [s.match_id for s in sessions]
    matches = {
        m.id: m for m in tournament_repository.get_matches_by_ids(match_ids)
    }
    contestants = tournament_repository.get_contestants_for_matches(match_ids)
    tournaments = {
        t.id: t
        for t in tournament_repository.get_tournaments_for_party(party.id)
    }

    names: dict[UUID, str | None] = {}
    for tournament_id in {m.tournament_id for m in matches.values()}:
        names |= _names_by_contestant_id(
            tournament_id,
            [
                contestants.get(m.id, [])
                for m in matches.values()
                if m.tournament_id == tournament_id
            ],
        )

    links = {}
    for session in sessions:
        match = matches.get(session.match_id)
        if match is None or match.tournament_id not in tournaments:
            continue
        tournament = tournaments[match.tournament_id]
        links[session.id] = {
            'match_id': match.id,
            'title': _title(session, names),
            'subtitle': f'{tournament.name}, {build_match_label(match)}',
        }

    return links


def _names_by_contestant_id(
    tournament_id, contestants_list
) -> dict[UUID, str | None]:
    teams, users = build_contestant_name_lookups(
        tournament_id, contestants_list
    )
    names: dict[UUID, str | None] = {}
    for contestants in contestants_list:
        for c in contestants:
            if c.team_id in teams:
                names[c.id] = teams[c.team_id].name
            elif c.participant_id in users:
                names[c.id] = users[c.participant_id].screen_name

    return names


def _title(session: Tmt2Session, names: dict[UUID, str | None]) -> str:
    return gettext(
        '%(a)s vs. %(b)s',
        a=names.get(session.contestant_a_id) or '–',
        b=names.get(session.contestant_b_id) or '–',
    )


def _refuse_simulator_csrf(party: Party):
    flash_error(str(CSRF_INVALID_NOTICE))
    return _to_simulator(party)


def _to_simulator(party: Party):
    return redirect(url_for('.server_simulator', party_id=party.id), code=303)


def _render_settings(
    party: Party, *, submitted=None, notice=None, error=None
) -> str:
    """Render the settings form. The stored token never leaves the server."""
    settings = tournament_tmt2_settings_service.get_settings(party.id)
    values = _settings_values(settings)
    if submitted is not None:
        for name in values:
            values[name] = submitted.get(name, '')

    return render_template(
        'admin/lan_tournament/server_settings.html',
        party=party,
        values=values,
        has_token=settings is not None and settings.access_token is not None,
        notice=notice,
        error=error,
        csrf_token=get_dashboard_csrf_token(g.user),
    )


def _settings_values(settings: Tmt2PartySettings | None) -> dict[str, str]:
    if settings is None:
        return {
            'mode': Tmt2Mode.TMT2.value,
            'base_url': '',
            'bot_user': '',
            'webhook_base_url': '',
            'log_address': '',
            'revision': '',
        }

    bot_user = user_service.find_user(settings.bot_user_id)
    return {
        'mode': settings.mode.value,
        'base_url': settings.base_url or '',
        'bot_user': (bot_user.screen_name or '') if bot_user else '',
        'webhook_base_url': settings.webhook_base_url or '',
        'log_address': settings.log_address or '',
        'revision': str(settings.revision),
    }


def _parse_revision(value: str) -> int | None:
    """Return the revision the form was built from, `None` for a new one."""
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return 0


def _is_csrf_valid() -> bool:
    token = request.form.get('csrf_token')
    return validate_dashboard_csrf(g.user, token).is_ok()


def _refuse_csrf(party: Party):
    flash_error(str(CSRF_INVALID_NOTICE))
    return _to_servers(party)


def _to_servers(party: Party):
    return redirect(url_for('.servers_for_party', party_id=party.id), code=303)


def _server_row(server: Tmt2GameServer, rows_by_remote_id) -> dict:
    if not server.usable:
        state = 'locked'
    elif server.tmt_match_id is not None:
        state = 'busy'
    else:
        state = 'free'

    return {
        'ip': server.ip,
        'port': server.port,
        'state': state,
        'match': rows_by_remote_id.get(server.tmt_match_id),
        'is_foreign': server.tmt_match_id is not None
        and server.tmt_match_id not in rows_by_remote_id,
    }


def _session_rows(party: Party) -> list[dict]:
    """Return a row for each open session of the party."""
    sessions = tournament_tmt2_repository.get_open_sessions_for_party(party.id)
    places = {
        s.id: place
        for place, s in enumerate(
            tournament_tmt2_repository.get_waiting_sessions(party.id), 1
        )
    }

    rows: list[dict] = []
    for session in sessions:
        tournament = tournament_repository.find_tournament(
            session.tournament_id
        )
        match = tournament_repository.find_match(session.match_id)
        if tournament is None or match is None:
            continue

        contestants = tournament_repository.get_contestants_for_match(match.id)
        names = _names_by_contestant_id(tournament.id, [contestants])

        rows.append(
            {
                'session_id': session.id,
                'tmt_match_id': session.tmt_match_id,
                'match_id': match.id,
                'title': _title(session, names),
                'subtitle': f'{tournament.name}, {build_match_label(match)}',
                'state': session.state.value,
                'needs_orga': _needs_orga(session),
                'detail': _state_detail(session, places.get(session.id)),
                'is_unclear': session.problem == Tmt2Problem.UNCLEAR_RESULT,
                'server': _server_text(session),
                'since': _since(session),
            }
        )

    rows.sort(
        key=lambda r: (
            not r['needs_orga'],
            _STATE_RANKS[Tmt2State(r['state'])],
            r['since'].replace(tzinfo=None),
        )
    )
    return rows


def _needs_orga(session: Tmt2Session) -> bool:
    return (
        session.state in (Tmt2State.FAILED, Tmt2State.NEEDS_ORGA)
        or session.problem is not None
    )


def _state_detail(session: Tmt2Session, place: int | None) -> str:
    """Return the line below the state tag, empty if there is none."""
    if session.state == Tmt2State.FAILED and session.last_error:
        return gettext(session.last_error)

    if session.problem == Tmt2Problem.UNCLEAR_RESULT:
        maps_a, maps_b = maps_score(session.maps)
        return gettext(
            '%(maps_a)d : %(maps_b)d maps, %(rounds_a)d : %(rounds_b)d rounds',
            maps_a=maps_a,
            maps_b=maps_b,
            rounds_a=sum(m.score_a for m in session.maps),
            rounds_b=sum(m.score_b for m in session.maps),
        )

    if session.problem is not None:
        return str(_PROBLEM_TEXTS[session.problem])

    if session.state == Tmt2State.LIVE:
        return _live_score(session)

    if session.state == Tmt2State.ASSIGNED:
        return gettext('Waiting for players')

    if session.state == Tmt2State.WAITING and place is not None:
        return gettext('Place %(place)d', place=place)

    return ''


def _live_score(session: Tmt2Session) -> str:
    current = next((m for m in session.maps if m.state == 'LIVE'), None)
    parts = []
    if session.best_of > 1:
        maps_a, maps_b = maps_score(session.maps)
        parts.append(f'{maps_a} : {maps_b}')
    if current is not None:
        parts.append(
            f'{_map_label(current.map_name)} '
            f'{current.score_a} : {current.score_b}'
        )
    return ', '.join(parts)


def _server_text(session: Tmt2Session) -> dict:
    """Return the address while the game can be joined, else what is left."""
    address = None
    if session.state in (Tmt2State.ASSIGNED, Tmt2State.LIVE):
        address = f'{session.server_ip}:{session.server_port}'
    is_returned = (
        session.state in (Tmt2State.FINISHED, Tmt2State.NEEDS_ORGA)
        and session.assigned_at is not None
    )
    return {'address': address, 'is_returned': is_returned}


def _since(session: Tmt2Session) -> datetime:
    """Return when the session got into what its row shows."""
    since = None
    if session.state == Tmt2State.LIVE:
        since = session.live_at
    elif session.state == Tmt2State.ASSIGNED:
        since = session.assigned_at
    elif session.state == Tmt2State.WAITING:
        since = session.queued_at
    elif session.state == Tmt2State.READY_CHECK:
        since = session.ready_check_since
    elif session.state in (Tmt2State.FAILED, Tmt2State.NEEDS_ORGA):
        since = session.alerted_at
    return since or session.updated_at
