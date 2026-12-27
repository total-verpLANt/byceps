"""
tests.integration.services.lan_tournament.test_ruling_surfaces
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every page that shows a match, for every kind of ruling and every kind of
visitor: no technical score, no internal note and no dispute for those who
must not see it.
"""

from dataclasses import dataclass
from datetime import datetime, UTC
import html as htmllib
from io import BytesIO
import json
import re
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
import flask_babel
import pytest
from sqlalchemy import select

from byceps.database import db
from byceps.services.lan_tournament import (
    tournament_dispute_service,
    tournament_disqualification_service,
    tournament_match_service,
    tournament_orga_service,
    tournament_qualification_service,
    tournament_repository,
    tournament_ruling_service,
    tournament_seeding_service,
    tournament_service,
)
from byceps.services.lan_tournament.dbmodels.match_contestant import (
    DbTournamentMatchToContestant,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    EliminationMode,
    GameFormat,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.match_ruling import (
    RulingKind,
    RulingReason,
)
from byceps.services.lan_tournament.models.playoff import PlayoffReleaseMode
from byceps.services.lan_tournament.models.tournament_participant import (
    TournamentParticipant,
    TournamentParticipantID,
)
from byceps.services.party.models import PartyID
from byceps.services.site.models import SiteID
from byceps.util.uuid import generate_uuid7

from tests.helpers import http_client, log_in_user
from tests.integration.services.lan_tournament.test_start_check_routes import (
    _bind_site,
)


PARTY_ID = PartyID(f'ruling-surfaces-{uuid4().hex[:8]}')

ADMIN = 'http://admin.acmecon.test'
MODULE = '/lan-tournaments'

SITES = {
    'generic': (
        SiteID('rulingsurfaces-generic'),
        'rulingsurfaces.acmecon.test',
    ),
    'totalverplant-36': (
        SiteID('totalverplant-36'),
        'tv36-rulingsurfaces.acmecon.test',
    ),
    'genial-verplant': (
        SiteID('genial-verplant'),
        'gv-rulingsurfaces.acmecon.test',
    ),
}

NOTE = 'INTERNNOTIZ'
REASON = 'STRITTIGE-BEGRUENDUNG'
PUBLIC_TEXT = 'OEFFENTLICHER-TEXT'

# Stored in the place of the technical 1 and 0 of the decided matches: a
# page that reads the score of such a match then shows one of these.
WINNER_SENTINEL = 987001
LOSER_SENTINEL = 876002
SENTINEL = re.compile(r'987[\s.,\u202f\xa0]?001|876[\s.,\u202f\xa0]?002')

# The technical score as a page would write it.
TECHNICAL = re.compile(r'(?<![\d.:])(?:1\s*:\s*0|0\s*:\s*1)(?![\d:])')
TECHNICAL_JSON = re.compile(r'"score"\s*:\s*[01](?!\d)')

PLAYERS = ('anonymous', 'bystander', 'disputer', 'other_orga')
ORGAS = ('orga', 'admin')


@dataclass(frozen=True)
class Shot:
    surface: str
    who: str
    path: str
    status: int
    body: str

    @property
    def text(self) -> str:
        """Return what the visitor reads, without markup and scripts."""
        return _visible(self.body)


def _visible(markup: str) -> str:
    stripped = re.sub(r'<(script|style)\b.*?</\1>', ' ', markup, flags=re.S)
    stripped = re.sub(r'<[^>]+>', ' ', stripped)
    return ' '.join(htmllib.unescape(stripped).split())


@dataclass
class Scene:
    se: str
    walkover: str
    bye: str
    groups: str
    decided: dict  # match ID -> (kind, tournament ID)
    byes: list  # match IDs confirmed with a single contestant
    disputed: str
    group_disputed: str
    locked: str
    users: list
    bystander: object
    disputer: object

    @property
    def tournaments(self) -> list:
        return [self.se, self.walkover, self.bye, self.groups]


def _matches(tournament_id):
    db.session.rollback()
    return tournament_repository.get_matches_for_tournament_ordered_fresh(
        tournament_id
    )


def _sides(match_id):
    db.session.rollback()
    rows = sorted(
        tournament_repository.get_contestants_for_match(match_id),
        key=lambda c: (c.created_at, str(c.id)),
    )
    return [c.team_id or c.participant_id for c in rows]


def _user_of(tournament_id, side_id, users):
    rows = tournament_repository.get_participants_for_tournament(
        tournament_id, include_removed=True
    )
    (user_id,) = [p.user_id for p in rows if p.id == side_id]
    return next(u for u in users if u.id == user_id)


def _join(tournament_id, user):
    tournament_repository.create_participant(
        TournamentParticipant(
            id=TournamentParticipantID(generate_uuid7()),
            user_id=user.id,
            tournament_id=tournament_id,
            substitute_player=False,
            team_id=None,
            created_at=datetime.now(UTC),
        )
    )
    db.session.commit()


def _create(users, orga, name, **settings):
    settings = {
        'contestant_type': ContestantType.SOLO,
        'game_format': GameFormat.ONE_V_ONE,
        'elimination_mode': EliminationMode.SINGLE_ELIMINATION,
    } | settings
    tournament, _ = tournament_service.create_tournament(
        PARTY_ID,
        f'{name} {uuid4().hex[:6]}',
        tournament_status=TournamentStatus.REGISTRATION_CLOSED,
        **settings,
    ).unwrap()
    for user in users:
        _join(tournament.id, user)
    tournament_orga_service.assign_orga(
        tournament.id, orga.id, orga.id
    ).unwrap()
    return tournament.id


def _start(tournament_id, admin):
    tournament_service.change_status(
        tournament_id, TournamentStatus.ONGOING, admin.id
    ).unwrap()


def _enter(match_id, admin, winner_score, loser_score):
    first, second = _sides(match_id)
    tournament_match_service.admin_set_and_confirm_match(
        match_id, admin.id, {first: winner_score, second: loser_score}
    ).unwrap()


def _report(tournament_id, match_id, users, winner, loser, scores=(7, 4)):
    """Let the loser report the match, so that the winner may dispute it."""
    reporter = _user_of(tournament_id, loser, users)
    other = _user_of(tournament_id, winner, users)
    tournament_match_service.set_match_scores(
        match_id, reporter.id, {winner: scores[0], loser: scores[1]}
    ).unwrap()
    return reporter, other


def _defwin(match_id, admin, subject, note_tag):
    tournament_ruling_service.decide_match(
        match_id,
        admin.id,
        kind=RulingKind.DEFWIN,
        subject_id=subject,
        reason=RulingReason.NOT_READY,
        public_text=f'{PUBLIC_TEXT}-{note_tag}',
        internal_note=f'{NOTE}-{note_tag}',
    ).unwrap()


def _build_scene(users, admin, orga):
    decided = {}

    # A single elimination with a defwin, a draw, a disqualification of one
    # match, an open dispute, a played match and a locked match.
    se = _create(users, orga, 'Entscheidungen')
    tournament_match_service.generate_single_elimination_bracket(
        se, initiator_id=admin.id
    ).unwrap()
    _start(se, admin)
    first_round = sorted(
        (m for m in _matches(se) if m.round == 0),
        key=lambda m: m.match_order,
    )
    q1, q2, q3, q4 = [m.id for m in first_round]

    _defwin(q1, admin, _sides(q1)[0], 'EINS')
    decided[q1] = ('defwin', se)
    tournament_ruling_service.draw_random_winner(q2, admin.id).unwrap()
    decided[q2] = ('random_defwin', se)
    tournament_ruling_service.decide_match(
        q3,
        admin.id,
        kind=RulingKind.DISQUALIFICATION,
        subject_id=_sides(q3)[0],
        public_text=f'{PUBLIC_TEXT}-DQ',
        internal_note=f'{NOTE}-DQ',
    ).unwrap()
    decided[q3] = ('disqualification', se)

    winner, loser = _sides(q4)
    reporter, disputer = _report(se, q4, users, winner, loser)
    tournament_dispute_service.send_dispute(q4, disputer.id, REASON).unwrap()

    semifinals = sorted(
        (m for m in _matches(se) if m.round == 1), key=lambda m: m.match_order
    )
    _enter(semifinals[0].id, admin, 13, 9)
    locked = semifinals[1].id

    bystander = _user_of(se, _sides(q1)[0], users)

    # A disqualification from the tournament, out of a match and before one.
    walkover = _create(users[:4], orga, 'Disqualifikation')
    tournament_match_service.generate_single_elimination_bracket(
        walkover, initiator_id=admin.id
    ).unwrap()
    _start(walkover, admin)
    m1, m2 = sorted(
        (m for m in _matches(walkover) if m.round == 0),
        key=lambda m: m.match_order,
    )
    tournament_disqualification_service.disqualify(
        walkover,
        participant_id=_sides(m1.id)[0],
        public_text=f'{PUBLIC_TEXT}-TURNIER',
        internal_note=f'{NOTE}-TURNIER',
        initiator=admin,
        match_id=m1.id,
    ).unwrap()
    decided[m1.id] = ('disqualification', walkover)
    tournament_disqualification_service.disqualify(
        walkover,
        participant_id=_sides(m2.id)[0],
        public_text=f'{PUBLIC_TEXT}-OHNE-PARTIE',
        internal_note=f'{NOTE}-OHNE-PARTIE',
        initiator=admin,
    ).unwrap()

    # Three players in a bracket of four: one bye.
    bye = _create(users[:3], orga, 'Freilos Turnier')
    tournament_match_service.generate_single_elimination_bracket(
        bye, initiator_id=admin.id
    ).unwrap()
    _start(bye, admin)

    groups, group_disputed = _build_groups(users, admin, orga, decided)

    byes = [
        m.id
        for tournament_id in (walkover, bye)
        for m in _matches(tournament_id)
        if m.confirmed_by is not None and len(_sides(m.id)) == 1
    ]
    assert len(byes) >= 2, byes

    return Scene(
        se=se,
        walkover=walkover,
        bye=bye,
        groups=groups,
        decided=decided,
        byes=byes,
        disputed=q4,
        group_disputed=group_disputed,
        locked=locked,
        users=users,
        bystander=bystander,
        disputer=disputer,
    )


def _start_groups(users, admin, orga, name):
    """Start two groups of four; return the match IDs of each group."""
    groups = _create(
        users,
        orga,
        name,
        elimination_mode=EliminationMode.ROUND_ROBIN,
        playoff_game_format=GameFormat.ONE_V_ONE,
        playoff_elimination_mode=EliminationMode.SINGLE_ELIMINATION,
        playoff_group_count=2,
        playoff_qualifiers_per_group=2,
        playoff_release_mode=PlayoffReleaseMode.MANUAL,
    )
    tournament_match_service.generate_round_robin_bracket(groups).unwrap()
    _start(groups, admin)

    by_group = {}
    for match in _matches(groups):
        by_group.setdefault(match.group_order, []).append(match.id)
    first, second = [by_group[key] for key in sorted(by_group)]

    return groups, first, second


def _build_groups(users, admin, orga, decided):
    """Two groups with rulings, released playoffs and a disputed result."""
    groups, first, second = _start_groups(users, admin, orga, 'Gruppen')

    # The lower ID wins every match, so that no tie holds the release.
    _defwin(first[0], admin, min(_sides(first[0]), key=str), 'GRUPPE')
    decided[first[0]] = ('defwin', groups)

    choose = tournament_ruling_service.secrets.choice
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            tournament_ruling_service.secrets,
            'choice',
            lambda sides: sides[0] if len(sides) == 2 else choose(sides),
        )
        tournament_ruling_service.draw_random_winner(
            first[1], admin.id
        ).unwrap()
    decided[first[1]] = ('random_defwin', groups)

    tournament_ruling_service.decide_match(
        first[2],
        admin.id,
        kind=RulingKind.DISQUALIFICATION,
        subject_id=max(_sides(first[2]), key=str),
        public_text=f'{PUBLIC_TEXT}-GRUPPE-DQ',
        internal_note=f'{NOTE}-GRUPPE-DQ',
    ).unwrap()
    decided[first[2]] = ('disqualification', groups)

    disputed = second[0]
    for match_id in [*first[3:], *second]:
        low, high = sorted(_sides(match_id), key=str)
        if match_id == disputed:
            _, disputer = _report(groups, match_id, users, low, high)
        else:
            tournament_match_service.admin_set_and_confirm_match(
                match_id, admin.id, {low: 7, high: 4}
            ).unwrap()

    db.session.rollback()
    board = tournament_seeding_service.ensure_playoff_draft(groups).unwrap()
    tournament_qualification_service.release_playoffs(
        groups, expected_version=board.version, initiator_id=admin.id
    ).unwrap()
    tournament_dispute_service.send_dispute(
        disputed, disputer.id, REASON
    ).unwrap()

    return groups, disputed


