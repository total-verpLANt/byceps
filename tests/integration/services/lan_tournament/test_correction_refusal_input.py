"""
tests.integration.services.lan_tournament.test_correction_refusal_input
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A refused result correction shows the page again with what was entered,
for the admin and the site orga. The orga's status flash is translated.
"""

# ruff: noqa: F811
import re
from unittest.mock import patch

import pytest

from byceps.services.lan_tournament import (
    tournament_coin_service,
    tournament_match_service,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.result import Err

from tests.integration.services.lan_tournament.test_dispute_routes import (  # noqa: F401
    _clean_session,
    admin,
    browse,
    created,
    make_tournament,
    orga,
    users,
)
from tests.integration.services.lan_tournament.test_start_check_routes import (  # noqa: F401
    _bind_site,
    german,
    german_translations,
)


PARTY_ID = PartyID('lan-party-correction-input')
SITE_ID = SiteID('correctioninput-generic')
SERVER_NAME = 'correctioninput.acmecon.test'

SURFACES = ['admin', 'generic']
REASON = 'Falsch <eingetragen>'
ESCAPED_REASON = 'Falsch &lt;eingetragen&gt;'
ADMIN_VIEWS = 'byceps.services.lan_tournament.blueprints.admin.views'


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('correctioninputbrand', 'Correction Input Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, 'LAN Party Correction Input')


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    binding = _bind_site(SITE_ID, SERVER_NAME, party)
    site = next(binding)

    yield {
        'generic': (
            make_site_app(site.server_name, SITE_ID),
            f'http://{site.server_name}',
        )
    }

    next(binding, None)


@pytest.fixture
def make(make_tournament):
    def _make(**kwargs):
        return make_tournament(party_id=PARTY_ID, **kwargs)

    return _make


def _correct(browser, match_id, data):
    prefix = '' if browser.surface == 'admin' else '/orga'
    return browser.post(f'{prefix}/matches/{match_id}/correct_result', data)


def _form(html, match_id):
    (body,) = re.findall(
        rf'<form[^>]*action=[\'"][^\'"]*/{match_id}/correct_result[^\'"]*[\'"]'
        r'[^>]*>(.*?)</form>',
        html,
        re.S,
    )
    return body


def _value(body, name):
    (value,) = re.findall(
        rf'name=[\'"]{name}[\'"][^>]*?\bvalue=[\'"]([^\'"]*)[\'"]', body
    )
    return value


def _textarea(body, name):
    (value,) = re.findall(
        rf'<textarea[^>]*name=[\'"]{name}[\'"][^>]*>(.*?)</textarea>',
        body,
        re.S,
    )
    return value


def _ack_ticked(body):
    (tag,) = re.findall(r'<input[^>]*name=[\'"]ack_critical[\'"][^>]*>', body)
    return re.search(r'\bchecked\b', tag) is not None


def _scores(setup, match_id, scores):
    return {
        f'corrected_score_{side}': score
        for side, score in zip(setup.sides(match_id), scores, strict=True)
    }


def _assert_kept(response, browser, setup, match_id, data):
    assert response.status_code == 200
    assert browser.flashes and browser.flashes[0][0] != 'success'
    with browser.client.session_transaction() as session:
        assert 'eingetragen' not in str(dict(session))
    body = _form(response.get_data(as_text=True), match_id)
    for name, value in data.items():
        if name.startswith('corrected_score_'):
            assert _value(body, name) == value
    assert _textarea(body, 'reason') in (ESCAPED_REASON, data['reason'])
    return body


@pytest.mark.parametrize('surface', SURFACES)
@pytest.mark.parametrize(
    'scores, reason',
    [
        # fmt: off
        (('7', ''), REASON),  # one score missing
        (('7', '2'), ''),  # invalid form
        (('3', '1'), REASON),  # refused by the service
        (('', ''), ''),  # cleared scores stay cleared
        # fmt: on
    ],
)
def test_refused_correction_keeps_the_input(
    make, browse, admin, orga, surface, scores, reason
):
    setup = make()
    match_id = setup.semis[0].id
    setup.play(match_id)
    data = {'reason': reason, **_scores(setup, match_id, scores)}
    before = setup.scores(match_id)

    with browse(surface, admin if surface == 'admin' else orga) as browser:
        response = _correct(browser, match_id, data)
        _assert_kept(response, browser, setup, match_id, data)
        later = _form(browser.page(match_id), match_id)

    assert setup.scores(match_id) == before
    assert _textarea(later, 'reason') == ''


@pytest.mark.parametrize('surface', SURFACES)
def test_successful_correction_still_redirects(
    make, browse, admin, orga, surface
):
    setup = make()
    match_id = setup.semis[0].id
    setup.play(match_id)
    data = {'reason': REASON, **_scores(setup, match_id, ('1', '3'))}

    with browse(surface, admin if surface == 'admin' else orga) as browser:
        response = _correct(browser, match_id, data)

    assert response.status_code == 302


@pytest.mark.parametrize('surface', SURFACES)
def test_acknowledgement_is_kept_only_for_the_same_matches(
    make, browse, admin, orga, surface
):
    setup = make(players=8)
    quarters = setup.semis
    for match in quarters:
        setup.play(match.id)
    match_id = quarters[0].id
    next_id = setup.match(match_id).next_match_id
    setup.play(next_id)
    scores = _scores(setup, match_id, ('1', '3'))

    with browse(surface, admin if surface == 'admin' else orga) as browser:
        shown = _form(browser.page(match_id), match_id)
        ids = _value(shown, 'ack_match_ids')
        assert ids

        data = {
            'reason': '',
            'ack_critical': 'y',
            'ack_match_ids': ids,
            **scores,
        }
        same = _assert_kept(
            _correct(browser, match_id, data), browser, setup, match_id, data
        )
        assert _ack_ticked(same)

        data |= {'reason': REASON, 'ack_match_ids': ''}
        changed = _assert_kept(
            _correct(browser, match_id, data), browser, setup, match_id, data
        )
        assert not _ack_ticked(changed)
        assert _value(changed, 'ack_match_ids') == ids


def test_refused_overbooking_keeps_the_coin_fields(make, browse, admin):
    setup = make()
    match_id = setup.semis[0].id
    setup.play(match_id)
    data = {
        'reason': REASON,
        'ack_coin_overbook': 'y',
        'coin_overbook_reason': 'Sonderfall',
        **_scores(setup, match_id, ('1', '3')),
    }
    refusal = Err(tournament_coin_service.COIN_REASON_REQUIRED_ERROR)

    with (
        patch.object(tournament_coin_service, 'is_enabled', return_value=True),
        patch(f'{ADMIN_VIEWS}._may_bind_coins', return_value=True),
        patch.object(
            tournament_match_service,
            'correct_match_result',
            return_value=refusal,
        ),
        browse('admin', admin) as browser,
    ):
        response = _correct(browser, match_id, data)

    body = _assert_kept(response, browser, setup, match_id, data)
    assert re.search(r'name="ack_coin_overbook" value="y"[^>]*checked', body)
    assert _textarea(body, 'coin_overbook_reason') == 'Sonderfall'


def test_orga_status_flash_uses_the_translated_label(make, browse, orga):
    setup = make()

    with browse('generic', orga) as browser:
        browser.post(f'/orga/tournaments/{setup.id}/pause')
        paused = browser.flashes
        browser.post(f'/orga/tournaments/{setup.id}/resume')
        resumed = browser.flashes

    assert 'Pausiert' in paused[0][1], paused
    assert 'Laufend' in resumed[0][1], resumed
