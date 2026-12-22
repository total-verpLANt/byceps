import ast
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from byceps.services.authn.session.models import CurrentUser
from byceps.services.lan_tournament import (
    tournament_dashboard_coordination_service as service,
    tournament_dashboard_service as dashboard_service,
)
from byceps.services.lan_tournament.blueprints import dashboard_forms
from byceps.services.lan_tournament.models.operational_timing import (
    MatchDueEpisode,
    MatchDueEpisodeID,
    MatchEscalationAcknowledgement,
    OperationalClock,
)
from byceps.services.lan_tournament.models.tournament import (
    Tournament,
    TournamentID,
)
from byceps.services.lan_tournament.models.tournament_dashboard import (
    AckUnavailableReason,
    DashboardScope,
    DashboardSettings,
)
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
    TournamentMatchID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.tournament_operational_domain_service import (
    clock_value_us,
)
from byceps.services.party.models import PartyID
from byceps.services.user.models import User, UserID
from byceps.util.result import Err, Ok

from tests.helpers import generate_uuid


PARTY = PartyID('gv-36-acks')
MINUTE_US = 60_000_000
MINUTE = timedelta(minutes=1)
MICROSECOND = timedelta(microseconds=1)

# The tournament started three hours before `NOW`, and ran ever since.
START = datetime(2026, 10, 8, 9, 0, 0)
NOW = datetime(2026, 10, 8, 12, 0, 0)
CLOCK_AT_NOW_US = 180 * MINUTE_US
# The due episode opened twenty active minutes before `NOW`: yellow.
WAIT_MINUTES = 20
DEPLOYMENT = DashboardSettings(
    yellow_minutes=15,
    red_minutes=45,
    poll_seconds=30,
    page_size=50,
    threshold_source='deployment',
)

MODULE = Path(service.__file__)


def _user(name: str) -> User:
    return User(
        id=UserID(generate_uuid()),
        screen_name=name,
        initialized=True,
        suspended=False,
        deleted=False,
        avatar_url='',
    )


def _viewer(user: User) -> CurrentUser:
    return CurrentUser.create_authenticated(user, None, frozenset())


class Database:
    """Committed and staged rows, so a rollback has something to undo."""

    def __init__(self) -> None:
        self.episodes: dict[TournamentMatchID, MatchDueEpisode] = {}
        self.acks: list[MatchEscalationAcknowledgement] = []
        self.entries: list[dict] = []
        self._staged: tuple[dict, list, list] | None = None

    def staged(self) -> tuple[dict, list, list]:
        if self._staged is None:
            self._staged = (
                dict(self.episodes),
                list(self.acks),
                list(self.entries),
            )
        return self._staged

    def visible(self) -> tuple[dict, list, list]:
        if self._staged is not None:
            return self._staged

        return self.episodes, self.acks, self.entries

    def commit(self) -> None:
        if self._staged is not None:
            self.episodes, self.acks, self.entries = self._staged
        self._staged = None

    def rollback(self) -> None:
        self._staged = None

    def snapshot(self) -> tuple:
        return (dict(self.episodes), list(self.acks), list(self.entries))


