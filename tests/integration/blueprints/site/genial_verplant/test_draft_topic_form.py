"""
tests.integration.blueprints.site.genial_verplant.test_draft_topic_form
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import re
from types import SimpleNamespace

import pytest

from byceps.services.board import (
    board_category_command_service,
    board_service,
)
from byceps.services.board.models import BoardID

from tests.helpers import log_in_user

from .conftest import update_site


def _main(response):
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    return html[html.index('<main') : html.index('</main>')]


@pytest.fixture(scope='module')
def area(gv_app, gv_site, brand):
    board = board_service.create_board(brand, BoardID('gv-topic-form'))
    category = board_category_command_service.create_category(
        board.id, 'turniere', 'Turniere <gv-a>', 'Spiel'
    )
    update_site(gv_site.id, board_id=board.id)
    yield SimpleNamespace(
        url=f'/board/categories/{category.id}/create',
        slug=category.slug,
    )
    update_site(gv_site.id, board_id=None)


@pytest.fixture(scope='module')
def writer_client(make_client, gv_app, make_admin):
    user = make_admin({'board_topic.create'}, screen_name='GvTopicFormWriter')
    log_in_user(user.id)
    client = make_client(gv_app, user_id=user.id)
    client.environ_base['HTTP_ACCEPT_LANGUAGE'] = 'de'
    return client


def test_area_is_named_and_changeable(area, writer_client):
    html = _main(writer_client.get(area.url))

    assert 'Bereich: <b>Turniere &lt;gv-a&gt;</b>' in html
    assert 'href="/board/#gv-new-topic">Bereich ändern</a>' in html
    assert f'href="/board/categories/{area.slug}">' in html
    assert 'Zur Themenliste' in html
    assert '<select' not in html
    assert 'class="breadcrumbs"' not in html


def test_error_keeps_input(area, writer_client):
    response = writer_client.post(
        area.url,
        data={'title': 'Bleibt "so"', 'body': ''},
        headers={'Sec-Fetch-Site': 'same-origin'},
    )

    html = _main(response)
    assert re.search(r'<input [^>]*value="Bleibt &#34;so&#34;"', html)
    assert 'form-control-block invalid' in html
    assert 'class="form-errors"' in html
    assert 'Bereich: <b>Turniere &lt;gv-a&gt;</b>' in html