# ------------------------------------------------------------------- setup


@pytest.fixture(scope='module')
def german_translations():
    """Read the catalogue as it stands, not the compiled one on disk."""
    po_path = (
        Path(__file__).parents[4]
        / 'byceps/translations/de/LC_MESSAGES/messages.po'
    )
    with po_path.open('rb') as f:
        catalog = read_po(f, locale='de')
    buffer = BytesIO()
    write_mo(buffer, catalog)
    buffer.seek(0)
    return Translations(fp=buffer)


@pytest.fixture(scope='module')
def brand(make_brand):
    return make_brand('rulingsurfacesbrand', 'Ruling Surfaces Brand')


@pytest.fixture(scope='module')
def party(make_party, brand):
    return make_party(brand, PARTY_ID, f'LAN Party {PARTY_ID}')


@pytest.fixture(scope='module')
def site_apps(database, make_site_app, party):
    bindings = []
    apps = {}
    for name, (site_id, server_name) in SITES.items():
        binding = _bind_site(site_id, server_name, party)
        site = next(binding)
        bindings.append(binding)
        apps[name] = (
            make_site_app(site.server_name, site_id),
            f'http://{site.server_name}',
        )

    yield apps

    for binding in bindings:
        next(binding, None)


def _logged_in(user):
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def admin(make_admin):
    return _logged_in(
        make_admin(
            {
                'admin.access',
                'lan_tournament.administrate',
                'lan_tournament.view',
                'lan_tournament.update',
                'lan_tournament.maintain',
            },
            screen_name=f'SurfaceAdmin{uuid4().hex[:6]}',
        )
    )


