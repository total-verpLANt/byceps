"""
tests.integration.blueprints.site.genial_verplant.test_forum
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from types import SimpleNamespace

import pytest

from byceps.services.board import (
    board_category_command_service,
    board_posting_command_service,
    board_service,
    board_topic_command_service,
)
from byceps.services.board.models import BoardID
from byceps.services.site import site_setting_service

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


def test_empty_forum_has_no_recent_topics(empty, writer_client):
    html = _main(_get(writer_client, '/board/'))

    assert 'Zuletzt aktive Themen' not in html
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

    head = html[html.index('gv-forum-head') : html.index('main-body-box')]
    assert f'/board/categories/{empty.team.id}/create' in head
    assert 'Thema erstellen' in head
    assert 'href="/board/"' in head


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

    rows = re.findall(r'<a class="gv-forum-row".*?</a>', html, re.DOTALL)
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
    assert 'begonnen von GvForum&lt;b&gt;x' in html
    assert 'Antworten: 1' in html
    assert 'Neue Beiträge' in html
    assert 'data-action="mark-all-topics-as-viewed"' in html
    assert 'mark-all-topics' not in guest_html
