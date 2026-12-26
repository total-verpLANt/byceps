"""
tests.integration.services.lan_tournament.test_signup_switches_editor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The default-on sign-up and waitlist switches in the tournament editor.
"""

import base64
from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
import json
import re
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_config_document,
    tournament_draft_service,
    tournament_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.party.models import PartyID

from tests.helpers import log_in_user

from .edit_form_helpers import opened_fingerprint


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-signup-switches')

_SWITCHES = ('waitlist_enabled', 'waitlist_auto_promote')

_ALL_ON = dict.fromkeys(_SWITCHES, True)
_ALL_OFF = dict.fromkeys(_SWITCHES, False)


@dataclass(frozen=True)
class World:
    admin: object
    brand_id: str
    client: object


@pytest.fixture(scope='module')
def world(make_brand, make_party, make_admin, make_client, admin_app):
    brand = make_brand('signupswitchesbrand', 'Sign-up Switches Brand')
    make_party(brand, PARTY_ID, 'Sign-up Switches Party')

    admin = make_admin(
        {
            'admin.access',
            'lan_tournament.create',
            'lan_tournament.update',
            'lan_tournament.view',
        }
    )
    log_in_user(admin.id)

    return World(
        admin=admin,
        brand_id=brand.id,
        client=make_client(admin_app, user_id=admin.id),
    )


class _Inputs(HTMLParser):
    """Collect what a browser would post, and which boxes are disabled."""

    def __init__(self, html: str):
        super().__init__()
        self.values: dict[str, str] = {}
        self.disabled: set[str] = set()
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get('name')
        if tag != 'input' or not name:
            return
        if 'disabled' in attrs:
            self.disabled.add(name)
        if (
            attrs.get('type') in ('radio', 'checkbox')
            and 'checked' not in attrs
        ):
            return
        self.values[name] = attrs.get('value', '')


def _page(response) -> _Inputs:
    assert response.status_code == 200, response.status_code
    return _Inputs(response.get_data(as_text=True))


def _checked(page: _Inputs) -> dict[str, bool]:
    return {name: name in page.values for name in _SWITCHES}


def _switches(tournament) -> dict[str, bool]:
    return {name: getattr(tournament.details, name) for name in _SWITCHES}


def _create_url(suffix: str = '') -> str:
    return f'{BASE_URL}/for_party/{PARTY_ID}{suffix}'


def _data(contestant_type: str = 'TEAM', **extra) -> dict:
    limit = 'max_teams' if contestant_type == 'TEAM' else 'max_players'
    return {
        'submission_token': str(uuid4()),
        'category': 'MAIN',
        'name': f'Switches {uuid4().hex[:8]}',
        'contestant_type': contestant_type,
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'SINGLE_ELIMINATION',
        limit: '8',
        'has_details': 'y',
        **extra,
    }


def _create(world, data: dict):
    response = world.client.post(_create_url(), data=data)
    assert response.status_code == 302, response.get_data(as_text=True)
    return tournament_service.find_tournament_by_creation_token(
        UUID(data['submission_token'])
    )


def _stored(tournament_id):
    db.session.expire_all()
    return tournament_service.get_tournament(tournament_id)


def _edit_page(world, tournament) -> _Inputs:
    url = f'{BASE_URL}/tournaments/{tournament.id}/update'
    return _page(world.client.get(url))


def _post_update(world, tournament, data: dict):
    response = world.client.post(
        f'{BASE_URL}/tournaments/{tournament.id}',
        data={
            'image_id': '',
            **data,
            'settings_fingerprint': opened_fingerprint(tournament.id),
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)


def _update_data(tournament, **extra) -> dict:
    data = _data(tournament.contestant_type.name, **extra)
    del data['submission_token']
    return data | {'name': tournament.name}


def _lock(tournament) -> None:
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status='ONGOING')
    )
    db.session.commit()


def test_off_is_stored_and_shown(world):
    tournament = _create(world, _data(has_signup_switches='y'))

    assert _switches(tournament) == _ALL_OFF
    page = _edit_page(world, tournament)
    assert page.values['has_signup_switches'] == 'y'
    assert _checked(page) == _ALL_OFF
    copy = world.client.get(
        _create_url('/create'), query_string={'copy_from': tournament.id}
    )
    assert _checked(_page(copy)) == _ALL_OFF

    on = dict.fromkeys(_SWITCHES, 'y')
    _post_update(
        world,
        tournament,
        _update_data(tournament, has_signup_switches='y', **on),
    )
    assert _switches(_stored(tournament.id)) == _ALL_ON
    assert _checked(_edit_page(world, tournament)) == _ALL_ON

    _post_update(
        world,
        tournament,
        _update_data(tournament, has_signup_switches='y'),
    )
    assert _switches(_stored(tournament.id)) == _ALL_OFF

    solo = _create(world, _data('SOLO', has_signup_switches='y'))
    assert _switches(solo) == _ALL_OFF


def test_post_without_marker_keeps_defaults(world):
    blank = _page(world.client.get(_create_url('/create')))
    assert _checked(blank) == _ALL_ON

    assert _switches(_create(world, _data())) == _ALL_ON

    off = _create(world, _data(has_signup_switches='y'))
    _post_update(world, off, _update_data(off, match_minutes='30'))

    stored = _stored(off.id)
    assert stored.details.match_minutes == 30
    assert _switches(stored) == _ALL_OFF


