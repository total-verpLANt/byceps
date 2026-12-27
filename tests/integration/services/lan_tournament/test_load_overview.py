"""
tests.integration.services.lan_tournament.test_load_overview
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The load of each player of a party, the thresholds that colour it, and
their admin pages.
"""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, UTC
import html as htmllib
from io import BytesIO
from pathlib import Path
import re
import secrets
from uuid import uuid4

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
import flask_babel
import pytest
from sqlalchemy import event, text, update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_elimination_service,
    tournament_load_service as service,
    tournament_match_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_service,
    tournament_team_service,
    tournament_waitlist_repository,
)
from byceps.services.lan_tournament.blueprints.dashboard_csrf import (
    CSRF_SESSION_KEY,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.models import ContestantType
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.lan_tournament.tournament_elimination_domain_service import (
    OutReason,
)
from byceps.services.party.models import PartyID
from byceps.util.result import Err
from byceps.util.uuid import generate_uuid7

from tests.helpers import log_in_user
from tests.integration.services.lan_tournament.match_ops import build_ffa_round


SUFFIX = uuid4().hex[:8]
BASE = 'http://admin.acmecon.test/lan-tournaments'
DEFAULTS = (service.DEFAULT_YELLOW_COUNT, service.DEFAULT_RED_COUNT)


# -- fixtures --


@pytest.fixture(scope='module')
def load_brand(make_brand):
    return make_brand(f'load{SUFFIX}', f'Load overview brand {SUFFIX}')


@pytest.fixture
def new_party(make_party, load_brand):
    def _make():
        token = uuid4().hex[:8]
        return make_party(
            load_brand, PartyID(f'load-{token}'), f'Load party {token}'
        )

    return _make


@pytest.fixture
def party(new_party):
    return new_party()


@pytest.fixture(scope='module')
def users(make_user):
    return [make_user(f'Load{i}x{SUFFIX}') for i in range(12)]


@pytest.fixture(scope='module')
def admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.view', 'lan_tournament.maintain'},
        screen_name=f'LoadAdmin{SUFFIX}',
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def viewer(make_admin):
    """Hold the view permission, but not the maintenance one."""
    user = make_admin(
        {'admin.access', 'lan_tournament.view'},
        screen_name=f'LoadViewer{SUFFIX}',
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def nobody(make_admin):
    user = make_admin({'admin.access'}, screen_name=f'LoadNobody{SUFFIX}')
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def client(make_client, admin_app, admin):
    return make_client(admin_app, user_id=admin.id)


@pytest.fixture(scope='module')
def german_translations():
    po_path = (
        Path(__file__).parents[4]
        / 'byceps/translations/de/LC_MESSAGES/messages.po'
    )
    with po_path.open('rb') as f:
        catalog = read_po(f, locale='de')
    buffer = BytesIO()
    write_mo(buffer, catalog)
    buffer.seek(0)
    return Translations(fp=buffer)


@pytest.fixture(autouse=True)
def german(monkeypatch, german_translations):
    """Read the catalogue as it stands, not the compiled one on disk."""
    monkeypatch.setattr(
        flask_babel.Domain,
        'get_translations',
        lambda self: german_translations,
    )


@pytest.fixture(autouse=True)
def _context(admin_app):
    yield
    db.session.rollback()


@pytest.fixture
def created():
    tournaments = []
    yield tournaments
    db.session.rollback()
    for tournament in tournaments:
        if tournament_repository.find_tournament(tournament.id) is not None:
            tournament_service.delete_tournament(tournament.id)


# -- helpers --


def _tournament(
    created,
    party,
    users,
    name,
    *,
    status=TournamentStatus.REGISTRATION_OPEN,
    **settings,
):
    settings.setdefault('contestant_type', ContestantType.SOLO)
    result = tournament_service.create_tournament(
        party.id, name, tournament_status=status, **settings
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    created.append(tournament)
    for user in users:
        _register(tournament, user)
    return tournament


def _register(tournament, user):
    tournament_repository.create_participant(
        TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=user.id,
            tournament_id=tournament.id,
            substitute_player=False,
            team_id=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()


def _participant(tournament, user):
    return tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )


def _team(tournament, captain, *others):
    team, _ = tournament_team_service.create_team(
        tournament.id, f'LoadTeam {uuid4().hex[:8]}', captain.id
    ).unwrap()
    for user in others:
        tournament_repository.update_participant(
            replace(_participant(tournament, user), team_id=team.id)
        )
    return team


def _start(tournament, admin):
    result = tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING, admin.id
    )
    assert result.is_ok(), result.unwrap_err()


def _single_elimination(created, party, users, name, admin):
    tournament = _tournament(
        created,
        party,
        users,
        name,
        status=TournamentStatus.REGISTRATION_CLOSED,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)
    return tournament


def _play_1v1(match, admin):
    """Confirm the match for its first side; return winner and loser."""
    first, second = (
        c.participant_id or c.team_id
        for c in tournament_match_service.get_contestants_for_match(match.id)
    )
    confirmed = tournament_match_service.admin_set_and_confirm_match(
        match.id, admin.id, {first: 2, second: 1}
    )
    assert confirmed.is_ok(), confirmed.unwrap_err()
    return str(first), str(second)


def _ffa_with_one_cut(created, party, users, name, admin):
    """Play and decide one of two FFA lobbies of four.

    Places 3 and 4 tie across the cut of 3, so only the orga decision
    says who is out. Return the user IDs of the cut player, of those
    who stay in the played lobby and of the open lobby.
    """
    tournament = _tournament(
        created,
        party,
        users,
        name,
        status=TournamentStatus.REGISTRATION_CLOSED,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=16,
        group_size_min=2,
        group_size_max=6,
        advancement_count=3,
        point_table=[3, 2, 1, 1],
    )
    generated = build_ffa_round(tournament.id, initiator_id=admin.id)
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)

    first, second = sorted(
        tournament_repository.get_matches_for_tournament(tournament.id),
        key=lambda m: m.group_order or 0,
    )
    ids = sorted(
        str(c.participant_id)
        for c in tournament_match_service.get_contestants_for_match(first.id)
    )
    placed = tournament_match_service.set_ffa_placements(
        first.id, {cid: i + 1 for i, cid in enumerate(ids)}
    )
    assert placed.is_ok(), placed.unwrap_err()
    confirmed = tournament_match_service.confirm_ffa_match(first.id, admin.id)
    assert confirmed.is_ok(), confirmed.unwrap_err()
    saved = tournament_qualification_service.save_decision(
        tournament.id,
        tournament_match_service.ffa_lobby_scope(first),
        ids[2:],
        reason='Decided at the table.',
        initiator_id=admin.id,
    )
    assert saved.is_ok(), saved.unwrap_err()

    user_of = {
        str(p.id): p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    open_lobby = [
        user_of[str(c.participant_id)]
        for c in tournament_match_service.get_contestants_for_match(second.id)
    ]
    return user_of[ids[3]], [user_of[cid] for cid in ids[:3]], open_lobby


def _loads(party):
    return {p.user_id: p for p in service.get_load(party.id)}


def _numbers(load):
    return (load.registered, load.active, load.finished, load.open_matches)


@contextmanager
def _recorded_statements():
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, 'before_cursor_execute', record)
    try:
        yield statements
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)


