"""
tests.integration.blueprints.site.genial_verplant.test_dashboard
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

# ruff: noqa: F811

from datetime import datetime
import re

from markupsafe import escape
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from byceps.services.board import (
    board_category_command_service,
    board_service,
    board_topic_command_service,
)
from byceps.services.board.models import BoardID
from byceps.services.lan_tournament import (
    tournament_personal_service,
    tournament_service,
)
from byceps.services.lan_tournament.models import EliminationMode
from byceps.services.lan_tournament.models import GameFormat
from byceps.services.lan_tournament.models import TournamentStatus
from byceps.services.lan_tournament.models.score_ordering import ScoreOrdering
from byceps.services.news import news_channel_service, news_item_service
from byceps.services.news.models import BodyFormat, NewsChannelID
from byceps.services.party import party_service
from byceps.services.site import site_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
    ticket_seat_management_service,
    ticket_service,
    ticket_user_management_service,
)

from tests.helpers import generate_token, log_in_user

from .conftest import (
    _create,
    _elimination,
    _fill,
    _status,
    update_party,
    update_site,
)
from .test_ticket_sale import (  # noqa: F401
    catalog,
    make_order,
    make_sale_product,
    sale_brand,
    sale_category,
    sale_shop,
    site_request,
    storefront,
)


LONG = 'Langername' * 12
EMPTY_TEXTS = (
    'Noch keine News',
    'Noch keine Themen',
    'No news yet',
    'No topics yet',
    'No servers registered',
    'Keine offenen',
    'dashboard-item',
)


@pytest.fixture
def make_party_state(gv_app, gv_party):
    party = party_service.get_party(gv_party.id)

    def _wrapper(*, seats=False, chairs=False, title=None):
        update_party(
            party,
            starts_at=datetime(2038, 4, 2, 15, 0),
            ends_at=datetime(2038, 4, 4, 8, 0),
            seat_management_enabled=seats,
            ticket_management_enabled=chairs,
            title=title or party.title,
        )

    _wrapper()
    yield _wrapper
    update_party(party)


@pytest.fixture
def no_party(gv_app, gv_site):
    update_site(gv_site.id, party_id=None)
    yield
    update_site(gv_site.id, party_id=gv_site.party_id)


@pytest.fixture(scope='module')
def ticket_category(gv_app, gv_party, make_ticket_category):
    """Not deleted: revoked tickets keep referencing it."""
    return make_ticket_category(gv_party.id, f'Dash {generate_token()}')


@pytest.fixture
def make_own_ticket(ticket_category):
    """Create tickets and revoke them afterwards."""
    tickets = []

    def _wrapper(owner, user=None):
        ticket = ticket_creation_service.create_ticket(
            ticket_category, owner, user=user
        )
        tickets.append((ticket, owner))
        return ticket

    yield _wrapper
    for ticket, owner in tickets:
        ticket_revocation_service.revoke_ticket(ticket.id, owner)


@pytest.fixture
def make_match(gv_app, gv_party, make_user, make_own_ticket):
    """Start a running tournament in which the user has an open match.

    Joining needs a ticket; pass `has_ticket` if the user already has one.
    """
    tournaments = []

    def _wrapper(user, opponent=None, name=None, has_ticket=False):
        others = [opponent or make_user()]
        for player in others if has_ticket else [user, *others]:
            make_own_ticket(player, player)
        tournament = _elimination(
            gv_party,
            name or f'Match {generate_token()}',
            [user, *others],
            EliminationMode.SINGLE_ELIMINATION,
        )
        tournaments.append(tournament)
        return tournament

    yield _wrapper
    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)


@pytest.fixture
def make_highscore(gv_app, gv_party, make_own_ticket):
    """Start a running highscore tournament the user takes part in."""
    tournaments = []

    def _wrapper(user, name='Punktecup', has_ticket=False):
        if not has_ticket:
            make_own_ticket(user, user)
        tournament = _create(
            gv_party,
            name,
            game_format=GameFormat.HIGHSCORE,
            elimination_mode=EliminationMode.NONE,
            score_ordering=ScoreOrdering.HIGHER_IS_BETTER,
        )
        tournaments.append(tournament)
        _fill(tournament, [user])
        _status(tournament, TournamentStatus.ONGOING)
        return tournament

    yield _wrapper
    for tournament in tournaments:
        tournament_service.delete_tournament(tournament.id)


@pytest.fixture
def move_party(gv_party, make_party_state):
    """Move the party into the given phase."""
    dates = {
        'running': (datetime(2020, 4, 3, 15, 0), datetime(2038, 4, 4, 8, 0)),
        'over': (datetime(2020, 4, 3, 15, 0), datetime(2020, 4, 5, 8, 0)),
    }

    def _wrapper(phase):
        starts_at, ends_at = dates[phase]
        update_party(
            party_service.get_party(gv_party.id),
            starts_at=starts_at,
            ends_at=ends_at,
        )

    return _wrapper


def _dashboard(client) -> str:
    response = client.get('/dashboard')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert len(re.findall(r'<h1[\s>]', html)) == 1
    return html


def _main(html: str) -> str:
    """Cut off the shell: only the page's own content."""
    start = html.index('class="gv-split gv-dash"')
    return html[start : html.index('</main>', start)]


