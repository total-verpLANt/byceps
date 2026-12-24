"""
tests.integration.services.lan_tournament.test_editor_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The tournament editor's routes through a real admin app.
"""

from dataclasses import dataclass
from datetime import datetime, UTC
from html.parser import HTMLParser
from io import BytesIO
import re
from unittest.mock import patch
from uuid import UUID, uuid4
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from PIL import Image
import pytest
from sqlalchemy import update

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_draft_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_request_service,
    tournament_service,
    tournament_team_service,
    tournament_template_service,
)
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.lan_tournament_view_helpers import (
    tournament_form_data,
)
from byceps.services.lan_tournament.models.elimination_mode import (
    EliminationMode,
)
from byceps.services.lan_tournament.models.game_format import GameFormat
from byceps.services.lan_tournament.models.tournament_details import (
    CheckinMode,
    SeedingMethod,
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_draft import (
    TournamentDraftKind,
)
from byceps.services.party.models import Party, PartyID
from byceps.services.user.models import User

from tests.helpers import log_in_user

from .edit_form_helpers import opened_fingerprint


BASE_URL = 'http://admin.acmecon.test/lan-tournaments'

PARTY_ID = PartyID('lan-party-editor-routes')

_CREATE_PERMISSIONS = {
    'admin.access',
    'lan_tournament.create',
    'lan_tournament.update',
    'lan_tournament.request_view',
    'lan_tournament.request_decide',
}


@dataclass(frozen=True)
class World:
    party: Party
    admin: User
    plain_admin: User
    client: object
    plain_client: object


@pytest.fixture(scope='module')
def world(make_brand, make_party, make_admin, make_client, admin_app):
    brand = make_brand('editorroutesbrand', 'Editor Routes Brand')
    party = make_party(brand, PARTY_ID, 'Editor Routes Party')

    admin = make_admin(
        _CREATE_PERMISSIONS
        | {
            'lan_tournament.orga_assign',
            'lan_tournament.view',
            'lan_tournament.delete',
        }
    )
    plain_admin = make_admin(_CREATE_PERMISSIONS)
    for user in (admin, plain_admin):
        log_in_user(user.id)

    return World(
        party=party,
        admin=admin,
        plain_admin=plain_admin,
        client=make_client(admin_app, user_id=admin.id),
        plain_client=make_client(admin_app, user_id=plain_admin.id),
    )


@pytest.fixture(scope='module')
def orga_one(make_user):
    return make_user(screen_name='EditorOrgaOne')


@pytest.fixture(scope='module')
def orga_two(make_user):
    return make_user(screen_name='EditorOrgaTwo')


@pytest.fixture(scope='module')
def suspended_user(make_user):
    return make_user(screen_name='EditorSuspended', suspended=True)


def _create_url() -> str:
    return f'{BASE_URL}/for_party/{PARTY_ID}'


def _solo_data(**extra) -> dict:
    return {
        'submission_token': str(uuid4()),
        'category': 'MAIN',
        'name': f'Editor {uuid4().hex[:8]}',
        'contestant_type': 'SOLO',
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'SINGLE_ELIMINATION',
        'max_players': '16',
        **extra,
    }


def _created(data: dict):
    return tournament_service.find_tournament_by_creation_token(
        UUID(data['submission_token'])
    )


def _post_create(client, data):
    return client.post(_create_url(), data=data)


def _orga_ids(tournament) -> set:
    return {
        orga.user_id
        for orga in tournament_orga_service.get_orgas_for_tournament(
            tournament.id
        )
    }


def _flashes(client) -> str:
    with client.session_transaction() as session:
        flashes = session.pop('_flashes', None) or []
    return ' | '.join(str(message) for _, message in flashes)


def _local(admin_app, value: datetime) -> str:
    zone = ZoneInfo(admin_app.config['TIMEZONE'])
    return value.astimezone(zone).strftime('%Y-%m-%dT%H:%M')


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def _stored(tournament_id):
    db.session.expire_all()
    return tournament_service.get_tournament(tournament_id)


# -- orga names -- #


def test_orga_names_are_assigned(world, orga_one, orga_two):
    data = _solo_data(
        orga_screen_names=' editororgaone , EditorOrgaTwo,, EditorOrgaOne '
    )

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    tournament = _created(data)
    assert _orga_ids(tournament) == {orga_one.id, orga_two.id}
    assert 'could not be appointed' not in _flashes(world.client)

    # A second submit of the same token neither assigns nor complains.
    again = _post_create(world.client, data)

    assert again.status_code == 302
    assert _orga_ids(tournament) == {orga_one.id, orga_two.id}
    flashes = _flashes(world.client)
    assert 'already been created' in flashes
    assert 'orga' not in flashes


def test_orga_names_without_permission_are_ignored(world, orga_one):
    data = _solo_data(orga_screen_names='EditorOrgaOne, NoSuchAccount')

    with patch(
        'byceps.services.user.user_service.find_user_by_screen_name'
    ) as find:
        response = _post_create(world.plain_client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    find.assert_not_called()
    assert _orga_ids(_created(data)) == set()

    validation = world.plain_client.post(
        f'{_create_url()}/create/validate',
        data=_solo_data(orga_screen_names='NoSuchAccount'),
    )
    assert validation.get_json()['errors'] == {}


@pytest.mark.parametrize('name', ['NoSuchAccount', 'EditorSuspended'])
def test_unknown_orga_name_is_refused(world, orga_one, suspended_user, name):
    data = _solo_data(orga_screen_names=f'EditorOrgaOne, {name}')

    response = _post_create(world.client, data)
    validation = world.client.post(
        f'{_create_url()}/create/validate', data=data
    )

    assert response.status_code == 200
    assert _created(data) is None
    assert validation.get_json()['errors'] == {
        'orga_screen_names': [f'Unknown or unusable account: {name}']
    }


def test_more_than_ten_orga_names_are_refused(world):
    data = _solo_data(
        orga_screen_names=', '.join(f'name{n}' for n in range(11))
    )

    validation = world.client.post(
        f'{_create_url()}/create/validate', data=data
    )

    assert validation.get_json()['errors'] == {
        'orga_screen_names': ['At most 10 orga names.']
    }


def test_failed_orga_assignment_keeps_the_tournament(world, orga_one):
    data = _solo_data(orga_screen_names='EditorOrgaOne')

    with patch.object(
        tournament_orga_service, 'assign_orga', side_effect=RuntimeError('boom')
    ):
        response = _post_create(world.client, data)

    assert response.status_code == 302
    assert _created(data) is not None
    assert 'EditorOrgaOne could not be appointed' in _flashes(world.client)


def test_proposer_who_is_also_named_gets_no_notice(world, make_user):
    proposer = make_user(screen_name='EditorProposer')
    request, _ = tournament_request_service.submit_request(
        PARTY_ID,
        proposer.id,
        party_capacity=None,
        name='Editor request',
        game='Mario Kart',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        team_size=1,
        participant_limit=16,
        preferred_start_time=datetime(2026, 10, 3, 12, 0, tzinfo=UTC),
        preferred_end_time=datetime(2026, 10, 3, 18, 0, tzinfo=UTC),
        description='Drei Cups.',
        special_rules=None,
    ).unwrap()
    tournament_request_service.accept_request(
        request.id, world.admin.id
    ).unwrap()
    data = _solo_data(
        from_request_id=str(request.id),
        orga_screen_names='EditorProposer',
    )

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    assert _orga_ids(_created(data)) == {proposer.id}
    assert 'appointed' not in _flashes(world.client)


# -- details and bracket reset -- #


def test_create_stores_details_in_utc(world, admin_app):
    end = datetime(2026, 10, 3, 18, 0, tzinfo=UTC)
    opens = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    deadline = datetime(2026, 10, 3, 17, 0, tzinfo=UTC)
    data = _solo_data(
        start_time=_local(admin_app, datetime(2026, 10, 3, 12, tzinfo=UTC)),
        has_details='y',
        has_bracket_reset='y',
        planned_end=_local(admin_app, end),
        registration_opens_at=_local(admin_app, opens),
        registration_closes_at=_local(admin_app, opens),
        checkin_opens_at=_local(admin_app, opens),
        checkin_closes_at=_local(admin_app, opens),
        seeding_method='MANUAL',
        best_of='3',
        best_of_final='',
        match_minutes='35',
        participation_prizes='y',
        checkin_mode='EVERYONE',
        internal_notes=' line one\r\nline two ',
        # Unfit for this format: dropped without an error.
        attempts='3',
        submission_deadline=_local(admin_app, deadline),
    )

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    tournament = _created(data)
    assert tournament.use_bracket_reset is False
    assert tournament.details == TournamentDetails(
        planned_end=_utc(end),
        registration_opens_at=_utc(opens),
        registration_closes_at=_utc(opens),
        checkin_opens_at=_utc(opens),
        checkin_closes_at=_utc(opens),
        seeding_method=SeedingMethod.MANUAL,
        best_of=3,
        match_minutes=35,
        participation_prizes=True,
        checkin_mode=CheckinMode.EVERYONE,
        internal_notes='line one\nline two',
    )


def test_create_without_markers_uses_defaults(world):
    data = _solo_data(seeding_method='MANUAL', match_minutes='35')

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    tournament = _created(data)
    assert tournament.details == TournamentDetails()
    assert tournament.use_bracket_reset is True


def test_detail_errors_sit_on_their_fields(world, admin_app):
    start = datetime(2026, 10, 3, 12, tzinfo=UTC)
    data = _solo_data(
        has_details='y',
        start_time=_local(admin_app, start),
        planned_end=_local(admin_app, start),
        best_of='4',
        match_minutes='0',
        # Neither is converted to UTC: one does not parse, one is too early.
        submission_deadline='junk',
        checkin_opens_at='0001-01-01T00:00',
    )

    validation = world.client.post(
        f'{_create_url()}/create/validate', data=data
    )

    assert set(validation.get_json()['errors']) == {
        'planned_end',
        'best_of',
        'match_minutes',
        'submission_deadline',
        'checkin_opens_at',
    }
    assert _post_create(world.client, data).status_code == 200
    assert _created(data) is None


def _make_tournament(world, admin_app, **details_data):
    data = _solo_data(
        has_details='y',
        has_bracket_reset='y',
        use_bracket_reset='y',
        match_minutes='35',
        planned_end=_local(admin_app, datetime(2026, 10, 3, 18, tzinfo=UTC)),
        **details_data,
    )
    assert _post_create(world.client, data).status_code == 302
    return _created(data)


def _update_data(tournament, **extra) -> dict:
    return {
        'category': 'MAIN',
        'name': tournament.name,
        'contestant_type': 'SOLO',
        'game_format': 'ONE_V_ONE',
        'elimination_mode': 'SINGLE_ELIMINATION',
        'max_players': '16',
        'image_id': '',
        **extra,
    }


def _post_update(client, tournament, data):
    """Post the edit form of a page opened just now."""
    opened = opened_fingerprint(tournament.id)
    return client.post(
        f'{BASE_URL}/tournaments/{tournament.id}',
        data={**data, 'settings_fingerprint': opened},
    )


def test_update_without_markers_keeps_details_and_reset(world, admin_app):
    tournament = _make_tournament(world, admin_app)

    response = _post_update(world.client, tournament, _update_data(tournament))

    assert response.status_code == 302, response.get_data(as_text=True)
    stored = _stored(tournament.id)
    assert stored.details == tournament.details
    assert stored.use_bracket_reset is True


def test_update_with_markers_replaces_details_and_reset(world, admin_app):
    tournament = _make_tournament(world, admin_app)
    data = _update_data(
        tournament,
        has_details='y',
        has_bracket_reset='y',
        parallel_matches='4',
    )

    response = _post_update(world.client, tournament, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    stored = _stored(tournament.id)
    assert stored.details == TournamentDetails(parallel_matches=4)
    assert stored.use_bracket_reset is False


def test_update_puts_detail_errors_on_their_fields(world, admin_app):
    tournament = _make_tournament(world, admin_app)
    data = _update_data(tournament, has_details='y', match_minutes='0')

    validation = world.client.post(
        f'{BASE_URL}/tournaments/{tournament.id}/update/validate', data=data
    )

    assert set(validation.get_json()['errors']) == {'match_minutes'}


@pytest.mark.parametrize('posted', [{}, {'has_bracket_reset': 'y'}])
def test_locked_bracket_reset_does_not_block_the_edit(world, admin_app, posted):
    tournament = _make_tournament(world, admin_app)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status='ONGOING')
    )
    db.session.commit()
    # The page disables the locked switch, so it posts nothing.
    data = {
        'image_id': '',
        'has_details': 'y',
        'match_minutes': '40',
        **posted,
    }

    response = _post_update(world.client, tournament, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    stored = _stored(tournament.id)
    assert stored.use_bracket_reset is True
    assert stored.details.match_minutes == 40


def test_form_data_round_trips_the_details(world, admin_app):
    tournament = _make_tournament(world, admin_app)

    with admin_app.test_request_context():
        data = tournament_form_data(tournament)

    assert data['planned_end'].strftime('%Y-%m-%dT%H:%M') == _local(
        admin_app, datetime(2026, 10, 3, 18, tzinfo=UTC)
    )
    assert data['match_minutes'] == 35
    assert data['has_details'] is True
    assert data['has_bracket_reset'] is True
    assert data['use_bracket_reset'] is True


# -- drafts, templates, copies and exports -- #


def _png(width: int, height: int) -> BytesIO:
    stream = BytesIO()
    Image.new('RGB', (width, height), (200, 40, 40)).save(stream, 'PNG')
    stream.seek(0)
    return stream


_ALL_PERMISSIONS = {
    'admin.access',
    'lan_tournament.create',
    'lan_tournament.delete',
    'lan_tournament.request_decide',
    'lan_tournament.request_view',
    'lan_tournament.update',
    'lan_tournament.view',
}


class _Inputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = {}
        self.form_actions = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.form_actions.append(attrs.get('action'))
        if tag != 'input' or not attrs.get('name'):
            return
        if attrs.get('type') in ('radio', 'checkbox'):
            if 'checked' not in attrs:
                return
        self.values[attrs['name']] = attrs.get('value', '')


def _inputs(response) -> _Inputs:
    assert response.status_code == 200, response.status_code
    parser = _Inputs()
    parser.feed(response.get_data(as_text=True))
    return parser


def _party_url(suffix: str, party_id=PARTY_ID) -> str:
    return f'{BASE_URL}/for_party/{party_id}{suffix}'


def _drafts():
    db.session.expire_all()
    return tournament_draft_service.get_drafts_for_party(PARTY_ID)


def _templates(world):
    db.session.expire_all()
    return tournament_template_service.get_templates()


def _draft_data(**extra) -> dict:
    data = _solo_data(draft_kind='TOURNAMENT', step='3', **extra)
    del data['submission_token']
    return data


def _save_draft(client, data):
    """Post a draft; return the new or changed one."""
    before = {(d.id, d.version) for d in _drafts()}

    response = client.post(_party_url('/drafts'), data=data)

    assert response.status_code == 302, response.get_data(as_text=True)
    assert response.location.endswith(f'/for_party/{PARTY_ID}/drafts')
    (draft,) = [d for d in _drafts() if (d.id, d.version) not in before]
    return draft


def _open(client, party_id=PARTY_ID, **args):
    return client.get(_party_url('/create', party_id), query_string=args)


def _accepted_request(world, make_user):
    proposer = make_user()
    request, _ = tournament_request_service.submit_request(
        PARTY_ID,
        proposer.id,
        party_capacity=None,
        name='Secret request name',
        game='Secret game',
        game_format=GameFormat.ONE_V_ONE,
        elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        team_size=1,
        participant_limit=16,
        preferred_start_time=datetime(2026, 10, 3, 12, 0, tzinfo=UTC),
        preferred_end_time=datetime(2026, 10, 3, 18, 0, tzinfo=UTC),
        description='Secret description.',
        special_rules=None,
    ).unwrap()
    tournament_request_service.accept_request(
        request.id, world.admin.id
    ).unwrap()
    return request


@pytest.fixture(scope='module')
def other_world(make_brand, make_party, world):
    brand = make_brand('editorroutesother', 'Editor Routes Other')
    party = make_party(brand, PartyID('lan-party-editor-other'), 'Other Party')
    data = _solo_data()
    response = world.client.post(f'{BASE_URL}/for_party/{party.id}', data=data)
    assert response.status_code == 302
    return party, _created(data)


def test_draft_round_trip_keeps_invalid_values(world):
    draft = _save_draft(
        world.client,
        _draft_data(name='Round trip', max_players='abc', match_minutes='x'),
    )
    assert (draft.title, draft.step, draft.version) == ('Round trip', 3, 1)

    opened = _open(world.client, draft=draft.id)
    assert 'data-wiz-draft-step="3"' in opened.get_data(as_text=True)
    first = _inputs(opened).values
    second = _inputs(_open(world.client, draft=draft.id)).values

    assert first['max_players'] == 'abc'
    assert first['match_minutes'] == 'x'
    assert first['name'] == 'Round trip'
    assert first['draft_id'] == str(draft.id)
    assert first['draft_version'] == '1'
    assert first['submission_token'] != second['submission_token']
    # The marker was not posted, so the switch keeps its default.
    assert first['use_bracket_reset'] == 'y'

    saved = _save_draft(
        world.client,
        _draft_data(
            name='Round trip 2',
            draft_id=str(draft.id),
            draft_version='1',
            has_bracket_reset='y',
        ),
    )
    assert (saved.id, saved.version) == (draft.id, 2)
    assert (
        'use_bracket_reset'
        not in _inputs(_open(world.client, draft=draft.id)).values
    )


def test_stale_draft_save_keeps_the_entries(world):
    draft = _save_draft(world.client, _draft_data(name='Stale'))

    response = world.client.post(
        _party_url('/drafts'),
        data=_draft_data(
            name='Typed later', draft_id=str(draft.id), draft_version='7'
        ),
    )

    assert _inputs(response).values['name'] == 'Typed later'
    assert 'changed in the meantime' in response.get_data(as_text=True)
    assert [d.title for d in _drafts() if d.id == draft.id] == ['Stale']


def test_draft_keeps_an_uploaded_image(world):
    data = _draft_data(name='With image')
    data['image'] = (_png(10, 10), 'tiny.png')

    draft = _save_draft(world.client, data)

    flashes = _flashes(world.client)
    # Too small for a tournament image: refused loudly, the draft is saved.
    assert 'The image was not saved' in flashes
    assert draft.image_id is None
    assert not draft.form_values.get('image_id')

    data = _draft_data(name='With image')
    data['image'] = (_png(960, 540), 'picture.png')

    stored = _save_draft(world.client, data)

    assert stored.image_id is not None
    assert stored.form_values['image_id'] == str(stored.image_id)
    reopened = _inputs(_open(world.client, draft=stored.id)).values
    assert reopened['image_id'] == str(stored.image_id)


def test_create_from_draft_deletes_draft(world):
    draft = _save_draft(world.client, _draft_data())
    data = _solo_data(draft_id=str(draft.id), draft_version='1')

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    assert _created(data) is not None
    assert draft.id not in {d.id for d in _drafts()}


@pytest.mark.parametrize(
    'draft_ref', ['newer_version', 'unknown', 'malformed', 'foreign']
)
def test_create_leaves_other_drafts_alone(world, other_world, draft_ref):
    other_party, _ = other_world
    draft = _save_draft(world.client, _draft_data())
    foreign = tournament_draft_service.save_draft(
        other_party.id,
        world.admin.id,
        TournamentDraftKind.TOURNAMENT,
        'Foreign',
        {},
        1,
        None,
    ).unwrap()
    draft_id, version = {
        'newer_version': (draft.id, '0'),
        'unknown': (uuid4(), '1'),
        'malformed': ('nope', '1'),
        'foreign': (foreign.id, '1'),
    }[draft_ref]
    data = _solo_data(draft_id=str(draft_id), draft_version=version)

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    assert _created(data) is not None
    assert draft.id in {d.id for d in _drafts()}
    assert tournament_draft_service.find_draft_for_party(
        foreign.id, other_party.id
    )


def test_failed_create_keeps_draft(world):
    draft = _save_draft(world.client, _draft_data())
    data = _solo_data(
        draft_id=str(draft.id), draft_version='1', max_players='abc'
    )

    response = _post_create(world.client, data)

    assert response.status_code == 200
    assert _created(data) is None
    assert draft.id in {d.id for d in _drafts()}


def test_draft_with_request_needs_request_permissions(
    world, make_user, make_admin, make_client, admin_app
):
    request = _accepted_request(world, make_user)
    draft = _save_draft(
        world.client,
        _draft_data(name='Linked', from_request_id=str(request.id)),
    )
    assert draft.form_values['from_request_id'] == str(request.id)
    allowed = _open(world.client, draft=draft.id)
    assert _inputs(allowed).values['from_request_id'] == str(request.id)
    assert f'/requests/{request.id}' in allowed.get_data(as_text=True)

    user = make_admin({'admin.access', 'lan_tournament.create'})
    log_in_user(user.id)
    client = make_client(admin_app, user_id=user.id)

    response = _open(client, draft=draft.id)

    body = response.get_data(as_text=True)
    assert _inputs(response).values['from_request_id'] == ''
    assert str(request.id) not in body
    assert 'Secret' not in body
    assert 'opened without its tournament request' in body

    # A forged link is not stored either.
    forged = _save_draft(
        client, _draft_data(name='Forged', from_request_id=str(request.id))
    )
    assert 'from_request_id' not in forged.form_values


def _identical_404(client, urls) -> None:
    responses = [client.get(url) for url in urls]
    assert [r.status_code for r in responses] == [404] * len(urls)
    assert len({r.get_data() for r in responses}) == 1


def test_foreign_draft_and_unknown_draft_give_404(world, other_world):
    other_party, other_tournament = other_world
    foreign_draft = tournament_draft_service.save_draft(
        other_party.id,
        world.admin.id,
        TournamentDraftKind.TOURNAMENT,
        'Foreign',
        {},
        1,
        None,
    ).unwrap()

    for source, foreign in (
        ('draft', foreign_draft.id),
        ('copy_from', other_tournament.id),
    ):
        _identical_404(
            world.client,
            [
                _party_url(f'/create?{source}={value}')
                for value in (foreign, uuid4(), 'nope', '')
            ],
        )

    for url in (
        f'/drafts/{foreign_draft.id}/delete',
        f'/drafts/{uuid4()}/delete',
        f'/templates/{uuid4()}/delete',
    ):
        assert world.client.post(_party_url(url)).status_code == 404

    assert tournament_draft_service.find_draft_for_party(
        foreign_draft.id, other_party.id
    )


def test_unknown_template_gives_404(world):
    _identical_404(
        world.client,
        [_party_url(f'/create?template={v}') for v in (uuid4(), 'nope', '')],
    )


def test_template_of_another_brand_is_usable(world, other_world):
    other_party, _ = other_world
    template = tournament_template_service.create_template(
        other_party.brand_id,
        'Shared cup',
        {'name': 'Shared cup'},
        None,
        world.admin.id,
    ).unwrap()

    cards = world.client.get(_party_url('/templates')).get_data(as_text=True)
    opened = _open(world.client, template=template.id)
    deleted = world.client.post(_party_url(f'/templates/{template.id}/delete'))

    assert 'Shared cup' in cards
    assert opened.status_code == 200
    assert 'value="Shared cup"' in opened.get_data(as_text=True)
    assert deleted.status_code == 302
    assert tournament_template_service.find_template(template.id) is None


def test_more_than_one_source_is_refused(world):
    response = _open(world.client, draft=uuid4(), template=uuid4())

    assert response.status_code == 400


def test_drafts_tab_lists_and_deletes(world):
    draft = _save_draft(
        world.client, _draft_data(name='<b>Listed</b>', category='bogus')
    )

    page = world.client.get(_party_url('/drafts'))

    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert '&lt;b&gt;Listed&lt;/b&gt;' in body
    assert '<b>Listed</b>' not in body
    assert f'/create?draft={draft.id}' in body

    response = world.client.post(_party_url(f'/drafts/{draft.id}/delete'))

    assert response.status_code == 302
    assert draft.id not in {d.id for d in _drafts()}


def test_template_mode_creates_no_tournament(world):
    before = len(tournament_service.get_tournaments_for_party(PARTY_ID))
    editor = _inputs(world.client.get(_party_url('/templates/create')))
    assert (
        _party_url('/templates').removeprefix('http://admin.acmecon.test')
        in editor.form_actions
    )

    validation = world.client.post(
        _party_url('/create/validate?mode=template'), data={'name': 'T'}
    )
    assert validation.get_json()['ok'] is True

    draft = _save_draft(
        world.client,
        _draft_data(name='Template draft') | {'draft_kind': 'TEMPLATE'},
    )
    resumed = _inputs(_open(world.client, draft=draft.id))
    assert resumed.values['draft_id'] == str(draft.id)
    assert any(a.endswith('/templates') for a in resumed.form_actions if a)

    name = f'Template {uuid4().hex[:8]}'
    response = world.client.post(
        _party_url('/templates'),
        data={
            'name': name,
            'max_players': 'abc',
            'draft_id': str(draft.id),
            'draft_version': '1',
        },
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    (template,) = [t for t in _templates(world) if t.name == name]
    assert template.form_values['max_players'] == 'abc'
    assert draft.id not in {d.id for d in _drafts()}
    assert len(tournament_service.get_tournaments_for_party(PARTY_ID)) == before

    listed = world.client.get(_party_url('/templates')).get_data(as_text=True)
    assert name in listed
    assert f'/create?template={template.id}' in listed
    used = _inputs(_open(world.client, template=template.id)).values
    assert (used['name'], used['max_players']) == (name, 'abc')

    deleted = world.client.post(_party_url(f'/templates/{template.id}/delete'))
    assert deleted.status_code == 302
    assert template.id not in {t.id for t in _templates(world)}


def test_template_without_name_is_refused(world):
    count = len(_templates(world))

    response = world.client.post(_party_url('/templates'), data={'name': ' '})

    assert response.status_code == 200
    assert 'Please enter a name.' in response.get_data(as_text=True)
    assert len(_templates(world)) == count


def test_save_as_template_on_create(world, admin_app):
    data = _solo_data(
        save_as_template='y',
        start_time=_local(admin_app, datetime(2026, 10, 3, 12, tzinfo=UTC)),
    )

    response = _post_create(world.client, data)

    assert response.status_code == 302, response.get_data(as_text=True)
    (template,) = [t for t in _templates(world) if t.name == data['name']]
    assert template.form_values['max_players'] == '16'
    assert 'start_time' not in template.form_values
    assert 'submission_token' not in template.form_values


def test_save_tournament_as_template(world, admin_app):
    tournament = _make_tournament(world, admin_app)

    response = world.client.post(
        f'{BASE_URL}/tournaments/{tournament.id}/template'
    )

    assert response.status_code == 302, response.get_data(as_text=True)
    assert response.location.endswith(f'/for_party/{PARTY_ID}/templates')
    (template,) = [t for t in _templates(world) if t.name == tournament.name]
    assert template.form_values['match_minutes'] == '35'
    assert 'planned_end' not in template.form_values


def test_copy_from_drops_times_and_request(world, admin_app, make_user):
    request = _accepted_request(world, make_user)
    tournament = _make_tournament(
        world,
        admin_app,
        from_request_id=str(request.id),
        start_time=_local(admin_app, datetime(2026, 10, 3, 12, tzinfo=UTC)),
    )
    assert tournament.created_from_request_id == request.id

    values = _inputs(_open(world.client, copy_from=tournament.id)).values

    assert values['name'] == f'{tournament.name} – Copy'
    assert values['match_minutes'] == '35'
    assert values.get('start_time', '') == ''
    assert values.get('planned_end', '') == ''
    assert values['from_request_id'] == ''
    assert values['draft_id'] == ''


def test_copy_name_is_cut_to_the_limit(world, admin_app):
    tournament = _make_tournament(world, admin_app)
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(name='n' * 80)
    )
    db.session.commit()

    values = _inputs(_open(world.client, copy_from=tournament.id)).values

    assert values['name'] == 'n' * 73 + ' – Copy'


def test_copy_from_other_brand_gives_404(world, other_world):
    _, other_tournament = other_world

    response = _open(world.client, copy_from=other_tournament.id)

    assert response.status_code == 404


def test_export_all_returns_a_zip(world, admin_app):
    _make_tournament(world, admin_app)

    response = world.client.post(_party_url('/export'))

    assert response.status_code == 200
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.headers['Cache-Control'] == 'no-store'
    assert re.fullmatch(
        r'attachment; filename=lan-tournaments-[a-z0-9-]+-\d{8}\.zip',
        response.headers['Content-Disposition'],
    )
    with ZipFile(BytesIO(response.get_data())) as archive:
        assert len(archive.namelist()) == len(
            tournament_service.get_tournaments_for_party(PARTY_ID)
        )


# fmt: off
_ROUTES = [
    # id, missing permission, method, path
    ('editor-prefill',   'create', 'get',  '/for_party/{party}/create?draft={draft}'),
    ('copy-needs-view',  'view',   'get',  '/for_party/{party}/create?copy_from={tournament}'),
    ('save-draft',       'create', 'post', '/for_party/{party}/drafts'),
    ('drafts-tab',       'create', 'get',  '/for_party/{party}/drafts'),
    ('delete-draft',     'create', 'post', '/for_party/{party}/drafts/{draft}/delete'),
    ('templates-tab',    'create', 'get',  '/for_party/{party}/templates'),
    ('template-editor',  'create', 'get',  '/for_party/{party}/templates/create'),
    ('store-template',   'create', 'post', '/for_party/{party}/templates'),
    ('delete-template',  'delete', 'post', '/for_party/{party}/templates/{template}/delete'),
    ('save-as-template', 'create', 'post', '/tournaments/{tournament}/template'),
    ('template-needs-view', 'view', 'post', '/tournaments/{tournament}/template'),
    ('export-all',       'view',   'post', '/for_party/{party}/export'),
    ('pane',             'view',   'get',  '/tournaments/{tournament}/pane'),
]
# fmt: on


@pytest.mark.parametrize(
    ('permission', 'method', 'path'),
    [route[1:] for route in _ROUTES],
    ids=[route[0] for route in _ROUTES],
)
def test_routes_need_permission(
    world,
    admin_app,
    make_admin,
    make_client,
    permission,
    method,
    path,
):
    user = make_admin(_ALL_PERMISSIONS - {f'lan_tournament.{permission}'})
    log_in_user(user.id)
    client = make_client(admin_app, user_id=user.id)
    draft = _save_draft(world.client, _draft_data())
    template = tournament_template_service.create_template(
        world.party.brand_id, 'Guarded', {}, None, world.admin.id
    ).unwrap()
    tournament = _make_tournament(world, admin_app)
    url = BASE_URL + path.format(
        party=PARTY_ID,
        draft=draft.id,
        template=template.id,
        tournament=tournament.id,
    )
    data = {'name': 'Denied', 'draft_kind': 'TOURNAMENT'}
    counts = len(_drafts()), len(_templates(world))

    response = getattr(client, method)(
        url, **({'data': data} if method == 'post' else {})
    )

    assert response.status_code == 403
    assert (len(_drafts()), len(_templates(world))) == counts
    allowed = getattr(world.client, method)(
        url, **({'data': data} if method == 'post' else {})
    )
    assert allowed.status_code in (200, 302), allowed.status_code


# -- registrations in the edit view -- #


def _open_registration(tournament) -> None:
    db.session.execute(
        update(DbTournament)
        .where(DbTournament.id == tournament.id)
        .values(tournament_status='REGISTRATION_OPEN')
    )
    db.session.commit()


def _registrations(client, tournament, *, rerender: bool) -> str:
    url = f'{BASE_URL}/tournaments/{tournament.id}'
    if rerender:
        response = client.post(url, data=_update_data(tournament, name=''))
    else:
        response = client.get(f'{url}/update')
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    return re.search(r'data-wiz-registrations="([^"]*)"', body).group(1)


@pytest.mark.parametrize('rerender', [False, True])
def test_edit_view_shows_solo_registrations(world, make_user, rerender):
    data = _solo_data()
    assert _post_create(world.client, data).status_code == 302
    tournament = _created(data)
    _open_registration(tournament)
    tournament_participant_service.admin_add_participant(
        tournament.id, make_user().id, initiator=world.admin
    ).unwrap()

    shown = _registrations(world.client, tournament, rerender=rerender)

    assert shown == '1 / 16'


def test_edit_view_shows_team_registrations(world, make_user):
    data = _solo_data(
        contestant_type='TEAM',
        min_players_in_team='1',
        max_players_in_team='5',
    )
    del data['max_players']
    assert _post_create(world.client, data).status_code == 302
    tournament = _created(data)
    _open_registration(tournament)
    for name in ('Red', 'Blue'):
        captain = make_user()
        tournament_participant_service.admin_add_participant(
            tournament.id, captain.id, initiator=world.admin
        ).unwrap()
        tournament_team_service.create_team(
            tournament.id, name, captain.id
        ).unwrap()

    shown = _registrations(world.client, tournament, rerender=False)

    # No team maximum is set: the count stands alone.
    assert shown == '2'
    assert 'data-wiz-registrations' not in world.client.get(
        _party_url('/create')
    ).get_data(as_text=True)


def _checkbox_after_refusal(response) -> dict:
    """Return the reset switch as the re-rendered page would post it."""
    values = _inputs(response).values
    return {
        name: values[name]
        for name in ('has_bracket_reset', 'use_bracket_reset')
        if name in values
    }


def test_refused_create_keeps_the_default_bracket_reset(world):
    refused = _post_create(world.client, _solo_data(name=''))

    switch = _checkbox_after_refusal(refused)
    assert switch['use_bracket_reset'] == 'y'

    data = _solo_data(elimination_mode='DOUBLE_ELIMINATION', **switch)
    assert _post_create(world.client, data).status_code == 302
    assert _created(data).use_bracket_reset is True


@pytest.mark.parametrize('stored', [True, False])
def test_refused_update_keeps_the_stored_bracket_reset(
    world, admin_app, stored
):
    data = _solo_data(has_bracket_reset='y')
    if stored:
        data['use_bracket_reset'] = 'y'
    assert _post_create(world.client, data).status_code == 302
    tournament = _created(data)

    refused = _post_update(
        world.client, tournament, _update_data(tournament, name='')
    )

    switch = _checkbox_after_refusal(refused)
    assert ('use_bracket_reset' in switch) is stored

    later = _update_data(
        tournament, elimination_mode='DOUBLE_ELIMINATION', **switch
    )
    assert _post_update(world.client, tournament, later).status_code == 302
    assert _stored(tournament.id).use_bracket_reset is stored


@pytest.mark.parametrize('path', ['template_editor', 'save_on_create'])
def test_templates_drop_orga_names_without_permission(world, path):
    data = _solo_data(orga_screen_names='EditorOrgaOne')

    if path == 'template_editor':
        response = world.plain_client.post(_party_url('/templates'), data=data)
    else:
        response = _post_create(
            world.plain_client, data | {'save_as_template': 'y'}
        )

    assert response.status_code == 302, response.get_data(as_text=True)
    (template,) = [t for t in _templates(world) if t.name == data['name']]
    assert 'orga_screen_names' not in template.form_values


@pytest.mark.parametrize('cause', ['changed', 'deleted'])
def test_stale_draft_can_be_saved_as_a_new_one(world, cause):
    draft = _save_draft(world.client, _draft_data(name='Theirs'))
    if cause == 'deleted':
        tournament_draft_service.delete_draft(draft.id, PARTY_ID).unwrap()
    data = _draft_data(
        name='Mine',
        draft_id=str(draft.id),
        draft_version='7' if cause == 'changed' else '1',
    )

    refused = world.client.post(_party_url('/drafts'), data=data)

    assert 'The next save creates a new draft.' in refused.get_data(
        as_text=True
    )
    kept = _inputs(refused).values
    assert (kept['draft_id'], kept['draft_version']) == ('', '')
    assert kept['name'] == 'Mine'

    saved = _save_draft(
        world.client,
        data
        | {
            'draft_id': kept['draft_id'],
            'draft_version': kept['draft_version'],
        },
    )

    assert saved.id != draft.id
    assert saved.title == 'Mine'
    theirs = [(d.title, d.version) for d in _drafts() if d.id == draft.id]
    assert theirs == ([('Theirs', 1)] if cause == 'changed' else [])


def test_refused_draft_save_for_another_reason_keeps_the_id(world):
    draft = _save_draft(world.client, _draft_data(name='Too large'))
    data = _draft_data(draft_id=str(draft.id), draft_version='1')

    with patch(
        'byceps.services.lan_tournament.editor_values.MAX_VALUES_BYTES', 1
    ):
        refused = world.client.post(_party_url('/drafts'), data=data)

    kept = _inputs(refused).values
    assert (kept['draft_id'], kept['draft_version']) == (str(draft.id), '1')


@pytest.mark.parametrize('version', ['99999999999999', '-99999999999999'])
def test_draft_version_out_of_range_is_a_conflict(world, version):
    draft = _save_draft(world.client, _draft_data(name='Range'))

    response = world.client.post(
        _party_url('/drafts'),
        data=_draft_data(draft_id=str(draft.id), draft_version=version),
    )

    assert response.status_code == 200
    assert 'changed in the meantime' in response.get_data(as_text=True)
    assert [d.version for d in _drafts() if d.id == draft.id] == [1]


@pytest.mark.parametrize('posted', [{}, {'orga_screen_names': 'EditorOrgaTwo'}])
def test_draft_keeps_stored_orgas_without_permission(world, posted):
    draft = _save_draft(
        world.client, _draft_data(orga_screen_names='EditorOrgaOne')
    )

    saved = _save_draft(
        world.plain_client,
        _draft_data(draft_id=str(draft.id), draft_version='1', **posted),
    )

    assert saved.form_values['orga_screen_names'] == 'EditorOrgaOne'


def test_new_draft_has_no_orgas_without_permission(world):
    draft = _save_draft(
        world.plain_client, _draft_data(orga_screen_names='EditorOrgaOne')
    )

    assert 'orga_screen_names' not in draft.form_values


def test_list_tabs_count_without_loading_the_rows(world):
    with (
        patch.object(
            tournament_draft_service, 'get_drafts_for_party'
        ) as drafts,
        patch.object(tournament_template_service, 'get_templates') as templates,
    ):
        response = world.client.get(_create_url())

    assert response.status_code == 200
    drafts.assert_not_called()
    templates.assert_not_called()
