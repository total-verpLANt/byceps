"""
byceps.services.lan_tournament.tournament_tmt2_settings_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The per-party connector settings and the connection test.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, UTC
import ipaddress
import re
from urllib.parse import urlsplit

import structlog

from byceps.services.party.models import PartyID
from byceps.services.user import user_service
from byceps.services.user.models import UserID
from byceps.util.result import Err, Ok, Result

from . import (
    tmt2_gateway,
    tournament_repository,
    tournament_tmt2_domain_service,
    tournament_tmt2_repository,
)
from .models.tmt2 import (
    SimAnswer,
    Tmt2Mode,
    Tmt2PartySettings,
    Tmt2Session,
)
from .tournament_log_service import create_log_entry


log = structlog.get_logger()


URL_INVALID_ERROR = (
    'Enter an http or https URL without credentials, query or fragment.'
)
TOKEN_REQUIRED_ERROR = 'Enter the TMT2 access token.'  # noqa: S105
TOKEN_INVALID_ERROR = 'The TMT2 access token contains invalid characters.'  # noqa: S105
STALE_SETTINGS_ERROR = (
    'The TMT2 settings were changed meanwhile. Reload and try again.'
)
NOT_CONFIGURED_ERROR = 'Save the TMT2 settings first.'
MODE_CHANGE_ERROR = 'The mode can only be changed while no match is open.'
URL_CHANGE_ERROR = (
    'The TMT2 address can only be changed while no match is open.'
)
BOT_USER_ERROR = (
    'The account for automatic results does not exist or is not active.'
)
SERVER_COUNT_ERROR = 'Enter a number of simulated servers from 0 to 32.'

URL_MAX_LENGTH = 512
TOKEN_MAX_LENGTH = 256
SIM_SERVER_COUNT_MAX = 32
DEFAULT_SIM_SERVER_COUNT = 2

# The revision column is a 32-bit integer.
_MAX_REVISION = 2**31 - 1

_SCHEMES = frozenset({'http', 'https'})
# The URL characters of RFC 3986, but no `?`, `#` and `@`.
_URL_PATTERN = re.compile(r"[A-Za-z0-9._~:/\[\]!$&'()*+,;=%-]+")
_HOST_PATTERN = re.compile(r'[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?')


def get_settings(party_id: PartyID) -> Tmt2PartySettings | None:
    """Return the connector settings of the party, or `None`."""
    return tournament_tmt2_repository.find_settings(party_id)


def is_valid_url(value: str) -> bool:
    """Tell whether `value` is an http(s) URL TMT2 can be reached at.

    Credentials, a query and a fragment are refused: the URL is logged,
    and the access token is sent to it.
    """
    if len(value) > URL_MAX_LENGTH or not _URL_PATTERN.fullmatch(value):
        return False

    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False

    return (
        parts.scheme in _SCHEMES
        and _is_valid_host(parts.hostname)
        and port != 0
    )


def is_valid_token(value: str) -> bool:
    """Tell whether `value` can be sent as a bearer token."""
    return (
        0 < len(value) <= TOKEN_MAX_LENGTH
        and value.isascii()
        and value.isprintable()
        and ' ' not in value
    )


def save_settings(
    party_id: PartyID,
    *,
    mode: Tmt2Mode,
    base_url: str | None,
    access_token: str | None,
    webhook_base_url: str | None,
    log_address: str | None,
    bot_user_id: UserID,
    expected_revision: int | None,
    initiator_id: UserID,
) -> Result[Tmt2PartySettings, str]:
    """Store the settings of the party if they are still the ones read.

    A blank `access_token` keeps the stored one. It is required whenever
    `base_url` changes, so a stored token is never sent to an address it
    was not entered for. The simulator needs neither of them.
    `expected_revision` is `None` while the party has no settings yet.
    """
    base_url = (base_url or '').strip() or None
    webhook_base_url = (webhook_base_url or '').strip() or None
    log_address = (log_address or '').strip() or None
    new_token = (access_token or '').strip()

    urls = [base_url, webhook_base_url, log_address]
    if not all(is_valid_url(url) for url in urls if url is not None):
        return Err(URL_INVALID_ERROR)
    if mode == Tmt2Mode.TMT2 and base_url is None:
        return Err(URL_INVALID_ERROR)

    if new_token and not is_valid_token(new_token):
        return Err(TOKEN_INVALID_ERROR)

    if not _is_usable_revision(expected_revision):
        return Err(STALE_SETTINGS_ERROR)

    if user_service.find_active_user(bot_user_id) is None:
        return Err(BOT_USER_ERROR)

    try:
        existing = tournament_tmt2_repository.lock_settings(party_id)
        checked = _check_change(
            party_id, existing, mode, base_url, new_token, expected_revision
        )
        if checked.is_err():
            tournament_repository.rollback_session()
            return Err(checked.unwrap_err())
        token, abandoned = checked.unwrap()

        saved = tournament_tmt2_repository.upsert_settings_flush(
            Tmt2PartySettings(
                party_id=party_id,
                mode=mode,
                base_url=base_url,
                access_token=token,
                webhook_base_url=webhook_base_url,
                log_address=log_address,
                bot_user_id=bot_user_id,
                sim_answer=(
                    existing.sim_answer if existing else SimAnswer.NORMAL
                ),
                sim_server_count=(
                    existing.sim_server_count
                    if existing
                    else DEFAULT_SIM_SERVER_COUNT
                ),
                sim_auto=existing.sim_auto if existing else False,
                revision=1,
                updated_at=datetime.now(UTC),
                updated_by=initiator_id,
            ),
            expected_revision=expected_revision,
        )
        if saved is None:
            tournament_repository.rollback_session()
            return Err(STALE_SETTINGS_ERROR)

        _abandon_servers(party_id, abandoned, initiator_id)
        _audit_change(
            'tmt2-settings-changed',
            initiator_id,
            existing,
            saved,
            (
                'mode',
                'base_url',
                'access_token',
                'webhook_base_url',
                'log_address',
                'bot_user_id',
            ),
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    if existing is not None and (existing.mode, existing.base_url) != (
        saved.mode,
        saved.base_url,
    ):
        _forget_health(party_id)

    log.info(
        'tmt2_settings_saved',
        party_id=str(party_id),
        actor_id=str(initiator_id),
        mode=saved.mode.value,
        base_url=saved.base_url,
        revision=saved.revision,
    )

    return Ok(saved)


def _forget_health(party_id: PartyID) -> None:
    """Clear what was observed at the previous backend."""
    try:
        tournament_tmt2_repository.merge_health_flush(
            party_id,
            last_contact_at=None,
            last_duration_ms=None,
            last_error_at=None,
            last_error=None,
            token_ok=None,
            token_checked_at=None,
            servers_total=None,
            servers_free=None,
            servers_disabled=None,
            webhook_at=None,
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        log.exception('tmt2_health_reset_failed', party_id=str(party_id))


def save_sim_answer(
    party_id: PartyID, answer: SimAnswer, *, initiator_id: UserID
) -> Result[Tmt2PartySettings, str]:
    """Set how the simulator answers from now on."""
    return _save_sim(
        party_id, initiator_id, lambda s: replace(s, sim_answer=answer)
    )


def save_sim_flow(
    party_id: PartyID,
    *,
    server_count: int,
    auto: bool,
    initiator_id: UserID,
) -> Result[Tmt2PartySettings, str]:
    """Set the number of simulated servers and who plays new matches."""
    if not 0 <= server_count <= SIM_SERVER_COUNT_MAX:
        return Err(SERVER_COUNT_ERROR)

    return _save_sim(
        party_id,
        initiator_id,
        lambda s: replace(s, sim_server_count=server_count, sim_auto=auto),
    )


def test_connection(party_id: PartyID) -> Result[tuple[int, int], str]:
    """Return `(free, total)` game servers as the backend reports them.

    This makes one blocking call, so it belongs to the admin button and
    to jobs only.
    """
    settings = tournament_tmt2_repository.find_settings(party_id)
    if settings is None:
        return Err(NOT_CONFIGURED_ERROR)

    result = tmt2_gateway.for_party(settings).list_game_servers()
    if result.is_err():
        return Err(result.unwrap_err().value)

    servers = result.unwrap()
    free = sum(1 for s in servers if s.usable and s.tmt_match_id is None)
    return Ok((free, len(servers)))


def _check_change(
    party_id: PartyID,
    existing: Tmt2PartySettings | None,
    mode: Tmt2Mode,
    base_url: str | None,
    new_token: str,
    expected_revision: int | None,
) -> Result[tuple[str | None, list[Tmt2Session]], str]:
    """Check a change against the stored settings.

    Return the token, and the closed sessions whose server is given up
    because their host cannot be reached.
    """
    if (existing.revision if existing else None) != expected_revision:
        return Err(STALE_SETTINGS_ERROR)

    if (
        existing is not None
        and existing.mode != mode
        and tournament_tmt2_repository.get_open_sessions_for_party(party_id)
    ):
        return Err(MODE_CHANGE_ERROR)

    abandoned: list[Tmt2Session] = []
    if existing is not None and existing.base_url != base_url:
        if tournament_tmt2_repository.get_open_sessions_for_party(party_id):
            return Err(URL_CHANGE_ERROR)
        abandoned = tournament_tmt2_repository.get_closed_sessions_with_server(
            party_id, Tmt2Mode.TMT2
        )
        # A release sent to another address would leave them occupied.
        if abandoned and not _is_host_gone(existing):
            return Err(URL_CHANGE_ERROR)

    token: str | None = new_token or None
    if token is None and base_url is not None:
        if existing is None or existing.base_url != base_url:
            return Err(TOKEN_REQUIRED_ERROR)
        token = existing.access_token

    if mode == Tmt2Mode.TMT2 and token is None:
        return Err(TOKEN_REQUIRED_ERROR)

    return Ok((token, abandoned))


def _is_host_gone(settings: Tmt2PartySettings) -> bool:
    """Tell if the last call to TMT2 got no answer at all.

    Reads the health record only; any HTTP answer counts as contact.
    """
    # In simulator mode the record says nothing about the TMT2 host.
    if settings.mode != Tmt2Mode.TMT2:
        return False

    health = tournament_tmt2_repository.find_health(settings.party_id)
    return (
        health is not None
        and health.last_error == tmt2_gateway.Tmt2Error.UNREACHABLE.value
        and health.last_error_at is not None
        and (
            health.last_contact_at is None
            or health.last_contact_at < health.last_error_at
        )
    )


def _abandon_servers(
    party_id: PartyID, sessions: list[Tmt2Session], initiator_id: UserID
) -> None:
    """Forget the servers of closed sessions on a host that is gone."""
    if not sessions:
        return

    # Tournament rows first, then the sessions, as everywhere.
    for tournament_id in sorted({s.tournament_id for s in sessions}, key=str):
        tournament_repository.lock_tournament_for_update(tournament_id)

    match_ids = []
    for found in sorted(sessions, key=lambda s: str(s.id)):
        session = tournament_tmt2_repository.lock_session(found.id)
        if session is None or session.tmt_match_id is None:
            continue
        tournament_tmt2_repository.update_session_flush(
            replace(
                tournament_tmt2_domain_service.without_server(session),
                updated_at=datetime.now(UTC),
            )
        )
        match_ids.append(str(session.match_id))

    create_log_entry(
        'tmt2-servers-abandoned',
        None,
        initiator_id,
        data={'party_id': str(party_id), 'match_ids': match_ids},
        commit=False,
    )


def _save_sim(
    party_id: PartyID,
    initiator_id: UserID,
    change: Callable[[Tmt2PartySettings], Tmt2PartySettings],
) -> Result[Tmt2PartySettings, str]:
    try:
        existing = tournament_tmt2_repository.lock_settings(party_id)
        if existing is None:
            tournament_repository.rollback_session()
            return Err(NOT_CONFIGURED_ERROR)

        saved = tournament_tmt2_repository.upsert_settings_flush(
            replace(
                change(existing),
                updated_at=datetime.now(UTC),
                updated_by=initiator_id,
            ),
            expected_revision=existing.revision,
        )
        if saved is None:
            tournament_repository.rollback_session()
            return Err(STALE_SETTINGS_ERROR)

        _audit_change(
            'tmt2-simulator-changed',
            initiator_id,
            existing,
            saved,
            ('sim_answer', 'sim_server_count', 'sim_auto'),
        )
        tournament_repository.commit_session()
    except Exception:
        tournament_repository.rollback_session()
        raise

    return Ok(saved)


def _audit_change(
    event_type: str,
    initiator_id: UserID,
    before: Tmt2PartySettings | None,
    after: Tmt2PartySettings,
    fields: tuple[str, ...],
) -> None:
    """Note which fields changed, never their values."""
    changed = [
        name
        for name in fields
        if getattr(before, name, None) != getattr(after, name)
    ]
    create_log_entry(
        event_type,
        None,
        initiator_id,
        data={'party_id': str(after.party_id), 'changed_fields': changed},
        commit=False,
    )


def _is_usable_revision(revision: object) -> bool:
    if revision is None:
        return True

    return type(revision) is int and 1 <= revision <= _MAX_REVISION


def _is_valid_host(host: str | None) -> bool:
    if not host:
        return False

    if _HOST_PATTERN.fullmatch(host):
        return True

    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return False

    return True