# -------------------------------------------------------------------- #
# counts
# -------------------------------------------------------------------- #


def test_counts_of_statuses_and_scope(created, new_party, users, admin):
    party, other_party = new_party(), new_party()
    player, bystander = users[0], users[1]
    statuses = {
        'Open': TournamentStatus.REGISTRATION_OPEN,
        'Closed': TournamentStatus.REGISTRATION_CLOSED,
        'Paused': TournamentStatus.PAUSED,
        'Done': TournamentStatus.COMPLETED,
        'Cancelled': TournamentStatus.CANCELLED,
        'Draft': TournamentStatus.DRAFT,
    }
    for name, status in statuses.items():
        _tournament(created, party, [player], f'{name} {SUFFIX}', status=status)
    _tournament(created, party, [bystander], f'Draft only {SUFFIX}',
                status=TournamentStatus.DRAFT)  # fmt: skip
    _tournament(created, other_party, [player], f'Elsewhere {SUFFIX}')

    loads = _loads(party)

    assert set(loads) == {player.id}
    load = loads[player.id]
    assert load.screen_name == player.screen_name
    assert _numbers(load) == (5, 3, 2, 0)
    assert load.active_tournament_names == (
        f'Open {SUFFIX}',
        f'Closed {SUFFIX}',
        f'Paused {SUFFIX}',
    )


