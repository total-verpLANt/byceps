"""
tests.integration.services.lan_tournament.test_dispute_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Dispute a result on the match page and decide the dispute there: who may,
which input is refused, and what each visitor reads.
"""

from contextlib import contextmanager
from datetime import datetime, UTC
import html as htmllib
import re
from uuid import uuid4

from flask import message_flashed
import pytest

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_dispute_service,
    tournament_log_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_repository,
    tournament_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.bracket import Bracket
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_team import (
    TournamentTeam,
    TournamentTeamID,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_dispute_service import (
    _group_match_scores,
    _join,
    _play_group_matches,
    _release,
    _report_group_match,
    Setup,
)
from tests.integration.services.lan_tournament.test_start_check_routes import (  # noqa: F401
    _bind_site,
    _text,
    german,
    german_translations,
)


PARTY_ID = PartyID('lan-party-dispute-routes')
OTHER_PARTY_ID = PartyID('lan-party-dispute-routes-b')

ADMIN = 'http://admin.acmecon.test/lan-tournaments'

SITES = {
    'generic': (SiteID('disputeroutes-generic'), 'disputeroutes.acmecon.test'),
    'totalverplant-36': (
        SiteID('totalverplant-36'),
        'tv36-disputeroutes.acmecon.test',
    ),
    'genial-verplant': (
        SiteID('genial-verplant'),
        'gv-disputeroutes.acmecon.test',
    ),
}

THEMES = list(SITES)
SURFACES = ['admin', 'generic']

REASON = 'Es stand <b>3 : 2</b>, nicht 3 : 1.'
ESCAPED_REASON = 'Es stand &lt;b&gt;3 : 2&lt;/b&gt;, nicht 3 : 1.'
TEXT = 'Demo geprüft, der Endstand war 3 : 2.'
BEFORE_DISPUTE = 'Ergebnis bestätigt. Bei einem Fehler'


# -------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('disputeroutesbrand', 'Dispute Routes Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Dispute Routes')


@pytest.fixture(scope='module')
def other_party(make_party, brand):
    return make_party(brand, OTHER_PARTY_ID, 'LAN Party Dispute Routes B')


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    bindings = []
    apps = {}
    for name, (site_id, server_name) in SITES.items():
        binding = _bind_site(site_id, server_name, party)
        site = next(binding)
        bindings.append(binding)
        apps[name] = (
            make_site_app(site.server_name, site_id),
            f'http://{site.server_name}',
        )

    yield apps

    for binding in bindings:
        next(binding, None)


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


def _logged_in(user):
    log_in_user(user.id)
    return user


def _user(make_user, name):
    return _logged_in(make_user(f'{name}{uuid4().hex[:8]}'))


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin(
            {
                'admin.access',
                'lan_tournament.administrate',
                'lan_tournament.view',
            }
        )
    )


@pytest.fixture(scope='module')
def viewer(make_admin):
    """Hold the view permission, but not the administration one."""
    return _logged_in(make_admin({'admin.access', 'lan_tournament.view'}))


@pytest.fixture(scope='module')
def orga(make_user):
    return _user(make_user, 'DisputeOrga')


@pytest.fixture(scope='module')
def other_orga(make_user):
    return _user(make_user, 'DisputeOtherOrga')


@pytest.fixture(scope='module')
def stranger(make_user):
    return _user(make_user, 'DisputeStranger')


@pytest.fixture(scope='module')
def users(make_user):
    return [_user(make_user, f'DisputeSeite{i}x') for i in range(8)]


@pytest.fixture
def created():
    tournament_ids = []
    yield tournament_ids
    db.session.rollback()
    for tournament_id in tournament_ids:
        if tournament_repository.find_tournament(tournament_id) is not None:
            tournament_service.delete_tournament(tournament_id)


@pytest.fixture
def make_tournament(party, users, admin, orga, created):
    """Make a running tournament with a bracket and its orga."""

    def _make(
        *,
        party_id=PARTY_ID,
        players=4,
        mode=EliminationMode.SINGLE_ELIMINATION,
        orga_user=None,
        teams=0,
        playoffs=False,
    ):
        settings = {
            'contestant_type': ContestantType.SOLO,
            'game_format': GameFormat.ONE_V_ONE,
            'elimination_mode': mode,
        }
        if teams:
            settings |= {
                'contestant_type': ContestantType.TEAM,
                'max_teams': 4,
                'min_players_in_team': 1,
                'max_players_in_team': 2,
            }
        if playoffs:
            players = 8
            settings |= {
                'elimination_mode': EliminationMode.ROUND_ROBIN,
                'playoff_game_format': GameFormat.ONE_V_ONE,
                'playoff_elimination_mode': EliminationMode.SINGLE_ELIMINATION,
                'playoff_group_count': 2,
                'playoff_qualifiers_per_group': 2,
                'playoff_release_mode': PlayoffReleaseMode.MANUAL,
            }
        tournament, _ = tournament_service.create_tournament(
            party_id,
            f'Dispute routes {uuid4().hex[:8]}',
            tournament_status=TournamentStatus.REGISTRATION_CLOSED,
            **settings,
        ).unwrap()
        created.append(tournament.id)

        if teams:
            for index in range(teams):
                members = users[index * 2 : index * 2 + 2]
                team_id = _create_team(tournament.id, index, members[0])
                for member in members:
                    _join(tournament.id, member, team_id=team_id)
        else:
            for user in users[:players]:
                _join(tournament.id, user)

        orga_user = orga_user or orga
        tournament_orga_service.assign_orga(
            tournament.id, orga_user.id, orga_user.id
        ).unwrap()

        if playoffs:
            tournament_match_service.generate_round_robin_bracket(
                tournament.id
            ).unwrap()
        elif mode is EliminationMode.DOUBLE_ELIMINATION:
            tournament_match_service.generate_double_elimination_bracket(
                tournament.id, initiator_id=admin.id
            ).unwrap()
        else:
            tournament_match_service.generate_single_elimination_bracket(
                tournament.id, initiator_id=admin.id
            ).unwrap()
        tournament_service.change_status(
            tournament.id, TournamentStatus.ONGOING, admin.id
        ).unwrap()

        return Setup(tournament.id, admin, users)

    return _make


