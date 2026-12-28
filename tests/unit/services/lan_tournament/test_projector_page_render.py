"""
tests.unit.services.lan_tournament.test_projector_page_render
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import replace
from datetime import datetime, timedelta, UTC
from html.parser import HTMLParser
import pathlib
from uuid import uuid4

from flask import Flask, render_template
from flask_babel import Babel
from jinja2 import StrictUndefined
from pytz import timezone
import pytest

from byceps.services.lan_tournament import projector_pages as pages
from byceps.services.lan_tournament.models.contestant_type import ContestantType
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament import Tournament
from byceps.services.lan_tournament.models.tournament_match import (
    TournamentMatch,
)
from byceps.services.lan_tournament.models.tournament_match_to_contestant import (
    TournamentMatchToContestant,
)
from byceps.services.lan_tournament.models.tournament_status import (
    TournamentStatus,
)


_ROOT = pathlib.Path(__file__).resolve().parents[4]
_TEMPLATES = _ROOT / 'byceps/services/lan_tournament/blueprints/site/templates'
_NOW = datetime(2026, 12, 28, 20, 0, tzinfo=UTC)
_HOSTILE = '<script>alert("x")</script>\'&'


@pytest.fixture(scope='module')
def app():
    app = Flask(
        __name__,
        template_folder=str(_TEMPLATES),
        static_folder=str(_ROOT / 'byceps/static'),
    )
    app.jinja_env.undefined = StrictUndefined
    Babel(app, default_locale='de', default_timezone='Europe/Berlin')
    return app


def _screen(app, screen_pages, **context):
    values = {
        'screen_name': 'Halle',
        'party_title': 'LAN party',
        'pages': screen_pages,
        'seconds': 15,
        'state_url': '/lan-tournaments/screens/halle/state',
        'now': _NOW,
        'time_zone': 'Europe/Berlin',
    }
    with app.test_request_context():
        return render_template(
            'site/lan_tournament/projector/screen.html', **{**values, **context}
        )


def _page(kind, body, title='Title', subtitle=None):
    return pages.ScreenPage(
        key=f'{kind}:1',
        kind=kind,
        title=title,
        subtitle=subtitle,
        body=body,
    )


def _side(name, score=None, state='open'):
    return pages.BracketSide(name=name, score=score, state=state)


def _bracket_match(
    first,
    second,
    *,
    word=None,
    joins_next=False,
    live=False,
    is_third_place=False,
):
    return pages.BracketMatch(
        sides=(_side(first, 2, 'win'), _side(second, 0, 'lose')),
        live=live,
        word=word,
        joins_next=joins_next,
        is_third_place=is_third_place,
    )


def _every_kind(name='Alpha'):
    """One page of each kind, with `name` wherever user text can appear."""
    result = pages.ResultRow(
        at=_NOW,
        tournament=name,
        left=name,
        right=name,
        left_score=2,
        right_score=1,
        winner='left',
        word=None,
        disputed=False,
    )
    ruled = pages.ResultRow(
        at=_NOW,
        tournament=name,
        left=name,
        right=name,
        left_score=None,
        right_score=None,
        winner='right',
        word=name,
        disputed=False,
    )
    columns = (
        pages.BracketColumn(
            heading=name,
            matches=(
                _bracket_match(name, name, joins_next=True, live=True),
                _bracket_match(name, name, joins_next=True, word=name),
            ),
        ),
        pages.BracketColumn(
            heading='Final',
            matches=(
                _bracket_match(name, name),
                _bracket_match(
                    name,
                    name,
                    word='Spiel um Platz 3',
                    is_third_place=True,
                ),
            ),
        ),
    )
    table = pages.StandingsTable(
        heading=name,
        columns=('', name, 'Points'),
        rows=(('1', name, '6'), ('2', name, '3')),
        qualified_count=1,
    )
    return [
        _page(
            'now',
            (
                pages.NowMatch(
                    tournament=name,
                    label=name,
                    sides=(name, name),
                    player_count=None,
                    both_ready=True,
                ),
                pages.NowMatch(
                    tournament=name,
                    label=name,
                    sides=(),
                    player_count=8,
                    both_ready=False,
                ),
            ),
            title=name,
            subtitle=name,
        ),
        _page('results', (result, ruled)),
        _page(
            'starts',
            (
                pages.StartGroup(
                    at=_NOW + timedelta(minutes=30),
                    entries=(
                        pages.StartEntry(
                            name=name, mode=name, state=name, tone='hot'
                        ),
                    ),
                ),
                pages.StartGroup(
                    at=_NOW + timedelta(days=2),
                    entries=(
                        pages.StartEntry(
                            name=name, mode='', state='Full', tone=None
                        ),
                    ),
                ),
            ),
        ),
        _page(
            'winners',
            pages.Podium(
                tournament=name,
                first=name,
                second=name,
                third=None,
                entrants=24,
            ),
        ),
        _page('bracket', columns),
        _page('table', (table,)),
        _page(
            'idle',
            pages.Idle(starts_at=_NOW, names=(name, name)),
            title='',
        ),
    ]


class _Page(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.text = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        if data.strip():
            self.text.append(' '.join(data.split()))

    def with_class(self, name):
        return [a for _, a in self.tags if name in a.get('class', '').split()]


def test_every_kind_renders(app):
    screen_pages = _every_kind()

    html = _screen(app, screen_pages)
    parsed = _Page(html)

    keys = [a['data-page-key'] for _, a in parsed.tags if 'data-page-key' in a]
    assert keys == [p.key for p in screen_pages]
    assert all('hidden' not in a for _, a in parsed.tags)
    for part in ('now', 'res', 'nxt', 'podi', 'br', 'tabs', 'idle'):
        assert len(parsed.with_class(f'ltp-{part}')) == 1, part

    root = next(a for _, a in parsed.tags if 'data-projector' in a)
    assert root['data-now'] == '2026-12-28T20:00:00Z'
    assert root['data-seconds'] == '15'
    assert root['data-time-zone'] == 'Europe/Berlin'
    assert root['data-state-url'] == '/lan-tournaments/screens/halle/state'
    assert root['data-age-text'] == 'Data is {minutes} minutes old'
    assert ('meta', {'name': 'robots', 'content': 'noindex'}) in parsed.tags
    assert ('html', {'lang': 'de'}) in parsed.tags
    assert '<span class="ltp-age" data-projector-age></span>' in html
    footer = html.split('data-projector-bars>')[1].split('</footer>')[0]
    assert footer.count('<i') == len(screen_pages)

    text = ' | '.join(parsed.text)
    # Times are shown in the site's time zone.
    assert '21:00' in parsed.text
    assert '2 : 1' in parsed.text
    assert '8 entrants, lobby complete' in text
    assert '24 entrants' in text
    assert 'Today' in parsed.text
    assert 'Today at 21:00: Alpha and Alpha' in text

    # A winner is marked by a class that adds weight and a sign.
    # The first result has the left side as winner, the second the right.
    assert 'ltp-win' in parsed.with_class('ltp-a')[0]['class']
    assert 'ltp-win' not in parsed.with_class('ltp-b')[0]['class']
    assert 'ltp-win' in parsed.with_class('ltp-b')[1]['class']
    assert len(parsed.with_class('ltp-win')) == 2 + 4
    assert len(parsed.with_class('ltp-pair')) == 1
    assert len(parsed.with_class('ltp-extra')) == 1
    assert len(parsed.with_class('ltp-q')) == 1


def test_dead_match_keeps_its_place_but_shows_nothing(app):
    dead = replace(
        _bracket_match('Ghost', 'Ghost', joins_next=True), is_dead=True
    )
    alive = _bracket_match('Alpha', 'Beta', joins_next=True)
    unfed = replace(_bracket_match('Gamma', 'Delta'), is_unfed=True)
    columns = (
        pages.BracketColumn(heading='One', matches=(dead, alive, alive, dead)),
        pages.BracketColumn(heading='Two', matches=(unfed, unfed)),
    )

    html = _screen(app, [_page('bracket', columns)])
    parsed = _Page(html)

    assert 'Ghost' not in html
    assert len(parsed.with_class('ltp-main')) == 6
    assert len(parsed.with_class('ltp-dead')) == 2
    assert len(parsed.with_class('ltp-pair')) == 2
    [no_top] = parsed.with_class('ltp-no-top')
    [no_bottom] = parsed.with_class('ltp-no-bottom')
    assert no_top != no_bottom
    assert len(parsed.with_class('ltp-unfed')) == 2
    assert all(
        a['class'] == 'ltp-bm ltp-main ltp-dead'
        for a in parsed.with_class('ltp-dead')
    )


def test_single_page_has_no_bars(app):
    html = _screen(app, _every_kind()[:1])

    assert html.split('data-projector-bars>')[1].startswith('</footer>')


def test_idle_without_a_next_start(app):
    idle = _page('idle', pages.Idle(starts_at=None, names=()), title='')

    text = ' '.join(_Page(_screen(app, [idle])).text)

    assert 'There is nothing to show here right now.' in text


@pytest.mark.parametrize(
    ('count', 'size'),
    [
        (2, None),
        (6, 'ltp-size-m'),
        (24, 'ltp-size-s'),
        (40, 'ltp-size-xs'),
    ],
)
def test_idle_keeps_every_name_and_shrinks_long_lists(app, count, size):
    names = tuple(f'Tournament number {i:02} ABCD' for i in range(count))
    idle = _page('idle', pages.Idle(starts_at=_NOW, names=names), title='')

    parsed = _Page(_screen(app, [idle]))

    text = ' '.join(parsed.text)
    assert all(name in text for name in names)
    classes = parsed.with_class('ltp-idle-text')[0]['class'].split()
    assert classes == ['ltp-idle-text', *([size] if size else [])]


def test_names_are_escaped(app):
    html = _screen(
        app,
        _every_kind(_HOSTILE),
        screen_name=_HOSTILE,
        party_title=_HOSTILE,
    )

    assert '<script>alert' not in html
    parsed = _Page(html)
    assert [a for t, a in parsed.tags if t == 'script' and 'src' not in a] == []
    assert any(_HOSTILE in text for text in parsed.text)


def test_page_has_no_user_ids_or_notes(app):
    naive = _NOW.replace(tzinfo=None)
    user_ids = [uuid4(), uuid4()]
    participant_ids = [uuid4(), uuid4()]
    note = 'internal note: watch this one'

    tournament = Tournament(
        id=uuid4(),
        party_id='party',
        name='Cup',
        game=None,
        description=note,
        image_url=None,
        ruleset=note,
        start_time=None,
        created_at=naive,
        min_players=None,
        max_players=None,
        min_teams=None,
        max_teams=None,
        min_players_in_team=None,
        max_players_in_team=None,
        contestant_type=ContestantType.SOLO,
        tournament_status=TournamentStatus.ONGOING,
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
    )

    def match(match_id, order, confirmed_by):
        return TournamentMatch(
            id=match_id,
            tournament_id=tournament.id,
            group_order=None,
            match_order=order,
            round=0,
            next_match_id=None,
            confirmed_by=confirmed_by,
            confirmed_at=naive if confirmed_by else None,
            created_at=naive,
            bracket=None,
        )

    matches = (match(uuid4(), 0, user_ids[0]), match(uuid4(), 1, None))
    contestants = {
        m.id: [
            TournamentMatchToContestant(
                id=uuid4(),
                tournament_match_id=m.id,
                team_id=None,
                participant_id=participant_id,
                score=score,
                created_at=naive + timedelta(seconds=score),
                placement=None,
            )
            for score, participant_id in enumerate(participant_ids)
        ]
        for m in matches
    }
    data = pages.TournamentData(
        tournament=tournament,
        matches=matches,
        contestants_by_match=contestants,
        names={str(participant_ids[0]): 'Ada'},
        results={},
        ready_match_ids=frozenset({matches[1].id}),
        entrant_count=2,
        check_in_open=False,
        ended_at=None,
        podium=(None, None, None),
        tables=(),
    )

    with app.test_request_context():
        screen_pages = [
            *pages.build_now_pages([data]),
            pages.build_results_page([data]),
            *pages.build_bracket_pages(
                data,
                game_format=tournament.game_format,
                elimination_mode=tournament.elimination_mode,
            ),
        ]
    html = _screen(app, screen_pages)

    assert [p.kind for p in screen_pages] == ['now', 'results', 'bracket']
    assert 'Ada' in html
    assert note not in html
    for secret in [*user_ids, *participant_ids, *contestants]:
        assert str(secret) not in html
        assert secret.hex not in html


def _local(month, day, hour, minute=0, year=2026):
    """Return a time given in the site's time zone."""
    return timezone('Europe/Berlin').localize(
        datetime(year, month, day, hour, minute)
    )