@pytest.fixture(scope='module')
def orga(make_user):
    return _logged_in(make_user(f'SurfaceOrga{uuid4().hex[:6]}'))


@pytest.fixture(scope='module')
def other_orga(make_user):
    return _logged_in(make_user(f'SurfaceFremd{uuid4().hex[:6]}'))


@pytest.fixture(scope='module')
def users(make_user):
    token = uuid4().hex[:6]
    return [
        _logged_in(make_user(f'SurfaceSpieler{i}x{token}')) for i in range(8)
    ]


@pytest.fixture(scope='module')
def scene(admin_app, party, users, admin, orga, other_orga):
    scene = _build_scene(users, admin, orga)
    other = _create(users[:4], other_orga, 'Fremdes Turnier')
    tournament_match_service.generate_single_elimination_bracket(
        other, initiator_id=admin.id
    ).unwrap()
    _start(other, admin)

    yield scene

    db.session.rollback()
    for tournament_id in [*scene.tournaments, other]:
        tournament_service.delete_tournament(tournament_id)


def _site_paths(scene):
    paths = ['/', '/dashboard']
    module = [
        '/',
        '/mine',
        '/supervised',
        '/orga-dashboard?view=all',
        '/orga-dashboard/poll?view=all',
    ]
    for tournament_id in scene.tournaments:
        module += [
            f'/{tournament_id}',
            f'/{tournament_id}/matches',
            f'/{tournament_id}/bracket',
        ]
        module += [f'/matches/{m.id}' for m in _matches(tournament_id)]
    module += [
        f'/{scene.groups}/bracket?phase=2',
        f'/orga/tournaments/{scene.groups}/qualification',
    ]
    return paths + [f'{MODULE}{path}' for path in module]