def _tasks(html: str) -> list[str]:
    """Return the titles of the priority action and the task rows."""
    priority = re.findall(
        r'<aside class="gv-prompt" aria-label="Nächste Aufgabe">\s*'
        r'<p><strong>(.*?)</strong>',
        html,
    )
    assert len(priority) <= 1
    assert html.count('gv-primary') >= len(priority)
    rows = re.findall(r'<li>\s*<span><strong>(.*?)</strong>', html)
    return priority + rows


def test_dashboard_without_ticket_has_no_empty_boxes(reader, make_party_state):
    user, client = reader

    html = _dashboard(client)
    main = _main(html)

    assert _tasks(main) == []
    assert 'class="gv-prompt"' not in main
    assert 'Gerade ist nichts offen.' in main
    assert 'Du hast noch kein Ticket</h2>' in main
    assert 'Dein Wochenende' in main
    for href in ('/event-infos', '/anfahrt', '/tickets-info'):
        assert f'href="{href}"' in main
    # The tabs and the header carry these two now.
    assert 'href="/tickets/mine"' in html
    assert re.search(r'href="/lan-tournaments/[^"]+">Meine Turniere<', html)
    assert 'class="gv-dash-section">\n    <h2>' not in main
    assert main.count('class="gv-dash-section"') == 1
    assert 'href="/guest_servers"' in main
    for text in EMPTY_TEXTS:
        assert text not in main
    assert user.screen_name in html
    assert str(escape('genial verpLANt #37')) in html


def test_dashboard_without_party(reader, no_party):
    _, client = reader

    main = _main(_dashboard(client))

    assert _tasks(main) == []
    assert 'href="/tickets-info"' in main
    assert 'href="/tickets/mine"' not in main
    assert 'href="/lan-tournaments/"' not in main
    assert 'gv-dash-section' not in main


def test_match_alone(reader, make_party_state, make_match, make_user):
    user, client = reader
    rival = make_user()
    tournament = make_match(user, rival, name='Matchcup')

    main = _main(_dashboard(client))

    assert _tasks(main) == [f'{user.screen_name} gegen {rival.screen_name}']
    assert f'<span>{tournament.name}</span>' in main
    assert re.search(
        r'gv-primary" href="/lan-tournaments/matches/[0-9a-f-]+"', main
    )
    assert 'gv-todo' not in main


def test_open_order_alone(
    reader, make_party_state, make_sale_product, make_order
):
    user, client = reader
    order = make_order(user, make_sale_product())

    main = _main(_dashboard(client))

    assert _tasks(main) == [f'Bestellung {order.order_number} ist offen']
    assert f'href="/shop/orders/{order.id}"' in main
    assert 'Du hast noch kein Ticket.' not in main


def test_purchase_hint_alone(reader, make_party_state, make_sale_product):
    _, client = reader
    make_sale_product()

    main = _main(_dashboard(client))

    assert _tasks(main) == ['Du hast noch kein Ticket.']
    assert '35,00' in main
    assert 'href="/shop/order"' in main