def _result_at(at):
    return pages.ResultRow(
        at=at,
        tournament='Cup',
        left='A',
        right='B',
        left_score=1,
        right_score=0,
        winner='left',
        word=None,
        disputed=False,
    )


@pytest.mark.parametrize(
    ('now', 'at', 'shown'),
    [
        (_local(12, 28, 20), _local(12, 28, 0, 5), '00:05'),
        # past midnight in the hall, but the same day in UTC
        (_local(12, 29, 0, 10), _local(12, 28, 23, 50), 'Mo. 23:50'),
        (_local(12, 28, 20), _local(12, 22, 23, 10), 'Di. 23:10'),
        (_local(12, 28, 20), _local(12, 21, 23, 10), '21.12.'),
        # six calendar days, but 168 hours across the change to winter time
        (_local(10, 25, 23, 30), _local(10, 19, 0, 30), 'Mo. 00:30'),
        # seven calendar days, but not quite 167 hours in spring
        (_local(3, 29, 3, 30), _local(3, 22, 23, 30), '22.03.'),
    ],
)
def test_old_results_carry_their_day(app, now, at, shown):
    html = _screen(app, [_page('results', (_result_at(at),))], now=now)

    assert html.split('<time>')[1].split('</time>')[0] == shown


@pytest.mark.parametrize(
    ('now', 'at', 'label', 'day'),
    [
        (_local(12, 28, 20), _local(12, 28, 23), 'Today', None),
        (_local(12, 28, 23, 50), _local(12, 29, 0, 10), 'Di.', 'Dienstag'),
        (_local(12, 28, 20), _local(1, 3, 20, year=2027), 'So.', 'Sonntag'),
        (
            _local(12, 31, 20),
            _local(1, 7, 18, year=2027),
            '07.01.',
            'Donnerstag, 7. Januar',
        ),
        # six calendar days across the change to summer time
        (_local(3, 27, 0, 30), _local(4, 2, 23, 30), 'Do.', 'Donnerstag'),
        # seven calendar days, but not quite 167 hours
        (
            _local(3, 27, 23, 30),
            _local(4, 3, 0, 30),
            '03.04.',
            'Freitag, 3. April',
        ),
    ],
)
def test_later_starts_carry_their_date(app, now, at, label, day):
    group = pages.StartGroup(
        at=at,
        entries=(
            pages.StartEntry(name='Cup', mode='', state='Full', tone=None),
        ),
    )
    idle = pages.Idle(starts_at=at, names=('Cup',))

    html = _screen(
        app,
        [_page('starts', (group,)), _page('idle', idle, title='')],
        now=now,
    )

    assert html.split('<time><small>')[1].split('</small>')[0] == label
    standby = ' '.join(_Page(html).text)
    time = at.strftime('%H:%M')
    if day is None:
        assert f'Today at {time}: Cup' in standby
    else:
        assert f'{day} at {time}: Cup' in standby


@pytest.mark.parametrize(
    ('score', 'classes'),
    [
        (2, 'ltp-s'),
        (99999, 'ltp-s ltp-long'),
        (999999999, 'ltp-s ltp-long ltp-xlong'),
    ],
)
def test_long_scores_get_smaller(app, score, classes):
    row = replace(_result_at(_NOW), left_score=score, right_score=score)

    html = _screen(app, [_page('results', (row,))])

    (found,) = (
        a['class']
        for _, a in _Page(html).tags
        if 'ltp-s' in a.get('class', '').split()
    )
    assert found == classes