def _admin_paths(scene):
    party_paths = [
        f'/for_party/{PARTY_ID}',
        f'/for_party/{PARTY_ID}/overview',
        f'/for_party/{PARTY_ID}/dashboard?view=all&scope=all',
        f'/for_party/{PARTY_ID}/dashboard/poll?view=all&scope=all',
        f'/for_party/{PARTY_ID}/load',
    ]
    for tournament_id in scene.tournaments:
        party_paths += [
            f'/tournaments/{tournament_id}',
            f'/tournaments/{tournament_id}/matches',
            f'/tournaments/{tournament_id}/bracket',
            f'/tournaments/{tournament_id}/participants',
            f'/tournaments/{tournament_id}/audit-log',
        ]
        party_paths += [f'/matches/{m.id}' for m in _matches(tournament_id)]
    party_paths.append(f'/tournaments/{scene.groups}/qualification')
    return [f'{MODULE}{path}' for path in party_paths]


def _take(app, base_url, user, surface, who, path, method='get'):
    with http_client(app, user_id=user.id if user else None) as client:
        response = getattr(client, method)(
            f'{base_url}{path}', headers={'Accept-Language': 'de'}
        )
    return Shot(surface, who, path, response.status_code, _body(response))


def _body(response) -> str:
    data = response.get_data()
    if not data.startswith(b'PK'):
        return data.decode()

    # The export of all tournaments of a party is a ZIP archive.
    with ZipFile(BytesIO(data)) as archive:
        return '\n'.join(
            archive.read(name).decode() for name in archive.namelist()
        )