class FakeRepository:
    """Offers exactly `ALLOWED_REPOSITORY_CALLS`; anything else is an error."""

    def __init__(self, world: 'World') -> None:
        self._world = world

    def find_match(self, match_id):
        self._world.calls.append('find_match')
        return self._world.matches.get(match_id)

    def lock_tournament_for_update(self, tournament_id):
        self._world.calls.append('lock_tournament_for_update')
        self._world.locked.append(tournament_id)

    def lock_matches_for_update(self, match_ids):
        self._world.calls.append('lock_matches_for_update')
        assert self._world.locked, 'a match was locked before its tournament'
        self._world.locked.extend(match_ids)

    def find_match_fresh(self, match_id):
        self._world.calls.append('find_match_fresh')
        assert match_id in self._world.locked
        return self._world.matches.get(match_id)

    def get_tournament(self, tournament_id, *, fresh=False):
        self._world.calls.append('get_tournament')
        assert fresh, 'the tournament must be read afresh after the lock'
        return self._world.tournaments[tournament_id]

    def find_open_due_episode(self, match_id):
        self._world.calls.append('find_open_due_episode')
        assert self._world.locked, 'an episode was read without the locks'
        return self._world.database.visible()[0].get(match_id)

    def find_latest_escalation_ack(self, episode_id):
        self._world.calls.append('find_latest_escalation_ack')
        assert self._world.locked, 'an ack was read without the locks'
        acks = [
            ack
            for ack in self._world.database.visible()[1]
            if ack.episode_id == episode_id
        ]
        return max(acks, key=lambda ack: ack.revision, default=None)

    def get_operation_time(self):
        self._world.calls.append('get_operation_time')
        return self._world.now

    def advance_episode_ack_revision_flush(
        self, episode_id, *, expected_revision
    ):
        self._world.calls.append('advance_episode_ack_revision_flush')
        self._world.advances.append((episode_id, expected_revision))
        if self._world.lose_next_advance:
            self._world.lose_next_advance = False
            return False

        episodes, _, _ = self._world.database.staged()
        for match_id, episode in episodes.items():
            if (
                episode.id == episode_id
                and episode.closed_at is None
                and episode.ack_revision == expected_revision
            ):
                episodes[match_id] = replace(
                    episode, ack_revision=expected_revision + 1
                )
                return True

        return False

    def create_escalation_ack_flush(self, ack):
        self._world.calls.append('create_escalation_ack_flush')
        self._world.saved.append(ack)
        _, acks, _ = self._world.database.staged()
        if self._world.ack_insert_error is not None:
            raise self._world.ack_insert_error
        assert not any(
            (a.episode_id, a.revision) == (ack.episode_id, ack.revision)
            for a in acks
        ), 'the unique constraint would refuse this acknowledgement'
        acks.append(ack)

    def commit_session(self):
        self._world.calls.append('commit_session')
        if self._world.commit_error is not None:
            raise self._world.commit_error
        self._world.database.commit()

    def rollback_session(self):
        self._world.calls.append('rollback_session')
        self._world.locked.clear()
        self._world.database.rollback()


class FakeLog:
    def __init__(self, world: 'World') -> None:
        self._world = world

    def create_log_entry(
        self, event_type, tournament_id, initiator_id, *, data=None, commit
    ):
        self._world.calls.append('create_log_entry')
        assert commit is False, 'the audit must be staged, not committed'
        if self._world.audit_error is not None:
            raise self._world.audit_error
        self._world.database.staged()[2].append(
            dict(
                event_type=event_type,
                tournament_id=tournament_id,
                initiator_id=initiator_id,
                data=data,
            )
        )