def test_counts_of_open_matches_and_elimination(created, party, users, admin):
    solo = users[:8]
    tournament = _single_elimination(
        created, party, solo, f'SE {SUFFIX}', admin
    )
    before = _loads(party)
    assert [_numbers(before[u.id]) for u in solo] == [(1, 1, 0, 1)] * 8

    quarter = next(
        m
        for m in tournament_repository.get_matches_for_tournament_ordered(
            tournament.id
        )
        if m.round == 0
    )
    winner, loser = _play_1v1(quarter, admin)
    user_of = {
        str(p.id): p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }

    after = _loads(party)

    assert _numbers(after[user_of[loser]]) == (1, 0, 1, 0)
    assert after[user_of[loser]].active_tournament_names == ()
    # The winner waits for an opponent, so no match is open.
    assert _numbers(after[user_of[winner]]) == (1, 1, 0, 0)
    others = set(user_of.values()) - {user_of[loser], user_of[winner]}
    assert {_numbers(after[uid]) for uid in others} == {(1, 1, 0, 1)}


def test_counts_of_a_free_for_all_cut_need_the_decision(
    created, party, users, admin
):
    cut, kept, waiting = _ffa_with_one_cut(
        created, party, users[:8], f'FFA {SUFFIX}', admin
    )

    loads = _loads(party)

    assert _numbers(loads[cut]) == (1, 0, 1, 0)
    assert {_numbers(loads[uid]) for uid in kept} == {(1, 1, 0, 0)}
    assert {_numbers(loads[uid]) for uid in waiting} == {(1, 1, 0, 1)}


def test_counts_of_a_team_tournament(created, party, users, admin):
    members, (free, gone, dissolved_captain) = users[:8], users[8:11]
    tournament = _tournament(
        created,
        party,
        users[:11],
        f'Teams {SUFFIX}',
        status=TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )
    _team(tournament, members[0], members[1], gone)
    for i in (2, 4, 6):
        _team(tournament, members[i], members[i + 1])
    dissolved = _team(tournament, dissolved_captain)
    db.session.execute(
        update(DbTournamentTeam)
        .where(DbTournamentTeam.id == dissolved.id)
        .values(removed_at=datetime.now(UTC))
    )
    # A substituted-out member keeps a soft-deleted row.
    tournament_repository.soft_delete_participants_by_ids(
        {_participant(tournament, gone).id}, datetime.now(UTC)
    )
    db.session.commit()
    counted = {u.id for u in members} | {free.id}

    # Before the start the player without a team takes part too.
    loads = _loads(party)
    assert set(loads) == counted
    assert _numbers(loads[free.id]) == (1, 1, 0, 0)

    generated = tournament_match_service.generate_single_elimination_bracket(
        tournament.id
    )
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)

    loads = _loads(party)
    assert set(loads) == counted
    assert {_numbers(loads[u.id]) for u in members} == {(1, 1, 0, 1)}
    assert _numbers(loads[free.id]) == (1, 0, 1, 0)

    matches = tournament_repository.get_matches_for_tournament_ordered(
        tournament.id
    )
    for semifinal in (m for m in matches if m.round == 0):
        _play_1v1(semifinal, admin)
    third_place = next(m for m in matches if m.bracket is Bracket.THIRD_PLACE)
    _, fourth = _play_1v1(third_place, admin)
    out = {
        p.user_id
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
        if str(p.team_id) == fourth
    }
    assert len(out) == 2

    # The final is still open; the losers of the third place match are out.
    loads = _loads(party)

    for user in members:
        numbers = _numbers(loads[user.id])
        if user.id in out:
            assert numbers == (1, 0, 1, 0)
        else:
            assert numbers[:3] == (1, 1, 0)
    assert sorted(loads[u.id].open_matches for u in members) == (
        [0, 0, 0, 0, 1, 1, 1, 1]
    )


