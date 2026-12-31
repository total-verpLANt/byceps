"""
tests.integration.services.announcement.test_template_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

import pytest

from byceps.services.announcement import (
    announcement_domain_service as rules,
    announcement_template_service as service,
)
from byceps.services.announcement.models import Accent, DisplayMode
from byceps.services.orga_team import orga_team_service
from byceps.util.uuid import generate_uuid7

from tests.helpers import generate_token


BUILTIN_TITLES = [
    'Bitte umparken',
    'Turnierstart',
    'Fundsache',
    'Essensausgabe',
]


@pytest.fixture
def make_orga_party(make_brand, make_party, make_user):
    def _wrapper():
        party = make_party(make_brand())
        orga = make_user()
        team = orga_team_service.create_team(party.id, generate_token())
        orga_team_service.create_membership(team.id, orga.id, None)
        return party, orga

    return _wrapper


def _fields(**overrides):
    return {
        'title': 'Turnierstart',
        'highlight': '',
        'body': 'Bitte jetzt einchecken.',
        'accent': Accent.green,
        'display_mode': DisplayMode.rotation,
        'minutes': 20,
        'sensitive': False,
    } | overrides


def _titles(party_id):
    return [t.title for t in service.get_templates(party_id)]


def test_builtin_templates_are_listed(make_orga_party):
    party, _ = make_orga_party()

    templates = service.get_templates(party.id)

    assert [t.title for t in templates] == BUILTIN_TITLES
    assert all(t.id is None and t.builtin_key for t in templates)
    car = templates[0]
    assert car.accent == Accent.orange
    assert car.display_mode == DisplayMode.fullscreen
    assert (car.minutes, car.sensitive, car.highlight) == (15, True, '')


def test_edited_builtin_replaces_it(make_orga_party):
    party, orga = make_orga_party()
    other_party, _ = make_orga_party()
    key = service.get_templates(party.id)[1].builtin_key

    first = service.save_template(
        party.id, builtin_key=key, initiator_id=orga.id, **_fields(title='A')
    ).unwrap()
    second = service.save_template(
        party.id, builtin_key=key, initiator_id=orga.id, **_fields(title='B')
    ).unwrap()

    assert first.id == second.id
    assert service.get_templates(party.id)[1] == second
    assert _titles(party.id) == [
        'Bitte umparken',
        'B',
        'Fundsache',
        'Essensausgabe',
    ]
    assert _titles(other_party.id) == BUILTIN_TITLES


def test_deleted_builtin_is_hidden_until_saved_again(make_orga_party):
    party, orga = make_orga_party()
    key = service.get_templates(party.id)[0].builtin_key

    for _ in range(2):
        assert service.delete_template(
            party.id, builtin_key=key, initiator_id=orga.id
        ).is_ok()

    assert _titles(party.id) == BUILTIN_TITLES[1:]

    service.save_template(
        party.id, builtin_key=key, initiator_id=orga.id, **_fields(title='C')
    ).unwrap()

    assert _titles(party.id) == ['C', *BUILTIN_TITLES[1:]]


def test_own_template_is_added_changed_and_deleted(make_orga_party):
    party, orga = make_orga_party()

    own = service.save_template(
        party.id, initiator_id=orga.id, **_fields(title=' Eigene ')
    ).unwrap()
    assert own.builtin_key is None
    assert _titles(party.id) == [*BUILTIN_TITLES, 'Eigene']

    service.save_template(
        party.id,
        template_id=own.id,
        initiator_id=orga.id,
        **_fields(title='Neu'),
    ).unwrap()
    assert _titles(party.id) == [*BUILTIN_TITLES, 'Neu']

    assert service.delete_template(
        party.id, template_id=own.id, initiator_id=orga.id
    ).is_ok()
    assert _titles(party.id) == BUILTIN_TITLES


def test_template_of_another_party_is_unknown(make_orga_party):
    party, orga = make_orga_party()
    other_party, other_orga = make_orga_party()
    own = service.save_template(
        party.id, initiator_id=orga.id, **_fields(title='Eigene')
    ).unwrap()

    refused = [
        service.save_template(
            other_party.id,
            template_id=own.id,
            initiator_id=other_orga.id,
            **_fields(),
        ),
        service.delete_template(
            other_party.id, template_id=own.id, initiator_id=other_orga.id
        ),
        service.delete_template(
            party.id, template_id=generate_uuid7(), initiator_id=orga.id
        ),
        service.save_template(
            party.id, builtin_key='nope', initiator_id=orga.id, **_fields()
        ),
        service.delete_template(party.id, initiator_id=orga.id),
    ]

    assert [r.unwrap_err() for r in refused] == (
        [service.UNKNOWN_TEMPLATE_ERROR] * 5
    )
    assert _titles(party.id) == [*BUILTIN_TITLES, 'Eigene']


# fmt: off
@pytest.mark.parametrize(
    ('overrides', 'error'),
    [
        ({'title': '  '},          service.TITLE_LENGTH_ERROR),
        ({'title': 'x' * 33},      service.TITLE_LENGTH_ERROR),
        ({'highlight': 'x' * 33},  service.HIGHLIGHT_LENGTH_ERROR),
        ({'body': 'x' * 126},      service.BODY_LENGTH_ERROR),
        ({'title': 'a\x00'},      rules.FORBIDDEN_CHARACTER_ERROR),
        ({'minutes': 0},           service.MINUTES_ERROR),
        ({'minutes': 721},         service.MINUTES_ERROR),
    ],
)
# fmt: on
def test_values_out_of_limits_are_refused(make_orga_party, overrides, error):
    party, orga = make_orga_party()

    result = service.save_template(
        party.id, initiator_id=orga.id, **_fields(**overrides)
    )

    assert result.unwrap_err() == error
    assert _titles(party.id) == BUILTIN_TITLES