def _create_team(tournament_id, index, captain):
    team_id = TournamentTeamID(generate_uuid7())
    tournament_repository.create_team(
        TournamentTeam(
            id=team_id,
            tournament_id=tournament_id,
            name=f'Widerspruch {index}',
            tag=None,
            description=None,
            image_url=None,
            captain_user_id=captain.id,
            join_code=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()
    return team_id


def _name(setup, side_id):
    rows = tournament_repository.get_participants_for_tournament(setup.id)
    (user_id,) = [p.user_id for p in rows if side_id in (p.id, p.team_id)][:1]
    return next(u.screen_name for u in setup.users if u.id == user_id)


def _bracket_reset(make_tournament):
    """Report a first grand final that needs a second one."""
    setup = make_tournament(mode=EliminationMode.DOUBLE_ELIMINATION)
    for match in setup.semis:
        setup.play(match.id)
    (winners_final,) = [
        m for m in setup.bracket(Bracket.WINNERS) if m.round == 1
    ]
    setup.play(winners_final.id)
    for match in sorted(setup.bracket(Bracket.LOSERS), key=lambda m: m.round):
        setup.play(match.id)
    (grand_final,) = setup.bracket(Bracket.GRAND_FINAL)

    scores = setup.scores(winners_final.id)
    champion = max(scores, key=scores.get)
    (challenger,) = [s for s in setup.sides(grand_final.id) if s != champion]
    tournament_match_service.set_match_scores(
        grand_final.id,
        setup.user_of(champion).id,
        {champion: 1, challenger: 3},
    ).unwrap()
    reset_id = setup.match(grand_final.id).next_match_id
    assert reset_id is not None

    return (
        setup,
        grand_final.id,
        reset_id,
        champion,
        setup.user_of(challenger),
    )


def _disputed(make_tournament, **kwargs):
    """Report the first semifinal and dispute it as its other side."""
    setup = make_tournament(**kwargs)
    match = setup.semis[0]
    reporter, other = setup.report(match.id)
    tournament_dispute_service.send_dispute(match.id, other.id, REASON).unwrap()
    return setup, match.id, reporter, other


def _snapshot(setup):
    db.session.rollback()
    return (
        setup.tournament.tournament_status,
        [
            (
                m.id,
                m.confirmed_by,
                sorted((str(k), v) for k, v in setup.scores(m.id).items()),
                [(d.closed_at, d.resolution) for d in setup.disputes(m.id)],
            )
            for m in setup.matches
        ],
        len(tournament_log_service.get_entries_for_tournament(setup.id)),
    )


# ------------------------------------------------------------------- http


class Browser:
    """One visitor of one surface, with its session kept between requests."""

    def __init__(self, client, base_url, surface):
        self.client = client
        self.base_url = base_url
        self.surface = surface
        self.flashes = []

    def post(self, path, data=None):
        flashes = []

        def record(app, message, category):
            flashes.append((message.category, message.text))

        with message_flashed.connected_to(record, self.client.application):
            response = self.client.post(
                f'{self.base_url}{path}', data=data or {}
            )
        # A redirect leaves the message for the next page; drop it.
        if response.status_code == 302:
            with self.client.session_transaction() as session:
                session.pop('_flashes', None)
        self.flashes = [(c, str(t)) for c, t in flashes]
        return response

    def page(self, match_id):
        response = self.client.get(f'{self.base_url}/matches/{match_id}')
        assert response.status_code == 200, response.status_code
        return response.get_data(as_text=True)

    def send(self, match_id, reason=REASON):
        return self.post(f'/matches/{match_id}/dispute', {'reason': reason})

    def withdraw(self, match_id):
        return self.post(f'/matches/{match_id}/dispute/withdraw')

    def resolve(self, match_id, data):
        prefix = '' if self.surface == 'admin' else '/orga'
        return self.post(f'{prefix}/matches/{match_id}/dispute/resolve', data)


@pytest.fixture
def browse(admin_app, site_apps):
    @contextmanager
    def _browse(surface, user):
        app, base_url = (
            (admin_app, ADMIN)
            if surface == 'admin'
            else (
                site_apps[surface][0],
                f'{site_apps[surface][1]}/lan-tournaments',
            )
        )
        with http_client(app, user_id=user.id if user else None) as client:
            yield Browser(client, base_url, surface)

    return _browse


def _actor(surface, admin, orga):
    return admin if surface == 'admin' else orga


def _german(translations, msgid):
    translated = translations.gettext(msgid)
    assert translated != msgid, msgid
    return translated


def _page_text(html):
    """Return the visible text of the page."""
    html = re.sub(r'<(script|style)\b.*?</\1>', ' ', html, flags=re.S)
    return _text(html)


def _assert_in_order(text, *parts):
    position = 0
    for part in parts:
        found = text.find(part, position)
        assert found >= 0, (part, text[position : position + 600])
        position = found + len(part)


def _resolution(html):
    """Return the resolution form of the page, `None` without one."""
    match = re.search(
        r'<section class="lt-rule">\s*<h3>Widerspruch entscheiden</h3>'
        r'(.*?)</section>',
        html,
        re.S,
    )
    return match[1] if match else None


def _input_value(body, name):
    (value,) = re.findall(rf'name="{name}"[^>]*\bvalue="([^"]*)"', body)
    return value


def _textarea(body, name):
    (value,) = re.findall(
        rf'<textarea[^>]*name="{name}"[^>]*>(.*?)</textarea>', body, re.S
    )
    return value


def _checked(body):
    return re.findall(
        r'<input type="radio" name="decision" value="([^"]*)"[^>]*\bchecked\b',
        body,
    )


def _correct(setup, match_id, scores, **extra):
    """Return the form data of a correction with those scores."""
    data = {'decision': 'correct', 'public_text': TEXT, **extra}
    for side_id, score in zip(setup.sides(match_id), scores, strict=True):
        data[f'corrected_score_{side_id}'] = str(score)
    return data


# ----------------------------------------------------------------- guards


@pytest.mark.parametrize('surface', ['generic', 'genial-verplant'])
@pytest.mark.parametrize('who', ['reporter', 'stranger', 'other_orga', 'admin'])
def test_only_the_other_side_can_send_a_dispute(
    surface,
    who,
    browse,
    make_tournament,
    request,
    german_translations,  # noqa: F811
):
    setup = make_tournament()
    match = setup.semis[0]
    reporter, _ = setup.report(match.id)
    user = reporter if who == 'reporter' else request.getfixturevalue(who)
    before = _snapshot(setup)

    with browse(surface, user) as browser:
        browser.send(match.id)

    assert browser.flashes == [
        (
            'danger',
            _german(
                german_translations,
                tournament_dispute_service.NOT_OTHER_SIDE_ERROR,
            ),
        )
    ]
    assert _snapshot(setup) == before


@pytest.mark.parametrize('action', ['send', 'withdraw'])
def test_dispute_routes_ask_an_anonymous_visitor_to_log_in(
    action, browse, make_tournament
):
    setup, match_id, _, _ = _disputed(make_tournament)
    before = _snapshot(setup)

    with browse('generic', None) as browser:
        response = getattr(browser, action)(match_id)

    assert response.status_code == 302
    assert '/authentication/log_in' in response.location
    assert _snapshot(setup) == before


@pytest.mark.parametrize('who', ['reporter', 'stranger', 'orga'])
def test_only_the_disputing_side_can_withdraw(
    who,
    browse,
    make_tournament,
    request,
    german_translations,  # noqa: F811
):
    setup, match_id, reporter, _ = _disputed(make_tournament)
    user = reporter if who == 'reporter' else request.getfixturevalue(who)
    before = _snapshot(setup)

    with browse('generic', user) as browser:
        browser.withdraw(match_id)

    assert browser.flashes == [
        (
            'danger',
            _german(
                german_translations,
                tournament_dispute_service.NOT_DISPUTING_SIDE_ERROR,
            ),
        )
    ]
    assert _snapshot(setup) == before


# fmt: off
@pytest.mark.parametrize(
    ('surface', 'who'),
    [
        ('admin',   'anonymous'),
        ('admin',   'reporter'),
        ('admin',   'disputer'),
        ('admin',   'orga'),
        ('admin',   'viewer'),
        ('generic', 'anonymous'),
        ('generic', 'reporter'),
        ('generic', 'disputer'),
        ('generic', 'other_orga'),
        ('generic', 'viewer'),
    ],
)
# fmt: on
def test_who_may_not_decide_a_dispute(
    surface, who, browse, make_tournament, request
):
    setup, match_id, reporter, disputer = _disputed(make_tournament)
    other_orga = request.getfixturevalue('other_orga')
    make_tournament(orga_user=other_orga)
    user = {
        'anonymous': lambda: None,
        'reporter': lambda: reporter,
        'disputer': lambda: disputer,
        'other_orga': lambda: other_orga,
        'orga': lambda: request.getfixturevalue('orga'),
        'viewer': lambda: request.getfixturevalue('viewer'),
    }[who]()
    before = _snapshot(setup)

    with browse(surface, user) as browser:
        response = browser.resolve(
            match_id, {'decision': 'uphold', 'public_text': TEXT}
        )

    if (surface, who) == ('generic', 'anonymous'):
        assert response.status_code == 302
        assert '/authentication/log_in' in response.location
    else:
        assert response.status_code == 403
    assert _snapshot(setup) == before


@pytest.mark.parametrize('action', ['send', 'withdraw', 'resolve'])
def test_dispute_routes_of_another_party_are_not_found(
    action, browse, make_tournament, other_party, admin, users
):
    setup = make_tournament(party_id=OTHER_PARTY_ID)
    match = setup.semis[0]
    reporter, other = setup.report(match.id)
    if action != 'send':
        tournament_dispute_service.send_dispute(
            match.id, other.id, REASON
        ).unwrap()
    before = _snapshot(setup)

    with browse('generic', admin if action == 'resolve' else other) as browser:
        if action == 'resolve':
            response = browser.resolve(
                match.id, {'decision': 'uphold', 'public_text': TEXT}
            )
        else:
            response = getattr(browser, action)(match.id)

    assert response.status_code == 404
    assert _snapshot(setup) == before


# fmt: off
@pytest.mark.parametrize(
    ('surface', 'action'),
    [
        ('generic', 'send'),
        ('generic', 'withdraw'),
        ('generic', 'resolve'),
        ('admin',   'resolve'),
    ],
)
# fmt: on
@pytest.mark.parametrize('match_id', ['not-a-uuid', str(uuid4())])
def test_dispute_routes_of_an_unknown_match_are_not_found(
    surface, action, match_id, browse, admin, orga
):
    with browse(surface, _actor(surface, admin, orga)) as browser:
        if action == 'resolve':
            response = browser.resolve(match_id, {'decision': 'uphold'})
        else:
            response = getattr(browser, action)(match_id)

    assert response.status_code == 404


# ---------------------------------------------------------------- dispute


@pytest.mark.parametrize('surface', THEMES)
def test_other_side_sends_and_withdraws_a_dispute(
    surface, browse, make_tournament
):
    setup = make_tournament()
    match = setup.semis[0]
    _, other = setup.report(match.id)

    with browse(surface, other) as browser:
        response = browser.send(match.id)

        assert response.status_code == 302
        assert response.location.endswith(f'/matches/{match.id}')
        assert browser.flashes == [
            ('success', 'Dein Widerspruch wurde gesendet.')
        ]
        (row,) = setup.disputes(match.id)
        assert (row.public_text, row.closed_at) == (REASON, None)

        browser.withdraw(match.id)

    assert browser.flashes == [
        ('success', 'Dein Widerspruch wurde zurückgezogen.')
    ]
    assert setup.disputes(match.id)[0].resolution == 'withdrawn'


@pytest.mark.parametrize('surface', THEMES)
def test_match_page_offers_the_other_side_a_dispute(
    surface, browse, make_tournament, stranger
):
    setup = make_tournament()
    match = setup.semis[0]
    reporter, other = setup.report(match.id)
    score = ' : '.join(str(v) for v in setup.scores(match.id).values())
    reporter_name = reporter.screen_name

    with browse(surface, other) as browser:
        html = browser.page(match.id)

    _assert_in_order(
        _page_text(html),
        f'{reporter_name} hat {score} gemeldet. Das Ergebnis gilt.',
        'Ergebnis widersprechen',
        'Was stimmt nicht?',
        'Eine Orga prüft das Ergebnis. Bis dahin sind die nächsten Partien '
        'gesperrt. Du kannst einem Ergebnis nur einmal widersprechen.',
        'Widerspruch senden',
        'Möglich, bis eine der nächsten Partien ein Ergebnis hat.',
    )
    assert '<details class="gv-dispute">' in html
    assert f'/matches/{match.id}/dispute"' in html
    assert BEFORE_DISPUTE not in html

    for user in (reporter, stranger, None):
        with browse(surface, user) as browser:
            html = browser.page(match.id)
        assert 'gv-dispute' not in html
        assert f'/matches/{match.id}/dispute"' not in html


def test_without_a_next_match_the_page_names_the_end_of_the_time(
    browse, make_tournament
):
    setup = make_tournament(players=2)
    (final,) = setup.matches
    _, other = setup.report(final.id)

    with browse('genial-verplant', other) as browser:
        text = _page_text(browser.page(final.id))

    assert re.search(r'Möglich bis \d\d:\d\d Uhr\.', text), text
    assert 'ein Ergebnis hat.' not in text
    assert 'Partien gesperrt' not in text


def test_refused_dispute_keeps_the_reason_and_opens_the_form_again(
    browse, make_tournament, german_translations  # noqa: F811
):
    setup = make_tournament()
    match = setup.semis[0]
    _, other = setup.report(match.id)
    reason = 'Zu lang. ' * 60

    with browse('genial-verplant', other) as browser:
        response = browser.send(match.id, reason)
        again = browser.page(match.id)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    refusal = _german(
        german_translations,
        tournament_dispute_service.REASON_TOO_LONG_ERROR,
    )
    assert htmllib.unescape(html).count(refusal) == 1
    assert refusal not in htmllib.unescape(again)
    assert '<details class="gv-dispute" open>' in html
    assert _textarea(html, 'reason') == reason
    assert '<details class="gv-dispute">' in again
    assert setup.disputes(match.id) == []


@pytest.mark.parametrize('surface', ['generic', 'genial-verplant'])
def test_refused_long_reason_stays_out_of_the_session_cookie(
    surface, browse, make_tournament
):
    setup = make_tournament()
    match = setup.semis[0]
    _, other = setup.report(match.id)
    reason = ''.join(chr(0x4E00 + i * 37 % 20000) for i in range(1500))

    with browse(surface, other) as browser:
        response = browser.send(match.id, reason)

    cookies = response.headers.getlist('Set-Cookie')
    assert all(len(cookie) < 600 for cookie in cookies), cookies
    assert _textarea(response.get_data(as_text=True), 'reason') == reason


@pytest.mark.parametrize('surface', THEMES)
def test_open_dispute_as_each_visitor_reads_it(
    surface, browse, make_tournament, stranger, orga
):
    setup, match_id, reporter, disputer = _disputed(make_tournament)
    name = disputer.screen_name

    def read(user):
        with browse(surface, user) as browser:
            return browser.page(match_id)

    html = read(disputer)
    text = _page_text(html)
    _assert_in_order(text, 'Prüfung erforderlich', 'Du hast dem Ergebnis')
    assert re.search(
        r'Du hast dem Ergebnis widersprochen, \w\w\. \d\d:\d\d\.', text
    ), text
    _assert_in_order(
        text,
        'Du hast dem Ergebnis widersprochen',
        '„Es stand <b>3 : 2</b>, nicht 3 : 1.“',
        'Eine Orga entscheidet. Bis dahin sind die nächsten Partien '
        'gesperrt.',
        'Widerspruch zurückziehen',
    )
    assert ESCAPED_REASON in html
    assert REASON not in html
    assert BEFORE_DISPUTE not in html

    sentence = f'{name} widerspricht dem Ergebnis. Eine Orga entscheidet.'
    for user, sees_reason in (
        (reporter, True),
        (stranger, False),
        (None, False),
        (orga, None),
    ):
        html = read(user)
        text = _page_text(html)
        assert sentence in text
        assert 'Widerspruch zurückziehen' not in text
        assert 'Du hast dem Ergebnis' not in text
        assert REASON not in html
        if sees_reason is not None:
            assert (ESCAPED_REASON in html) == sees_reason


def test_team_mates_read_and_withdraw_the_dispute_of_their_team(
    browse, make_tournament, users
):
    setup = make_tournament(teams=2)
    (final,) = setup.matches
    first, second = setup.sides(final.id)
    teams = {
        p.user_id: p.team_id
        for p in tournament_repository.get_participants_for_tournament(setup.id)
    }
    (reporter, _) = [u for u in users[:4] if teams[u.id] == second]
    (disputer, mate) = [u for u in users[:4] if teams[u.id] == first]
    tournament_match_service.set_match_scores(
        final.id, reporter.id, {first: 3, second: 1}
    ).unwrap()
    tournament_dispute_service.send_dispute(
        final.id, disputer.id, REASON
    ).unwrap()
    team_name = tournament_repository.get_team(first).name

    with browse('generic', mate) as browser:
        text = _page_text(browser.page(final.id))
        assert re.search(
            rf'{team_name} hat dem Ergebnis widersprochen, \w\w\. \d\d:\d\d\.',
            text,
        ), text
        assert 'Du hast dem Ergebnis' not in text
        assert 'Widerspruch zurückziehen' in text
        # A final has nothing to lock.
        assert 'Partien gesperrt' not in text

        browser.withdraw(final.id)

    assert setup.disputes(final.id)[0].resolution == 'withdrawn'


# ------------------------------------------------------------------- lock


@pytest.mark.parametrize('surface', ['admin', 'genial-verplant', 'generic'])
def test_locked_match_names_the_disputed_one_and_takes_no_result(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    semi, other_semi = setup.semis
    _, other = setup.report(semi.id)
    setup.play(other_semi.id)
    final = setup.final
    player = setup.user_of(setup.sides(final.id)[0])
    # Each visitor sees their controls before the dispute.
    with browse(surface, _actor(surface, admin, orga)) as browser:
        assert 'confirm_with_scores' in browser.page(final.id)
    if surface != 'admin':
        with browse(surface, player) as browser:
            assert 'score-submit-card' in browser.page(final.id)

    tournament_dispute_service.send_dispute(
        semi.id, other.id, REASON
    ).unwrap()

    visitors = [_actor(surface, admin, orga)]
    if surface != 'admin':
        visitors.append(player)
    for user in visitors:
        with browse(surface, user) as browser:
            html = browser.page(final.id)

        text = _page_text(html)
        _assert_in_order(
            text,
            'Noch gesperrt',
            'wird geprüft. Hier kann erst ein Ergebnis eingetragen werden, '
            'wenn eine Orga entschieden hat.',
        )
        # Only a player of the match can report ready.
        hint = 'entschieden hat. Bereit melden könnt ihr euch schon.'
        assert (hint in text) is (user is player)
        assert re.search(
            rf'Das Ergebnis von <a href="[^"]*/matches/{semi.id}">', html
        )
        assert 'score-submit-card' not in html
        assert 'confirm_with_scores' not in html
        assert '/decide"' not in html


# ----------------------------------------------------------------- orga


@pytest.mark.parametrize('surface', ['admin', *THEMES])
def test_orga_reads_the_dispute_in_place_of_the_correction(
    surface, browse, make_tournament, admin, orga
):
    setup, match_id, reporter, disputer = _disputed(make_tournament)
    score = ' : '.join(str(v) for v in setup.scores(match_id).values())

    with browse(surface, _actor(surface, admin, orga)) as browser:
        html = browser.page(match_id)

    body = _resolution(html)
    assert body is not None
    text = _text(body)
    _assert_in_order(
        text,
        f'{disputer.screen_name} widerspricht seit',
        f'Gemeldet von {reporter.screen_name}: {score}.',
        'Gesperrt sind Runde 2, Partie 1 und Spiel um Platz 3.',
        f'{disputer.screen_name}: Es stand <b>3 : 2</b>, nicht 3 : 1.',
        'Entscheidung',
        'Ergebnis bleibt',
        f'{score} gilt weiter.',
        'Ergebnis korrigieren',
        'Trage den richtigen Stand ein.',
        'Öffentliche Begründung (Pflicht)',
        'Steht für alle sichtbar auf der Partieseite. Danach ist der '
        'Widerspruch geschlossen und die nächsten Partien sind frei. Gewinnt '
        'durch die Korrektur die andere Seite, tauschen beide in den nächsten '
        'Partien den Platz.',
        'Entscheidung speichern',
    )
    assert re.search(r'widerspricht seit \d\d:\d\d \([^)]*min\)\.', text), text
    assert ESCAPED_REASON in body
    assert _checked(body) == []
    for side_id, value in setup.scores(match_id).items():
        assert _input_value(body, f'corrected_score_{side_id}') == str(value)
    # The normal correction is gone while the dispute is open.
    assert 'correct_result"' not in html


@pytest.mark.parametrize('who', ['reporter', 'disputer', 'stranger'])
def test_resolution_form_is_only_for_orgas(who, browse, make_tournament, request):
    setup, match_id, reporter, disputer = _disputed(make_tournament)
    user = {
        'reporter': reporter,
        'disputer': disputer,
        'stranger': request.getfixturevalue('stranger'),
    }[who]

    with browse('generic', user) as browser:
        html = browser.page(match_id)

    assert _resolution(html) is None
    assert 'dispute/resolve' not in html


def test_admin_viewer_reads_the_dispute_but_cannot_decide(
    browse, make_tournament, viewer
):
    setup, match_id, _, disputer = _disputed(make_tournament)

    with browse('admin', viewer) as browser:
        html = browser.page(match_id)

    text = _page_text(html)
    assert (
        f'{disputer.screen_name} widerspricht dem Ergebnis. Eine Orga '
        'entscheidet.'
    ) in text
    assert _resolution(html) is None
    assert 'Widerspruch zurückziehen' not in text
    assert REASON not in html and ESCAPED_REASON not in html


@pytest.mark.parametrize('surface', ['admin', 'genial-verplant'])
def test_upheld_result_shows_the_public_text_to_everyone(
    surface, browse, make_tournament, admin, orga, stranger
):
    setup, match_id, _, _ = _disputed(make_tournament)
    before = setup.scores(match_id)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.resolve(
            match_id,
            {'decision': 'uphold', 'public_text': 'Demo <geprüft>.'},
        )
        assert browser.flashes == [
            (
                'success',
                'Das Ergebnis bleibt. Der Widerspruch ist geschlossen.',
            )
        ]

    assert setup.disputes(match_id)[0].resolution == 'upheld'
    assert setup.scores(match_id) == before

    for user in (None, stranger):
        with browse('genial-verplant', user) as browser:
            html = browser.page(match_id)
        _assert_in_order(
            _page_text(html),
            'Widerspruch entschieden',
            'Das Ergebnis bleibt.',
            'Demo <geprüft>.',
        )
        assert 'Demo <geprüft>.' not in html
        assert 'Prüfung erforderlich' not in html
        # The reason belongs to the review and goes away with it.
        assert ESCAPED_REASON not in html


@pytest.mark.parametrize('surface', SURFACES)
def test_corrected_result_swaps_the_winner(
    surface, browse, make_tournament, admin, orga
):
    setup, match_id, _, _ = _disputed(make_tournament)
    old_scores = setup.scores(match_id)
    old_winner = max(old_scores, key=old_scores.get)
    scores = [1, 3] if setup.sides(match_id)[0] == old_winner else [3, 1]

    with browse(surface, _actor(surface, admin, orga)) as browser:
        browser.resolve(match_id, _correct(setup, match_id, scores))
        flash = (
            'Das Ergebnis wurde korrigiert. Der Widerspruch ist geschlossen.'
        )
        assert browser.flashes == [('success', flash)]
        html = browser.page(match_id)

    new_scores = setup.scores(match_id)
    assert max(new_scores, key=new_scores.get) != old_winner
    assert setup.disputes(match_id)[0].resolution == 'corrected'
    assert setup.sides(setup.final.id) == [
        max(new_scores, key=new_scores.get)
    ]
    _assert_in_order(
        _page_text(html),
        'Widerspruch entschieden',
        'Das Ergebnis wurde korrigiert.',
        TEXT,
    )


def test_resolved_card_goes_with_the_result_it_was_about(
    browse, make_tournament, admin
):
    setup, match_id, _, _ = _disputed(make_tournament)
    with browse('admin', admin) as browser:
        browser.resolve(match_id, {'decision': 'uphold', 'public_text': TEXT})
    tournament_match_service.unconfirm_match(
        match_id, admin.id, reason='Neu.'
    ).unwrap()
    setup.play(match_id)

    with browse('generic', None) as browser:
        text = _page_text(browser.page(match_id))

    assert 'Widerspruch entschieden' not in text
    assert TEXT not in text


# fmt: off
@pytest.mark.parametrize(
    ('case', 'message'),
    [
        ('no decision',   'Bitte wähle eine Entscheidung.'),
        ('missing score', 'Alle Teilnehmer müssen Ergebnisse haben.'),
        ('no text',       'Fehler beim Entscheiden des Widerspruchs: '),
    ],
)
# fmt: on
@pytest.mark.parametrize('surface', SURFACES)
def test_refused_resolution_keeps_the_input(
    surface, case, message, browse, make_tournament, admin, orga
):
    setup, match_id, _, _ = _disputed(make_tournament)
    first, second = setup.sides(match_id)
    data = {
        'decision': 'correct',
        'public_text': 'Kam <nicht>.',
        f'corrected_score_{first}': '7',
        f'corrected_score_{second}': '8',
    }
    if case == 'no decision':
        del data['decision']
    elif case == 'missing score':
        del data[f'corrected_score_{second}']
    else:
        data['public_text'] = '   '
    before = _snapshot(setup)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.resolve(match_id, data)
        html = response.get_data(as_text=True)
        again = _resolution(browser.page(match_id))

    assert response.status_code == 200
    assert htmllib.unescape(html).count(message) == 1
    body = _resolution(html)
    assert _input_value(body, f'corrected_score_{first}') == '7'
    assert _textarea(body, 'public_text') == (
        '   ' if case == 'no text' else 'Kam &lt;nicht&gt;.'
    )
    assert _checked(body) == ([] if case == 'no decision' else ['correct'])
    assert _textarea(again, 'public_text') == ''
    assert _snapshot(setup) == before


@pytest.mark.parametrize('surface', SURFACES)
def test_a_decision_the_page_does_not_offer_is_a_bad_request(
    surface, browse, make_tournament, admin, orga
):
    setup, match_id, _, _ = _disputed(make_tournament)
    before = _snapshot(setup)

    with browse(surface, _actor(surface, admin, orga)) as browser:
        response = browser.resolve(
            match_id, {'decision': 'withdraw', 'public_text': TEXT}
        )

    assert response.status_code == 400
    assert _snapshot(setup) == before


def test_site_orga_decides_a_dispute_of_a_completed_tournament(
    browse, make_tournament, admin, orga
):
    setup = make_tournament(players=2)
    (final,) = setup.matches
    reporter, other = setup.report(final.id)
    tournament_dispute_service.send_dispute(
        final.id, other.id, REASON
    ).unwrap()
    # The reported final has completed the tournament.
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED

    with browse('genial-verplant', orga) as browser:
        html = browser.page(final.id)
        body = _resolution(html)
        assert body is not None
        assert 'Ergebnis korrigieren' in _text(body)
        # The normal correction stays closed for the orga.
        assert 'correct_result"' not in html
        browser.post(
            f'/orga/matches/{final.id}/correct_result',
            {'reason': 'x', 'ack_critical': 'y'},
        )
        assert browser.flashes == [('danger', 'Das Turnier ist nicht in Gange.')]

        browser.resolve(final.id, {'decision': 'uphold', 'public_text': TEXT})

    assert setup.disputes(final.id)[0].resolution == 'upheld'


def test_a_paused_tournament_only_offers_to_keep_the_result(
    browse, make_tournament, admin
):
    setup, match_id, _, _ = _disputed(make_tournament)
    tournament_service.change_status(
        setup.id, TournamentStatus.PAUSED, admin.id
    ).unwrap()

    with browse('admin', admin) as browser:
        body = _resolution(browser.page(match_id))

        assert _checked(body) == ['uphold']
        assert 'value="correct"' not in body
        assert 'corrected_score_' not in body
        assert (
            'Ergebnisse können nur geändert werden, während das Turnier läuft '
            'oder abgeschlossen ist.'
        ) in _text(body)

        browser.resolve(match_id, {'decision': 'uphold', 'public_text': TEXT})

    assert setup.disputes(match_id)[0].resolution == 'upheld'


@pytest.mark.parametrize('surface', ['admin', 'generic'])
def test_released_playoffs_show_the_service_text_and_the_way_back(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament(playoffs=True)
    plan = _group_match_scores(setup)
    first_id = next(iter(plan))
    _, other = _report_group_match(setup, first_id, plan[first_id])
    _play_group_matches(setup, plan, skip={first_id})
    _release(setup).unwrap()
    tournament_dispute_service.send_dispute(
        first_id, other.id, REASON
    ).unwrap()

    with browse(surface, _actor(surface, admin, orga)) as browser:
        body = _resolution(browser.page(first_id))
        assert 'value="correct"' not in body
        assert 'corrected_score_' not in body
        _assert_in_order(
            _text(body),
            'Gesperrt sind alle Playoff-Partien.',
            'Bitte nimm zuerst die Playoff-Freigabe zurück.',
            'Zu Qualifikation & Freigabe',
        )
        assert re.search(r'href="[^"]*/qualification#unrelease"', body)
        assert 'Gewinnt durch die Korrektur' not in _text(body)

        browser.resolve(first_id, _correct(setup, first_id, [0, 1]))
        ((category, flash),) = browser.flashes
        assert category == 'danger'
        assert flash.endswith('Bitte nimm zuerst die Playoff-Freigabe zurück.')

        browser.resolve(first_id, {'decision': 'uphold', 'public_text': TEXT})

    assert setup.disputes(first_id)[0].resolution == 'upheld'


@pytest.mark.parametrize('surface', SURFACES)
def test_critical_correction_needs_the_acknowledgement(
    surface, browse, make_tournament, admin, orga
):
    setup, grand_final_id, reset_id, champion, other = _bracket_reset(
        make_tournament
    )
    tournament_dispute_service.send_dispute(
        grand_final_id, other.id, REASON
    ).unwrap()
    scores = [
        3 if side == champion else 1 for side in setup.sides(grand_final_id)
    ]

    with browse(surface, _actor(surface, admin, orga)) as browser:
        body = _resolution(browser.page(grand_final_id))
        _assert_in_order(
            _text(body),
            'Kritisch: Dies ist das erste Grand Final',
            'Ich bestätige, dass die oben aufgeführte Bracket-Reset-Partie',
        )
        assert _input_value(body, 'ack_match_ids') == str(reset_id)
        assert 'name="ack_critical"' in body

        browser.resolve(
            grand_final_id, _correct(setup, grand_final_id, scores)
        )
        ((category, flash),) = browser.flashes
        assert category == 'danger'
        assert 'Bracket-Reset' in flash
        assert setup.disputes(grand_final_id)[0].closed_at is None
        assert setup.match(reset_id) is not None

        browser.resolve(
            grand_final_id,
            _correct(
                setup,
                grand_final_id,
                scores,
                ack_critical='y',
                ack_match_ids=str(reset_id),
            ),
        )
        assert [c for c, _ in browser.flashes] == ['success'], browser.flashes

    assert setup.match(reset_id) is None
    assert setup.tournament.winner_participant_id == champion


@pytest.mark.parametrize('surface', SURFACES)
def test_completion_with_only_an_open_dispute_needs_consent(
    surface, browse, make_tournament, admin, orga
):
    setup = make_tournament()
    for match in setup.semis:
        setup.play(match.id)
    _, other = setup.report(setup.third.id)
    tournament_dispute_service.send_dispute(
        setup.third.id, other.id, REASON
    ).unwrap()
    setup.play(setup.final.id)
    prefix = '/tournaments' if surface == 'admin' else ''
    path = (
        f'/tournaments/{setup.id}/complete'
        if surface == 'admin'
        else f'/orga/tournaments/{setup.id}/complete'
    )

    with browse(surface, _actor(surface, admin, orga)) as browser:
        page = _page_text(
            browser.client.get(
                f'{browser.base_url}{prefix}/{setup.id}'
            ).get_data(as_text=True)
        )
        browser.post(path)
        refused = browser.flashes
        status = setup.tournament.tournament_status
        browser.post(path, {'ack_open_matches': '1'})

    assert '1 Widerspruch ist noch offen.' in page
    assert 'kein bestätigtes Ergebnis' not in page
    assert 'ohne die offenen Ergebnisse' not in page
    assert [category for category, _ in refused] == ['danger']
    assert 'Es ist noch ein Widerspruch offen.' in refused[0][1]
    assert status is TournamentStatus.ONGOING
    assert setup.tournament.tournament_status is TournamentStatus.COMPLETED
    assert setup.disputes(setup.third.id)[0].closed_at is None
