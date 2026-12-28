"""
byceps.services.lan_tournament.start_flow_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The guided way of the admin pages from the registration to the start.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from flask_babel import gettext, ngettext

from byceps.services.user.models import User

from .lan_tournament_view_helpers import (
    build_scheduled_action_rows,
    needs_seeding,
    StartGate,
)
from .models.bracket import Bracket
from .models.contestant_type import ContestantType
from .models.elimination_mode import EliminationMode
from .models.scheduled_action import ScheduledAction, ScheduledActionKind
from .models.tournament import Tournament
from .models.tournament_match import TournamentMatch
from .models.tournament_match_to_contestant import TournamentMatchToContestant
from .models.tournament_participant import TournamentParticipantID
from .models.tournament_status import TournamentStatus
from .models.tournament_team import TournamentTeam, TournamentTeamID
from .tournament_domain_service import derive_contestant_type
from .tournament_seeding_service import InitialDraftPeek


@dataclass(frozen=True, kw_only=True)
class FlowStep:
    key: str  # registration, seeding, check, running
    label: str
    state: str  # done, current, todo


@dataclass(frozen=True, kw_only=True)
class StartFlow:
    steps: tuple[FlowStep, ...]
    current: str  # draft, registration, seeding, check
    has_seeding: bool


@dataclass(frozen=True, kw_only=True)
class SeedingStep:
    kind: str  # players, reseed, generate
    text: str


@dataclass(frozen=True, kw_only=True)
class ChecklistItem:
    state: str  # ok, warn, err
    text: str


@dataclass(frozen=True, kw_only=True)
class RoundOneCard:
    match: TournamentMatch | None  # set for a knockout match
    label: str | None  # set for a group or a lobby
    entries: tuple[str | None, ...]  # `None` is a bye


def build_start_flow(
    tournament: Tournament,
    seeding_reason: str | None = None,
    *,
    on_board: bool = False,
) -> StartFlow | None:
    """Return the steps to the start, `None` once there are none left."""
    has_seeding = needs_seeding(tournament)
    match tournament.tournament_status:
        case TournamentStatus.DRAFT:
            current = 'draft'
        case TournamentStatus.REGISTRATION_OPEN:
            current = 'registration'
        case TournamentStatus.REGISTRATION_CLOSED:
            seeding_is_due = on_board or (
                has_seeding and seeding_reason is not None
            )
            current = 'seeding' if seeding_is_due else 'check'
        case _:
            return None

    labels = {
        'registration': gettext('Registration'),
        'seeding': gettext('Seeding'),
        'check': gettext('Check the start'),
        'running': gettext('Running'),
    }
    if not has_seeding:
        del labels['seeding']

    keys = list(labels)
    position = keys.index(current) if current in keys else None
    steps = tuple(
        FlowStep(
            key=key,
            label=label,
            state=(
                'todo'
                if position is None or index > position
                else 'current'
                if index == position
                else 'done'
            ),
        )
        for index, (key, label) in enumerate(labels.items())
    )

    return StartFlow(steps=steps, current=current, has_seeding=has_seeding)


def build_seeding_step(
    seeding_reason: str, peek: InitialDraftPeek
) -> SeedingStep:
    """Return what the seeding step asks for, and why."""
    if peek.shortage is not None:
        msgid, params = peek.shortage
        return SeedingStep(
            kind='players',
            text=' '.join(
                (
                    gettext(msgid, **params),
                    gettext('Reopen the registration and add participants.'),
                )
            ),
        )
    if peek.stale:
        return SeedingStep(
            kind='reseed',
            text=gettext('The seeding is out of date. Re-seed, then generate.'),
        )
    if peek.outdated:
        return SeedingStep(
            kind='generate',
            text=gettext(
                'The seeding is up to date. Now generate the matches again.'
            ),
        )
    return SeedingStep(kind='generate', text=gettext(seeding_reason))


def build_next_planned_action(
    tournament: Tournament,
    actions: Sequence[ScheduledAction],
    now: datetime,
) -> dict[str, Any] | None:
    """Return the next automatic action that still has something to do."""
    status = tournament.tournament_status
    spent = set()
    if status is not TournamentStatus.DRAFT:
        spent.add(ScheduledActionKind.OPEN_REGISTRATION)
    if status is TournamentStatus.REGISTRATION_CLOSED:
        spent.add(ScheduledActionKind.CLOSE_REGISTRATION)

    open_actions = [
        action
        for action in actions
        if action.done_at is None and action.kind not in spent
    ]
    upcoming = [
        row
        for row in build_scheduled_action_rows(tournament, open_actions, now)
        if not row['is_late']
    ]
    if not upcoming:
        return None

    row = min(upcoming, key=lambda row: row['due_at'])
    return {'kind_label': row['kind_label'], 'due_at': row['due_at']}


def build_start_checklist(
    tournament: Tournament,
    gate: StartGate,
    *,
    contestant_count: int,
    layout_changed: bool,
    coins_enabled: bool,
) -> tuple[ChecklistItem, ...]:
    """Return the start conditions that apply to the tournament."""
    is_team = (
        derive_contestant_type(
            tournament.contestant_type,
            tournament.max_players_in_team,
            tournament.min_players_in_team,
        )
        == ContestantType.TEAM
    )
    items = [_count_item(tournament, contestant_count, is_team)]

    if gate.missing is None:
        if contestant_count:
            items.append(
                ChecklistItem(state='ok', text=gettext('Everybody is here'))
            )
    else:
        items.append(
            ChecklistItem(
                state='warn',
                text=ngettext(
                    '%(num)s of %(total)s is not here yet',
                    '%(num)s of %(total)s are not here yet',
                    len(gate.missing.missing),
                    total=gate.missing.total,
                ),
            )
        )

    if needs_seeding(tournament):
        items.append(
            ChecklistItem(
                state='warn',
                text=gettext('The seeding was changed after the generation'),
            )
            if layout_changed
            else ChecklistItem(
                state='ok',
                text=gettext('Seeding and generated matches agree'),
            )
        )

    # A blocked gate has not checked the coins.
    if coins_enabled and gate.state != 'blocked':
        items.append(
            ChecklistItem(
                state='warn',
                text=gettext(
                    'Participants have more coins bound than they own'
                ),
            )
            if gate.coin_conflicts
            else ChecklistItem(state='ok', text=gettext('No coin conflicts'))
        )

    if is_team and tournament.min_players_in_team:
        items.append(
            ChecklistItem(state='err', text=gettext('Some teams are too small'))
            if gate.incomplete_teams
            else ChecklistItem(
                state='ok', text=gettext('All teams are complete')
            )
        )

    return tuple(items)


def build_round_one(
    tournament: Tournament,
    match_data: Sequence[Mapping[str, Any]],
    teams_by_id: Mapping[TournamentTeamID, TournamentTeam],
    participants_by_id: Mapping[TournamentParticipantID, User],
) -> tuple[RoundOneCard, ...]:
    """Return the cards of the first round from the generated matches."""
    game_format = tournament.game_format
    if game_format is None or not needs_seeding(tournament):
        return ()

    entries = [
        (
            data['match'],
            tuple(
                _contestant_name(c, teams_by_id, participants_by_id)
                for c in data['contestants']
            ),
        )
        for data in match_data
        if data['match'].phase == 1
    ]

    if game_format.uses_placements:
        return _lobby_cards(entries)
    if tournament.elimination_mode is EliminationMode.ROUND_ROBIN:
        return _group_cards(entries)
    return _knockout_cards(entries)


def _count_item(
    tournament: Tournament, count: int, is_team: bool
) -> ChecklistItem:
    if is_team:
        text = ngettext('%(num)s team', '%(num)s teams', count)
        minimum = tournament.min_teams
    else:
        text = ngettext('%(num)s participant', '%(num)s participants', count)
        minimum = tournament.min_players

    if minimum is None or count >= minimum:
        return ChecklistItem(state='ok' if count else 'warn', text=text)

    shortfall = gettext(
        'fewer than the planned minimum of %(min)s', min=minimum
    )
    return ChecklistItem(state='warn', text=f'{text}, {shortfall}')


def _contestant_name(
    contestant: TournamentMatchToContestant,
    teams_by_id: Mapping[TournamentTeamID, TournamentTeam],
    participants_by_id: Mapping[TournamentParticipantID, User],
) -> str:
    if contestant.team_id:
        team = teams_by_id.get(contestant.team_id)
        if team is not None:
            return team.name
    if contestant.participant_id:
        user = participants_by_id.get(contestant.participant_id)
        if user is not None and user.screen_name:
            return user.screen_name
    return gettext('Unknown')


def _knockout_cards(
    entries: list[tuple[TournamentMatch, tuple[str, ...]]],
) -> tuple[RoundOneCard, ...]:
    first_round = sorted(
        (
            (match, names)
            for match, names in entries
            if match.round == 0 and match.bracket in (None, Bracket.WINNERS)
        ),
        key=lambda entry: entry[0].match_order or 0,
    )
    return tuple(
        RoundOneCard(
            match=match,
            label=None,
            entries=(names[0], None) if len(names) == 1 else names,
        )
        for match, names in first_round
    )


def _group_cards(
    entries: list[tuple[TournamentMatch, tuple[str, ...]]],
) -> tuple[RoundOneCard, ...]:
    groups: dict[int, dict[str, None]] = {}
    for match, names in entries:
        groups.setdefault(match.group_order or 0, {}).update(
            dict.fromkeys(names)
        )

    return tuple(
        RoundOneCard(
            match=None,
            label=(
                gettext('Everyone plays everyone')
                if len(groups) == 1
                else gettext('Group %(letter)s', letter=chr(ord('A') + group))
            ),
            entries=tuple(names),
        )
        for group, names in sorted(groups.items())
    )


def _lobby_cards(
    entries: list[tuple[TournamentMatch, tuple[str, ...]]],
) -> tuple[RoundOneCard, ...]:
    lobbies = sorted(
        ((match, names) for match, names in entries if match.round == 0),
        key=lambda entry: entry[0].group_order or 0,
    )
    return tuple(
        RoundOneCard(
            match=None,
            label=gettext('Lobby %(n)s', n=(match.group_order or 0) + 1),
            entries=names,
        )
        for match, names in lobbies
    )