def test_counts_leave_out_a_team_on_the_waitlist(created, party, users):
    playing, waiting = users[:2], users[2:4]
    tournament = _tournament(
        created,
        party,
        users[:4],
        f'Waiting {SUFFIX}',
        contestant_type=ContestantType.TEAM,
    )
    _team(tournament, *playing)
    queued = _team(tournament, *waiting)
    entry = tournament_waitlist_repository.create_entry_flush(
        tournament.id, waiting[0].id, datetime.now(UTC), team_id=queued.id
    )
    db.session.commit()

    assert set(_loads(party)) == {user.id for user in playing}

    tournament_waitlist_repository.close_entry_flush(
        entry.id,
        reason=WaitlistCloseReason.PROMOTED,
        closed_at=datetime.now(UTC),
        closed_by=None,
    )
    db.session.commit()

    loads = _loads(party)
    assert {user_id: _numbers(load) for user_id, load in loads.items()} == {
        user.id: (1, 1, 0, 0) for user in users[:4]
    }


def test_counts_rank_a_team_without_members_like_the_elimination(
    created, party, users, admin
):
    tournament = _tournament(
        created,
        party,
        users[:8],
        f'Team FFA {SUFFIX}',
        status=TournamentStatus.REGISTRATION_CLOSED,
        contestant_type=ContestantType.TEAM,
        game_format=GameFormat.FREE_FOR_ALL,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=16,
        group_size_min=2,
        group_size_max=6,
        advancement_count=3,
        point_table=[4, 3, 2, 1],
    )
    for user in users[:8]:
        _team(tournament, user)
    generated = build_ffa_round(tournament.id, initiator_id=admin.id)
    assert generated.is_ok(), generated.unwrap_err()
    _start(tournament, admin)

    lobby = tournament_repository.get_matches_for_tournament(tournament.id)[0]
    team_ids = [
        c.team_id
        for c in tournament_match_service.get_contestants_for_match(lobby.id)
    ]
    placed = tournament_match_service.set_ffa_placements(
        lobby.id, {str(tid): i + 1 for i, tid in enumerate(team_ids)}
    )
    assert placed.is_ok(), placed.unwrap_err()
    confirmed = tournament_match_service.confirm_ffa_match(lobby.id, admin.id)
    assert confirmed.is_ok(), confirmed.unwrap_err()

    members = {
        p.team_id: p
        for p in tournament_repository.get_participants_for_tournament(
            tournament.id
        )
    }
    winner, last = members[team_ids[0]], members[team_ids[-1]]
    tournament_repository.soft_delete_participants_by_ids(
        {winner.id}, datetime.now(UTC)
    )
    db.session.commit()
    out_states = tournament_elimination_service.get_out_states(tournament.id)
    assert out_states[str(last.team_id)] is OutReason.FFA_CUT

    loads = _loads(party)

    assert winner.user_id not in loads
    assert _numbers(loads[last.user_id]) == (1, 0, 1, 0)


def test_load_of_an_empty_party(party):
    assert service.get_load(party.id) == []


# -------------------------------------------------------------------- #
# query budget
# -------------------------------------------------------------------- #