def _sweep(admin_app, site_apps, scene, visitors):
    db.session.rollback()
    site_paths = _site_paths(scene)
    admin_paths = _admin_paths(scene)
    shots = []
    for who, user in visitors.items():
        for surface, (app, base_url) in site_apps.items():
            shots += [
                _take(app, base_url, user, surface, who, path)
                for path in site_paths
            ]
        shots += [
            _take(admin_app, ADMIN, user, 'admin', who, path)
            for path in admin_paths
        ]

    for tournament_id in scene.tournaments:
        path = f'{MODULE}/tournaments/{tournament_id}/export'
        shots.append(
            _take(
                admin_app,
                ADMIN,
                visitors['admin'],
                'admin',
                'admin',
                path,
                method='post',
            )
        )
    shots.append(
        _take(
            admin_app,
            ADMIN,
            visitors['admin'],
            'admin',
            'admin',
            f'{MODULE}/for_party/{PARTY_ID}/export',
            method='post',
        )
    )

    failed = [(s.surface, s.who, s.path) for s in shots if s.status >= 500]
    assert not failed, failed
    return shots


def _poison(scene):
    for match_id in scene.decided:
        rows = db.session.scalars(
            select(DbTournamentMatchToContestant).filter_by(
                tournament_match_id=match_id
            )
        ).all()
        assert sorted(r.score for r in rows) in ([0, 1], [1])
        for row in rows:
            row.score = WINNER_SENTINEL if row.score == 1 else LOSER_SENTINEL
    db.session.commit()


@pytest.fixture(scope='module')
def pages(
    admin_app,
    site_apps,
    german_translations,
    scene,
    admin,
    orga,
    other_orga,
):
    """Return every page with the true scores, then with marked ones."""
    visitors = {
        'anonymous': None,
        'bystander': scene.bystander,
        'disputer': scene.disputer,
        'orga': orga,
        'other_orga': other_orga,
        'admin': admin,
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            flask_babel.Domain,
            'get_translations',
            lambda self: german_translations,
        )
        flask_babel.refresh()
        true = _sweep(admin_app, site_apps, scene, visitors)
        _poison(scene)
        marked = _sweep(admin_app, site_apps, scene, visitors)

    return true, marked


@pytest.fixture(autouse=True)
def _clean_session(admin_app):
    yield
    db.session.rollback()


def _of(shots, *, surface=None, who=None, path=None, status=200):
    return [
        s
        for s in shots
        if (surface is None or s.surface == surface)
        and (who is None or s.who in who)
        and (path is None or s.path == f'{MODULE}{path}')
        and (status is None or s.status == status)
    ]


def _one(shots, surface, who, path):
    (shot,) = _of(shots, surface=surface, who=(who,), path=path, status=None)
    assert shot.status == 200, (surface, who, path, shot.status)
    return shot


def _bracket_data(shot):
    found = re.search(
        r"<script type='application/json' id='bracket-data'>(.*?)</script>",
        shot.body,
        re.S,
    )
    return json.loads(found[1]) if found else None


WORDS = {
    'defwin': 'Defwin',
    'random_defwin': 'Zufalls-Defwin',
    'disqualification': 'Disqualifiziert',
}


# ------------------------------------------------------------------- tests


