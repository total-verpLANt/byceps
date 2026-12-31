"""
tests.integration.services.lan_tournament.test_tmt2_mails
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from dataclasses import fields, replace
from datetime import datetime
from pathlib import Path
from string import Formatter
from types import SimpleNamespace

from babel import Locale
from babel.messages.pofile import read_po
from flask_babel import get_locale
import pytest
from sqlalchemy import update
import structlog

import byceps
from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_notification_service as notif,
    tournament_orga_service,
    tournament_tmt2_mail_service as service,
)
from byceps.services.lan_tournament.dbmodels.match import DbTournamentMatch
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.dbmodels.participant import (
    DbTournamentParticipant,
)
from byceps.services.lan_tournament.dbmodels.team import DbTournamentTeam
from byceps.services.lan_tournament.dbmodels.tournament import DbTournament
from byceps.services.lan_tournament.models.tmt2 import (
    Tmt2Mode,
    Tmt2Problem,
    Tmt2Session,
    Tmt2State,
    VetoKind,
    VetoStep,
)
from byceps.services.lan_tournament.models.tournament_details import (
    TournamentDetails,
)
from byceps.services.lan_tournament.models.tournament_match import MatchSide
from byceps.services.lan_tournament.tournament_repository import details_to_json
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import SiteID
from byceps.services.snippet import snippet_service
from byceps.services.snippet.models import SnippetScope
from byceps.services.user.dbmodels import DbUser
from byceps.util.uuid import generate_uuid7


pytestmark = pytest.mark.usefixtures('admin_app')

NOW = datetime(2026, 12, 30, 12, 0)
SERVER_NAME = 'tmt2-mails.example.test'

KINDS = ('veto_open', 'confirm_ready', 'server_ready', 'orga_needed')
SENDERS = {kind: getattr(service, f'send_{kind}') for kind in KINDS}

SECRETS = {
    'server_ip': '203.0.113.77',
    'server_port': 27999,
    'server_password': 'pw-SENTINEL-4711',
    'webhook_token_hash': 'hash-SENTINEL-4711',
    'tmt_match_id': 'tmt-SENTINEL-4711',
    'last_error': 'error-SENTINEL-4711',
}


@pytest.fixture(scope='module')
def creator(make_user):
    return make_user('Tmt2MailCreator')


@pytest.fixture(scope='module')
def brand_with_templates(make_brand, make_email_config, creator):
    brand = make_brand()
    make_email_config(brand.id, sender_address='noreply@tmt2.test')
    scope = SnippetScope.for_brand(brand.id)
    for language in ('en', 'de'):
        snippet_service.create_snippet(
            scope, 'email_footer', language, creator, f'FOOTER-{language}'
        )
    assert notif.create_match_ready_email_snippets(brand, creator)
    return brand


@pytest.fixture(scope='module')
def party(make_party, brand_with_templates):
    party = make_party(
        brand_with_templates, PartyID('tmt2-mails'), 'TMT2 mails'
    )
    site_service.create_site(
        SiteID('tmt2-mails-site'),
        'TMT2 mails',
        SERVER_NAME,
        brand_with_templates.id,
        enabled=True,
        party_id=party.id,
    )
    return party


@pytest.fixture(scope='module')
def users(make_user):
    return [
        make_user(f'Tmt2Mail{i}', locale=Locale('de' if i < 6 else 'en'))
        for i in range(8)
    ]


@pytest.fixture
def sent(monkeypatch):
    """Capture the messages that would have been enqueued."""
    messages = []
    monkeypatch.setattr(notif.email_service, 'enqueue_message', messages.append)
    return messages


@pytest.fixture
def marked_problem_texts(monkeypatch):
    """Show which locale a problem text was rendered in."""

    class _Marked:
        def __init__(self, problem):
            self.problem = problem

        def __str__(self):
            return f'{get_locale().language}:{self.problem.value}'

    for problem in Tmt2Problem:
        monkeypatch.setitem(service._PROBLEM_TEXTS, problem, _Marked(problem))


@pytest.fixture(autouse=True)
def clean_session():
    db.session.rollback()
    yield
    db.session.rollback()


@pytest.fixture
def make_world(party, users):
    """Two teams of two (users 0+1 and 2+3) and one orga per locale."""

    def _wrapper(
        *, names=None, tournament_name=None, team_size=2, party_id=None, **extra
    ):
        tournament = DbTournament(
            generate_uuid7(),
            party_id or party.id,
            tournament_name or f'TMT2 mails {generate_uuid7()}',
            NOW,
            game_format='ONE_V_ONE',
            tournament_status='ONGOING',
            details=details_to_json(TournamentDetails(**extra)),
        )
        db.session.add(tournament)
        db.session.flush()
        match = DbTournamentMatch(generate_uuid7(), tournament.id, NOW, round=2)
        db.session.add(match)
        db.session.flush()

        names = names or (f'Rush {generate_uuid7()}', f'Lag {generate_uuid7()}')
        rows = []
        for side, name in enumerate(names):
            roster = users[side * 2 : side * 2 + team_size]
            team_id = None
            if team_size > 1:
                team = DbTournamentTeam(
                    generate_uuid7(), tournament.id, name, roster[0].id, NOW
                )
                db.session.add(team)
                db.session.flush()
                team_id = team.id
            participants = [
                DbTournamentParticipant(
                    generate_uuid7(),
                    user.id,
                    tournament.id,
                    NOW,
                    team_id=team_id,
                )
                for user in roster
            ]
            db.session.add_all(participants)
            db.session.flush()
            key = 'team_id' if team_id else 'participant_id'
            row = DbTournamentMatchToContestant(
                generate_uuid7(),
                match.id,
                NOW,
                **{key: team_id or participants[0].id},
            )
            db.session.add(row)
            rows.append(row)
        db.session.commit()

        session = _session(tournament, match, rows)
        return SimpleNamespace(
            session=session, names=names, tournament=tournament, match=match
        )

    return _wrapper


def _session(tournament, match, rows):
    values = dict.fromkeys(f.name for f in fields(Tmt2Session))
    values.update(
        id=generate_uuid7(),
        party_id=tournament.party_id,
        tournament_id=tournament.id,
        match_id=match.id,
        pairing_generation=0,
        contestant_a_id=rows[0].id,
        contestant_b_id=rows[1].id,
        mode=Tmt2Mode.SIMULATOR,
        state=Tmt2State.VETO,
        revision=1,
        best_of=3,
        map_pool=('de_nuke', 'de_inferno', 'de_mirage'),
        start_side=MatchSide.B,
        steps=(
            VetoStep(kind=VetoKind.PICK, side=MatchSide.B, map_name='de_nuke'),
            VetoStep(
                kind=VetoKind.PICK, side=MatchSide.A, map_name='de_inferno'
            ),
            VetoStep(kind=VetoKind.DECIDER, side=None, map_name='de_mirage'),
        ),
        maps=(),
        attempts=0,
        release_pending=False,
        created_at=NOW,
        updated_at=NOW,
    )
    return Tmt2Session(**values)


def _by_recipient(sent, users):
    by_address = {
        db.session.get(DbUser, user.id).email_address: index
        for index, user in enumerate(users)
    }
    result = {by_address[m.recipients[0]]: m for m in sent}
    assert len(result) == len(sent), 'a user was mailed twice'
    return result


def _link(match):
    return f'https://{SERVER_NAME}/lan-tournaments/matches/{match.id}'


def test_snippets_are_required_and_created_in_both_languages(
    brand_with_templates,
):
    scope = SnippetScope.for_brand(brand_with_templates.id)
    allowed = {
        'tournament_name',
        'match_round',
        'match_url',
        'footer',
        'opponent_name',
        'starting_name',
        'first_step_minutes',
        'step_seconds',
        'map_list',
        'first_map',
        'name_a',
        'name_b',
        'problem',
    }
    for kind in KINDS:
        for part in ('body', 'subject'):
            name = f'email_tmt2_{kind}_{part}'
            for language in ('en', 'de'):
                assert (name, language) in notif._REQUIRED_SNIPPET_PAIRS
                content = snippet_service.get_snippet_body(
                    scope, name, language
                ).unwrap()
                used = {f for _, f, _, _ in Formatter().parse(content) if f}
                assert used <= allowed, name


def test_veto_mail_goes_to_the_captains(make_world, users, sent):
    world = make_world(tmt2_first_step_minutes=7, tmt2_step_seconds=45)

    service.send_veto_open(world.session)

    messages = _by_recipient(sent, users)
    assert set(messages) == {0, 2}
    name_a, name_b = world.names
    for index, opponent in ((0, name_b), (2, name_a)):
        body = messages[index].body
        assert f'Gegner: {opponent}' in body
        assert f'Es beginnt: {name_b}' in body
        assert 'habt ihr 7 Minuten, danach jeweils 45 Sekunden' in body
        assert f'Hier abstimmen:\n{_link(world.match)}\n' in body
        assert 'FOOTER-de' in body
        assert messages[index].subject == (
            f'[{world.tournament.name}] Das Map-Veto ist offen (Runde 3)'
        )


def test_veto_mail_uses_the_default_times(make_world, sent):
    service.send_veto_open(make_world().session)

    assert 'habt ihr 5 Minuten, danach jeweils 60 Sekunden' in sent[0].body


def test_confirm_ready_mail_lists_the_maps(make_world, users, sent):
    world = make_world(team_size=1)

    service.send_confirm_ready(world.session)

    messages = _by_recipient(sent, users)
    assert set(messages) == {0, 2}
    body = messages[0].body
    assert '1. Nuke\n2. Inferno\n3. Mirage\n' in body
    assert 'Gegner: Tmt2Mail2\n' in body
    assert _link(world.match) in body
    assert 'bitte bereit melden (Runde 3)' in messages[0].subject


def test_server_mail_goes_to_all_members(make_world, users, sent):
    world = make_world()

    service.send_server_ready(world.session)

    messages = _by_recipient(sent, users)
    assert set(messages) == {0, 1, 2, 3}
    name_a, name_b = world.names
    for index, opponent in ((0, name_b), (1, name_b), (2, name_a), (3, name_a)):
        assert f'Gegner: {opponent}' in messages[index].body
        assert 'Erste Map: Nuke' in messages[index].body
        assert _link(world.match) in messages[index].body


def test_orga_mail_once_per_problem(
    make_world, users, creator, sent, marked_problem_texts
):
    world = make_world()
    for user in (users[4], users[6]):
        tournament_orga_service.assign_orga(
            world.tournament.id, user.id, creator.id
        ).unwrap()

    session = replace(
        world.session,
        state=Tmt2State.NEEDS_ORGA,
        problem=Tmt2Problem.UNCLEAR_RESULT,
    )
    service.send_orga_needed(session)

    messages = _by_recipient(sent, users)
    assert set(messages) == {4, 6}
    name_a, name_b = world.names
    assert f'{name_a} gegen ' in messages[4].body
    assert 'Grund: de:UNCLEAR_RESULT\n' in messages[4].body
    assert 'Reason: en:UNCLEAR_RESULT\n' in messages[6].body
    assert 'A match needs you (round 3)' in messages[6].subject
    assert _link(world.match) in messages[4].body


def test_rounds_are_counted_from_one(make_world, sent):
    world = make_world()
    db.session.execute(
        update(DbTournamentMatch).filter_by(id=world.match.id).values(round=0)
    )
    db.session.commit()

    service.send_veto_open(world.session)

    for message in sent:
        assert '(Runde 1)' in message.subject
        assert 'Runde 0' not in message.body


def test_team_mails_name_the_team_only(make_world, users, sent):
    world = make_world()

    service.send_server_ready(world.session)

    name_a, name_b = world.names
    body = _by_recipient(sent, users)[0].body
    assert f'Gegner: {name_b}\n' in body
    assert 'captain' not in body


def test_every_problem_has_a_german_text():
    path = Path(byceps.__file__).parent / 'translations/de/LC_MESSAGES'
    with (path / 'messages.po').open('rb') as f:
        catalog = read_po(f, locale='de')

    assert set(service._PROBLEM_TEXTS) == set(Tmt2Problem)
    texts = [*service._PROBLEM_TEXTS.values(), service._UNKNOWN_PROBLEM_TEXT]
    for text in texts:
        msgid = text._args[0]
        message = catalog.get(msgid)
        assert message is not None and message.string, msgid


def test_no_connect_line_in_any_mail(make_world, users, creator, sent):
    world = make_world()
    tournament_orga_service.assign_orga(
        world.tournament.id, users[4].id, creator.id
    ).unwrap()
    session = replace(
        world.session,
        state=Tmt2State.ASSIGNED,
        problem=Tmt2Problem.NO_SERVER,
        **SECRETS,
    )

    for send in SENDERS.values():
        send(session)

    assert len(sent) == 2 + 2 + 4 + 1
    for message in sent:
        text = f'{message.subject}\n{message.body}'
        for secret in SECRETS.values():
            assert str(secret) not in text
        assert 'connect ' not in text.lower()
        assert 'password' not in text.lower()


def test_braces_in_names_survive(make_world, users, creator, sent):
    tag = str(generate_uuid7())
    names = (f'{{footer}} {{0}} {tag}', f'}}{{ {tag}')
    world = make_world(names=names, tournament_name=f'Cup {{x}} {tag}')
    tournament_orga_service.assign_orga(
        world.tournament.id, users[4].id, creator.id
    ).unwrap()

    for send in SENDERS.values():
        send(replace(world.session, problem=Tmt2Problem.STOPPED))

    assert len(sent) == 9
    for message in sent:
        assert f'Cup {{x}} {tag}' in message.subject
    assert f'{names[0]} gegen {names[1]}' in sent[-1].body


def test_a_recipient_without_address_does_not_stop_the_others(
    make_world, users, sent
):
    world = make_world()
    db_user = db.session.get(DbUser, users[0].id)
    address = db_user.email_address
    db_user.email_address = None
    db.session.commit()
    try:
        service.send_server_ready(world.session)
        assert len(sent) == 3
    finally:
        db.session.get(DbUser, users[0].id).email_address = address
        db.session.commit()


def test_a_failing_recipient_does_not_stop_the_others(
    make_world, users, sent, monkeypatch
):
    world = make_world()
    original = notif._send_formatted_email

    def flaky(**kwargs):
        if kwargs['user_id'] == users[0].id:
            raise RuntimeError('smtp down')
        original(**kwargs)

    monkeypatch.setattr(notif, '_send_formatted_email', flaky)

    service.send_server_ready(world.session)

    assert len(sent) == 3


@pytest.mark.parametrize('kind', KINDS)
def test_senders_never_raise_and_log_no_session(
    make_world, sent, monkeypatch, kind
):
    world = make_world()
    session = replace(world.session, **SECRETS)

    def broken(*args):
        raise RuntimeError(SECRETS['server_password'])

    monkeypatch.setattr(notif, '_load_match_mail_context', broken)

    with structlog.testing.capture_logs() as logs:
        SENDERS[kind](session)

    assert sent == []
    assert [entry['event'] for entry in logs] == ['tmt2_mail_failed']
    assert 'exc_info' not in logs[0]
    assert 'SENTINEL' not in str(logs)
    assert SECRETS['server_ip'] not in str(logs)


def test_changed_pairing_sends_nothing(make_world, sent):
    world = make_world()

    service.send_veto_open(
        replace(world.session, contestant_b_id=generate_uuid7())
    )

    assert sent == []


def test_party_without_site_has_an_empty_link_line(
    make_world, make_party, brand_with_templates, sent
):
    other = make_party(
        brand_with_templates, PartyID('tmt2-mails-nosite'), 'No site'
    )
    world = make_world(party_id=other.id)

    service.send_veto_open(world.session)

    assert len(sent) == 2
    assert 'Hier abstimmen:\n\n' in sent[0].body
    assert 'https://' not in sent[0].body
