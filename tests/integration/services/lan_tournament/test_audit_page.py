"""
tests.integration.services.lan_tournament.test_audit_page
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The audit log page of a tournament.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, UTC
import html
import re
from uuid import uuid4

from babel import Locale
import pytest
from sqlalchemy import delete, event
from sqlalchemy.engine import Engine

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_log_service,
    tournament_match_service,
    tournament_dispute_service,
    tournament_disqualification_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_ruling_repository,
    tournament_ruling_service,
    tournament_service,
    tournament_start_check_service,
)
from byceps.services.lan_tournament.dbmodels.tournament_log_entry import (
    DbTournamentLogEntry,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.match_ruling import (
    RulingKind,
    RulingReason,
)
from byceps.services.lan_tournament.models.tournament_log_entry import (
    TournamentLogEntry,
    TournamentLogEntryID,
)
from byceps.services.party.models import PartyID
from byceps.services.ticketing import ticket_creation_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user


ADMIN = 'http://admin.acmecon.test/lan-tournaments'
EN = {'Accept-Language': 'en'}
# Later than anything the services log during a test run.
START = datetime(2030, 1, 1, 18, 0, tzinfo=UTC)


@pytest.fixture(scope='module')
def party(make_party, brand):
    token = uuid4().hex[:8]
    return make_party(brand, PartyID(f'audit-{token}'), f'Audit Page {token}')


@pytest.fixture(scope='module')
def players(make_user, make_ticket_category, party):
    token = uuid4().hex[:8]
    category = make_ticket_category(party.id, f'Audit Page {token}')
    users = [make_user(f'Audit{i}x{token}') for i in range(4)]
    for user in users:
        ticket_creation_service.create_ticket(category, user, user=user)
        log_in_user(user.id)
    return users


def _logged_in(make_admin, permissions, name):
    user = make_admin(
        {'admin.access'} | permissions,
        screen_name=f'{name}{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def administrator(make_admin):
    return _logged_in(
        make_admin,
        {'lan_tournament.administrate', 'lan_tournament.view'},
        'AuditAdmin',
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    return _logged_in(
        make_admin,
        {
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        },
        'AuditViewer',
    )


@pytest.fixture(scope='module')
def orga(make_admin):
    return _logged_in(make_admin, set(), 'AuditOrga')


@pytest.fixture(autouse=True)
def _session():
    yield
    db.session.rollback()


def _tournament(party, **kwargs):
    result = tournament_service.create_tournament(
        party.id,
        f'Audit Cup {uuid4().hex[:8]}',
        contestant_type=ContestantType.SOLO,
        **kwargs,
    )
    assert result.is_ok(), result.unwrap_err()
    tournament, _ = result.unwrap()
    return tournament


def _log(
    tournament, event_type, *, initiator=None, data=None, minutes=0
) -> None:
    tournament_log_service.persist_log_entry(
        TournamentLogEntry(
            id=TournamentLogEntryID(generate_uuid7()),
            occurred_at=START + timedelta(minutes=minutes),
            event_type=event_type,
            tournament_id=tournament.id,
            initiator_id=initiator.id if initiator else None,
            data=data or {},
        )
    )


def _url(tournament, query=''):
    return f'{ADMIN}/tournaments/{tournament.id}/audit-log{query}'


def _get(app, user, url):
    user_id = user.id if user else None
    with http_client(app, user_id=user_id) as client:
        return client.get(url, headers=EN)


def _page(app, user, url):
    response = _get(app, user, url)
    assert response.status_code == 200, response.status_code
    return response.get_data(as_text=True)


def _rows(page):
    """Return the text of each entry row, top to bottom."""
    body = page.split('<table class="a-tbl">')[1].split('<tbody>')[1]
    body = body.split('</tbody>')[0]
    return [
        _text(row)
        for row in re.findall(r'<tr>(.*?)</tr>', body, re.S)
        if 'class="a-when"' in row
    ]


def _text(markup):
    text = html.unescape(re.sub(r'<[^>]+>', ' ', markup))
    return ' '.join(text.split())


def _detail(row_text, term):
    assert term in row_text, row_text
    return row_text.split(term, 1)[1]


@pytest.fixture(scope='module')
def empty_tournament(party, orga, administrator):
    tournament = _tournament(party)
    assert tournament_orga_service.assign_orga(
        tournament.id, orga.id, administrator.id
    ).is_ok()
    return tournament


def test_only_global_admin_reads(
    admin_app, empty_tournament, administrator, viewer, orga, players
):
    url = _url(empty_tournament)

    for user in (None, players[0], orga, viewer):
        response = _get(admin_app, user, url)
        assert response.status_code == 403, (user, response.status_code)

    assert _get(admin_app, administrator, url).status_code == 200


def test_tab_is_shown_to_global_admins_only(
    admin_app, empty_tournament, administrator, viewer
):
    view = f'{ADMIN}/tournaments/{empty_tournament.id}'
    link = (
        f'href="/lan-tournaments/tournaments/{empty_tournament.id}/audit-log"'
    )

    assert link in _page(admin_app, administrator, view)
    assert link not in _page(admin_app, viewer, view)


def test_unknown_tournament_is_404(admin_app, administrator):
    url = f'{ADMIN}/tournaments/{uuid4()}/audit-log'

    assert _get(admin_app, administrator, url).status_code == 404


def test_filter_and_paging(admin_app, party, administrator):
    tournament = _tournament(party)
    other = _tournament(party)
    _log(other, 'team-waitlisted', data={'team_name': 'Foreign team'})
    for number in range(57):
        _log(
            tournament,
            'participant-checked-in',
            minutes=number,
            data={'marker': f'entry-{number:02d}'},
        )
    for number in range(3):
        _log(
            tournament,
            'team-waitlisted',
            minutes=100 + number,
            data={'team_name': f'Team {number}'},
        )

    first = _page(admin_app, administrator, _url(tournament))
    rows = _rows(first)

    assert len(rows) == 50
    assert 'Team 2' in rows[0] and 'Team 1' in rows[1]
    assert 'entry-56' in rows[3]
    assert '1 to 50 of 60 entries' in first
    assert 'page=2' in first and 'rel="prev"' not in first

    second = _page(admin_app, administrator, _url(tournament, '?page=2'))
    rows = _rows(second)

    assert len(rows) == 10
    assert 'entry-09' in rows[0] and 'entry-00' in rows[-1]
    assert '51 to 60 of 60 entries' in second
    assert 'page=1' in second and 'rel="next"' not in second

    teams = _page(admin_app, administrator, _url(tournament, '?group=teams'))

    assert len(_rows(teams)) == 3
    assert all('Team' in row for row in _rows(teams))
    assert 'Foreign team' not in teams
    assert '1 to 3 of 3 entries' in teams
    assert '<option value="teams" selected>' in teams


def test_filtered_paging_keeps_the_group(admin_app, party, administrator):
    tournament = _tournament(party)
    for number in range(51):
        _log(tournament, 'participant-checked-in', minutes=number)
    _log(tournament, 'team-waitlisted', minutes=200)

    page = _page(
        admin_app, administrator, _url(tournament, '?group=participants')
    )

    assert '1 to 50 of 51 entries' in page
    assert 'group=participants&amp;page=2' in page


@pytest.mark.parametrize(
    'query',
    [
        '?group=nonsense',
        '?group=nonsense&page=2',
        '?group=',
        '?page=0',
        '?page=-3',
        '?page=abc',
        '?page=99',
        '?page=99999999999999999999999999',
    ],
)
def test_unknown_group_or_page_gives_the_first_page(
    admin_app, party, administrator, query
):
    tournament = _tournament(party)
    for number in range(52):
        _log(tournament, 'participant-checked-in', minutes=number)

    page = _page(admin_app, administrator, _url(tournament, query))

    assert '1 to 50 of 52 entries' in page
    assert len(_rows(page)) == 50


def test_empty_log(admin_app, party, administrator):
    tournament = _tournament(party)

    page = _page(admin_app, administrator, _url(tournament, '?group=teams'))

    assert _rows(page) == []
    assert 'No entries.' in page
    assert 'class="a-foot"' not in page


def test_details_are_escaped(admin_app, party, make_user, administrator):
    tournament = _tournament(party)
    attacker = make_user(f'Audit<i>{uuid4().hex[:6]}</i>')
    _log(
        tournament,
        'participant-removed',
        initiator=attacker,
        data={
            'user_id': str(attacker.id),
            'reason': '<script>alert(1)</script>',
            '<b>key</b>': '<u>value</u>',
        },
    )
    _log(tournament, 'x-<img src=x>', minutes=1, data={'a': ['<s>1</s>']})

    page = _page(admin_app, administrator, _url(tournament))

    for raw in ('<script>alert', '<b>key', '<u>value', '<img src=x', '<s>1'):
        assert raw not in page
    assert '<i>' not in page
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in page
    assert '&lt;b&gt;key&lt;/b&gt;' in page
    assert '&lt;u&gt;value&lt;/u&gt;' in page
    # An unknown event type shows its technical name.
    assert '<b>x-&lt;img src=x&gt;</b>' in page


def _started_bracket(party, players, administrator):
    tournament = _tournament(
        party,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        max_players=8,
    )
    assert tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_OPEN
    ).is_ok()
    for user in players:
        assert tournament_participant_service.join_tournament(
            tournament.id, user.id
        ).is_ok()
    assert tournament_service.change_status(
        tournament.id, TournamentStatus.REGISTRATION_CLOSED
    ).is_ok()
    assert tournament_match_service.generate_single_elimination_bracket(
        tournament.id, initiator_id=administrator.id
    ).is_ok()
    assert tournament_service.change_status(
        tournament.id, TournamentStatus.ONGOING
    ).is_ok()
    matches = tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )
    semi = next(m for m in matches if m.round == 0 and m.match_order == 0)
    first, second = tournament_match_service.get_contestants_for_match(semi.id)
    names = {
        p.id: next(u.screen_name for u in players if u.id == p.user_id)
        for p in tournament_participant_service.get_participants_for_tournament(
            tournament.id
        )
    }
    return tournament, semi, first, second, names


def test_real_actions_in_words(admin_app, party, players, administrator):
    tournament, semi, a, b, names = _started_bracket(
        party, players, administrator
    )
    assert tournament_match_service.admin_set_and_confirm_match(
        semi.id,
        administrator.id,
        {a.participant_id: 13, b.participant_id: 9},
    ).is_ok()
    corrected = tournament_match_service.correct_match_result(
        semi.id,
        administrator.id,
        reason='Demo checked',
        corrected_scores={a.participant_id: 13, b.participant_id: 11},
    )
    assert corrected.is_ok(), corrected.unwrap_err()
    sides = f'{names[a.participant_id]} against {names[b.participant_id]}'

    page = _page(admin_app, administrator, _url(tournament, '?group=results'))
    correction, entry = _rows(page)

    assert 'Results Result corrected Round 1, match 1: ' + sides in correction
    assert '<s>13 : 9</s> → <b>13 : 11</b>' in page
    assert 'Reason Demo checked' in correction
    assert 'Consequences No match affected' in correction
    assert correction.endswith(administrator.screen_name)
    assert 'Result entered Round 1, match 1: ' + sides in entry
    assert 'Score 13 : 9' in entry

    status = _page(admin_app, administrator, _url(tournament, '?group=status'))

    assert 'Tournament started' in _rows(status)[0]
    assert 'Registration closed' in status
    assert 'Registration opened' in status
    # A service call without an initiator is the system.
    assert _rows(status)[0].endswith('System')


def test_ruling_entry_in_words(admin_app, party, players, administrator):
    tournament, semi, a, b, names = _started_bracket(
        party, players, administrator
    )
    winner, loser = str(b.participant_id), str(a.participant_id)
    _log(
        tournament,
        'match-ruling-created',
        initiator=administrator,
        data={
            'match_id': str(semi.id),
            'kind': 'defwin',
            'reason': 'not_ready',
            'public_text': None,
            'sides': [loser, winner],
            'winner': winner,
            'internal_note': 'present',
        },
    )

    page = _page(admin_app, administrator, _url(tournament, '?group=results'))
    (row,) = _rows(page)

    assert (
        f'Defwin entered Round 1, match 1: {names[b.participant_id]} wins'
        f' against {names[a.participant_id]}'
    ) in row
    assert 'Reason Not ready in time' in row
    assert 'Internal note Present, not logged' in row
    assert 'Public text' not in row
    assert winner not in row and loser not in row
    # The match line already says who played and who won.
    assert not {'Winner', 'sides', 'kind'} & set(row.split())


def test_new_events_of_later_issues(admin_app, party, players, administrator):
    tournament, semi, a, b, names = _started_bracket(
        party, players, administrator
    )
    _log(
        tournament,
        'match-dispute-resolved',
        data={
            'match_id': str(semi.id),
            'resolution': 'corrected',
            'previous_scores': {
                str(a.participant_id): 13,
                str(b.participant_id): 9,
            },
            'new_scores': {
                str(a.participant_id): 13,
                str(b.participant_id): 11,
            },
        },
    )
    _log(
        tournament,
        'participant-disqualified',
        minutes=1,
        data={'user_id': str(players[0].id), 'match_id': str(uuid4())},
    )
    _log(
        tournament,
        'tournament-status-changed',
        minutes=2,
        data={
            'old_status': 'REGISTRATION_CLOSED',
            'new_status': 'ONGOING',
            'missing_count': 3,
            'missing_user_ids': [str(u.id) for u in players[:3]],
        },
    )

    page = _page(admin_app, administrator, _url(tournament))
    rows = _rows(page)
    start, disqualified, resolved = rows[:3]

    assert 'Tournament started 3 players not on site, start confirmed' in start
    for user in players[:3]:
        assert user.screen_name in _detail(start, 'Not on site')
    assert f'Player disqualified : {players[0].screen_name}' in disqualified
    assert 'The match no longer exists' in disqualified
    assert 'Dispute decided : Result corrected Round 1, match 1' in resolved
    assert '<s>13 : 9</s> → <b>13 : 11</b>' in page


def _detail_terms(page):
    """Return the action and the detail labels of each entry."""
    body = page.split('<table class="a-tbl">')[1].split('<tbody>')[1]
    body = body.split('</tbody>')[0]
    return [
        (
            _text(re.search(r'<b>(.*?)</b>', row, re.S)[1]),
            [_text(t) for t in re.findall(r'<dt>(.*?)</dt>', row, re.S)],
        )
        for row in re.findall(r'<tr>(.*?)</tr>', body, re.S)
        if 'class="a-when"' in row
    ]


def test_written_entries_show_no_raw_key(
    admin_app, party, players, administrator, monkeypatch
):
    initiator = administrator

    def report_and_dispute(match):
        sides = tournament_match_service.get_contestants_for_match(match.id)
        winner, loser = (c.participant_id for c in sides)
        participants = (
            tournament_participant_service.get_participants_for_tournament(
                match.tournament_id
            )
        )
        user_of = {p.id: p.user_id for p in participants}
        assert tournament_match_service.set_match_scores(
            match.id, user_of[loser], {winner: 3, loser: 2}
        ).is_ok()
        assert tournament_dispute_service.send_dispute(
            match.id, user_of[winner], 'Falscher Stand'
        ).is_ok()
        return user_of[winner]

    def semis(tournament):
        matches = tournament_match_service.get_matches_for_tournament_ordered(
            tournament.id
        )
        return sorted(
            (m for m in matches if m.round == 0), key=lambda m: m.match_order
        )

    decided, semi, a, b, names = _started_bracket(party, players, initiator)
    assert tournament_match_service.admin_set_and_confirm_match(
        semi.id,
        initiator.id,
        {a.participant_id: 13, b.participant_id: 9},
        confirmation_comment='Gewertet',
    ).is_ok()
    other = semis(decided)[1]
    subject = tournament_match_service.get_contestants_for_match(other.id)[0]
    assert tournament_ruling_service.decide_match(
        other.id,
        initiator.id,
        kind=RulingKind.DEFWIN,
        subject_id=subject.participant_id,
        reason=RulingReason.NOT_READY,
        public_text='Zu spät',
        internal_note='Nur intern',
    ).is_ok()

    disputed = _started_bracket(party, players, initiator)[0]
    first, second = semis(disputed)
    disputer = report_and_dispute(first)
    assert tournament_dispute_service.withdraw_dispute(
        first.id, disputer
    ).is_ok()
    report_and_dispute(second)
    assert tournament_dispute_service.uphold_result(
        second.id, initiator.id, 'Geprüft'
    ).is_ok()

    removed, _, c, _, _ = _started_bracket(party, players, initiator)
    assert tournament_disqualification_service.disqualify(
        removed.id,
        participant_id=c.participant_id,
        public_text='Gemogelt',
        internal_note='Nur intern',
        initiator=initiator,
    ).is_ok()
    (held,) = tournament_ruling_repository.get_active_for_tournament(removed.id)
    assert tournament_disqualification_service.lift(
        held.id, initiator.id
    ).is_ok()

    started = _tournament(party, max_players=8)
    for status in (
        TournamentStatus.REGISTRATION_OPEN,
        TournamentStatus.REGISTRATION_CLOSED,
    ):
        assert tournament_service.change_status(started.id, status).is_ok()
    for user in players[:2]:
        assert tournament_participant_service.admin_add_participant(
            started.id, user.id, initiator=initiator
        ).is_ok()
    absent = tournament_start_check_service.MissingPlayer(
        user=players[0],
        team_name=None,
        reason=tournament_start_check_service.MissingReason.NO_TICKET,
    )
    monkeypatch.setattr(
        tournament_start_check_service,
        'get_missing_at_event',
        lambda _: [absent],
    )
    assert tournament_service.change_status(
        started.id,
        TournamentStatus.ONGOING,
        initiator.id,
        missing_confirmation=tournament_start_check_service.MissingConfirmation(
            True, tournament_start_check_service.fingerprint([absent])
        ),
    ).is_ok()

    written = {
        'Result entered',
        'Defwin entered',
        'Dispute sent',
        'Dispute withdrawn',
        'Dispute decided',
        'Player disqualified',
        'Disqualification lifted',
        'Tournament started',
    }
    seen = set()
    for tournament in (decided, disputed, removed, started):
        for title, terms in _detail_terms(
            _page(admin_app, administrator, _url(tournament))
        ):
            action = title.split(':')[0].strip()
            if action not in written:
                continue
            seen.add(action)
            assert not [t for t in terms if '_' in t], (action, terms)

    assert seen == written


@contextmanager
def _statements():
    recorded = []

    def record(conn, cursor, statement, parameters, context, executemany):
        recorded.append(statement)

    event.listen(Engine, 'before_cursor_execute', record)
    try:
        yield recorded
    finally:
        event.remove(Engine, 'before_cursor_execute', record)


def _count_queries(app, user, url):
    with http_client(app, user_id=user.id) as client:
        client.get(url, headers=EN)
        with _statements() as recorded:
            response = client.get(url, headers=EN)
    assert response.status_code == 200
    return len(recorded), response.get_data(as_text=True)


def test_query_count_is_constant(
    admin_app, party, players, make_user, administrator
):
    tournament, semi, a, b, names = _started_bracket(
        party, players, administrator
    )
    matches = tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )
    url = _url(tournament, '?group=participants')

    def add(number):
        user = make_user(f'AuditMany{number}x{uuid4().hex[:8]}')
        _log(
            tournament,
            'participant-removed',
            initiator=user,
            minutes=number,
            data={
                'user_id': str(user.id),
                'match_id': str(matches[number % len(matches)].id),
                'roster_before': number + 1,
                'roster_after': number,
            },
        )
        return user

    # A third-place match costs one query of its own, so name every match
    # already in the first run.
    for number in range(len(matches)):
        add(number)
    few, page = _count_queries(admin_app, administrator, url)
    first_rows = len(_rows(page))

    added = [add(number) for number in range(len(matches), 40)]
    many, page = _count_queries(admin_app, administrator, url)

    assert len(_rows(page)) > first_rows + 30
    assert added[-1].screen_name in page
    assert many == few, (few, many)


def _decide_first_semi(party, players, administrator):
    tournament, semi, a, b, _ = _started_bracket(party, players, administrator)
    decided = tournament_ruling_service.decide_match(
        semi.id,
        administrator.id,
        kind=RulingKind.DEFWIN,
        subject_id=a.participant_id,
        reason=RulingReason.NOT_READY,
    )
    assert decided.is_ok(), decided.unwrap_err()
    return tournament, semi, a.participant_id, b.participant_id


def _data_of(tournament, event_type):
    (data,) = [
        entry.data
        for entry in tournament_log_service.get_entries_for_tournament(
            tournament.id
        )
        if entry.event_type == event_type
    ]
    return data


def test_correction_in_place_marks_the_score_of_a_decision(
    admin_app, party, players, administrator
):
    tournament, semi, winner, loser = _decide_first_semi(
        party, players, administrator
    )

    corrected = tournament_match_service.correct_match_result(
        semi.id,
        administrator.id,
        reason='Played after all',
        corrected_scores={winner: 3, loser: 1},
    )

    assert corrected.is_ok(), corrected.unwrap_err()
    data = _data_of(tournament, 'match-result-corrected')
    assert data['decision_kind'] == 'defwin'
    page = _page(admin_app, administrator, _url(tournament, '?group=results'))
    assert '<s>Defwin</s> → <b>3 : 1</b>' in page


def test_retraction_and_cascade_mark_the_scores_of_decisions(
    admin_app, party, players, administrator
):
    tournament, semi, winner, loser = _decide_first_semi(
        party, players, administrator
    )
    matches = tournament_match_service.get_matches_for_tournament_ordered(
        tournament.id
    )
    other = next(m for m in matches if m.round == 0 and m.match_order == 1)
    c, d = tournament_match_service.get_contestants_for_match(other.id)
    assert tournament_match_service.admin_set_and_confirm_match(
        other.id,
        administrator.id,
        {c.participant_id: 2, d.participant_id: 0},
    ).is_ok()
    final = tournament_match_service.get_match(semi.next_match_id)
    assert tournament_ruling_service.decide_match(
        final.id,
        administrator.id,
        kind=RulingKind.DEFWIN,
        subject_id=c.participant_id,
        reason=RulingReason.NOT_READY,
    ).is_ok()

    corrected = tournament_match_service.correct_match_result(
        semi.id,
        administrator.id,
        reason='Wrong side',
        corrected_scores={winner: 1, loser: 3},
        ack_critical=True,
    )

    assert corrected.is_ok(), corrected.unwrap_err()
    retracted = _data_of(tournament, 'match-result-retracted')
    assert retracted['decision_kind'] == 'defwin'
    assert retracted['cascaded_decision_kinds'] == {str(final.id): 'defwin'}
    data = _data_of(tournament, 'match-result-corrected')
    assert data['decision_kind'] == 'defwin'
    page = _page(admin_app, administrator, _url(tournament, '?group=results'))
    retraction = next(r for r in _rows(page) if 'Result retracted' in r)
    assert 'Previous score Defwin' in retraction
    assert retraction.count('Defwin') == 2, retraction
    assert '1 : 0' not in retraction


def test_upheld_dispute_shows_the_score_once(
    admin_app, party, players, administrator
):
    tournament, semi, a, b, names = _started_bracket(
        party, players, administrator
    )
    scores = {str(a.participant_id): 3, str(b.participant_id): 1}
    _log(
        tournament,
        'match-dispute-resolved',
        data={
            'match_id': str(semi.id),
            'resolution': 'upheld',
            'previous_scores': scores,
            'new_scores': scores,
        },
    )

    page = _page(admin_app, administrator, _url(tournament, '?group=results'))

    assert '<s>' not in page
    assert '<b>3 : 1</b>' in page
    assert (
        f'{names[a.participant_id]} against {names[b.participant_id]}'
        in _rows(page)[0]
    )


def _markers(page):
    return re.findall(r'marker-\w+', ' '.join(_rows(page)))


def test_user_filter_finds_acting_and_named_users(
    admin_app, party, make_user, administrator
):
    token = uuid4().hex[:8]
    ada, bob = make_user(f'Ada_{token}'), make_user(f'Bob{token}')
    tournament = _tournament(party)
    for number, (initiator, data) in enumerate(
        [
            (None, {'marker': 'marker-system'}),
            (ada, {'marker': 'marker-acting'}),
            (bob, {'marker': 'marker-named', 'user_id': str(ada.id)}),
            (bob, {'marker': 'marker-list', 'user_ids': [str(ada.id)]}),
            (bob, {'marker': 'marker-other', 'user_id': str(bob.id)}),
        ]
    ):
        _log(
            tournament,
            'participant-checked-in',
            initiator=initiator,
            minutes=number,
            data=data,
        )

    def found(query):
        page = _page(admin_app, administrator, _url(tournament, query))
        return _markers(page)

    assert found(f'?q=ada_{token}') == [
        'marker-list',
        'marker-named',
        'marker-acting',
    ]
    assert found(f'?q=%20Bob{token}%20') == [
        'marker-other',
        'marker-list',
        'marker-named',
    ]
    # `_` and `%` are plain characters.
    assert found(f'?q=B_b{token}') == []
    assert found('?q=%25') == []
    assert len(found('?q=%00')) == 5
    assert found(f'?q=ada_{token}&group=teams') == []


def test_user_filter_finds_the_matches_of_a_player(
    admin_app, party, players, administrator
):
    tournament, semi, first, second, names = _started_bracket(
        party, players, administrator
    )
    _log(
        tournament,
        'match-pinned',
        minutes=1,
        data={'match_id': str(semi.id), 'marker': 'marker-match'},
    )
    _log(
        tournament,
        'participant-checked-in',
        minutes=2,
        data={
            'participant_id': str(first.participant_id),
            'marker': 'marker-participant',
        },
    )
    in_semi = {first.participant_id, second.participant_id}
    outsider = next(name for id_, name in names.items() if id_ not in in_semi)

    def found(name):
        url = _url(tournament, f'?q={name}')
        return _markers(_page(admin_app, administrator, url))

    assert found(names[first.participant_id]) == [
        'marker-participant',
        'marker-match',
    ]
    assert found(names[second.participant_id]) == ['marker-match']
    assert found(outsider) == []


def test_sorting(admin_app, party, make_user, administrator):
    token = uuid4().hex[:8]
    ada, bob = make_user(f'ada{token}'), make_user(f'Bob{token}')
    tournament = _tournament(party)
    for number, (event_type, initiator, data) in enumerate(
        [
            ('team-waitlisted', bob, {}),
            ('match-pinned', None, {}),
            ('tournament-status-changed', ada, {'new_status': 'PAUSED'}),
            ('tournament-status-changed', ada, {'new_status': 'CANCELLED'}),
            ('unknown-event', bob, {}),
        ]
    ):
        _log(
            tournament,
            event_type,
            initiator=initiator,
            minutes=number,
            data=data | {'marker': f'marker-{number}'},
        )

    def order(query):
        page = _page(admin_app, administrator, _url(tournament, query))
        return ''.join(m[-1] for m in _markers(page))

    assert order('') == order('?sort=nonsense&dir=asc') == '43210'
    assert order('?sort=time&dir=asc') == '01234'
    # Readiness, Status, Teams; without an area last.
    assert order('?sort=area') == '13204'
    assert order('?sort=area&dir=desc') == '03214'
    assert order('?sort=person') == '32401'
    assert order('?sort=person&dir=desc') == '40321'


def test_action_sort_follows_the_shown_labels(admin_app, party, administrator):
    tournament = _tournament(party)
    for event_type, data in [
        ('tournament-status-changed', {'new_status': 'PAUSED'}),
        ('match-pinned', {}),
        ('tournament-status-changed', {'new_status': 'CANCELLED'}),
        ('team-deleted', {}),
    ]:
        _log(tournament, event_type, data=data)

    def labels(query):
        page = _page(admin_app, administrator, _url(tournament, query))
        body = page.split('<tbody>')[1]
        return re.findall(r'<td>\s*<b>(.*?)</b>', body)

    ascending = labels('?sort=action')

    assert ascending == [
        'Match pinned',
        'Team deleted',
        'Tournament cancelled',
        'Tournament paused',
    ]
    assert labels('?sort=action&dir=desc') == ascending[::-1]


def test_links_keep_filter_and_order(admin_app, party, administrator):
    tournament = _tournament(party)
    for number in range(51):
        _log(
            tournament,
            'participant-checked-in',
            initiator=administrator,
            minutes=number,
        )
    name = administrator.screen_name

    page = html.unescape(
        _page(
            admin_app,
            administrator,
            _url(tournament, f'?group=participants&q={name}&sort=person'),
        )
    )

    kept = f'?group=participants&q={name}'
    assert f'{kept}&sort=person&dir=asc&page=2" rel="next">Next page' in page
    assert f'{kept}&sort=person&dir=desc">Person ▲' in page
    assert f'{kept}">Logged at' in page
    assert f'name="q" value="{name}"' in page
    assert '<input type="hidden" name="sort" value="person">' in page


def test_search_text_is_escaped(admin_app, empty_tournament, administrator):
    url = _url(empty_tournament, '?q="><script>x</script>')

    assert '<script>x' not in _page(admin_app, administrator, url)


def _suggested(page, list_id):
    (body,) = re.findall(
        rf'<datalist id="{list_id}">(.*?)</datalist>', page, re.S
    )
    return [
        html.unescape(value)
        for value in re.findall(r'<option value="([^"]*)" data-meta=', body)
    ]


def _meta(page):
    return {
        html.unescape(value): meta
        for value, meta in re.findall(
            r'<option value="([^"]*)" data-meta="([^"]*)">', page
        )
    }


def test_suggestions_carry_the_number_of_entries(
    admin_app, party, make_user, administrator
):
    token = uuid4().hex[:8]
    one, ten = make_user(f'N{token}-1'), make_user(f'N{token}-10')
    tournament = _tournament(party)
    for number, (initiator, data) in enumerate(
        [
            # Acting and named in one entry counts once.
            (one, {'marker': 'marker-own', 'user_id': str(one.id)}),
            (ten, {'marker': 'marker-ten'}),
            (ten, {'marker': 'marker-both', 'user_ids': [str(one.id)]}),
            (ten, {'marker': 'marker-last'}),
        ]
    ):
        _log(
            tournament,
            'participant-checked-in',
            initiator=initiator,
            minutes=number,
            data=data,
        )

    def page(query=''):
        return _page(admin_app, administrator, _url(tournament, query))

    expected = {one.screen_name: '2 entries', ten.screen_name: '3 entries'}
    for query in ('', f'?q={one.screen_name}', '?q=nobody&group=teams'):
        assert _meta(page(query)) == expected, query

    # A whole name means that user only, a part of it every match.
    assert _markers(page(f'?q={one.screen_name.upper()}')) == [
        'marker-both',
        'marker-own',
    ]
    assert len(_markers(page(f'?q=N{token}-'))) == 4


def test_user_filter_suggests_only_possible_hits(
    admin_app, party, make_user, administrator
):
    token = uuid4().hex[:8]
    acting = make_user(f'b-acting-{token}')
    named = make_user(f'A<i>-named-{token}')
    listed = make_user(f'C-listed-{token}')
    uninvolved = make_user(f'Uninvolved-{token}')
    foreign = make_user(f'Foreign-{token}')
    tournament = _tournament(party)
    other = _tournament(party)
    for data in (
        {'user_id': str(named.id)},
        {'user_ids': [str(listed.id), str(named.id), str(uuid4())]},
    ):
        _log(tournament, 'participant-checked-in', initiator=acting, data=data)
    _log(tournament, 'team-waitlisted')
    _log(
        other,
        'participant-checked-in',
        initiator=foreign,
        data={'user_id': str(foreign.id)},
    )
    expected = [named.screen_name, acting.screen_name, listed.screen_name]

    for query in ('', f'?q={acting.screen_name}', '?q=nobody&group=teams'):
        page = _page(admin_app, administrator, _url(tournament, query))
        assert _suggested(page, 'audit-user-suggestions') == expected, query
        assert uninvolved.screen_name not in page
        assert foreign.screen_name not in page
        assert '<i>' not in page

    assert 'list="audit-user-suggestions" autocomplete="off"' in page


def test_suggestions_include_the_players_of_named_entries(
    admin_app, party, players, administrator
):
    tournament, semi, first, second, names = _started_bracket(
        party, players, administrator
    )
    other, other_semi, c, _, other_names = _started_bracket(
        party, players, administrator
    )

    def suggested():
        page = _page(admin_app, administrator, _url(tournament))
        return set(_suggested(page, 'audit-user-suggestions'))

    # Joining logs each player as an initiator; only naming counts here.
    db.session.execute(
        delete(DbTournamentLogEntry).where(
            DbTournamentLogEntry.tournament_id == tournament.id
        )
    )
    db.session.commit()
    in_semi = {names[first.participant_id], names[second.participant_id]}
    assert suggested() == set()

    # A participation or match of another tournament names nobody.
    _log(
        tournament,
        'participant-checked-in',
        data={
            'participant_id': str(c.participant_id),
            'match_id': str(other_semi.id),
        },
    )
    assert suggested() == set()

    _log(tournament, 'match-pinned', data={'match_id': str(semi.id)})
    assert suggested() == in_semi

    outsider = next(id_ for id_, name in names.items() if name not in in_semi)
    _log(
        tournament,
        'participant-checked-in',
        data={'participant_id': str(outsider)},
    )
    assert suggested() == in_semi | {names[outsider]}
