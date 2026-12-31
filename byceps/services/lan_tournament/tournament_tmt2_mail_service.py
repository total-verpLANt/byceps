"""
byceps.services.lan_tournament.tournament_tmt2_mail_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The four mails of an automatic match. None of them holds connect data.
"""

from collections.abc import Callable
from dataclasses import dataclass

from flask_babel import force_locale, lazy_gettext
import structlog

from byceps.services.brand.models import Brand
from byceps.services.email.models import EmailConfig
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.user import user_service
from byceps.services.user.models import UserID
from byceps.util.l10n import get_default_locale

from . import (
    tournament_notification_service as notifications,
    tournament_orga_service,
    tournament_repository,
)
from .models.tmt2 import Tmt2Problem, Tmt2Session
from .models.tournament import Tournament
from .models.tournament_details import (
    DEFAULT_FIRST_STEP_MINUTES,
    DEFAULT_STEP_SECONDS,
)
from .models.tournament_match import MatchSide, TournamentMatch
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .tournament_tmt2_domain_service import series_maps


log = structlog.get_logger()


_PROBLEM_TEXTS = {
    Tmt2Problem.NO_SERVER: lazy_gettext('No server found'),
    Tmt2Problem.SIDE_NOT_READY: lazy_gettext(
        'A side has not confirmed that it is ready'
    ),
    Tmt2Problem.UNCLEAR_RESULT: lazy_gettext('The result is unclear'),
    Tmt2Problem.STOPPED: lazy_gettext(
        'The match was stopped in TMT2 without a result'
    ),
    Tmt2Problem.ALREADY_DECIDED: lazy_gettext(
        'The match is already confirmed with another result'
    ),
    Tmt2Problem.LOCKED: lazy_gettext('The match is locked by a dispute'),
    Tmt2Problem.REFUSED: lazy_gettext('The result could not be entered'),
}
_UNKNOWN_PROBLEM_TEXT = lazy_gettext('The match does not continue by itself')

_MAP_PREFIXES = frozenset({'ar', 'cs', 'de'})


@dataclass(frozen=True, kw_only=True)
class _Context:
    tournament: Tournament
    match: TournamentMatch
    brand: Brand
    email_config: EmailConfig
    contestants: tuple[TournamentMatchToContestant, ...]  # side A, side B
    names: tuple[str, str]
    match_url: str


def send_veto_open(session: Tmt2Session) -> None:
    """Tell both captains that the map veto is open. Never raise."""
    _guarded('tmt2-veto-open', session, _send_veto_open)


def send_confirm_ready(session: Tmt2Session) -> None:
    """Ask both captains to confirm that their side is ready. Never raise."""
    _guarded('tmt2-confirm-ready', session, _send_confirm_ready)


def send_server_ready(session: Tmt2Session) -> None:
    """Tell all members of both sides that the server is ready. Never raise."""
    _guarded('tmt2-server-ready', session, _send_server_ready)


def send_orga_needed(session: Tmt2Session) -> None:
    """Tell the orgas of the tournament about a stuck match. Never raise."""
    _guarded('tmt2-orga-needed', session, _send_orga_needed)


def _guarded(
    label: str,
    session: Tmt2Session,
    sender: Callable[[str, Tmt2Session, _Context], None],
) -> None:
    try:
        context = _load_context(label, session)
        if context is not None:
            sender(label, session, context)
    except Exception as exc:
        # No traceback: its frames hold the session with the server address.
        log.warning(
            'tmt2_mail_failed',
            mail=label,
            match_id=str(session.match_id),
            error=type(exc).__name__,
        )


def _send_veto_open(
    label: str, session: Tmt2Session, context: _Context
) -> None:
    details = context.tournament.details
    start_index = 0 if session.start_side == MatchSide.A else 1
    first_minutes = details.tmt2_first_step_minutes
    step_seconds = details.tmt2_step_seconds

    for index, user_id in _captains(context):
        _send(
            label,
            context,
            user_id,
            notifications.SNIPPET_NAME_TMT2_VETO_OPEN_BODY,
            notifications.SNIPPET_NAME_TMT2_VETO_OPEN_SUBJECT,
            {
                'opponent_name': context.names[1 - index],
                'starting_name': context.names[start_index],
                'first_step_minutes': str(
                    first_minutes or DEFAULT_FIRST_STEP_MINUTES
                ),
                'step_seconds': str(step_seconds or DEFAULT_STEP_SECONDS),
            },
        )


def _send_confirm_ready(
    label: str, session: Tmt2Session, context: _Context
) -> None:
    map_list = '\n'.join(
        f'{number}. {_map_label(name)}'
        for number, name in enumerate(series_maps(session.steps), start=1)
    )

    for index, user_id in _captains(context):
        _send(
            label,
            context,
            user_id,
            notifications.SNIPPET_NAME_TMT2_CONFIRM_READY_BODY,
            notifications.SNIPPET_NAME_TMT2_CONFIRM_READY_SUBJECT,
            {
                'opponent_name': context.names[1 - index],
                'map_list': map_list,
            },
        )