def test_query_budget(created, party, users, admin):
    _tournament(created, party, users[:1], f'One {SUFFIX}')

    def queries():
        party_id = party.id
        db.session.commit()
        with _recorded_statements() as statements:
            loads = service.get_load(party_id)
        return len(statements), loads

    small, loads = queries()
    assert len(loads) == 1
    assert small == 3

    _single_elimination(created, party, users[:8], f'SE {SUFFIX}', admin)
    _ffa_with_one_cut(created, party, users[:8], f'FFA A {SUFFIX}', admin)
    _ffa_with_one_cut(created, party, users[4:12], f'FFA B {SUFFIX}', admin)
    teams = _tournament(
        created,
        party,
        users[:4],
        f'Teams {SUFFIX}',
        contestant_type=ContestantType.TEAM,
    )
    _team(teams, users[0], users[1])
    _team(teams, users[2], users[3])

    large, loads = queries()

    assert len(loads) == 12
    assert large == 3


# -------------------------------------------------------------------- #
# thresholds
# -------------------------------------------------------------------- #


def _version(thresholds):
    return {
        'expected_revision': thresholds.revision,
        'expected_updated_at': thresholds.updated_at,
    }


NO_OVERRIDE = {'expected_revision': 0, 'expected_updated_at': None}


def _set(party, yellow, red, admin, version=NO_OVERRIDE):
    return service.set_party_load_thresholds(
        party.id,
        yellow_count=yellow,
        red_count=red,
        initiator_id=admin.id,
        **version,
    )


def _stored(party):
    with db.engine.connect() as connection:
        row = connection.execute(
            text(
                'SELECT yellow_count, red_count, revision'
                ' FROM lan_tournament_load_party_thresholds'
                ' WHERE party_id = :party_id'
            ),
            {'party_id': party.id},
        ).one_or_none()
    return tuple(row) if row else None


def test_thresholds_roundtrip(party, new_party, admin):
    other = new_party()
    assert service.get_effective_load_thresholds(party.id) == DEFAULTS
    assert DEFAULTS == (3, 5)

    saved = _set(party, 2, 7, admin).unwrap()

    assert _stored(party) == (2, 7, 1)
    assert saved.updated_by == admin.id
    assert service.get_effective_load_thresholds(party.id) == (2, 7)
    assert service.get_effective_load_thresholds(other.id) == DEFAULTS

    # A second save from the first form is stale.
    assert _set(party, 4, 8, admin) == Err(service.LOAD_THRESHOLDS_STALE_ERROR)
    again = _set(party, 4, 8, admin, _version(saved)).unwrap()
    assert _stored(party) == (4, 8, 2)

    stale = service.reset_party_load_thresholds(
        party.id, initiator_id=admin.id, **_version(saved)
    )
    assert stale == Err(service.LOAD_THRESHOLDS_STALE_ERROR)
    assert _stored(party) == (4, 8, 2)

    reset = service.reset_party_load_thresholds(
        party.id, initiator_id=admin.id, **_version(again)
    )
    assert reset.is_ok()
    assert _stored(party) is None
    assert service.get_effective_load_thresholds(party.id) == DEFAULTS


@pytest.mark.parametrize(
    ('yellow', 'red', 'error'),
    [
        (0, 5, service.INVALID_YELLOW_COUNT_ERROR),
        (101, 102, service.INVALID_YELLOW_COUNT_ERROR),
        (True, 5, service.INVALID_YELLOW_COUNT_ERROR),
        (3, 101, service.INVALID_RED_COUNT_ERROR),
        (3, 0, service.INVALID_RED_COUNT_ERROR),
        (5, 5, service.INVALID_COUNT_ORDER_ERROR),
        (6, 5, service.INVALID_COUNT_ORDER_ERROR),
    ],
)
def test_thresholds_refuse_bad_counts(party, admin, yellow, red, error):
    assert _set(party, yellow, red, admin) == Err(error)
    assert _stored(party) is None


def _card(page):
    match = re.search(
        r'<article class="lt-maint-action" id="load-thresholds".*?</article>',
        page,
        re.S,
    )
    assert match, 'no load card'
    return htmllib.unescape(match.group(0))


def _fields(card):
    def value(name):
        match = re.search(rf'name="{name}" value="([^"]*)"', card)
        assert match, name
        return match.group(1)

    return {
        name: value(name)
        for name in (
            'csrf_token',
            'expected_revision',
            'expected_updated_at',
            'yellow_count',
            'red_count',
        )
    }


