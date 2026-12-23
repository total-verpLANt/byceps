"""
tests.integration.blueprints.site.genial_verplant.test_draft_topic
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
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
from byceps.services.orga_team import orga_team_service
from byceps.services.site import site_setting_service
from byceps.services.ticketing import (
    ticket_creation_service,
    ticket_revocation_service,
)
from byceps.services.user import user_command_service
from byceps.services.user_badge import (
    user_badge_awarding_service,
    user_badge_service,
)

from tests.helpers import log_in_user

from .conftest import update_site


def _get(client, url):
    response = client.get(url)
    assert response.status_code == 200, url
    html = response.get_data(as_text=True)
    return html[html.index('<main') : html.index('</main>')]


def _post(html, posting):
    start = html.index(f'id="posting-{posting.id}"')
    return html[start : html.index('</article>', start)]


def _reply(topic, author, body):
    return board_posting_command_service.create_posting(topic.id, author, body)[
        0
    ]


@pytest.fixture(scope='module')
def topic_board(
    gv_app,
    gv_site,
    gv_party,
    brand,
    make_user,
    make_admin,
    make_ticket_category,
):
    board = board_service.create_board(brand, BoardID('gv-topic-board'))
    category = board_category_command_service.create_category(
        board.id, 'gv-topic', 'Turniere <gv-c>', 'Zweck'
    )

    starter = make_user('GvTopicStarter<b>')
    badged = make_user('GvTopicBadged')
    plain = make_user('GvTopicPlain')
    gone = make_user('GvTopicGone')
    moderator = make_admin(
        {
            'board.hide',
            'board.view_hidden',
            'board_posting.create',
            'board_topic.lock',
        },
        screen_name='GvTopicMod',
    )
    log_in_user(moderator.id)

    team = orga_team_service.create_team(gv_party.id, 'GvTopicOrgas')
    membership = orga_team_service.create_membership(team.id, starter.id, None)
    ticket_category = make_ticket_category(gv_party.id, 'GvTopic')
    ticket = ticket_creation_service.create_ticket(
        ticket_category, starter, user=starter
    )

    for user, count in [(starter, 2), (badged, 5), (gone, 1)]:
        for number in range(count):
            badge = user_badge_service.create_badge(
                f'gv-topic-{user.screen_name[:9]}-{number}-{user.id}',
                f'Abzeichen {number} {user.id}',
                'gv-topic.svg',
                brand_id=brand.id,
                featured=True,
            )
            user_badge_awarding_service.award_badge_to_user(badge, user)

    topic, _ = board_topic_command_service.create_topic(
        category.id, starter, 'Thema <gv-t>', '[b]Start[/b]'
    )
    badged_posting = _reply(topic, badged, 'Zwei')
    plain_posting = _reply(topic, plain, 'Drei')
    gone_posting = _reply(topic, gone, 'Vier')
    user_command_service.delete_account(gone, moderator, 'Test')

    locked, _ = board_topic_command_service.create_topic(
        category.id, plain, 'Zu', 'Text'
    )
    board_topic_command_service.lock_topic(locked.id, moderator)

    yield SimpleNamespace(
        board=board,
        category=category,
        topic=topic,
        locked=locked,
        starter=starter,
        badged=badged,
        gone=gone,
        moderator=moderator,
        badged_posting=badged_posting,
        plain_posting=plain_posting,
        gone_posting=gone_posting,
    )

    ticket_revocation_service.revoke_ticket(ticket.id, moderator)
    orga_team_service.delete_membership(membership.id)
    orga_team_service.delete_team(team.id)


@pytest.fixture
def topic(gv_site, topic_board):
    update_site(gv_site.id, board_id=topic_board.board.id)
    yield topic_board
    update_site(gv_site.id, board_id=None)


@pytest.fixture
def paged(gv_site, topic):
    site_setting_service.create_setting(
        gv_site.id, 'board_postings_per_page', '2'
    )
    yield topic
    site_setting_service.remove_setting(gv_site.id, 'board_postings_per_page')


@pytest.fixture
def mod_client(make_client, gv_app, topic_board):
    client = make_client(gv_app, user_id=topic_board.moderator.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


def test_numbers_continue_on_page_two(paged, anonymous):
    url = f'/board/topics/{paged.topic.id}'

    first = _get(anonymous, url + '/pages/1')
    second = _get(anonymous, url + '/pages/2')

    def numbers(html):
        return re.findall(r'gv-post-number">(#\d+)<', html)

    assert numbers(first) == ['#1', '#2']
    assert numbers(second) == ['#3', '#4']
    assert f'id="posting-{paged.plain_posting.id}"' in second
    assert f'/board/postings/{paged.plain_posting.id}' in second


def test_marks_and_badges(topic, anonymous, reader):
    html = _get(anonymous, f'/board/topics/{topic.topic.id}')

    initial = html[html.index('<article') : html.index('</article>')]
    assert 'gv-mark--orga' in initial
    assert 'Ticket #37' in initial
    assert 'Themenstarter' in initial
    assert initial.count('class="user-badge size-24"') == 2
    assert 'gv-post-more' not in initial
    assert f'/users/{topic.starter.id}' in initial
    assert 'class="avatar size-96"' in initial
    assert 'GvTopicStarter&lt;b&gt;' in initial
    assert 'GvTopicStarter<b>' not in html

    plain = _post(html, topic.plain_posting)
    assert 'gv-post-marks' not in plain
    assert 'Themenstarter' not in plain

    _, client = reader
    assert 'board-index-tag-new' in _post(
        _get(client, f'/board/topics/{topic.topic.id}/pages/1'),
        topic.plain_posting,
    )


def test_more_than_three_badges(topic, anonymous):
    post = _post(
        _get(anonymous, f'/board/topics/{topic.topic.id}'),
        topic.badged_posting,
    )

    assert post.count('class="user-badge size-24"') == 3
    assert re.search(
        rf'<a class="gv-post-more" href="/users/{topic.badged.id}"[^>]*>\+2</a>',
        post,
    )


def test_deleted_author_has_no_profile_link(topic, anonymous):
    post = _post(
        _get(anonymous, f'/board/topics/{topic.topic.id}'),
        topic.gone_posting,
    )

    assert 'gelöscht' in post
    assert f'/users/{topic.gone.id}' not in post
    assert 'GvTopicGone' not in post


def test_reply_states(paged, anonymous, mod_client, reader):
    url = f'/board/topics/{paged.topic.id}'
    locked_url = f'/board/topics/{paged.locked.id}'

    guest = _get(anonymous, url + '/pages/2')
    assert 'id="gv-reply"' in guest
    assert '/authentication/log_in' in guest
    assert 'href="#gv-reply"' not in guest
    assert '<textarea' not in guest

    locked = _get(mod_client, locked_url + '/pages/1')
    assert 'is-disabled' in locked
    assert 'href="#gv-reply"' not in locked
    assert '<textarea' not in locked
    assert 'Dieses Thema ist <strong>geschlossen</strong>' in locked

    middle = _get(mod_client, url + '/pages/1')
    assert 'href="#gv-reply"' in middle
    assert f'href="/board/topics/{paged.topic.id}/create"' in middle
    assert '<textarea' not in middle

    last = _get(mod_client, url + '/pages/2')
    assert 'href="#gv-reply"' in last
    assert 'collapsible collapsed' in last
    assert 'class="button is-outlined cancel"' in last
    assert 'Schreib eine Antwort' in last


def test_moderation_and_reactions_stay(topic, mod_client):
    board_posting_command_service.update_posting(
        topic.plain_posting.id, topic.moderator, 'Drei, geändert'
    )
    board_posting_command_service.hide_posting(
        topic.badged_posting.id, topic.moderator
    )

    html = _get(mod_client, f'/board/topics/{topic.topic.id}/pages/1')

    assert f'/board/topics/{topic.topic.id}/moderate' in html
    hidden = _post(html, topic.badged_posting)
    assert 'user-comment-hidden' in hidden
    assert f'gv-post dimmed" id="posting-{topic.badged_posting.id}"' in html
    plain = _post(html, topic.plain_posting)
    assert f'/board/postings/{topic.plain_posting.id}/moderate' in plain
    assert f'quote={topic.plain_posting.id}' in plain
    assert 'data-action="posting-react"' in plain
    assert 'mal bearbeitet' in plain
    assert 'gv-post-edit' in plain

    board_posting_command_service.unhide_posting(
        topic.badged_posting.id, topic.moderator
    )
