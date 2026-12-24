"""
tests.integration.blueprints.site.genial_verplant.test_forum
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from types import SimpleNamespace

import pytest

from byceps.database import db
from byceps.services.board import (
    board_category_command_service,
    board_posting_command_service,
    board_service,
    board_topic_command_service,
)
from byceps.services.board.models import BoardID
from byceps.services.site import site_setting_service
from byceps.services.site_navigation import site_navigation_service
from byceps.services.site_navigation.dbmodels import DbNavMenu
from byceps.services.site_navigation.models import NavItemTargetType

from tests.helpers import log_in_user

from .conftest import update_site


TEAM_TEXT = (
    'Du suchst noch jemanden fürs Team? Schreib dazu, welches Spiel ihr '
    'spielt und wie viele Plätze frei sind.'
)
NEUTRAL_TEXT = 'In dieser Kategorie gibt es noch keine Themen.'
TITLE_HINT = 'Ein guter Titel sagt, worum es geht'


def _get(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status, url
    return response.get_data(as_text=True)


def _main(html):
    return html[html.index('<main') : html.index('</main>')]


def _band_action(html):
    band = html[html.index('gv-band-head') :]
    return band[: band.index('gv-layout')]


def _rows(html):
    return re.findall(r'<a class="gv-forum-row".*?</a>', html, re.DOTALL)


def _category(board, slug, title):
    return board_category_command_service.create_category(
        board.id, slug, title, 'Zweck ' + slug
    )


@pytest.fixture(scope='module')
def writer(gv_app, make_admin):
    user = make_admin(
        {
            'board.hide',
            'board_posting.create',
            'board_topic.create',
            'board_topic.update',
        },
        screen_name='GvForumWriter',
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def writer_client(make_client, gv_app, writer):
    client = make_client(gv_app, user_id=writer.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


@pytest.fixture(scope='module')
def empty_board(gv_app, gv_site, brand):
    board = board_service.create_board(brand, BoardID('gv-forum-empty'))
    team = _category(board, 'teamsuche', 'Teamsuche')
    other = _category(board, 'orga', 'Orgateam')
    return SimpleNamespace(board=board, team=team, other=other)


@pytest.fixture(scope='module')
def full_board(gv_app, gv_site, brand, make_user):
    board = board_service.create_board(brand, BoardID('gv-forum-full'))
    category = _category(board, 'laber', 'Laber <gv-c>')
    author = make_user('GvForum<b>x')
    topic, _ = board_topic_command_service.create_topic(
        category.id, author, 'Thema <gv-t>', '[b]Text[/b]'
    )
    board_posting_command_service.create_posting(topic.id, author, 'Antwort')
    return SimpleNamespace(board=board, category=category, topic=topic)


def _bind(gv_site, board):
    update_site(gv_site.id, board_id=board.id)
    yield board
    update_site(gv_site.id, board_id=None)


@pytest.fixture
def empty(gv_site, empty_board):
    for _ in _bind(gv_site, empty_board.board):
        yield empty_board


@pytest.fixture
def full(gv_site, full_board):
    for _ in _bind(gv_site, full_board.board):
        yield full_board


@pytest.fixture
def board_menu(gv_app, gv_site):
    menu = site_navigation_service.create_menu(gv_site.id, 'board', 'de')
    item = site_navigation_service.create_item(
        menu.id,
        NavItemTargetType.url,
        '/board/categories/laber',
        'Laber',
        'gv-forum-nav',
    ).unwrap()

    yield menu

    site_navigation_service.delete_item(item.id).unwrap()
    db.session.delete(db.session.get(DbNavMenu, menu.id))
    db.session.commit()


def test_empty_forum_has_no_recent_topics(empty, writer_client):
    html = _main(_get(writer_client, '/board/'))

    assert 'gv-forum-topics' not in html
    assert 'Noch gibt es keine Themen.' in html
    assert 'mark-all-topics' not in html
    assert html.count('class="gv-forum-row"') == 2
    assert html.count('Noch kein Beitrag') == 2
    assert 'Zweck teamsuche' in html


@pytest.mark.parametrize(
    ('slug', 'expected', 'absent'),
    [
        ('teamsuche', TEAM_TEXT, NEUTRAL_TEXT),
        ('orga', NEUTRAL_TEXT, TEAM_TEXT),
    ],
)
def test_empty_category_text(empty, writer_client, slug, expected, absent):
    html = _main(_get(writer_client, f'/board/categories/{slug}'))

    assert expected in html
    assert absent not in html
    assert 'mark-all-topics' not in html


def test_category_head_has_create_action(empty, writer_client):
    html = _main(_get(writer_client, '/board/categories/teamsuche'))

    head = _band_action(html)
    assert f'href="/board/categories/{empty.team.id}/create"' in head
    assert 'Neues Thema' in head
    assert 'href="/board/">' in html
    assert '<p class="gv-forum-purpose">Zweck teamsuche</p>' in html


def test_area_column_replaces_list_and_breadcrumb(
    full, board_menu, writer_client
):
    index = _main(_get(writer_client, '/board/'))
    area = _main(_get(writer_client, '/board/categories/laber'))

    assert 'class="gv-areas"' in index
    assert 'gv-forum-areas-title' not in index
    assert len(_rows(index)) == 1
    assert 'class="breadcrumbs"' not in area


def test_areas_stay_listed_without_menu(full, anonymous):
    html = _main(_get(anonymous, '/board/'))

    assert 'gv-forum-areas-title' in html
    assert 'href="/board/categories/laber"' in html


def test_new_topic_list_names_areas(empty, writer_client):
    html = _main(_get(writer_client, '/board/'))

    head = _band_action(html)
    assert 'id="gv-new-topic"' in head
    links = re.findall(r'<a href="([^"]+)">([^<]+?) <svg', head)
    assert links == [
        (f'/board/categories/{empty.team.id}/create', 'Teamsuche'),
        (f'/board/categories/{empty.other.id}/create', 'Orgateam'),
    ]


def test_new_topic_list_offers_login_to_guests(full, anonymous):
    head = _band_action(_main(_get(anonymous, '/board/')))

    assert 'id="gv-new-topic"' in head
    assert '/authentication/log_in' in head
    assert '/create' not in head


@pytest.mark.parametrize(
    'url', ['/board/', '/board/topics', '/board/categories/laber']
)
def test_no_new_topic_action_without_permission(full, reader, url):
    _, client = reader

    html = _main(_get(client, url))

    assert '/create' not in html
    assert 'gv-new-topic' not in html
    assert ('gv-btn is-disabled' in html) == ('categories' in url)


def test_all_topics_button_leads_to_area_list(full, writer_client):
    head = _band_action(_main(_get(writer_client, '/board/topics')))

    assert 'href="/board/#gv-new-topic"' in head
    assert 'Neues Thema' in head


@pytest.mark.parametrize(
    'url', ['/board/', '/board/topics', '/board/categories/laber']
)
def test_row_has_avatar_and_reply_count(full, anonymous, url):
    html = _main(_get(anonymous, url))

    row = next(row for row in _rows(html) if 'gv-forum-avatar' in row)
    assert re.search(
        r'<img class="gv-forum-avatar" src="[^"]+" width="44" height="44" '
        r'alt="">',
        row,
    )
    assert 'aria-label="1 Antwort"' in row
    assert 'GvForum&lt;b&gt;x' in row
    assert ('<b>Laber &lt;gv-c&gt;</b>' in row) == ('categories' not in url)


def test_recent_topics_link_to_all_topics(full, anonymous):
    html = _main(_get(anonymous, '/board/'))

    assert 'Aktuelle Themen' in html
    assert 'href="/board/topics">Alle Themen anzeigen' in html


def test_anonymous_sees_login_hint_not_action(full, anonymous):
    html = _main(_get(anonymous, '/board/categories/laber'))

    assert '/create' not in html
    assert 'is-disabled' not in html
    assert '/authentication/log_in' in html
    assert 'mark-all-topics' not in html
    assert 'Neue Beiträge' not in html


@pytest.mark.parametrize('url', ['/board/', '/board/categories/laber'])
def test_rows_are_single_links_and_escaped(full, anonymous, url):
    html = _main(_get(anonymous, url))

    rows = _rows(html)
    assert rows
    for row in rows:
        assert row.count('<a ') == 1
        assert '<button' not in row
    assert 'Thema &lt;gv-t&gt;' in html
    assert 'GvForum&lt;b&gt;x' in html
    assert '<gv-' not in html
    assert 'GvForum<b>' not in html


@pytest.mark.parametrize('url', ['/board/', '/board/categories/laber'])
def test_unread_state_has_text_and_offers_mark_read(full, reader, url):
    _, client = reader

    html = _main(_get(client, url))

    assert 'Neue Beiträge' in html
    assert 'data-action="mark-all-topics' in html


@pytest.fixture(scope='module')
def paged_board(gv_app, gv_site, brand, make_user):
    board = board_service.create_board(brand, BoardID('gv-forum-paged'))
    category = _category(board, 'seiten', 'Seiten')
    author = make_user()
    topics = [
        board_topic_command_service.create_topic(
            category.id, author, f'Thema {number}', 'Text'
        )[0]
        for number in (1, 2)
    ]
    return SimpleNamespace(board=board, category=category, topics=topics)


@pytest.fixture
def paged(gv_site, paged_board):
    site_setting_service.create_setting(
        gv_site.id, 'board_topics_per_page', '1'
    )
    for _ in _bind(gv_site, paged_board.board):
        yield paged_board
    site_setting_service.remove_setting(gv_site.id, 'board_topics_per_page')


@pytest.mark.parametrize('url', ['/board/topics', '/board/categories/seiten'])
def test_mark_read_is_offered_for_unread_topics_on_later_pages(
    paged, reader, anonymous, url
):
    _, client = reader
    newest = paged.topics[1]
    _get(client, f'/board/topics/{newest.id}')

    html = _main(_get(client, url))

    assert 'Thema 2' in html
    assert 'Neue Beiträge' not in html
    assert 'data-action="mark-all-topics' in html
    assert 'mark-all-topics' not in _main(_get(anonymous, url))


@pytest.mark.parametrize('url', ['/board/topics', '/board/categories/laber'])
def test_no_mark_read_on_a_single_read_page(full, reader, url):
    _, client = reader
    _get(client, f'/board/topics/{full.topic.id}')

    html = _main(_get(client, url))

    assert 'Thema &lt;gv-t&gt;' in html
    assert 'mark-all-topics' not in html


def test_filled_topic_keeps_moderation_and_reactions(full, writer_client):
    html = _main(_get(writer_client, f'/board/topics/{full.topic.id}'))

    assert f'/board/topics/{full.topic.id}/moderate' in html
    assert 'data-action="posting-react"' in html
    assert '/moderate" title="Diesen Beitrag moderieren"' in html
    assert '<strong>Text</strong>' in html
    assert 'class="gv-reply-label" for="body">Deine Antwort</label>' in html
    assert html.count('Deine Antwort') == 1
    assert 'class="button is-outlined cancel"' in html
    assert TITLE_HINT not in html
    assert 'gv-bbcode-hint' in html


def test_form_hints_and_cancel(full, writer_client):
    new = _main(
        _get(writer_client, f'/board/categories/{full.category.id}/create')
    )
    reply = _main(_get(writer_client, f'/board/topics/{full.topic.id}/create'))

    assert TITLE_HINT in new
    assert TITLE_HINT not in reply
    assert 'gv-reply-label' not in reply
    for html in (new, reply):
        assert '[b]fett[/b]' in html
        assert '>Abbrechen</a>' in html


def test_failed_topic_form_keeps_input(full, writer_client):
    response = writer_client.post(
        f'/board/categories/{full.category.id}/create',
        data={'title': '', 'body': 'Bleibt <stehen>'},
        headers={'Sec-Fetch-Site': 'same-origin'},
    )

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'Bleibt &lt;stehen&gt;' in html
    assert 'form-errors' in html


def test_topic_list_shows_rows_with_state_text(full, anonymous, reader):
    _, client = reader

    guest_html = _main(_get(anonymous, '/board/topics'))
    html = _main(_get(client, '/board/topics'))

    assert '<table' not in html
    assert 'class="gv-forum-row"' in html
    assert 'Thema &lt;gv-t&gt;' in html
    assert 'Laber &lt;gv-c&gt;' in html
    assert re.search(r'class="gv-forum-meta">GvForum&lt;b&gt;x · <b>', html)
    assert 'aria-label="1 Antwort"' in html
    assert 'Neue Beiträge' in html
    assert 'data-action="mark-all-topics-as-viewed"' in html
    assert 'mark-all-topics' not in guest_html