class World:
    """One party with one running tournament and one due match."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.locked: list = []
        self.advances: list[tuple] = []
        self.saved: list[MatchEscalationAcknowledgement] = []
        self.scope_requests: list[tuple] = []
        self.settings_requests: list[PartyID] = []
        self.now = NOW
        self.settings: DashboardSettings | Err = DEPLOYMENT
        self.lose_next_advance = False
        self.old_episode_id: MatchDueEpisodeID | None = None
        self.commit_error: Exception | None = None
        self.audit_error: Exception | None = None
        self.ack_insert_error: Exception | None = None
        self.database = Database()
        self.tournaments: dict[TournamentID, Tournament] = {}
        self.matches: dict[TournamentMatchID, TournamentMatch] = {}

        self.tournament = self.add_tournament()
        self.match = self.add_match(self.tournament)
        self.episode = self.open_episode(self.match)
        # Viewer ID -> (party, tournament IDs, is a global administrator).
        self.grants: dict[UserID, tuple[PartyID, tuple, bool]] = {}

    def add_tournament(
        self,
        status: TournamentStatus = TournamentStatus.ONGOING,
        *,
        clock: OperationalClock | None = None,
    ) -> Tournament:
        clock = clock or OperationalClock(
            elapsed_us=0, running_since=START, activated_at=START
        )
        tournament = Tournament(
            id=TournamentID(generate_uuid()),
            party_id=PARTY,
            name='Kupfer-Cup',
            game=None,
            description=None,
            image_url=None,
            ruleset=None,
            start_time=None,
            created_at=START,
            min_players=None,
            max_players=None,
            min_teams=None,
            max_teams=None,
            min_players_in_team=None,
            max_players_in_team=None,
            contestant_type=None,
            tournament_status=status,
            game_format=None,
            elimination_mode=None,
            operational_clock_elapsed_us=clock.elapsed_us,
            operational_clock_running_since=clock.running_since,
            operational_clock_activated_at=clock.activated_at,
        )
        self.tournaments[tournament.id] = tournament
        return tournament

    def add_match(
        self, tournament: Tournament, *, confirmed_by: UserID | None = None
    ) -> TournamentMatch:
        match = TournamentMatch(
            id=TournamentMatchID(generate_uuid()),
            tournament_id=tournament.id,
            group_order=None,
            match_order=1,
            round=1,
            next_match_id=None,
            confirmed_by=confirmed_by,
            created_at=START,
            occupied_since=START + 30 * MINUTE,
            last_changed_at=START + 40 * MINUTE,
        )
        self.matches[match.id] = match
        return match

    def open_episode(
        self,
        match: TournamentMatch,
        *,
        wait_minutes: float = WAIT_MINUTES,
        ack_revision: int = 0,
    ) -> MatchDueEpisode:
        episode = MatchDueEpisode(
            id=MatchDueEpisodeID(generate_uuid()),
            tournament_id=match.tournament_id,
            match_id=match.id,
            pairing_key='key',
            opened_at=NOW - timedelta(minutes=wait_minutes),
            opened_clock_us=CLOCK_AT_NOW_US - int(wait_minutes * MINUTE_US),
            ack_revision=ack_revision,
        )
        self.database.episodes[match.id] = episode
        return episode

    def orga(self, name: str, *tournaments: Tournament) -> CurrentUser:
        user = _user(name)
        self.grants[user.id] = (PARTY, tuple(t.id for t in tournaments), False)
        return _viewer(user)

    def admin(self, name: str = 'Admin') -> CurrentUser:
        user = _user(name)
        self.grants[user.id] = (PARTY, tuple(self.tournaments), True)
        return _viewer(user)

    def stranger(self, name: str = 'Stranger') -> CurrentUser:
        return _viewer(_user(name))

    def resolve_scope(self, viewer, party_id, requested_scope):
        self.calls.append('resolve_dashboard_scope')
        self.scope_requests.append((viewer.id, party_id, requested_scope))
        if not viewer.authenticated:
            return Err(dashboard_service.DASHBOARD_UNAUTHENTICATED_ERROR)

        granted_party, tournament_ids, is_admin = self.grants.get(
            viewer.id, (None, (), False)
        )
        if not is_admin and (granted_party != party_id or not tournament_ids):
            return Err(dashboard_service.DASHBOARD_FORBIDDEN_ERROR)

        return Ok(
            DashboardScope(
                user_id=viewer.id,
                party_id=party_id,
                kind='all' if is_admin else 'assigned',
                tournament_ids=tournament_ids if party_id == PARTY else (),
                is_global_admin=is_admin,
            )
        )

    def effective_settings(self, party_id):
        self.calls.append('get_effective_dashboard_settings')
        self.settings_requests.append(party_id)
        if isinstance(self.settings, Err):
            return self.settings

        return Ok(self.settings)

    def acknowledge(
        self,
        viewer,
        *,
        at: datetime | None = None,
        episode_id='current',
        revision='current',
        comment=None,
        match_id=None,
        party=PARTY,
    ):
        """Acknowledge the way a form built from the stored state would."""
        if at is not None:
            self.now = at
        stored = self.episode_state
        current_id = (
            stored.id
            if stored is not None
            else MatchDueEpisodeID(generate_uuid())
        )
        current_revision = stored.ack_revision if stored is not None else 0
        return service.acknowledge_match(
            viewer,
            party,
            self.match.id if match_id is None else match_id,
            expected_episode_id=(
                current_id if episode_id == 'current' else episode_id
            ),
            expected_ack_revision=(
                current_revision if revision == 'current' else revision
            ),
            comment=comment,
        )

    @property
    def episode_state(self) -> MatchDueEpisode | None:
        return self.database.episodes.get(self.match.id)

    @property
    def acks(self) -> list[MatchEscalationAcknowledgement]:
        return self.database.acks

    @property
    def audit_events(self) -> list[str]:
        return [entry['event_type'] for entry in self.database.entries]

    def pause(self, at: datetime) -> None:
        """Freeze the clock, as the status setter does."""
        tournament = self.tournaments[self.tournament.id]
        self.tournaments[tournament.id] = replace(
            tournament,
            tournament_status=TournamentStatus.PAUSED,
            operational_clock_elapsed_us=clock_value_us(
                self._clock(tournament), at
            ),
            operational_clock_running_since=None,
        )

    def resume(self, at: datetime) -> None:
        tournament = self.tournaments[self.tournament.id]
        self.tournaments[tournament.id] = replace(
            tournament,
            tournament_status=TournamentStatus.ONGOING,
            operational_clock_running_since=at,
        )

    @staticmethod
    def _clock(tournament: Tournament) -> OperationalClock:
        return OperationalClock(
            elapsed_us=tournament.operational_clock_elapsed_us,
            running_since=tournament.operational_clock_running_since,
            activated_at=tournament.operational_clock_activated_at,
        )

    def clock_us(self, at: datetime) -> int:
        return clock_value_us(
            self._clock(self.tournaments[self.tournament.id]), at
        )

    def forget_calls(self) -> None:
        self.calls.clear()


@pytest.fixture
def world(monkeypatch):
    world = World()
    monkeypatch.setattr(service, 'tournament_repository', FakeRepository(world))
    monkeypatch.setattr(service, 'tournament_log_service', FakeLog(world))
    monkeypatch.setattr(service, 'resolve_dashboard_scope', world.resolve_scope)
    monkeypatch.setattr(
        service, 'get_effective_dashboard_settings', world.effective_settings
    )
    return world


# -- compare and set, rollback --


def test_a_lost_compare_and_set_is_a_conflict_and_leaves_no_trace(world):
    ada = world.orga('Ada', world.tournament)
    world.lose_next_advance = True
    before = world.database.snapshot()

    result = world.acknowledge(ada, at=NOW)

    assert result.unwrap_err() == service.DASHBOARD_ACK_CONFLICT_ERROR
    assert world.database.snapshot() == before
    assert world.saved == []
    assert world.audit_events == []
    assert world.calls[-1] == 'rollback_session'
    # The advance is the first write, so a lost one writes no record.
    assert world.advances == [(world.episode.id, 0)]
    assert 'create_escalation_ack_flush' not in world.calls


@pytest.mark.parametrize('failing', ['commit', 'insert'])
def test_a_failing_commit_or_insert_rolls_back_the_revision_too(world, failing):
    ada = world.orga('Ada', world.tournament)
    before = world.database.snapshot()
    if failing == 'commit':
        world.commit_error = RuntimeError('commit failed')
    else:
        world.ack_insert_error = RuntimeError('insert failed')

    with pytest.raises(RuntimeError, match='failed'):
        world.acknowledge(ada, at=NOW)

    assert world.database.snapshot() == before
    assert world.episode_state.ack_revision == 0
    assert world.calls[-1] == 'rollback_session'
    assert world.locked == []
    if failing == 'commit':
        # The audit entry was staged with the rest and is gone with it.
        assert 'create_log_entry' in world.calls
    else:
        assert 'create_log_entry' not in world.calls


# -- authority and order --


def test_the_transaction_runs_in_the_documented_order(world):
    ada = world.orga('Ada', world.tournament)
    world.forget_calls()

    world.acknowledge(ada, at=NOW).unwrap()

    # Tournament, then match, then fresh reads and the authority under the
    # lock; the clock is sampled once, after them; one commit at the end.
    assert world.calls == [
        'find_match',
        'lock_tournament_for_update',
        'lock_matches_for_update',
        'find_match_fresh',
        'get_tournament',
        'resolve_dashboard_scope',
        'get_effective_dashboard_settings',
        'find_open_due_episode',
        'get_operation_time',
        'find_latest_escalation_ack',
        'advance_episode_ack_revision_flush',
        'create_escalation_ack_flush',
        'create_log_entry',
        'commit_session',
    ]
    assert world.scope_requests == [(ada.id, PARTY, 'all')]
    assert world.settings_requests == [PARTY]


def test_the_audit_entry_names_the_acknowledgement_and_not_the_comment(world):
    ada = world.orga('Ada', world.tournament)

    ack = world.acknowledge(ada, at=NOW, comment='Very private').unwrap()

    (entry,) = world.database.entries
    assert entry == dict(
        event_type='match-acknowledged',
        tournament_id=world.tournament.id,
        initiator_id=ada.id,
        data={
            'match_id': str(world.match.id),
            'episode_id': str(ack.episode_id),
            'revision': 1,
        },
    )
    assert service.MATCH_ACKNOWLEDGED_EVENT == 'match-acknowledged'


def test_the_alert_interval_follows_the_thresholds_of_the_party(world):
    ada = world.orga('Ada', world.tournament)
    # Twenty minutes waited: yellow at 15, still green at 30.
    world.settings = replace(DEPLOYMENT, yellow_minutes=30, red_minutes=60)

    refused = world.acknowledge(ada, at=NOW)

    assert refused.unwrap_err() == service.DASHBOARD_ACK_BELOW_THRESHOLD_ERROR
    assert world.acknowledge(ada, at=NOW + 10 * MINUTE - MICROSECOND).is_err()
    assert world.acknowledge(ada, at=NOW + 10 * MINUTE).unwrap().revision == 1
    assert world.settings_requests == [PARTY] * 3


def test_a_broken_configuration_refuses_and_releases_the_locks(world):
    ada = world.orga('Ada', world.tournament)
    world.settings = Err('invalid_dashboard_yellow_minutes')

    result = world.acknowledge(ada, at=NOW)

    assert result.unwrap_err() == 'invalid_dashboard_yellow_minutes'
    assert world.acks == []
    assert world.calls[-1] == 'rollback_session'
    assert world.locked == []


def test_an_administrator_without_an_assignment_may_acknowledge(world):
    admin = world.admin()

    ack = world.acknowledge(admin, at=NOW).unwrap()

    assert ack.actor_id == admin.id


# fmt: off
@pytest.mark.parametrize('who, error', [
    ('anonymous', dashboard_service.DASHBOARD_UNAUTHENTICATED_ERROR),
    ('stranger',  dashboard_service.DASHBOARD_FORBIDDEN_ERROR),
    ('sibling',   service.DASHBOARD_MATCH_NOT_FOUND_ERROR),
])
# fmt: on
def test_nobody_without_authority_over_the_tournament_acknowledges(
    world, who, error
):
    sibling = world.add_tournament()
    viewer = {
        'anonymous': CurrentUser.create_anonymous(None),
        'stranger': world.stranger(),
        'sibling': world.orga('Eve', sibling),
    }[who]
    before = world.database.snapshot()
    world.forget_calls()

    result = world.acknowledge(viewer, at=NOW)

    assert result.unwrap_err() == error
    assert world.database.snapshot() == before
    # No episode, clock or settings was read for somebody who may not know.
    assert 'find_open_due_episode' not in world.calls
    assert 'get_effective_dashboard_settings' not in world.calls
    assert 'get_operation_time' not in world.calls
    if who == 'anonymous':
        assert world.calls == []
    else:
        assert world.calls[-1] == 'rollback_session'
    assert world.locked == []


def test_a_forged_party_cannot_widen_the_scope(world):
    ada = world.orga('Ada', world.tournament)

    result = world.acknowledge(ada, at=NOW, party=PartyID('elsewhere'))

    assert result.unwrap_err() == dashboard_service.DASHBOARD_FORBIDDEN_ERROR
    assert world.acks == []


def test_an_unknown_match_looks_like_a_foreign_one(world):
    ada = world.orga('Ada', world.tournament)

    unknown = world.acknowledge(
        ada, at=NOW, match_id=TournamentMatchID(generate_uuid())
    )

    assert unknown.unwrap_err() == service.DASHBOARD_MATCH_NOT_FOUND_ERROR
    assert 'find_open_due_episode' not in world.calls
    assert world.calls[-1] == 'rollback_session'


def test_a_string_match_and_episode_id_is_accepted(world):
    ada = world.orga('Ada', world.tournament)
    world.now = NOW

    result = service.acknowledge_match(
        ada,
        PARTY,
        str(world.match.id),
        expected_episode_id=str(world.episode.id),
        expected_ack_revision=0,
        comment=None,
    )

    assert result.unwrap().revision == 1


def test_a_terminal_match_gets_its_own_refusal_and_the_pin_keeps_its_own(world):
    ada = world.orga('Ada', world.tournament)
    world.matches[world.match.id] = replace(world.match, confirmed_by=ada.id)

    acknowledged = world.acknowledge(ada, at=NOW)
    pinned = service.set_match_pin(
        ada, PARTY, world.match.id, pinned=True, expected_revision=0
    )

    assert acknowledged.unwrap_err() == service.DASHBOARD_ACK_TERMINAL_ERROR
    assert pinned.unwrap_err() == service.DASHBOARD_MATCH_TERMINAL_ERROR
    assert (
        service.DASHBOARD_ACK_TERMINAL_ERROR
        != service.DASHBOARD_MATCH_TERMINAL_ERROR
    )


# -- the comment --


# fmt: off
COMMENTS = [
    # id,              given,                              stored
    ('none',           None,                               None),
    ('empty',          '',                                 None),
    ('blank',          '   \t ',                           None),
    ('newlines',       '\n\r\n',                           None),
    ('stripped',       '  checked  ',                      'checked'),
    ('inner-newline',  'a\nb',                             'a\nb'),
    ('crlf',           'a\r\nb\rc',                        'a\nb\nc'),
    ('inner-tab',      'a\tb',                             'a\tb'),
    ('markup',         '<b>x</b> & "y" {{z}}',             '<b>x</b> & "y" {{z}}'),
    ('umlauts',        'Zuspätkommer: Müller',             'Zuspätkommer: Müller'),
    ('exactly-500',    'x' * 500,                          'x' * 500),
    ('500-after-strip', ' ' + 'x' * 500 + ' ',             'x' * 500),
]
# fmt: on


@pytest.mark.parametrize(
    'given, stored',
    [case[1:] for case in COMMENTS],
    ids=[case[0] for case in COMMENTS],
)
def test_a_comment_is_stripped_and_stored_as_plain_text(world, given, stored):
    ada = world.orga('Ada', world.tournament)

    ack = world.acknowledge(ada, at=NOW, comment=given).unwrap()

    assert ack.comment == stored
    assert world.acks[0].comment == stored


# fmt: off
BAD_COMMENTS = [
    ('too-long',       'x' * 501),
    ('way-too-long',   'x' * 5000),
    ('nul',            'a\x00b'),
    ('escape',         'a\x1bb'),
    ('bell',           'a\x07b'),
    ('delete',         'a\x7fb'),
    ('c1',             'a\x85b'),
    ('line-separator', 'a\u2028b'),
    ('para-separator', 'a\u2029b'),
    ('bidi-override',  'a\u202eb'),
    ('bidi-isolate',   'a\u2066b'),
    ('lone-surrogate', 'a\ud800b'),
    ('not-text',       b'bytes'),
    ('number',         12),
    ('list',           ['a']),
]
# fmt: on


@pytest.mark.parametrize(
    'given',
    [case[1] for case in BAD_COMMENTS],
    ids=[case[0] for case in BAD_COMMENTS],
)
def test_a_comment_that_is_not_plain_text_of_bounded_length_is_refused(
    world, given
):
    ada = world.orga('Ada', world.tournament)
    before = world.database.snapshot()

    result = world.acknowledge(ada, at=NOW, comment=given)

    assert result.unwrap_err() == service.DASHBOARD_ACK_COMMENT_INVALID_ERROR
    assert world.database.snapshot() == before
    assert world.saved == []
    assert world.calls[-1] == 'rollback_session'
    assert world.locked == []


def test_a_comment_is_judged_after_the_authority_and_before_the_state(world):
    stranger = world.stranger()
    ada = world.orga('Ada', world.tournament)

    # Somebody without authority learns nothing from the comment check.
    assert world.acknowledge(
        stranger, at=NOW, comment='x' * 501
    ).unwrap_err() == (dashboard_service.DASHBOARD_FORBIDDEN_ERROR)
    # An invalid comment does not reach the episode.
    world.forget_calls()
    assert world.acknowledge(ada, at=NOW, comment='x' * 501).unwrap_err() == (
        service.DASHBOARD_ACK_COMMENT_INVALID_ERROR
    )
    assert 'find_open_due_episode' not in world.calls


def test_the_comment_rule_equals_the_one_of_the_form():
    samples = [
        'plain',
        'a\nb\tc',
        'a\x00b',
        'a\x1bb',
        'a\x7fb',
        'a\x85b',
        'a\u2028b',
        'a\u2029b',
        'a\u202ab',
        'a\u202eb',
        'a\u2066b',
        'a\u2069b',
        'a\u200bb',
        'a\ufeffb',
        'a\ud800b',
        'Zuspätkommer',
        '\U0001f600',
    ]

    for sample in samples:
        assert service._is_plain_text(sample) is (
            dashboard_forms._is_plain_text(sample)
        ), repr(sample)
    assert service.MAX_COMMENT_LENGTH == dashboard_forms.MAX_COMMENT_LENGTH


# -- the codes --


def test_every_reason_the_read_side_gives_has_one_refusal():
    codes = {
        value
        for name, value in vars(service).items()
        if name.startswith('DASHBOARD_ACK_') and name.endswith('_ERROR')
    }

    for reason in AckUnavailableReason:
        assert f'dashboard_ack_{reason.value}' in codes
    assert codes - {
        f'dashboard_ack_{r.value}' for r in AckUnavailableReason
    } == {
        'dashboard_ack_conflict',
        'dashboard_ack_comment_invalid',
    }
    assert len(codes) == len(
        [name for name in vars(service) if name.startswith('DASHBOARD_ACK_')]
    )


def test_a_failure_anywhere_rolls_back_and_is_raised():
    public = _function(MODULE, 'acknowledge_match')
    handlers = [
        node for node in ast.walk(public) if isinstance(node, ast.ExceptHandler)
    ]

    assert len(handlers) == 1
    (handler,) = handlers
    assert ast.unparse(handler.type) == 'Exception'
    assert [ast.unparse(statement) for statement in handler.body] == [
        'tournament_repository.rollback_session()',
        'raise',
    ]


# -- helpers --


def _function(path: Path, name: str) -> ast.FunctionDef:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f'{name} not found in {path}')