def _open_card(client, party):
    response = client.get(f'{BASE}/for_party/{party.id}/maintenance')
    assert response.status_code == 200
    card = _card(response.get_data(as_text=True))
    return card, _fields(card)


def _post(client, party, fields, **overrides):
    return client.post(
        f'{BASE}/for_party/{party.id}/maintenance/load-thresholds',
        data={**fields, **overrides},
    )


def test_thresholds_roundtrip_on_the_maintenance_card(party, admin, client):
    card, fields = _open_card(client, party)
    for wording in (
        'Auslastung: Warnschwellen',
        'Gilt für alle Turniere dieser Party.',
        'Standard: 3 und 5 aktive Turniere',
        'Gelb ab (aktive Turniere)',
        'Rot ab (aktive Turniere)',
        '>Speichern</button>',
    ):
        assert wording in card
    assert 'Auf Standard zurücksetzen' not in card
    assert (fields['yellow_count'], fields['red_count']) == ('3', '5')

    saved = _post(
        client,
        party,
        fields,
        yellow_count=' 02 ',
        red_count='4',
        action='save',
    )

    assert saved.status_code == 303
    assert saved.location == (
        f'/lan-tournaments/for_party/{party.id}/maintenance'
    )
    assert _stored(party) == (2, 4, 1)
    card, fields = _open_card(client, party)
    assert f'Für diese Party gesetzt von {admin.screen_name} am ' in card
    assert 'Auf Standard zurücksetzen' in card
    assert (fields['yellow_count'], fields['red_count']) == ('2', '4')

    reset = _post(client, party, fields, action='reset')

    assert reset.status_code == 303
    assert _stored(party) is None
    assert 'Standard: 3 und 5 aktive Turniere' in _open_card(client, party)[0]


@pytest.mark.parametrize(
    ('yellow', 'red', 'marked'),
    [
        ('101', '102', {'yellow', 'red'}),
        ('0', '0', {'yellow', 'red'}),
        ('101', '9', {'yellow'}),
        ('6', '101', {'red'}),
    ],
)
def test_thresholds_card_marks_every_field_out_of_range(
    party, admin, client, yellow, red, marked
):
    _, fields = _open_card(client, party)

    response = _post(
        client,
        party,
        fields,
        yellow_count=yellow,
        red_count=red,
        action='save',
    )

    assert response.status_code == 422
    card = _card(response.get_data(as_text=True))
    assert (
        set(re.findall(r'id="lt-load-threshold-(\w+)-error"', card)) == marked
    )
    assert _stored(party) is None


def test_thresholds_card_keeps_the_draft_when_refused(party, admin, client):
    _set(party, 2, 4, admin).unwrap()
    _, fields = _open_card(client, party)

    cases = [
        # fmt: off
        ({'csrf_token': 'x'}, 403, 'Die Formularprüfung ist abgelaufen.'),
        ({'action': 'drop'}, 422, 'Ungültige Formulardaten.'),
        (
            {'expected_revision': '9'},
            409,
            'Die Schwellen wurden inzwischen geändert.',
        ),
        (
            {'expected_updated_at': 'nonsense'},
            409,
            'Die Schwellen wurden inzwischen geändert.',
        ),
        (
            {'yellow_count': 'three'},
            422,
            'Die Gelb-Schwelle muss eine ganze Zahl zwischen 1 und 100 sein.',
        ),
        (
            {'red_count': '101'},
            422,
            'Die Rot-Schwelle muss eine ganze Zahl zwischen 1 und 100 sein.',
        ),
        (
            {'yellow_count': '0'},
            422,
            'Die Gelb-Schwelle muss eine ganze Zahl zwischen 1 und 100 sein.',
        ),
        (
            {'yellow_count': '8', 'red_count': '8'},
            422,
            'Rot muss größer als Gelb sein.',
        ),
        # fmt: on
    ]
    for overrides, status, wording in cases:
        data = {
            **fields,
            'yellow_count': '6',
            'red_count': '9',
            'action': 'save',
            **overrides,
        }

        response = _post(client, party, data)

        assert response.status_code == status, overrides
        card = _card(response.get_data(as_text=True))
        assert wording in card, overrides
        shown = _fields(card)
        assert shown['yellow_count'] == data['yellow_count'], overrides
        assert shown['red_count'] == data['red_count'], overrides
        assert _stored(party) == (2, 4, 1), overrides