def test_old_draft_and_template_stay_on(world):
    old = _data()
    del old['submission_token']

    def open_draft(values: dict):
        draft = tournament_draft_service.save_draft(
            PARTY_ID,
            world.admin.id,
            tournament_draft_service.TournamentDraftKind.TOURNAMENT,
            values['name'],
            values,
            3,
            None,
        ).unwrap()
        url = _create_url('/create')
        return _page(world.client.get(url, query_string={'draft': draft.id}))

    assert _checked(open_draft(old)) == _ALL_ON

    template = tournament_template_service.create_template(
        world.brand_id, old['name'], old, None, world.admin.id
    ).unwrap()
    opened = world.client.get(
        _create_url('/create'), query_string={'template': template.id}
    )
    assert _checked(_page(opened)) == _ALL_ON

    # A draft of the new editor keeps what was switched off ...
    new = old | {'has_signup_switches': 'y'}
    assert _checked(open_draft(new)) == _ALL_OFF


def test_locked_edit_keeps_stored_values(world):
    off = _create(world, _data(has_signup_switches='y'))
    _lock(off)

    page = _edit_page(world, off)
    assert _checked(page) == _ALL_OFF
    # A disabled box would read as "off" for a switch that is on.
    assert not page.disabled & {'has_signup_switches', *_SWITCHES}

    locked_post = {'has_details': 'y', 'match_minutes': '40'}
    _post_update(world, off, locked_post | {'has_signup_switches': 'y'})
    assert _switches(_stored(off.id)) == _ALL_OFF
    _post_update(world, off, locked_post)
    assert _switches(_stored(off.id)) == _ALL_OFF

    on = _create(world, _data())
    _lock(on)
    _post_update(world, on, locked_post)

    stored = _stored(on.id)
    assert stored.details.match_minutes == 40
    assert _switches(stored) == _ALL_ON


@pytest.mark.parametrize('value', [True, False])
def test_retired_individual_signup_key_is_ignored(world, value):
    def silent(response) -> _Inputs:
        page = _page(response)
        html = response.get_data(as_text=True)
        assert 'individual_signup' not in html
        assert 'Einzelanmeldung' not in html
        assert 'individual sign-up' not in html.lower()
        return page

    def stored_keys(tournament_id) -> set[str]:
        db.session.expire_all()
        return set(db.session.get(DbTournament, tournament_id).details or {})

    # A browser that still has the old page posts the field.
    post = {'has_signup_switches': 'y', 'individual_signup': 'y'}
    tournament = _create(world, _data(**post))
    assert 'individual_signup' not in stored_keys(tournament.id)

    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(details={'individual_signup': value, 'team_search': True})
    )
    db.session.commit()
    assert _stored(tournament.id).details.team_search

    edit_url = f'{BASE_URL}/tournaments/{tournament.id}/update'
    silent(world.client.get(edit_url))
    silent(
        world.client.get(
            _create_url('/create'), query_string={'copy_from': tournament.id}
        )
    )
    _post_update(world, tournament, _update_data(tournament, **post))
    assert 'individual_signup' not in stored_keys(tournament.id)

    values = _data(individual_signup='y' if value else '')
    del values['submission_token']
    draft = tournament_draft_service.save_draft(
        PARTY_ID,
        world.admin.id,
        tournament_draft_service.TournamentDraftKind.TOURNAMENT,
        values['name'],
        values,
        3,
        None,
    ).unwrap()
    template = tournament_template_service.create_template(
        world.brand_id, values['name'], values, None, world.admin.id
    ).unwrap()
    for query in ({'draft': draft.id}, {'template': template.id}):
        url = _create_url('/create')
        silent(world.client.get(url, query_string=query))


def test_import_without_keys_stays_on(world):
    def document(**details) -> bytes:
        return json.dumps(
            {
                'format': tournament_config_document.FORMAT,
                'version': tournament_config_document.VERSION,
                'tournament': {
                    'name': f'Imported {uuid4().hex[:8]}',
                    'category': 'MAIN',
                    'contestant_type': 'TEAM',
                    'game_format': 'ONE_V_ONE',
                    'elimination_mode': 'SINGLE_ELIMINATION',
                    'max_teams': 8,
                    **details,
                },
            }
        ).encode()

    def post(raw: bytes, **data):
        return world.client.post(
            _create_url('/import'),
            data=data,
            content_type='multipart/form-data',
        )

    def preview_rows(raw: bytes) -> list[str]:
        response = post(
            raw, action='check', config_file=(BytesIO(raw), 'config.json')
        )
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        cells = re.findall(r'<d[td]>\s*(.*?)\s*</d[td]>', html, re.DOTALL)
        assert cells
        return cells

    def commit(raw: bytes):
        token = str(uuid4())
        response = post(
            raw,
            action='import',
            config_document=base64.b64encode(raw).decode('ascii'),
            submission_token=token,
        )
        assert response.status_code == 302, response.get_data(as_text=True)
        return tournament_service.find_tournament_by_creation_token(UUID(token))

    labels = {
        'waitlist_enabled': ('Enable waitlist', 'Warteliste aktivieren'),
        'waitlist_auto_promote': (
            'Move up automatically',
            'Automatisch nachrücken',
        ),
    }

    def listed(cells: list[str]) -> set[str]:
        return {
            name for name, texts in labels.items() if set(texts) & set(cells)
        }

    without = document()
    assert listed(preview_rows(without)) == set()
    assert _switches(commit(without)) == _ALL_ON

    off = document(details=_ALL_OFF)
    cells = preview_rows(off)
    assert listed(cells) == set(_SWITCHES)
    for texts in labels.values():
        label = next(t for t in texts if t in cells)
        assert cells[cells.index(label) + 1] in ('No', 'Nein')
    assert _switches(commit(off)) == _ALL_OFF
