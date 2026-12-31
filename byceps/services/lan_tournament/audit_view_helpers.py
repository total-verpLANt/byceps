"""
byceps.services.lan_tournament.audit_view_helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from flask_babel import gettext, ngettext

from byceps.services.lan_tournament import seed_code, tournament_repository
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    _audit_scope_label,
    _DISQUALIFICATION_EVENTS,
    _in_user_timezone,
    _REGISTRATION_STATUS_LABELS,
    _release_codes,
    _SCHEDULED_KIND_LABELS,
    _scheduled_outcome_label,
    _round_number,
    _seeding_event_details,
    _SEEDING_EVENT_LABELS,
    _SKIP_REASON_LABELS,
    _skip_reason_text,
    _TEAM_SKIP_REASON_LABELS,
    _tier_letter,
    build_match_label,
    gone_contestant_names,
    phase_match_labels,
    seeding_target_label,
    substitution_reason,
)
from byceps.services.lan_tournament.models.scheduled_action import (
    ScheduledActionKind,
)
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_log_entry import (
    TournamentLogEntry,
    TournamentLogEntryID,
)
from byceps.services.lan_tournament.table_view_helpers import rank_by_label
from byceps.services.user import user_service
from byceps.services.user.models import User, UserID


@dataclass(frozen=True, kw_only=True)
class EventGroup:
    """A filter of the audit page and the event types it holds."""

    label: Callable[[], str]
    area: Callable[[], str]
    event_types: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class AuditMatch:
    label: str
    sides: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class AuditNames:
    """The names behind the IDs of one page of entries."""

    users: Mapping[UserID, User]
    contestants: Mapping[str, str]
    matches: Mapping[str, AuditMatch]
    release_codes: Mapping[TournamentLogEntryID, str]

    def resolve(self, value: str) -> str:
        """Return the name behind an ID, or the value itself."""
        if value in self.contestants:
            return self.contestants[value]
        if value in self.matches:
            return self.matches[value].label
        user_id = _parse_uuid(value)
        if user_id is None:
            return value
        user = self.users.get(UserID(user_id))
        if user is None:
            return gettext('Deleted entry')
        return user.screen_name or gettext('Unknown')


@dataclass(frozen=True, kw_only=True)
class AuditRow:
    occurred_at: datetime
    area: str
    label: str
    subject: str | None
    context: str | None
    change: tuple[str | None, str] | None
    details: tuple[tuple[str, str], ...]
    person: str


# The query uses the event types as prefixes, so no type may start with the
# name of a type from another group.
EVENT_GROUPS: dict[str, EventGroup] = {
    'results': EventGroup(
        label=lambda: gettext('Results'),
        area=lambda: gettext('Results'),
        event_types=(
            'ffa-match-confirmed',
            'match-dispute-resolved',
            'match-dispute-sent',
            'match-dispute-withdrawn',
            'match-result-corrected',
            'match-result-entered',
            'match-result-retracted',
            'match-ruling-created',
            'score-submission-voided',
            'score-submissions-deleted',
        ),
    ),
    'participants': EventGroup(
        label=lambda: gettext('Participants'),
        area=lambda: gettext('Participants'),
        event_types=(
            'disqualification-lifted',
            'missing-players-removed',
            'participant-check-in-undone',
            'participant-checked-in',
            'participant-coin-overbooked',
            'participant-disqualified',
            'participant-left',
            'participant-no-show-removed',
            'participant-promoted',
            'participant-promotion-skipped',
            'participant-removed',
            'participant-replacement-added',
            'participant-substitute-accepted',
            'participant-substitute-approved',
            'participant-substitute-cancelled',
            'participant-substitute-declined',
            'participant-substitute-inserted',
            'participant-substitute-rejected',
            'participant-substitute-requested',
            'participant-substitute-returned',
            'participant-waitlist-expired',
            'participant-waitlist-left',
            'participant-waitlist-prioritized',
            'participant-waitlist-removed',
            'participant-waitlisted',
        ),
    ),
    'teams': EventGroup(
        label=lambda: gettext('Teams'),
        area=lambda: gettext('Teams'),
        event_types=(
            'team-admin-created',
            'team-deleted',
            'team-invitation-accepted',
            'team-invitation-declined',
            'team-invitation-sent',
            'team-invitation-withdrawn',
            'team-promoted',
            'team-promotion-skipped',
            'team-search-post-cleared',
            'team-search-post-set',
            'team-waitlist-expired',
            'team-waitlist-prioritized',
            'team-waitlist-removed',
            'team-waitlisted',
        ),
    ),
    'seeding': EventGroup(
        label=lambda: gettext('Seeding and playoffs'),
        area=lambda: gettext('Seeding'),
        event_types=(
            'bracket-cleared',
            'bracket-generated',
            'bracket-lobby-bye',
            'bracket-lobby-undersized',
            'bracket-regenerated',
            'bracket-single-survivor',
            'match-lobby-announced',
            'playoffs-de-fallback',
            'playoffs-released',
            'playoffs-shortfall',
            'playoffs-unreleased',
            'qualification-leaderboard-closed',
            'qualification-leaderboard-reopened',
            'qualification-tie-decided',
            'qualification-tie-withdrawn',
            'seeding-code-replayed',
            'seeding-drawn',
            'seeding-fixes-reset',
            'seeding-reordered',
            'seeding-reprefilled',
            'seeding-roster-reseeded',
            'seeding-separated',
            'seeding-swapped',
            'seeding-tier-changed',
            'seeding-tiers-resized',
        ),
    ),
    'status': EventGroup(
        label=lambda: gettext('Status and settings'),
        area=lambda: gettext('Status'),
        event_types=(
            'coin-settings-changed',
            'projector-screen-created',
            'projector-screen-deleted',
            'projector-screen-renamed',
            'projector-screen-settings-changed',
            'scheduled-action-run',
            'template-created',
            'template-deleted',
            'tmt2-servers-abandoned',
            'tmt2-settings-changed',
            'tmt2-simulator-changed',
            'tournament-config-exported',
            'tournament-config-imported',
            'tournament-deleted',
            'tournament-orga-assigned',
            'tournament-orga-revoked',
            'tournament-request-accepted',
            'tournament-request-edited',
            'tournament-request-rejected',
            'tournament-request-submitted',
            'tournament-request-tournament-created',
            'tournament-request-tournament-deleted',
            'tournament-request-withdrawn',
            'tournament-restarted',
            'tournament-status-changed',
        ),
    ),
    'readiness': EventGroup(
        label=lambda: gettext('Readiness and dashboard'),
        area=lambda: gettext('Readiness'),
        event_types=(
            'match-acknowledged',
            'match-pairing-invalidated',
            'match-pairing-refreshed',
            'match-pinned',
            'match-readiness-reset',
            'match-ready-claimed',
            'match-ready-revoked',
            'match-unpinned',
        ),
    ),
    'server': EventGroup(
        label=lambda: gettext('CS2 servers'),
        area=lambda: gettext('CS2 server'),
        event_types=(
            'tmt2-accept-maps-score',
            'tmt2-dismiss',
            'tmt2-map-chosen',
            'tmt2-map-drawn',
            'tmt2-problem',
            'tmt2-ready-confirmed',
            'tmt2-ready-withdrawn',
            'tmt2-release',
            'tmt2-restart-veto',
            'tmt2-result-entered',
            'tmt2-retry',
            'tmt2-server-assigned',
            'tmt2-server-kept',
            'tmt2-server-released',
            'tmt2-session-closed',
            'tmt2-started',
            'tmt2-take-over',
        ),
    ),
}


EVENT_LABELS: dict[str, Callable[[], str]] = {
    **_SEEDING_EVENT_LABELS,
    'seeding-drawn': lambda: gettext('Seeding drawn'),
    'bracket-generated': lambda: gettext('Bracket generated'),
    'bracket-regenerated': lambda: gettext('Bracket regenerated'),
    'match-result-entered': lambda: gettext('Result entered'),
    'match-result-corrected': lambda: gettext('Result corrected'),
    'match-result-retracted': lambda: gettext('Result retracted'),
    'ffa-match-confirmed': lambda: gettext('Lobby result confirmed'),
    'match-ruling-created': lambda: gettext('Match decided without playing'),
    'match-dispute-sent': lambda: gettext('Dispute sent'),
    'match-dispute-withdrawn': lambda: gettext('Dispute withdrawn'),
    'match-dispute-resolved': lambda: gettext('Dispute decided'),
    'participant-disqualified': lambda: gettext('Player disqualified'),
    'disqualification-lifted': lambda: gettext('Disqualification lifted'),
    'missing-players-removed': lambda: gettext('Missing players removed'),
    'match-ready-claimed': lambda: gettext('Readiness reported'),
    'match-ready-revoked': lambda: gettext('Readiness taken back'),
    'match-readiness-reset': lambda: gettext('Readiness reset'),
    'match-pairing-refreshed': lambda: gettext('Pairing refreshed'),
    'match-pairing-invalidated': lambda: gettext('Pairing changed'),
    'match-pinned': lambda: gettext('Match pinned'),
    'match-unpinned': lambda: gettext('Match unpinned'),
    'match-acknowledged': lambda: gettext('Match acknowledged'),
    'match-lobby-announced': lambda: gettext('Lobby announced'),
    'team-admin-created': lambda: gettext('Team created by an admin'),
    'team-deleted': lambda: gettext('Team deleted'),
    'coin-settings-changed': lambda: gettext('Coin settings changed'),
    'projector-screen-created': lambda: gettext('Projector screen created'),
    'projector-screen-deleted': lambda: gettext('Projector screen deleted'),
    'projector-screen-renamed': lambda: gettext('Projector screen renamed'),
    'projector-screen-settings-changed': lambda: gettext(
        'Projector screen settings changed'
    ),
    'template-created': lambda: gettext('Template created'),
    'template-deleted': lambda: gettext('Template deleted'),
    'tournament-config-exported': lambda: gettext('Configuration exported'),
    'tournament-config-imported': lambda: gettext('Configuration imported'),
    'tournament-deleted': lambda: gettext('Tournament deleted'),
    'tournament-orga-assigned': lambda: gettext('Orga assigned'),
    'tournament-orga-revoked': lambda: gettext('Orga removed'),
    'tournament-request-accepted': lambda: gettext('Request accepted'),
    'tournament-request-edited': lambda: gettext('Request edited'),
    'tournament-request-rejected': lambda: gettext('Request rejected'),
    'tournament-request-submitted': lambda: gettext('Request submitted'),
    'tournament-request-tournament-created': lambda: gettext(
        'Tournament created from the request'
    ),
    'tournament-request-tournament-deleted': lambda: gettext(
        'Tournament of the request deleted'
    ),
    'tournament-request-withdrawn': lambda: gettext('Request withdrawn'),
    'tournament-status-changed': lambda: gettext('Status changed'),
    'tmt2-problem': lambda: gettext('Server problem'),
    'tmt2-result-entered': lambda: gettext('Result entered from the server'),
    'tmt2-server-assigned': lambda: gettext('Server assigned'),
    'tmt2-server-released': lambda: gettext('Server given back'),
    'tmt2-server-kept': lambda: gettext('Server kept, the game has started'),
    'tmt2-servers-abandoned': lambda: gettext(
        'Servers given up at the old TMT2 address'
    ),
    'tmt2-settings-changed': lambda: gettext('TMT2 settings changed'),
    'tmt2-simulator-changed': lambda: gettext('Simulator changed'),
    'tmt2-accept-maps-score': lambda: gettext('Server result accepted by maps'),
    'tmt2-dismiss': lambda: gettext('Server problem dismissed'),
    'tmt2-map-chosen': lambda: gettext('Map chosen in the veto'),
    'tmt2-map-drawn': lambda: gettext('Map drawn after the time limit'),
    'tmt2-ready-confirmed': lambda: gettext('Ready for the server'),
    'tmt2-ready-withdrawn': lambda: gettext('Ready for the server taken back'),
    'tmt2-release': lambda: gettext('Server released'),
    'tmt2-restart-veto': lambda: gettext('Map veto restarted'),
    'tmt2-retry': lambda: gettext('Server step tried again'),
    'tmt2-session-closed': lambda: gettext('Server connection ended'),
    'tmt2-started': lambda: gettext('Server connection started'),
    'tmt2-take-over': lambda: gettext(
        'Match taken over from the server connector'
    ),
}


_SCORE_KEYS = ('scores', 'retracted_scores')
_CHANGE_KEYS = ('previous_scores', 'old_scores', 'new_scores')
_TIME_KEYS = ('due_at', 'preferred_start_time', 'preferred_end_time')
_USER_KEYS = ('user_id', 'user_ids', 'team_name')

_RULING_KIND_LABELS: dict[str, Callable[[], str]] = {
    'defwin': lambda: gettext('Defwin entered'),
    'random_defwin': lambda: gettext('Random defwin drawn'),
    'disqualification': lambda: gettext('Disqualification in this match'),
}

_RULING_REASON_LABELS: dict[str, Callable[[], str]] = {
    'other_tournament': lambda: gettext('Playing in another tournament'),
    'not_ready': lambda: gettext('Not ready in time'),
    'gave_up': lambda: gettext('Gave up'),
    'other': lambda: gettext('Other reason'),
}

_RESOLUTION_LABELS: dict[str, Callable[[], str]] = {
    'upheld': lambda: gettext('Result upheld'),
    'corrected': lambda: gettext('Result corrected'),
    'withdrawn': lambda: gettext('Dispute withdrawn'),
    'superseded': lambda: gettext('Superseded'),
}

_CORRECTION_CASE_LABELS: dict[str, Callable[[], str]] = {
    'no_downstream': lambda: gettext('No match affected'),
    'unconfirmed_downstream': lambda: gettext(
        'Following matches without a result adjusted'
    ),
    'confirmed_downstream': lambda: gettext(
        'Results of following matches retracted'
    ),
    'bracket_reset_deletion': lambda: gettext('Bracket reset match deleted'),
}

_DETAIL_LABELS: dict[str, Callable[[], str]] = {
    'actor_role': lambda: gettext('Acting as'),
    'auto_release_suspended': lambda: gettext('Automatic release suspended'),
    'automatic': lambda: gettext('Automatic'),
    'bracket_tournament_id': lambda: gettext('Bracket tournament'),
    'by': lambda: gettext('Edited by'),
    'cascaded_retracted_scores': lambda: gettext('Following results removed'),
    'candidate_user_id': lambda: gettext('Substitute'),
    'candidates': lambda: gettext('Drawn between'),
    'captain_user_id': lambda: gettext('Captain'),
    'case': lambda: gettext('Consequences'),
    'changed_fields': lambda: gettext('Changed fields'),
    'configured': lambda: gettext('Configured places'),
    'confirmed_result_count': lambda: gettext('Deleted results'),
    'confirmed_results': lambda: gettext('Confirmed results'),
    'contestant': lambda: gettext('Contestant'),
    'contestant_id': lambda: gettext('Contestant'),
    'contestant_ids': lambda: gettext('Tie order'),
    'contestants': lambda: gettext('Contestants'),
    'count': lambda: gettext('Count'),
    'decision_reason': lambda: gettext('Original reason'),
    'default_coins': lambda: gettext('Coins per user'),
    'document_sha256': lambda: gettext('File checksum'),
    'dropped_fixes': lambda: gettext('Dropped layout corrections'),
    'due_at': lambda: gettext('Planned for'),
    'enabled': lambda: gettext('Coins active'),
    'free_after': lambda: gettext('Free coins after'),
    'free_before': lambda: gettext('Free coins before'),
    'from': lambda: gettext('Previous mode'),
    'from_tier': lambda: gettext('Previous tier'),
    'game': lambda: gettext('Game'),
    'internal_note': lambda: gettext('Internal note'),
    'joiner_ids': lambda: gettext('Added contestants'),
    'kind': lambda: gettext('Automatic action'),
    'leaderboard_was_closed': lambda: gettext('Leaderboard was closed'),
    'leaver_ids': lambda: gettext('Removed contestants'),
    'lobbies': lambda: gettext('Lobby sizes'),
    'map_name': lambda: gettext('Map'),
    'match_count': lambda: gettext('Matches'),
    'match_ids': lambda: gettext('Matches'),
    'member_names': lambda: gettext('Members'),
    'minimum': lambda: gettext('Minimum'),
    'missing_user_ids': lambda: gettext('Not on site'),
    'mode': lambda: gettext('Mode'),
    'name': lambda: gettext('Name'),
    'new_status': lambda: gettext('New status'),
    'new_values': lambda: gettext('New values'),
    'note': lambda: gettext('Note'),
    'number': lambda: gettext('Request number'),
    'old_bracket_tournament_id': lambda: gettext('Previous bracket tournament'),
    'old_default_coins': lambda: gettext('Previous coins per user'),
    'old_enabled': lambda: gettext('Coins were active'),
    'old_mode': lambda: gettext('Previous mode'),
    'old_name': lambda: gettext('Previous name'),
    'old_seconds_per_view': lambda: gettext('Previous seconds per view'),
    'old_status': lambda: gettext('Previous status'),
    'old_tournament_ids': lambda: gettext('Previous tournaments'),
    'old_views': lambda: gettext('Previous views'),
    'outcome': lambda: gettext('Outcome'),
    'outdated': lambda: gettext('Decision was outdated'),
    'outgoing_user_id': lambda: gettext('Original player'),
    'phase': lambda: gettext('Phase'),
    'place_in_tier': lambda: gettext('Place in tier'),
    'placements': lambda: gettext('Placements'),
    'playoffs_were_released': lambda: gettext('Playoffs were released'),
    'pool': lambda: gettext('Pool'),
    'previous_display_status': lambda: gettext('Previous state'),
    'previous_seed_code': lambda: gettext('Previous seed code'),
    'previous_values': lambda: gettext('Previous values'),
    'problem': lambda: gettext('Problem'),
    'public_text': lambda: gettext('Public text'),
    'qualified': lambda: gettext('Qualified'),
    'qualifier_count': lambda: gettext('Qualified'),
    'rank_from': lambda: gettext('First place of the tie'),
    'rank_to': lambda: gettext('Last place of the tie'),
    'reason': lambda: gettext('Reason'),
    'resolution': lambda: gettext('Resolution'),
    'retracted_placements': lambda: gettext('Previous placements'),
    'retracted_scores': lambda: gettext('Previous score'),
    'roster_after': lambda: gettext('Registrations after'),
    'roster_before': lambda: gettext('Registrations before'),
    'round': lambda: gettext('Round'),
    'scope': lambda: gettext('Tie scope'),
    'score': lambda: gettext('Score'),
    'score_entry_count': lambda: gettext('Deleted highscore entries'),
    'scores': lambda: gettext('Score'),
    'seconds_per_view': lambda: gettext('Seconds per view'),
    'seed_code': lambda: gettext('Seed code'),
    'side': lambda: gettext('Side'),
    'simulated': lambda: gettext('Simulated'),
    'source': lambda: gettext('Origin of the substitution'),
    'state': lambda: gettext('State'),
    'superseded': lambda: gettext('Replaced decisions'),
    'target': lambda: gettext('Seeding for'),
    'team_id': lambda: gettext('Team'),
    'team_name': lambda: gettext('Team name'),
    'tier_count': lambda: gettext('Tiers'),
    'to': lambda: gettext('New mode'),
    'to_tier': lambda: gettext('New tier'),
    'tournament_ids': lambda: gettext('Tournaments'),
    'tournament_name': lambda: gettext('Tournament name'),
    'tournament_status': lambda: gettext('Tournament status'),
    'trigger': lambda: gettext('Triggered by action'),
    'triggered_by': lambda: gettext('Triggered by'),
    'user_id': lambda: gettext('User'),
    'user_ids': lambda: gettext('Users'),
    'views': lambda: gettext('Views'),
}

# Keys of the mappings inside a data value.
_NESTED_LABELS: dict[str, Callable[[], str]] = {
    'placement': lambda: gettext('Placement'),
    'points': lambda: gettext('Points'),
}

_FIELD_LABELS: dict[str, Callable[[], str]] = {
    'name': lambda: gettext('Name'),
    'game': lambda: gettext('Game'),
    'game_format': lambda: gettext('Game format'),
    'elimination_mode': lambda: gettext('Elimination mode'),
    'team_size': lambda: gettext('Team size'),
    'participant_limit': lambda: gettext('Participant limit'),
    'preferred_start_time': lambda: gettext('Preferred start'),
    'preferred_end_time': lambda: gettext('Preferred end'),
    'description': lambda: gettext('Description'),
    'special_rules': lambda: gettext('Special rules'),
    'notes': lambda: gettext('Notes'),
    'desired_template': lambda: gettext('Desired template'),
    'mode': lambda: gettext('Mode'),
    'base_url': lambda: gettext('TMT2 address'),
    'access_token': lambda: gettext('Access token'),
    'webhook_base_url': lambda: gettext('Webhook address'),
    'log_address': lambda: gettext('Log address'),
    'bot_user_id': lambda: gettext('Account for automatic results'),
    'sim_answer': lambda: gettext('Simulated answer'),
    'sim_server_count': lambda: gettext('Simulated servers'),
    'sim_auto': lambda: gettext('Matches play themselves'),
}

_SCREEN_MODE_LABELS: dict[str, Callable[[], str]] = {
    'show': lambda: gettext('Rotating show'),
    'matches': lambda: gettext('Matches'),
    'bracket': lambda: gettext('Bracket'),
}

_SCREEN_VIEW_LABELS: dict[str, Callable[[], str]] = {
    'now': lambda: gettext('Up now'),
    'results': lambda: gettext('Latest results'),
    'starts': lambda: gettext('Next starts'),
    'winners': lambda: gettext('Winners'),
    'standings': lambda: gettext('Bracket or table'),
}

# The words for stored codes, by the data key that holds the code.
_VALUE_LABELS: dict[str, dict[str, Callable[[], str]]] = {
    'actor_role': {
        'player': lambda: gettext('Player'),
        'orga': lambda: gettext('Orga'),
    },
    'by': {
        'proposer': lambda: gettext('Proposer'),
        'admin': lambda: gettext('Admin'),
    },
    'elimination_mode': {
        'SINGLE_ELIMINATION': lambda: gettext('Single elimination'),
        'DOUBLE_ELIMINATION': lambda: gettext('Double elimination'),
        'ROUND_ROBIN': lambda: gettext('Round robin'),
        'NONE': lambda: gettext('None'),
    },
    'from': {
        'SINGLE_ELIMINATION': lambda: gettext('Single elimination'),
        'DOUBLE_ELIMINATION': lambda: gettext('Double elimination'),
        'ROUND_ROBIN': lambda: gettext('Round robin'),
        'NONE': lambda: gettext('None'),
    },
    'game_format': {
        'ONE_V_ONE': lambda: gettext('1v1'),
        'FREE_FOR_ALL': lambda: gettext('Free-for-all'),
        'HIGHSCORE': lambda: gettext('Highscore'),
    },
    'mode': {
        'manual': lambda: gettext('Manual'),
        'automatic': lambda: gettext('Automatic'),
        **_SCREEN_MODE_LABELS,
    },
    'old_mode': _SCREEN_MODE_LABELS,
    'new_status': {
        'DRAFT': lambda: gettext('Draft'),
        'REGISTRATION_OPEN': lambda: gettext('Registration open'),
        'REGISTRATION_CLOSED': lambda: gettext('Registration closed'),
        'ONGOING': lambda: gettext('Ongoing'),
        'PAUSED': lambda: gettext('Paused'),
        'COMPLETED': lambda: gettext('Completed'),
        'CANCELLED': lambda: gettext('Cancelled'),
    },
    'old_status': {
        'DRAFT': lambda: gettext('Draft'),
        'REGISTRATION_OPEN': lambda: gettext('Registration open'),
        'REGISTRATION_CLOSED': lambda: gettext('Registration closed'),
        'ONGOING': lambda: gettext('Ongoing'),
        'PAUSED': lambda: gettext('Paused'),
        'COMPLETED': lambda: gettext('Completed'),
        'CANCELLED': lambda: gettext('Cancelled'),
    },
    'pool': {
        'WB': lambda: gettext('Winners Pool'),
        'LB': lambda: gettext('Losers Pool'),
        'SE': lambda: gettext('Single elimination'),
    },
    'previous_display_status': {
        'not_yet_occupied': lambda: gettext('Not yet occupied'),
        'open': lambda: gettext('Not ready'),
        'partially_ready': lambda: gettext('Partially ready'),
        'both_ready': lambda: gettext('Both ready'),
    },
    'side': {
        'a': lambda: gettext('Side A'),
        'b': lambda: gettext('Side B'),
    },
    'source': {
        'request': lambda: gettext('Request of the team'),
        'admin_direct': lambda: gettext('Entered by an admin'),
    },
    'to': {
        'SINGLE_ELIMINATION': lambda: gettext('Single elimination'),
        'DOUBLE_ELIMINATION': lambda: gettext('Double elimination'),
        'ROUND_ROBIN': lambda: gettext('Round robin'),
        'NONE': lambda: gettext('None'),
    },
    'tournament_status': {
        'DRAFT': lambda: gettext('Draft'),
        'REGISTRATION_OPEN': lambda: gettext('Registration open'),
        'REGISTRATION_CLOSED': lambda: gettext('Registration closed'),
        'ONGOING': lambda: gettext('Ongoing'),
        'PAUSED': lambda: gettext('Paused'),
        'COMPLETED': lambda: gettext('Completed'),
        'CANCELLED': lambda: gettext('Cancelled'),
    },
    'trigger': {
        'admin_add_member': lambda: gettext('Member added by an admin'),
        'admin_add_participant': lambda: gettext(
            'Participant added by an admin'
        ),
        'admin_create_team_with_members': lambda: gettext(
            'Team created by an admin'
        ),
        'admin_remove_participant': lambda: gettext(
            'Participant removed by an admin'
        ),
        'correct_match_result': lambda: gettext('Result correction'),
        'create_team_with_restart': lambda: gettext('Restart with a new team'),
        'disqualify': lambda: gettext('Disqualification'),
        'generate_from_seeding': lambda: gettext('Bracket generation'),
        'remove_participants_without_tickets': lambda: gettext(
            'Removal of participants without ticket'
        ),
        'remove_team_member': lambda: gettext('Team member removed'),
        'reopen': lambda: gettext('Tournament reopened'),
        'unconfirm_match': lambda: gettext('Result retraction'),
        'unrelease_playoffs': lambda: gettext('Playoff release taken back'),
        'unspecified': lambda: gettext('Unknown'),
        'withdraw_decision': lambda: gettext('Tie decision withdrawn'),
    },
}


def _team_disqualified_label() -> str:
    return gettext('Team disqualified')


# The technical score of a decision is shown as the kind of the decision.
_DECIDED_WORDS: dict[str, Callable[[], str]] = {
    'defwin': lambda: gettext('Defwin'),
    'random_defwin': lambda: gettext('Random defwin'),
    'disqualification': lambda: gettext('Disqualified'),
}

# Purely technical: clocks, counters and IDs that no reader can resolve.
_HIDDEN_KEYS = frozenset(
    {
        'a',
        'after_assignment',
        'b',
        'brand_id',
        'contestant_kind',
        'entry_id',
        'episode_id',
        'format',
        'format_version',
        'member_ids',
        'occurred_at',
        'outgoing_participant_id',
        'p',
        'pairing_generation',
        'pairing_id',
        'participant_id',
        'participant_ids',
        'party_id',
        'previous_pairing_generation',
        'previous_pairing_id',
        'q',
        'readiness_revision',
        'ready_at',
        'revision',
        'revoked_at',
        'scores_applied',
        'screen_id',
        'session_id',
        'submission_id',
        'substitution_id',
        'template_id',
        'tournament_id',
        'unit_p',
        'unit_q',
        'version',
    }
)

# Keys that other lines of the row show. The ID of the public comment says
# nothing to a reader; the match page shows the comment.
_ROW_KEYS = frozenset(
    {
        'cascaded_decision_kinds',
        'comment_id',
        'decision_kind',
        'match_id',
        'missing_count',
        'sides',
        'winner',
        *_CHANGE_KEYS,
    }
)

# Events whose match line also names the two sides.
_SIDE_EVENTS = frozenset(
    {
        'ffa-match-confirmed',
        'match-dispute-resolved',
        'match-dispute-sent',
        'match-dispute-withdrawn',
        'match-result-corrected',
        'match-result-entered',
        'match-result-retracted',
        'match-ruling-created',
    }
)

_USER_SUBJECT_EVENTS = frozenset(
    {
        'disqualification-lifted',
        'participant-disqualified',
        'participant-left',
        'participant-removed',
        'participant-replacement-added',
        'tournament-orga-assigned',
        'tournament-orga-revoked',
    }
)
_NAME_SUBJECT_EVENTS = frozenset(
    {
        'projector-screen-created',
        'projector-screen-deleted',
        'projector-screen-settings-changed',
        'team-admin-created',
        'template-created',
        'template-deleted',
        'tournament-deleted',
    }
)


def group_of(event_type: str) -> str | None:
    """Return the key of the group that holds the event type."""
    for key, group in EVENT_GROUPS.items():
        if event_type in group.event_types:
            return key
    return None


def rank_areas() -> dict[str, int]:
    """Return the alphabetical position of the area of each event type."""
    return rank_by_label(
        {
            event_type: group.area()
            for group in EVENT_GROUPS.values()
            for event_type in group.event_types
        }
    )


def rank_actions(samples: Mapping[str, TournamentLogEntry]) -> dict[str, int]:
    """Return the alphabetical position of the label of each sample."""
    return rank_by_label(
        {
            key: _label(entry.event_type, entry.data)
            for key, entry in samples.items()
        }
    )


def build_audit_names(
    tournament: Tournament | None, entries: Sequence[TournamentLogEntry]
) -> AuditNames:
    """Look up every name the entries need, with a fixed number of queries."""
    mentioned = {found for entry in entries for found in _uuids_in(entry.data)}
    if tournament is None:
        # Entries of no tournament name no contestant and no match.
        return AuditNames(
            users=user_service.get_users_indexed_by_id(
                {e.initiator_id for e in entries if e.initiator_id}
            ),
            contestants={},
            matches={},
            release_codes={},
        )

    participants = tournament_repository.get_participants_for_tournament(
        tournament.id, include_removed=True
    )
    users = user_service.get_users_indexed_by_id(
        {p.user_id for p in participants}
        | {e.initiator_id for e in entries if e.initiator_id}
        | {UserID(found) for found in mentioned}
    )

    teams = tournament_repository.get_teams_for_tournament(
        tournament.id, include_removed=True, include_waiting=True
    )
    contestants = {str(team.id): team.name for team in teams}
    for participant in participants:
        user = users.get(participant.user_id)
        contestants[str(participant.id)] = (
            user.screen_name
            if user is not None and user.screen_name
            else gettext('Unknown')
        )

    contestants.update(
        gone_contestant_names(tournament.id, entries, contestants)
    )

    matches = tournament_repository.get_matches_for_tournament(tournament.id)
    contestants_by_match = tournament_repository.get_contestants_for_tournament(
        tournament.id
    )
    phase_labels = (
        phase_match_labels(tournament, matches)
        if tournament.has_playoffs
        else {}
    )
    audit_matches = {}
    for match in matches:
        if match.id not in mentioned:
            continue
        label = build_match_label(match)
        phase_label = phase_labels.get(str(match.id))
        if phase_label:
            label = f'{phase_label} \u00b7 {label}'
        audit_matches[str(match.id)] = AuditMatch(
            label=label,
            sides=tuple(
                str(c.team_id or c.participant_id)
                for c in contestants_by_match.get(match.id, [])
                if c.team_id or c.participant_id
            ),
        )

    release_codes = {
        entries[index].id: code
        for index, code in _release_codes(entries).items()
    }

    return AuditNames(
        users=users,
        contestants=contestants,
        matches=audit_matches,
        release_codes=release_codes,
    )


def describe(entry: TournamentLogEntry, names: AuditNames) -> AuditRow:
    """Put one log entry into the words of the audit page."""
    data = entry.data
    group = group_of(entry.event_type)
    match_id = data.get('match_id')
    match = names.matches.get(match_id) if isinstance(match_id, str) else None
    subject = _subject(entry.event_type, data, names)
    context = _context(entry, names, match)

    said: set[str] = set()
    if entry.event_type == 'team-deleted':
        said.update({'team_id', 'team_name'})
    elif subject is not None:
        if entry.event_type in _NAME_SUBJECT_EVENTS:
            said.add('name')
        elif entry.event_type in _USER_SUBJECT_EVENTS:
            said.update(_USER_KEYS)
            # A team reads as its name, so the members are still news.
            if _is_whole_team(data):
                said.discard('user_ids')
    # Without a match, the context line is made of the data itself.
    if context and match_id is None and 'missing_count' not in data:
        said |= _said_by_context(entry.event_type, data)

    return AuditRow(
        occurred_at=entry.occurred_at,
        area=EVENT_GROUPS[group].area() if group else '\u2013',
        label=_label(entry.event_type, data),
        subject=subject,
        context=context,
        change=_score_change(entry.event_type, data, match),
        details=tuple(_details(entry.event_type, data, names, match, said)),
        person=_person(entry.initiator_id, names),
    )


def _label(event_type: str, data: Mapping[str, Any]) -> str:
    label = None
    if event_type == 'tournament-status-changed':
        label = _status_change_label(data)
    elif event_type == 'match-ruling-created':
        label = _lookup(_RULING_KIND_LABELS, data.get('kind'))
    elif event_type == 'participant-disqualified' and _is_whole_team(data):
        label = _team_disqualified_label
    if label is None:
        label = EVENT_LABELS.get(event_type)

    # An unknown type keeps its technical name.
    return label() if label is not None else event_type


def _status_change_label(
    data: Mapping[str, Any],
) -> Callable[[], str] | None:
    old, new = data.get('old_status'), data.get('new_status')
    if new == 'REGISTRATION_OPEN' and old != 'REGISTRATION_CLOSED':
        return lambda: gettext('Registration opened')
    if new == 'ONGOING':
        if old == 'PAUSED':
            return lambda: gettext('Tournament resumed')
        if old == 'COMPLETED':
            return lambda: gettext('Tournament reopened')
        return lambda: gettext('Tournament started')
    if new == 'PAUSED':
        return lambda: gettext('Tournament paused')
    if new == 'COMPLETED':
        return lambda: gettext('Tournament completed')
    if new == 'CANCELLED':
        return lambda: gettext('Tournament cancelled')
    return _lookup(_REGISTRATION_STATUS_LABELS, new)


def _lookup(
    labels: Mapping[str, Callable[[], str]], key: Any
) -> Callable[[], str] | None:
    return labels.get(key) if isinstance(key, str) else None


def _subject(
    event_type: str, data: Mapping[str, Any], names: AuditNames
) -> str | None:
    if event_type == 'match-dispute-resolved':
        label = _lookup(_RESOLUTION_LABELS, data.get('resolution'))
        return label() if label is not None else None

    if event_type == 'team-deleted':
        return data.get('team_name') or None

    if event_type in _NAME_SUBJECT_EVENTS:
        name = data.get('name')
        return name if isinstance(name, str) and name else None

    if event_type not in _USER_SUBJECT_EVENTS:
        return None

    team_name = data.get('team_name')
    if not isinstance(team_name, str):
        team_name = ''
    if _is_whole_team(data):
        return team_name

    user_ids = data.get('user_ids')
    if not isinstance(user_ids, list):
        user_ids = [data.get('user_id')]
    users = ', '.join(names.resolve(i) for i in user_ids if isinstance(i, str))
    if users and team_name:
        return f'{users} ({team_name})'
    return users or team_name or None


def _is_whole_team(data: Mapping[str, Any]) -> bool:
    # One player is logged as `user_id`, a team as `user_ids`.
    return isinstance(data.get('user_ids'), list) and bool(
        data.get('team_name')
    )


def _said_by_context(event_type: str, data: Mapping[str, Any]) -> set[str]:
    """Return the keys that the context line of a seeding event words."""
    if event_type.startswith('qualification-tie-'):
        return {
            'contestant_ids',
            'decision_reason',
            'rank_from',
            'rank_to',
            'reason',
            'scope',
        }
    if event_type == 'playoffs-released':
        if 'qualifier_count' in data:
            return {'mode', 'qualifier_count'}
        return {'mode', 'match_count'}
    if event_type in (
        'playoffs-unreleased',
        'qualification-leaderboard-reopened',
    ):
        return {'reason', 'auto_release_suspended'}
    if event_type == 'playoffs-shortfall':
        return {'configured', 'qualified'}
    if event_type == 'playoffs-de-fallback':
        return {'qualified'}
    if event_type == 'score-submission-voided':
        return {'contestant_id', 'reason', 'score'}
    if event_type == 'score-submissions-deleted':
        return {'count'}
    if event_type.startswith('participant-substitute-'):
        note = (
            {'note'}
            if event_type == 'participant-substitute-requested'
            else {'reason'}
        )
        return {'candidate_user_id', 'outgoing_user_id'} | note
    if event_type == 'participant-coin-overbooked':
        return {'free_after', 'free_before', 'reason', 'user_id'}
    if event_type in (
        'participant-check-in-undone',
        'participant-checked-in',
        'participant-no-show-removed',
    ):
        return {'user_id', 'user_ids'}
    if event_type in (
        'participant-promoted',
        'participant-promotion-skipped',
        'participant-waitlist-left',
        'participant-waitlist-prioritized',
        'participant-waitlist-removed',
        'participant-waitlisted',
    ):
        return {'reason', 'user_id'}
    if event_type == 'participant-waitlist-expired':
        return {'count'}
    if event_type.startswith('participant-'):
        return {'roster_after', 'roster_before'}
    if event_type.startswith(('team-search-', 'team-invitation-')):
        return {'reason', 'team_id' if 'team_id' in data else 'user_id'}
    if event_type.startswith('team-'):
        return {'reason', 'team_name'}
    if event_type == 'tournament-restarted':
        return {
            'confirmed_result_count',
            'reason',
            'score_entry_count',
            'team_name',
        }
    if event_type == 'scheduled-action-run':
        return {'due_at', 'kind', 'outcome'}
    if event_type in ('seeding-reordered', 'seeding-tier-changed'):
        return {'contestant_id', 'from_tier', 'place_in_tier', 'to_tier'}
    if event_type == 'seeding-reprefilled':
        return {'automatic'}
    if event_type in ('seeding-fixes-reset', 'seeding-tiers-resized'):
        return {'dropped_fixes', 'tier_count'}
    if event_type == 'seeding-roster-reseeded':
        return {'leaver_ids'}
    if event_type == 'bracket-lobby-bye':
        return {'contestant', 'pool', 'round'}
    if event_type == 'bracket-single-survivor':
        return {'contestant', 'round'}
    if event_type == 'bracket-lobby-undersized':
        return {'lobbies', 'minimum', 'pool', 'reason'}
    return set()


def _context(
    entry: TournamentLogEntry,
    names: AuditNames,
    match: AuditMatch | None,
) -> str | None:
    data = entry.data
    if isinstance(data.get('match_id'), str):
        if match is None:
            return gettext('The match no longer exists')
        sides = _sides_text(entry.event_type, data, names, match)
        return f'{match.label}: {sides}' if sides else match.label

    missing = data.get('missing_count')
    if isinstance(missing, int) and missing > 0:
        return ngettext(
            '%(num)s player not on site, start confirmed',
            '%(num)s players not on site, start confirmed',
            missing,
        )

    if entry.event_type in (*_DISQUALIFICATION_EVENTS, 'team-deleted'):
        # The subject already names the player or the team.
        return None

    return (
        _seeding_event_details(
            entry.event_type,
            data,
            names.contestants,
            names.release_codes.get(entry.id),
            names.users,
        )
        or None
    )


def _sides_text(
    event_type: str,
    data: Mapping[str, Any],
    names: AuditNames,
    match: AuditMatch,
) -> str | None:
    if event_type not in _SIDE_EVENTS:
        return None

    sides = data.get('sides')
    if not isinstance(sides, list):
        sides = match.sides
    sides = [str(side) for side in sides]
    if len(sides) != 2:
        return None

    winner = data.get('winner')
    if winner in sides:
        loser = sides[1] if sides[0] == winner else sides[0]
        return gettext(
            '%(winner)s wins against %(loser)s',
            winner=names.resolve(str(winner)),
            loser=names.resolve(loser),
        )
    return gettext(
        '%(first)s against %(second)s',
        first=names.resolve(sides[0]),
        second=names.resolve(sides[1]),
    )


def _score_change(
    event_type: str, data: Mapping[str, Any], match: AuditMatch | None
) -> tuple[str | None, str] | None:
    previous = data.get('previous_scores', data.get('old_scores'))
    new = data.get('new_scores')
    if not (isinstance(previous, Mapping) and isinstance(new, Mapping)):
        return None

    # Both lines list the contestants in the same order.
    order = _score_order(match, previous, new)
    if not order:
        return None
    if (
        event_type == 'match-dispute-resolved'
        and data.get('resolution') == 'upheld'
    ):
        return None, _score_line(new, order)
    decided = _decided_word(data.get('decision_kind'))
    return decided or _score_line(previous, order), _score_line(new, order)


def _decided_word(kind: Any) -> str | None:
    label = _lookup(_DECIDED_WORDS, kind)
    return label() if label is not None else None


def _score_order(
    match: AuditMatch | None, *scores: Mapping[str, Any]
) -> list[str]:
    keys = dict.fromkeys(key for mapping in scores for key in mapping)
    sides = match.sides if match else ()
    return [s for s in sides if s in keys] + [k for k in keys if k not in sides]


def _score_line(scores: Mapping[str, Any], order: Sequence[str]) -> str:
    return ' : '.join(
        '\u2013' if scores.get(key) is None else str(scores[key])
        for key in order
    )


def _details(
    event_type: str,
    data: Mapping[str, Any],
    names: AuditNames,
    match: AuditMatch | None,
    said: set[str],
) -> Iterator[tuple[str, str]]:
    shown = _ROW_KEYS | _HIDDEN_KEYS | said
    if event_type == 'match-ruling-created':
        shown |= {'kind'}
    elif event_type == 'match-dispute-resolved':
        shown |= {'resolution'}
    elif event_type == 'tournament-status-changed':
        # The action names the new status.
        if _status_change_label(data) is not None:
            shown |= {'old_status', 'new_status'}
    elif event_type == 'bracket-generated' and data.get('contestants'):
        shown |= {'target'}

    if match is not None:
        # The match line names the phase.
        shown |= {'phase'}

    # "All tournaments", "no views" and "no bracket" are values of a setting.
    empty_is_news = event_type == 'projector-screen-settings-changed'

    for key, value in data.items():
        if key in shown:
            continue
        if not empty_is_news and (value is None or value in ('', [], {})):
            continue
        # A free-for-all result has no score.
        if (
            key in _SCORE_KEYS
            and isinstance(value, Mapping)
            and all(score is None for score in value.values())
        ):
            continue
        label = _DETAIL_LABELS.get(key)
        # Without a match, the text is only shown here in the admin.
        if (
            key == 'public_text'
            and event_type in _DISQUALIFICATION_EVENTS
            and 'match_id' not in data
        ):
            label = _DETAIL_LABELS['reason']
        yield (
            label() if label is not None else key,
            _detail_value(event_type, key, data, names, match),
        )


def _detail_value(
    event_type: str,
    key: str,
    data: Mapping[str, Any],
    names: AuditNames,
    match: AuditMatch | None,
) -> str:
    value = data[key]
    if key == 'case':
        label = _lookup(_CORRECTION_CASE_LABELS, value)
        if label is not None:
            return label()
    elif key == 'resolution':
        label = _lookup(_RESOLUTION_LABELS, value)
        if label is not None:
            return label()
    elif key == 'round':
        return str(_round_number(value))
    elif key in ('tournament_ids', 'old_tournament_ids'):
        # The page has no tournament names at hand, so they are counted.
        if value is None:
            return gettext('All running')
        return _tournament_count(len(value))
    elif key in ('bracket_tournament_id', 'old_bracket_tournament_id'):
        return '\u2013' if value is None else _tournament_count(1)
    elif key in ('views', 'old_views'):
        return ', '.join(_screen_view_name(v) for v in value) or '\u2013'
    elif key == 'phase':
        return gettext('Playoffs') if value == 2 else gettext('Group phase')
    elif key == 'internal_note' and value == 'present':
        return gettext('Present, not logged')
    elif key == 'reason' and isinstance(value, str):
        return _reason_text(event_type, value)
    elif key == 'retracted_scores' and _decided_word(data.get('decision_kind')):
        return str(_decided_word(data.get('decision_kind')))
    elif key in _SCORE_KEYS and isinstance(value, Mapping):
        return _score_line(value, _score_order(match, value))
    elif key == 'cascaded_retracted_scores' and isinstance(value, Mapping):
        kinds = data.get('cascaded_decision_kinds')
        if not isinstance(kinds, Mapping):
            kinds = {}
        return '; '.join(
            f'{_match_name(match_id, names)}: '
            + (
                _decided_word(kinds.get(match_id))
                or _score_line(scores, _score_order(None, scores))
            )
            for match_id, scores in value.items()
            if isinstance(scores, Mapping)
        )
    elif key in ('previous_values', 'new_values') and isinstance(
        value, Mapping
    ):
        return '; '.join(
            f'{_field_name(field)}: {_coded_value(field, item, names)}'
            for field, item in value.items()
        )
    elif key == 'changed_fields' and isinstance(value, list):
        return ', '.join(_field_name(field) for field in value)
    elif key == 'confirmed_results' and isinstance(value, Mapping):
        # The matches are gone, so only their number can be said.
        return str(len(value))
    return _coded_value(key, value, names)


def _tournament_count(count: int) -> str:
    return ngettext('%(num)s tournament', '%(num)s tournaments', count)


def _screen_view_name(view: Any) -> str:
    label = _lookup(_SCREEN_VIEW_LABELS, view)
    return label() if label is not None else str(view)


def _match_name(match_id: str, names: AuditNames) -> str:
    match = names.matches.get(match_id)
    return match.label if match else gettext('Deleted match')


def _field_name(field: Any) -> str:
    label = _lookup(_FIELD_LABELS, field)
    return label() if label is not None else str(field)


def _coded_value(key: str, value: Any, names: AuditNames) -> str:
    """Put a stored code into words; anything else stays as it is."""
    label = _lookup(_VALUE_LABELS.get(key, {}), value)
    if label is not None:
        return label()
    if isinstance(value, str):
        if key == 'kind' and value in ScheduledActionKind.__members__:
            return _SCHEDULED_KIND_LABELS[ScheduledActionKind[value]]()
        if key == 'outcome':
            return _scheduled_outcome_label(value)
        if key == 'scope':
            return _audit_scope_label(value) or value
        if key == 'target':
            # The Grand Final has a target of its own.
            if value == 'ffa:GF':
                return gettext('Grand Final')
            return seeding_target_label(value)
        if key in ('seed_code', 'previous_seed_code'):
            return seed_code.format_seed_code(value)
        if key in _TIME_KEYS:
            return _time_text(value)
    if key in ('from_tier', 'to_tier') and isinstance(value, int):
        return _tier_letter(value)
    return _plain_value(value, names)


def _time_text(value: str) -> str:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return _in_user_timezone(moment).strftime('%d.%m.%Y %H:%M')


def _reason_text(event_type: str, reason: str) -> str:
    """Translate the reasons the system wrote; typed ones stay as typed."""
    if event_type == 'match-ruling-created':
        label = _RULING_REASON_LABELS.get(reason)
        return label() if label is not None else reason
    if event_type.startswith('participant-substitute-'):
        return substitution_reason(reason) or reason
    if event_type == 'participant-promotion-skipped':
        return _skip_reason_text(reason, _SKIP_REASON_LABELS)
    if event_type == 'team-promotion-skipped':
        return _skip_reason_text(reason, _TEAM_SKIP_REASON_LABELS)
    return reason


def _plain_value(value: Any, names: AuditNames) -> str:
    if value is None:
        return '\u2013'
    if isinstance(value, bool):
        return gettext('Yes') if value else gettext('No')
    if isinstance(value, str):
        return names.resolve(value)
    if isinstance(value, Mapping):
        nested = all(key in _NESTED_LABELS for key in value)
        return (', ' if nested else '; ').join(
            f'{_NESTED_LABELS[k]() if nested else names.resolve(str(k))}: '
            f'{_plain_value(v, names)}'
            for k, v in value.items()
        )
    if isinstance(value, Iterable):
        return ', '.join(_plain_value(v, names) for v in value) or '\u2013'
    return str(value)


def _person(initiator_id: UserID | None, names: AuditNames) -> str:
    if initiator_id is None:
        return gettext('System')
    user = names.users.get(initiator_id)
    if user is None or not user.screen_name:
        return gettext('Unknown')
    return user.screen_name


def _uuids_in(value: Any) -> Iterator[UUID]:
    """Yield every ID of a data payload, dictionary keys included."""
    if isinstance(value, str):
        found = _parse_uuid(value)
        if found is not None:
            yield found
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _uuids_in(key)
            yield from _uuids_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from _uuids_in(item)


def _parse_uuid(value: str) -> UUID | None:
    if len(value) not in (32, 36):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None