def test_thresholds_need_the_maintenance_permission(
    party, viewer, nobody, make_client, admin_app
):
    data = {
        'expected_revision': '0',
        'expected_updated_at': '',
        'yellow_count': '2',
        'red_count': '4',
        'action': 'save',
    }
    for user in (viewer, nobody, None):
        other = make_client(admin_app, user_id=user.id if user else None)
        token = secrets.token_urlsafe(32)
        if user:
            # A valid form token: only the permission check can refuse.
            with other.session_transaction() as session:
                session[CSRF_SESSION_KEY] = {
                    'user_id': str(user.id),
                    'token': token,
                }

        response = _post(other, party, {**data, 'csrf_token': token})

        assert response.status_code == 403
    assert _stored(party) is None


def test_thresholds_route_of_an_unknown_party_is_404(client):
    response = client.post(
        f'{BASE}/for_party/no-such-party/maintenance/load-thresholds', data={}
    )

    assert response.status_code == 404


# -------------------------------------------------------------------- #
# the overview page
# -------------------------------------------------------------------- #


def _overview(client, party, query=''):
    response = client.get(f'{BASE}/for_party/{party.id}/load{query}')
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _rows(page):
    """Return `(name, registered, level, active, finished, open)` rows."""
    return [
        (name, int(registered), level.strip(), int(active), int(done), int(n))
        for name, registered, level, active, done, n in re.findall(
            r'<td><b>([^<]*)</b>.*?</td>\s*'
            r'<td class="n">(\d+)</td>\s*'
            r'<td class="n"><span class="lvl([^"]*)">(\d+)</span></td>\s*'
            r'<td class="n">(\d+)</td>\s*'
            r'<td class="n">(\d+)</td>',
            page,
            re.S,
        )
    ]


def _names(page):
    return [row[0] for row in _rows(page)]


