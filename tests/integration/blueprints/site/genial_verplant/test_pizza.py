"""
tests.integration.blueprints.site.genial_verplant.test_pizza
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import pytest

from byceps.services.pizza_delivery import pizza_delivery_service


BEAMERSHOW_RULE = '/pizza/beamershow'

# Entry numbers are stored upper-cased.
CALLED = '<B>&1'
WAITING = '<B>&2'
CALLED_ESCAPED = '&lt;B&gt;&amp;1'
WAITING_ESCAPED = '&lt;B&gt;&amp;2'


@pytest.fixture
def entries(gv_app, gv_party, reader):
    user, _ = reader
    created = [
        pizza_delivery_service.create_entry(
            gv_party.id, number, user_id, user.id
        ).unwrap()
        for number, user_id in [
            (CALLED, user.id),
            (WAITING, user.id),
            ('GV-77', None),
        ]
    ]
    for entry in (created[0], created[2]):
        pizza_delivery_service.deliver_entry(entry.id).unwrap()
    yield
    for entry in created:
        pizza_delivery_service.delete_entry(entry.id).unwrap()


@pytest.mark.parametrize(
    ('who', 'url', 'shown'),
    # fmt: off
    [
        ('anonymous', '/pizza/', [CALLED_ESCAPED, 'GV-77']),
        ('reader', '/pizza/', [CALLED_ESCAPED, WAITING_ESCAPED, 'GV-77']),
        ('reader', '/pizza/my-status', [CALLED_ESCAPED, WAITING_ESCAPED]),
        ('anonymous', BEAMERSHOW_RULE, [CALLED_ESCAPED, 'GV-77']),
    ],
    # fmt: on
    ids=['board', 'board-own-numbers', 'my-status', 'beamershow'],
)
def test_pizza_page_escapes_numbers(
    anonymous, reader, entries, who, url, shown
):
    client = anonymous if who == 'anonymous' else reader[1]

    response = client.get(url)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    for number in shown:
        assert number in html
    assert '<B>&' not in html
    assert ('class="gv-pz-beamer"' in html) == (url == BEAMERSHOW_RULE)


def test_board_refresh_is_scripted_and_can_be_paused(anonymous):
    running = anonymous.get('/pizza/').get_data(as_text=True)
    paused = anonymous.get('/pizza/?refresh=0').get_data(as_text=True)

    meta = '<meta http-equiv="refresh" content="30">'
    assert f'<noscript>{meta}</noscript>' in running
    assert running.count('http-equiv="refresh"') == 1
    assert 'behavior/gv-pizza.js' in running
    assert 'http-equiv="refresh"' not in paused
    assert 'behavior/gv-pizza.js' not in paused
