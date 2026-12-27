"""
tests.unit.services.lan_tournament.test_disqualification_surfaces
"""

from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import pytest

from byceps.services.lan_tournament import (
    lan_tournament_view_helpers as helpers,
)

from .test_qualification_seeding_tasks import (
    _ROOT,
    _state,
    _tournament,
    strings,  # noqa: F401
)


USER_ID = '0190c2a0-7b1e-7a3c-8d2f-4e5a6b7c8d01'
_TEMPLATES = _ROOT / 'byceps/services/lan_tournament/blueprints'


@pytest.mark.parametrize(
    ('event_type', 'label'),
    [
        ('participant-disqualified', 'Disqualified'),
        ('disqualification-lifted', 'Disqualification lifted'),
    ],
)
@pytest.mark.parametrize(
    ('data', 'who'),
    [
        ({'user_id': USER_ID}, 'Kaffeesatz'),
        ({'user_id': USER_ID, 'team_name': 'Zulu'}, 'Kaffeesatz'),
        ({'user_ids': [USER_ID], 'team_name': 'Zulu'}, 'Zulu'),
    ],
)
def test_disqualification_rows_are_listed_and_name_who(
    app, event_type, label, data, who
):
    entry = SimpleNamespace(
        event_type=event_type,
        data=data,
        occurred_at=helpers.datetime.now(helpers.UTC),
        initiator_id=None,
    )
    user_id = helpers._audit_user_id({'user_id': USER_ID})
    users = {user_id: SimpleNamespace(screen_name='Kaffeesatz')}

    with app.app_context(), app.test_request_context('/'):
        (row,) = helpers.seeding_audit_rows([entry], users)

    assert helpers.is_seeding_audit_entry(entry)
    assert (row['label'], row['details']) == (label, who)
    assert helpers._disqualification_user_ids([entry]) == (
        set() if 'user_ids' in data else {user_id}
    )


def test_waiting_reason_is_dispute_while_a_group_result_is_disputed():
    state = _state(ready=False)
    held = helpers.replace(state, dispute_hold=True)

    assert helpers.playoff_waiting_reason(held, _tournament()) == 'dispute'


@pytest.mark.parametrize(
    ('folder', 'template', 'macro', 'text'),
    [
        (
            'site',
            'site/lan_tournament/_standings.html',
            'render_playoffs_waiting',
            'A group result is still being checked.',
        ),
        (
            'admin',
            'admin/lan_tournament/_phase_sections.html',
            'render_phase_waiting',
            'A disputed group result must be decided before the release.',
        ),
    ],
)
def test_waiting_macros_name_the_dispute(folder, template, macro, text):
    env = Environment(
        loader=FileSystemLoader(_TEMPLATES / folder / 'templates'),
        autoescape=True,
        undefined=StrictUndefined,
    )
    env.globals['_'] = lambda message: message
    env.filters['dateformat'] = str

    module = env.get_template(template).module
    html = str(getattr(module, macro)('dispute'))

    assert text in html
    assert 'The qualifiers are set' not in html
    if folder == 'site':
        assert 'Playoffs: a result is under review' in html