def _send_server_ready(
    label: str, session: Tmt2Session, context: _Context
) -> None:
    maps = series_maps(session.steps)
    first_map = _map_label(maps[0]) if maps else '?'

    # A user is mailed once, on the side of their own contestant.
    index_by_user_id: dict[UserID, int] = {}
    for index, contestant in enumerate(context.contestants):
        for user_id in notifications._resolve_user_ids_for_contestant(
            contestant
        ):
            index_by_user_id.setdefault(user_id, index)

    for user_id, index in index_by_user_id.items():
        _send(
            label,
            context,
            user_id,
            notifications.SNIPPET_NAME_TMT2_SERVER_READY_BODY,
            notifications.SNIPPET_NAME_TMT2_SERVER_READY_SUBJECT,
            {
                'opponent_name': context.names[1 - index],
                'first_map': first_map,
            },
        )


def _send_orga_needed(
    label: str, session: Tmt2Session, context: _Context
) -> None:
    text = (
        _UNKNOWN_PROBLEM_TEXT
        if session.problem is None
        else _PROBLEM_TEXTS[session.problem]
    )
    orgas = tournament_orga_service.get_orgas_for_tournament(
        session.tournament_id
    )

    for orga in orgas:
        _send(
            label,
            context,
            orga.user_id,
            notifications.SNIPPET_NAME_TMT2_ORGA_NEEDED_BODY,
            notifications.SNIPPET_NAME_TMT2_ORGA_NEEDED_SUBJECT,
            {'name_a': context.names[0], 'name_b': context.names[1]},
            localized={'problem': text},
        )


def _send(
    label: str,
    context: _Context,
    user_id: UserID,
    body_snippet_name: str,
    subject_snippet_name: str,
    values: dict[str, str],
    *,
    localized: dict[str, object] | None = None,
) -> None:
    """Mail one recipient; a failure does not stop the others."""
    try:
        if localized:
            locale = user_service.find_locale(user_id) or get_default_locale()
            with force_locale(locale):
                values = values | {k: str(v) for k, v in localized.items()}

        notifications._send_formatted_email(
            user_id=user_id,
            sender=context.email_config.sender,
            brand=context.brand,
            body_snippet_name=body_snippet_name,
            subject_snippet_name=subject_snippet_name,
            format_kwargs={
                'tournament_name': context.tournament.name,
                'match_round': _round_number(context.match),
                'match_url': context.match_url,
                **values,
            },
            notification_label=label,
            extra_log_fields={'match_id': str(context.match.id)},
        )
    except Exception as exc:
        log.warning(
            'tmt2_mail_failed_for_recipient',
            mail=label,
            match_id=str(context.match.id),
            user_id=str(user_id),
            error=type(exc).__name__,
        )


def _load_context(label: str, session: Tmt2Session) -> _Context | None:
    shared = notifications._load_match_mail_context(
        session.tournament_id, session.match_id, label
    )
    if shared is None:
        return None
    tournament, match, brand, email_config = shared

    by_id = {
        str(c.id): c
        for c in tournament_repository.get_contestants_for_match(match.id)
    }
    side_a = by_id.get(str(session.contestant_a_id))
    side_b = by_id.get(str(session.contestant_b_id))
    if side_a is None or side_b is None:
        log.warning(
            'tmt2_mail_pairing_changed', mail=label, match_id=str(match.id)
        )
        return None

    return _Context(
        tournament=tournament,
        match=match,
        brand=brand,
        email_config=email_config,
        contestants=(side_a, side_b),
        names=(
            _side_name(side_a),
            _side_name(side_b),
        ),
        match_url=_match_url(tournament.party_id, brand, match),
    )


def _side_name(contestant: TournamentMatchToContestant) -> str:
    """Return the team name or the screen name, nothing added."""
    if contestant.team_id is not None:
        return tournament_repository.get_team(contestant.team_id).name

    if contestant.participant_id is not None:
        participant = tournament_repository.get_participant(
            contestant.participant_id
        )
        user = user_service.get_user(participant.user_id)
        return user.screen_name or 'Unknown'

    return 'TBD'


def _round_number(match: TournamentMatch) -> str:
    """Count the rounds from 1, as the match page does."""
    return '?' if match.round is None else str(match.round + 1)


def _match_url(party_id: PartyID, brand: Brand, match: TournamentMatch) -> str:
    """Return the match page on the site of the party, or an empty string."""
    sites = sorted(
        (
            site
            for site in site_service.get_sites_for_brand(brand.id)
            if site.party_id == party_id
        ),
        key=lambda s: (not s.enabled, s.archived, s.server_name),
    )
    if not sites:
        return ''

    return f'https://{sites[0].server_name}/lan-tournaments/matches/{match.id}'


def _captains(context: _Context) -> list[tuple[int, UserID]]:
    """Return the captain or single player of each side, once per user."""
    captains: dict[UserID, int] = {}
    for index, contestant in enumerate(context.contestants):
        if contestant.team_id is not None:
            team = tournament_repository.get_team(contestant.team_id)
            captains.setdefault(team.captain_user_id, index)
        else:
            for user_id in notifications._resolve_user_ids_for_contestant(
                contestant
            ):
                captains.setdefault(user_id, index)

    return [(index, user_id) for user_id, index in captains.items()]


def _map_label(map_name: str) -> str:
    """Turn a map name such as `de_nuke` into `Nuke`."""
    prefix, separator, rest = map_name.partition('_')
    if separator and rest and prefix in _MAP_PREFIXES:
        return rest[:1].upper() + rest[1:]
    return map_name