def test_the_sweep_reads_the_pages(pages, scene):
    true, _ = pages

    for surface in (*SITES, 'admin'):
        for match_id, (kind, _tournament) in scene.decided.items():
            shot = _one(true, surface, 'admin', f'/matches/{match_id}')
            assert WORDS[kind] in shot.text, (surface, kind, match_id)

    for surface in SITES:
        for who in PLAYERS + ORGAS:
            for tournament_id in scene.tournaments:
                _one(true, surface, who, f'/{tournament_id}/matches')
                _one(true, surface, who, f'/{tournament_id}/bracket')
            _one(true, surface, who, f'/matches/{scene.disputed}')
        _one(true, surface, 'orga', '/orga-dashboard?view=all')
        _one(true, surface, 'bystander', '/mine')

    for path in (
        f'/for_party/{PARTY_ID}/dashboard?view=all&scope=all',
        f'/tournaments/{scene.se}/matches',
        f'/tournaments/{scene.se}/bracket',
    ):
        _one(true, 'admin', 'admin', path)

    # The dashboards list the decided matches, so their text is checked.
    dashboard = _one(
        true,
        'admin',
        'admin',
        f'/for_party/{PARTY_ID}/dashboard?view=all&scope=all',
    )
    assert all(str(match_id) in dashboard.body for match_id in scene.decided)


def test_no_surface_shows_the_technical_score(pages, scene):
    true, marked = pages

    leaks = [
        (s.surface, s.who, s.path, found[0])
        for s in true
        for found in [
            TECHNICAL.search(s.body)
            or TECHNICAL.search(s.text)
            or TECHNICAL_JSON.search(s.body)
        ]
        if found
    ]
    assert not leaks, sorted(set(leaks))[:20]

    # The group standings add the stored scores up, so they change with the
    # marks. A single mark is still never a sum: every contestant also has
    # a played match.
    standing = f'/orga/tournaments/{scene.groups}/qualification'
    for surface in SITES:
        before = _one(true, surface, 'orga', standing)
        after = _one(marked, surface, 'orga', standing)
        assert before.text != after.text, surface
    leaks = [
        (s.surface, s.who, s.path)
        for s in marked
        if SENTINEL.search(s.body) or SENTINEL.search(s.text)
    ]
    assert not leaks, sorted(set(leaks))[:20]


def test_bracket_data_has_no_score_for_a_decided_match(pages, scene):
    true, _ = pages
    seen = set()

    for shot in true:
        if shot.status != 200 or not (data := _bracket_data(shot)):
            continue
        for match in data['matches']:
            match_id = match['id']
            kinds = {str(k): v[0] for k, v in scene.decided.items()}
            if match_id not in kinds:
                continue
            seen.add(match_id)
            assert match['ruling'] == kinds[match_id], (shot.surface, match_id)
            scores = [c['score'] for c in match['contestants']]
            assert scores == [None] * len(scores), (shot.surface, scores)

    # The bracket of the groups shows the playoffs only.
    assert seen == {
        str(k)
        for k, (_, tournament_id) in scene.decided.items()
        if tournament_id != scene.groups
    }


def test_internal_note_is_absent_for_players(pages, scene):
    true, marked = pages

    leaks = [
        (s.surface, s.who, s.path)
        for s in true + marked
        if s.who in PLAYERS and NOTE in s.body
    ]
    assert not leaks, sorted(set(leaks))[:20]

    # The orga and the admin do read it, so the pages do carry it.
    first = next(k for k, v in scene.decided.items() if v[0] == 'defwin')
    for surface in (*SITES, 'admin'):
        shot = _one(true, surface, 'admin', f'/matches/{first}')
        assert f'{NOTE}-' in shot.body, surface
    for surface in SITES:
        shot = _one(true, surface, 'orga', f'/matches/{first}')
        assert f'{NOTE}-' in shot.body, surface