def test_no_purchase_hint_for_ticket_manager(
    reader, make_party_state, make_sale_product, make_own_ticket, make_user
):
    user, client = reader
    make_sale_product()
    make_own_ticket(user, make_user())

    main = _main(_dashboard(client))

    assert 'Du hast noch kein Ticket.' not in main
    assert 'href="/shop/order"' not in main


def test_dashboard_shows_managed_ticket(
    reader, make_party_state, make_own_ticket, make_user
):
    user, client = reader
    ticket = make_own_ticket(user, make_user())

    main = _main(_dashboard(client))

    assert 'Du besitzt oder verwaltest Tickets' in main
    assert 'href="/tickets/mine"' in main
    assert ticket.code not in main


def test_seat_alone(reader, make_party_state, make_own_ticket):
    user, client = reader
    make_party_state(seats=True)
    ticket = make_own_ticket(user, user)

    main = _main(_dashboard(client))

    assert _tasks(main) == ['Ein Ticket hat noch keinen Sitzplatz.']
    assert f'gv-primary" href="/tickets/mine#ticket-{ticket.id}"' in main


def test_no_seat_task_without_seat_management(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    ticket = make_own_ticket(user, user)

    main = _main(_dashboard(client))

    assert _tasks(main) == []
    assert f'Ticket {ticket.code}' in main
    assert 'Noch kein Platz' in main


def test_no_seat_task_if_someone_else_chooses_the_seat(
    reader, make_party_state, make_own_ticket, make_user
):
    user, client = reader
    make_party_state(seats=True)
    owner = make_user()
    ticket = make_own_ticket(owner, user)

    main = _main(_dashboard(client))

    assert _tasks(main) == []
    assert f'Ticket {ticket.code}' in main


def test_no_seat_task_after_the_party(
    reader, gv_party, make_party_state, make_own_ticket
):
    user, client = reader
    make_party_state(seats=True, chairs=True)
    update_party(
        party_service.get_party(gv_party.id),
        starts_at=datetime(2020, 4, 3, 15, 0),
        ends_at=datetime(2020, 4, 5, 8, 0),
    )
    make_own_ticket(user)

    main = _main(_dashboard(client))

    assert _tasks(main) == []


def test_no_chair_task_after_the_party(
    reader, gv_party, make_party_state, make_own_ticket
):
    user, client = reader
    make_party_state(chairs=True)
    make_own_ticket(user, user)

    before = _main(_dashboard(client))
    update_party(
        party_service.get_party(gv_party.id),
        starts_at=datetime(2020, 4, 3, 15, 0),
        ends_at=datetime(2020, 4, 5, 8, 0),
    )
    after = _main(_dashboard(client))

    assert _tasks(before) == ['Stuhlabfrage offen']
    assert _tasks(after) == []


def test_chair_alone_links_to_its_ticket(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    make_party_state(chairs=True)
    ticket = make_own_ticket(user, user)

    main = _main(_dashboard(client))

    assert _tasks(main) == ['Stuhlabfrage offen']
    assert f'gv-primary" href="/tickets/mine#ticket-{ticket.id}"' in main


def test_dashboard_orders_tasks(
    reader,
    make_party_state,
    make_sale_product,
    make_order,
    make_own_ticket,
    make_match,
    make_user,
):
    user, client = reader
    make_party_state(seats=True, chairs=True)
    order = make_order(user, make_sale_product())
    make_own_ticket(user, user)
    rival = make_user()
    make_match(user, rival, has_ticket=True)

    main = _main(_dashboard(client))

    assert _tasks(main) == [
        f'Bestellung {order.order_number} ist offen',
        'Ein Ticket hat noch keinen Sitzplatz.',
        'Stuhlabfrage offen',
        f'{user.screen_name} gegen {rival.screen_name}',
    ]
    assert f'gv-primary" href="/shop/orders/{order.id}"' in main
    assert main.count('gv-primary') == 1


def test_hostile_and_long_names_are_escaped(
    gv_app, make_party_state, make_match, make_user, make_client
):
    user = make_user(f'<i>{LONG}{generate_token()}')
    rival = make_user(f'<b>{LONG}{generate_token()}')
    log_in_user(user.id)
    client = make_client(gv_app, user_id=user.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    title = f'<s>{LONG[:60]}'
    make_party_state(title=title)
    name = f'<u>{LONG[:60]}'
    make_match(user, rival, name=name)

    main = _main(_dashboard(client))

    for value in (user.screen_name, rival.screen_name, title, name):
        assert value not in main
        assert str(escape(value)) in main


def test_other_users_data_is_never_shown(
    gv_app,
    reader,
    make_party_state,
    make_sale_product,
    make_order,
    make_own_ticket,
    make_match,
    make_user,
    make_client,
):
    user, client = reader
    other = make_user()
    log_in_user(other.id)
    other_client = make_client(gv_app, user_id=other.id)
    other_client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    make_party_state(seats=True, chairs=True)
    order = make_order(other, make_sale_product())
    ticket = make_own_ticket(other, other)
    make_match(other, name='Geheimcup', has_ticket=True)
    secrets = (
        other.screen_name,
        str(order.order_number),
        str(order.id),
        ticket.code,
        str(ticket.id),
        'Geheimcup',
    )

    theirs = _dashboard(other_client)
    mine = _dashboard(client)

    for value in secrets:
        assert value in theirs, value
        assert value not in mine, value
    assert user.screen_name not in _main(theirs)


@pytest.fixture
def news(gv_app, gv_site, brand, make_user):
    channel = news_channel_service.create_channel(
        brand, NewsChannelID('gv-kontur-dash')
    )
    site_service.add_news_channel(gv_site.id, channel.id)
    creator = make_user()
    items = []
    for number in range(1, 5):
        item = news_item_service.create_item(
            channel,
            f'gv-dash-{number}',
            creator,
            f'Meldung {number} <b>',
            'Text',
            BodyFormat.html,
        ).unwrap()
        news_item_service.publish_item(
            item.id, publish_at=datetime(2026, 10, number, 12, 0)
        ).unwrap()
        items.append(item)
    yield
    site_service.remove_news_channel(gv_site.id, channel.id)
    for item in items:
        news_item_service.delete_item(item.id)
    news_channel_service.delete_channel(channel.id)


def test_card_shows_first_ticket_and_manage_row(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    make_party_state(chairs=True)
    make_own_ticket(user, user)

    main = _main(_dashboard(client))

    assert '<span>#37</span>' in main
    assert f'<dd>{user.screen_name}</dd>' in main
    assert 'Ticket verwalten' in main
    assert 'Stuhlauswahl noch offen' in main
    assert 'href="/tickets/mine"' in main
    assert 'Weitere Tickets' not in main


def test_further_tickets_are_listed_below(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    tickets = [make_own_ticket(user, user), make_own_ticket(user, user)]

    main = _main(_dashboard(client))

    assert main.count('class="gv-admit"') == 1
    further = main[main.index('Weitere Tickets') :]
    shown = [t for t in tickets if f'Ticket {t.code}</b>' in further]
    assert len(shown) == 1


def test_buy_offer_takes_the_place_of_the_card(
    reader, make_party_state, make_sale_product
):
    _, client = reader
    make_sale_product()

    main = _main(_dashboard(client))

    left, right = main.split('class="gv-paper"')
    assert 'Du hast noch kein Ticket.' in left
    assert 'href="/shop/order"' in left
    assert 'Dein Wochenende' in right
    assert 'gv-primary' not in right
    assert 'Gerade ist nichts offen.' not in main


@pytest.fixture
def topics(gv_app, gv_site, brand, make_user):
    board = board_service.create_board(
        brand, BoardID(f'dash-{generate_token()}')
    )
    site = site_service.get_site(gv_site.id)
    update_site(gv_site.id, board_id=board.id)
    category = board_category_command_service.create_category(
        board.id, 'dash', 'Dashraum', 'Text'
    )
    creator = make_user()
    for number in range(1, 4):
        board_topic_command_service.create_topic(
            category.id, creator, f'Thema {number} <b>', 'Text'
        )
    yield
    update_site(gv_site.id, board_id=site.board_id)


def test_forum_shows_two_topics(reader, make_party_state, topics):
    _, client = reader

    main = _main(_dashboard(client))

    assert 'Aus dem Forum' in main
    assert re.findall(r'Thema (\d) &lt;b&gt;', main) == ['3', '2']
    assert '<small>Dashraum</small>' in main


def test_news_is_a_short_link_list(reader, make_party_state, news):
    _, client = reader

    main = _main(_dashboard(client))

    assert re.findall(r'href="/news/(gv-dash-\d)"', main) == [
        'gv-dash-4',
        'gv-dash-3',
        'gv-dash-2',
    ]
    assert 'Meldung 4 &lt;b&gt;' in main


def _call_global(gv_app, gv_site, user=None):
    with site_request(gv_app, gv_site, user):
        get_tickets = gv_app.jinja_env.globals['get_own_and_managed_tickets']
        return [ticket.id for ticket in get_tickets()]


def test_global_returns_own_and_managed_tickets_only(
    gv_app, gv_site, reader, make_party_state, make_own_ticket, make_user
):
    user, _ = reader
    owner = make_user()
    own = make_own_ticket(user)
    user_managed = make_own_ticket(owner)
    ticket_user_management_service.appoint_user_manager(
        user_managed.id, user, owner
    ).unwrap()
    seat_managed = make_own_ticket(owner)
    ticket_seat_management_service.appoint_seat_manager(
        seat_managed.id, user, owner
    ).unwrap()
    make_own_ticket(owner, user)  # only used
    make_own_ticket(owner)  # foreign
    revoked = ticket_creation_service.create_ticket(
        ticket_service.get_ticket(own.id).category, user
    )
    ticket_revocation_service.revoke_ticket(revoked.id, user)

    found = _call_global(gv_app, gv_site, user)

    assert sorted(found) == sorted([own.id, user_managed.id, seat_managed.id])


def test_global_is_empty_for_anonymous(
    gv_app, gv_site, make_party_state, make_own_ticket, make_user, monkeypatch
):
    make_own_ticket(make_user())
    reads = []
    monkeypatch.setattr(
        ticket_service,
        'get_tickets_related_to_user_for_party',
        lambda *args: reads.append(args) or [],
    )

    assert _call_global(gv_app, gv_site) == []
    assert not reads


def test_global_is_empty_without_party(
    gv_app, gv_site, reader, make_own_ticket, no_party
):
    user, _ = reader
    make_own_ticket(user)

    assert _call_global(gv_app, gv_site, user) == []


def test_global_is_cached_per_request(
    gv_app, gv_site, reader, make_own_ticket, make_user, monkeypatch
):
    user, _ = reader
    ticket = make_own_ticket(user)
    other = make_user()
    log_in_user(other.id)
    read = ticket_service.get_tickets_related_to_user_for_party
    reads = []

    def _spy(*args):
        reads.append(args)
        return read(*args)

    monkeypatch.setattr(
        ticket_service, 'get_tickets_related_to_user_for_party', _spy
    )

    with site_request(gv_app, gv_site, user):
        get_tickets = gv_app.jinja_env.globals['get_own_and_managed_tickets']
        assert get_tickets() is get_tickets()
        assert [t.id for t in get_tickets()] == [ticket.id]
    assert _call_global(gv_app, gv_site, other) == []
    assert len(reads) == 2


def test_userless_and_seatless_managed_tickets_are_tasks(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    make_party_state(seats=True, chairs=True)
    ticket = make_own_ticket(user)

    main = _main(_dashboard(client))

    assert _tasks(main) == [
        'Ein Ticket hat noch keinen Nutzer.',
        'Ein Ticket hat noch keinen Sitzplatz.',
    ]
    assert f'gv-primary" href="/tickets/mine#ticket-{ticket.id}"' in main


def test_no_ticket_task_without_the_right_to_act(
    reader, make_party_state, make_own_ticket, make_user
):
    user, client = reader
    make_party_state(seats=True, chairs=True)
    manager = make_user()
    ticket = make_own_ticket(user)
    ticket_user_management_service.appoint_user_manager(
        ticket.id, manager, user
    ).unwrap()
    ticket_seat_management_service.appoint_seat_manager(
        ticket.id, manager, user
    ).unwrap()

    main = _main(_dashboard(client))

    assert _tasks(main) == []


def test_no_userless_task_without_ticket_management(
    reader, make_party_state, make_own_ticket
):
    user, client = reader
    make_own_ticket(user)

    main = _main(_dashboard(client))

    assert _tasks(main) == []


PHASE_LINKS = [
    ('running', '/lan', 'Auf der LAN'),
    ('over', '/galleries/', 'Zur Galerie'),
]


def test_highscore_alone_is_a_task(reader, make_party_state, make_highscore):
    user, client = reader
    tournament = make_highscore(user)

    main = _main(_dashboard(client))

    assert _tasks(main) == ['Highscore']
    assert f'<span>{tournament.name}</span>' in main
    assert (
        f'gv-primary" href="/lan-tournaments/{tournament.id}/highscore"' in main
    )
    assert 'Gerade ist nichts offen.' not in main


def test_every_open_match_and_highscore_is_a_row(
    reader, make_party_state, make_match, make_highscore, make_user
):
    user, client = reader
    first, second = make_user(), make_user()
    make_highscore(user)
    make_match(user, first, name='A-Cup')
    make_match(user, second, name='B-Cup', has_ticket=True)

    main = _main(_dashboard(client))

    tasks = _tasks(main)
    assert sorted(tasks[:2]) == sorted(
        f'{user.screen_name} gegen {rival.screen_name}'
        for rival in (first, second)
    )
    assert tasks[2:] == ['Highscore']
    assert main.count('gv-primary') == 1


def test_own_tasks_need_no_query_per_match(
    gv_app, gv_party, reader, make_party_state, make_match
):
    user, _ = reader
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    def count():
        statements.clear()
        event.listen(Engine, 'before_cursor_execute', record)
        try:
            with gv_app.app_context():
                tasks = tournament_personal_service.get_own_tasks(
                    gv_party.id, user.id, user.screen_name
                )
        finally:
            event.remove(Engine, 'before_cursor_execute', record)
        return len(tasks), len(statements)

    make_match(user, name='A-Cup')
    one_task, one_count = count()
    make_match(user, name='B-Cup', has_ticket=True)
    two_tasks, two_count = count()

    assert (one_task, two_tasks) == (1, 2)
    assert one_count == two_count


@pytest.mark.parametrize(('phase', 'href', 'label'), PHASE_LINKS)
def test_phase_link_without_task_and_sale(
    reader, move_party, phase, href, label
):
    _, client = reader
    move_party(phase)

    main = _main(_dashboard(client))

    assert f'<a class="gv-btn gv-primary" href="{href}">{label}</a>' in main
    assert main.count('gv-primary') == 1
    assert 'Gerade ist nichts offen.' in main


@pytest.mark.parametrize(('phase', 'href', 'label'), PHASE_LINKS)
def test_no_purchase_hint_outside_the_sale_phase(
    reader, move_party, make_sale_product, phase, href, label
):
    _, client = reader
    make_sale_product()
    move_party(phase)

    main = _main(_dashboard(client))

    assert 'Du hast noch kein Ticket.' not in main
    assert 'Ticket kaufen' not in main
    assert 'href="/shop/order"' not in main
    assert f'href="{href}">{label}</a>' in main


@pytest.mark.parametrize(('phase', 'href', 'label'), PHASE_LINKS)
def test_phase_link_follows_the_open_matches(
    reader,
    move_party,
    make_sale_product,
    make_order,
    make_match,
    make_user,
    phase,
    href,
    label,
):
    user, client = reader
    order = make_order(user, make_sale_product())
    first, second = make_user(), make_user()
    make_match(user, first, name='A-Cup')
    make_match(user, second, name='B-Cup', has_ticket=True)
    move_party(phase)

    main = _main(_dashboard(client))

    link = main.index(f'<a class="gv-btn" href="{href}">{label}</a>')
    order_row = main.index(f'Bestellung {order.order_number} ist offen')
    for rival in (first, second):
        assert main.index(f'gegen {rival.screen_name}') < link
    assert link < order_row
    assert main.count('gv-primary') == 1


def test_no_phase_link_before_the_party(
    reader, make_party_state, make_sale_product
):
    _, client = reader
    make_sale_product()

    main = _main(_dashboard(client))

    assert _tasks(main) == ['Du hast noch kein Ticket.']
    assert 'class="gv-prompt"' in main
    assert 'href="/lan"' not in main
    assert 'href="/galleries/"' not in main