def test_sort_and_filter(created, party, admin, client, make_user):
    token = uuid4().hex[:6]
    people = {
        label: make_user(f'{label}{token}')
        for label in ('Anna', 'Kabel', 'Nacht', 'Pixel', 'Moor', 'Frost')
    }
    active = dict(Anna=2, Kabel=5, Nacht=4, Pixel=3, Moor=3, Frost=1)
    finished = {'Kabel': 1, 'Pixel': 1, 'Frost': 3}
    for i in range(5):
        _tournament(
            created,
            party,
            [u for label, u in people.items() if active[label] > i],
            f'Running {i} {token}',
        )
    for i in range(3):
        _tournament(
            created,
            party,
            [u for label, u in people.items() if finished.get(label, 0) > i],
            f'Done {i} {token}',
            status=TournamentStatus.COMPLETED,
        )
    _single_elimination(
        created,
        party,
        [people['Moor'], people['Frost']],
        f'Final {token}',
        admin,
    )
    name = {label: user.screen_name for label, user in people.items()}
    order = lambda *labels: [name[label] for label in labels]  # noqa: E731

    # Most active first; equal values: most signed up, then the name.
    page = _overview(client, party)
    assert _rows(page) == [
        # fmt: off
        (name['Kabel'], 6, 'r', 5, 1, 0),
        (name['Moor'], 4, 'y', 4, 0, 1),
        (name['Nacht'], 4, 'y', 4, 0, 0),
        (name['Pixel'], 4, 'y', 3, 1, 0),
        (name['Frost'], 5, '', 2, 3, 1),
        (name['Anna'], 2, '', 2, 0, 0),
        # fmt: on
    ]
    assert 'aria-sort="descending"' in page
    assert 'Aktiv ▼</a>' in page
    assert '6 von 6 Spielern' in page
    assert re.search(r'Stand \d\d:\d\d</span>', page)

    by_name = sorted(name.values(), key=str.casefold)
    assert _names(_overview(client, party, '?sort=name')) == by_name
    assert _names(_overview(client, party, '?sort=name&dir=desc')) == list(
        reversed(by_name)
    )
    assert _names(_overview(client, party, '?sort=finished')) == order(
        'Frost', 'Kabel', 'Pixel', 'Moor', 'Nacht', 'Anna'
    )
    assert _names(_overview(client, party, '?sort=open&dir=asc')) == order(
        'Kabel', 'Nacht', 'Pixel', 'Anna', 'Moor', 'Frost'
    )
    assert _names(_overview(client, party, '?sort=registered')) == order(
        'Kabel', 'Frost', 'Moor', 'Nacht', 'Pixel', 'Anna'
    )
    assert _names(_overview(client, party, '?sort=__class__&dir=x')) == (
        _names(page)
    )

    # Search ignores case and keeps the chosen order in its links.
    found = _overview(client, party, f'?q=%20pIxEl{token.upper()}%20')
    assert _names(found) == [name['Pixel']]
    assert '1 von 6 Spielern' in found
    assert f'q=pIxEl{token.upper()}' in found
    assert 'name="sort" value="active"' in found

    # Yellow and red only, by the thresholds of the party.
    flagged = _overview(client, party, '?show=flagged')
    assert _names(flagged) == order('Kabel', 'Moor', 'Nacht', 'Pixel')
    assert '<option value="flagged" selected>' in flagged
    assert 'show=flagged' in flagged

    _set(party, 4, 5, admin).unwrap()
    raised = _overview(client, party, '?show=flagged')
    assert [(r[0], r[2]) for r in _rows(raised)] == [
        (name['Kabel'], 'r'),
        (name['Moor'], 'y'),
        (name['Nacht'], 'y'),
    ]
    assert 'ab 4 aktiven Turnieren' in raised

    none = _overview(client, party, '?q=%22%3E%3Cscript%3E')
    assert _rows(none) == []
    assert '"><script>' not in none
    assert 'Keine Spieler gefunden.' in none


def test_overview_page_wording_and_permissions(
    created, party, users, admin, viewer, nobody, make_client, admin_app
):
    _tournament(created, party, users[:1], f'Wording {SUFFIX}')
    url = f'{BASE}/for_party/{party.id}/load'

    page = htmllib.unescape(
        make_client(admin_app, user_id=admin.id).get(url).get_data(as_text=True)
    )

    for wording in (
        '<h1 class="title">Auslastung</h1>',
        (
            'Wer spielt in wie vielen Turnieren? Die Farben sind nur Hinweise,'
            ' es wird nichts gesperrt.'
        ),
        'ab 3 aktiven Turnieren',
        'ab 5 aktiven Turnieren',
        'Schwellen ändern</a>',
        'placeholder="Spieler suchen …"',
        'Alle Spieler',
        'Nur gelb und rot',
        '>Anwenden</button>',
        'Spieler</a>',
        'Angemeldet</a>',
        'Aktiv ▼</a>',
        'Beendet</a>',
        'Offene Partien gleichzeitig</a>',
        f'<small class="dimmed">Wording {SUFFIX}</small>',
        '1 von 1 Spieler<',
        'lan_tournament_load.css',
    ):
        assert wording in page, wording
    tab = re.search(
        r'<a href="[^"]*/load" class="main-tab main-tab--current">\s*'
        r'Auslastung\s*</a>',
        page,
    )
    assert tab

    seen = make_client(admin_app, user_id=viewer.id).get(url)
    assert seen.status_code == 200
    assert 'Schwellen ändern' not in seen.get_data(as_text=True)

    for user in (nobody, None):
        other = make_client(admin_app, user_id=user.id if user else None)
        assert other.get(url).status_code == 403
    unknown = make_client(admin_app, user_id=admin.id).get(
        f'{BASE}/for_party/no-such-party/load'
    )
    assert unknown.status_code == 404