def test_dispute_is_absent_for_outsiders(pages, scene):
    true, marked = pages
    outsiders = ('anonymous', 'bystander', 'other_orga')

    # The bystander of one tournament may be a side of the group dispute.
    group_page = f'{MODULE}/matches/{scene.group_disputed}'
    leaks = [
        (s.surface, s.who, s.path)
        for s in true + marked
        if s.who in outsiders
        and REASON in s.body
        and not (s.who == 'bystander' and s.path == group_page)
    ]
    assert not leaks, sorted(set(leaks))[:20]

    # No group of open disputes and no count for anybody but their orgas.
    for shot in true + marked:
        if shot.who in PLAYERS and shot.status == 200:
            assert 'ltd-disp' not in re.sub(
                r'<(script|style)\b.*?</\1>', '', shot.body, flags=re.S
            ), (shot.surface, shot.who, shot.path)
            assert not _dispute_counts(shot), (
                shot.surface,
                shot.who,
                shot.path,
            )

    # The orga and the admin see both.
    for surface in SITES:
        dashboard = _one(true, surface, 'orga', '/orga-dashboard?view=all')
        assert 'ltd-disp' in dashboard.body and REASON in dashboard.body
        index = _one(true, surface, 'orga', '/')
        assert _dispute_counts(index) == ['2'], (surface, index.path)
    dashboard = _one(
        true,
        'admin',
        'admin',
        f'/for_party/{PARTY_ID}/dashboard?view=all&scope=all',
    )
    assert 'ltd-disp' in dashboard.body and REASON in dashboard.body
    assert _dispute_counts(dashboard) == ['2']
    for surface in SITES:
        side = _one(true, surface, 'disputer', f'/matches/{scene.disputed}')
        assert REASON in side.body, surface


def _dispute_counts(shot):
    """Return the numbers of open disputes that the navigation shows."""
    if shot.surface == 'admin':
        return re.findall(
            r'Dashboard\s*<span class="tag color-warning">(\d+)</span>',
            shot.body,
        )
    return re.findall(
        r'Orga-Dashboard\s*<span class="tag color-warning">(\d+)</span>',
        shot.body,
    )


def test_bye_is_called_freilos(pages, scene):
    true, marked = pages

    assert not [
        (s.surface, s.who, s.path) for s in true + marked if 'DEFWIN' in s.body
    ]

    for match_id in scene.byes:
        for surface in (*SITES, 'admin'):
            shot = _one(true, surface, 'admin', f'/matches/{match_id}')
            assert 'Freilos' in shot.text, (surface, shot.path)
            assert 'defwin' not in shot.text.lower(), (surface, shot.path)

    for surface in (*SITES, 'admin'):
        path = (
            f'/tournaments/{scene.bye}/matches'
            if surface == 'admin'
            else f'/{scene.bye}/matches'
        )
        shot = _one(true, surface, 'admin', path)
        assert 'Freilos' in shot.text, surface
        assert 'defwin' not in shot.text.lower(), surface


def test_release_panel_names_the_open_dispute(
    admin_app,
    site_apps,
    german_translations,
    monkeypatch,
    party,
    users,
    admin,
    orga,
):
    monkeypatch.setattr(
        flask_babel.Domain,
        'get_translations',
        lambda self: german_translations,
    )
    groups, first, second = _start_groups(users, admin, orga, 'Freigabe')
    admin_path = f'{MODULE}/tournaments/{groups}/qualification'
    site_path = f'{MODULE}/orga/tournaments/{groups}/qualification'
    text = (
        'Vor der Freigabe muss der Widerspruch gegen ein Gruppenergebnis'
        ' entschieden werden.'
    )
    try:
        disputed = first[0]
        for match_id in [*first, *second]:
            low, high = sorted(_sides(match_id), key=str)
            if match_id == disputed:
                _, disputer = _report(groups, match_id, users, low, high)
            else:
                tournament_match_service.admin_set_and_confirm_match(
                    match_id, admin.id, {low: 7, high: 4}
                ).unwrap()

        def mentions():
            shots = [
                _take(admin_app, ADMIN, admin, 'admin', 'admin', admin_path)
            ] + [
                _take(app, base_url, orga, surface, 'orga', site_path)
                for surface, (app, base_url) in site_apps.items()
            ]
            assert {shot.status for shot in shots} == {200}
            return {shot.surface: shot.text.count(text) for shot in shots}

        nowhere = dict.fromkeys(('admin', *SITES), 0)
        assert mentions() == nowhere

        tournament_dispute_service.send_dispute(
            disputed, disputer.id, REASON
        ).unwrap()
        # Once in the list of conditions, once below the disabled button.
        assert mentions() == dict.fromkeys(('admin', *SITES), 2)

        tournament_dispute_service.uphold_result(
            disputed, admin.id, PUBLIC_TEXT
        ).unwrap()
        assert mentions() == nowhere
    finally:
        db.session.rollback()
        tournament_service.delete_tournament(groups)
