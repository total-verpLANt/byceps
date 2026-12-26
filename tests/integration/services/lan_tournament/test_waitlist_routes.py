"""
tests.integration.services.lan_tournament.test_waitlist_routes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Drive the waitlist routes of the site, the admin and the tournament orgas
through the real apps, templates and database.
"""

from collections.abc import Iterator
from datetime import datetime, UTC
from pathlib import Path
import re
from uuid import uuid4

from babel import Locale
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.support import Translations
from flask_babel import get_babel
from jinja2 import StrictUndefined
import pytest

from byceps.byceps_app import BycepsApp
from byceps.database import db
from byceps.services.email import email_service
from byceps.services.lan_tournament import (
    tournament_coin_repository,
    tournament_coin_service,
    tournament_log_service,
    tournament_notification_service,
    tournament_orga_service,
    tournament_participant_service,
    tournament_repository,
    tournament_service,
    tournament_waitlist_repository,
    tournament_waitlist_service,
)
from byceps.services.lan_tournament.models import (
    ContestantType,
    TournamentStatus,
)
from byceps.services.lan_tournament.models.tournament_category import (
    TournamentCategory,
)
from byceps.services.lan_tournament.models.waitlist_entry import (
    WaitlistCloseReason,
)
from byceps.services.party.models import PartyID
from byceps.services.site import site_service
from byceps.services.site.models import Site, SiteID
from byceps.services.ticketing import ticket_creation_service

from tests.helpers import create_site, http_client, log_in_user


SITE = '/lan-tournaments'
ADMIN = 'http://admin.acmecon.test/lan-tournaments'
TRANSLATIONS_DIR = Path(__file__).resolve().parents[4] / 'byceps/translations'

EN = {'Accept-Language': 'en'}
DE = {'Accept-Language': 'de'}

S = TournamentStatus
SERVICE = tournament_waitlist_service


# -------------------------------------------------------------------- apps


def _bound_to(site: Site, party_id: PartyID | None) -> Site:
    return site_service.update_site(
        site.id,
        site.title,
        site.server_name,
        party_id,
        site.enabled,
        site.user_account_creation_enabled,
        site.login_enabled,
        site.board_id,
        site.storefront_id,
        site.is_intranet,
        site.check_in_on_login,
        site.archived,
    )


def _bind_site(site_id: SiteID, server_name: str, party) -> Iterator[Site]:
    """Bind the real on-disk site to the shared party, then undo it."""
    previous = site_service.find_site(site_id)
    if previous is None:
        site = create_site(
            site_id,
            party.brand_id,
            server_name=server_name,
            party_id=party.id,
        )
    else:
        site = _bound_to(previous, party.id)

    yield site

    if previous is None:
        site_service.delete_site(site_id)
    else:
        _bound_to(previous, previous.party_id)


@pytest.fixture(scope='module')
def tv36_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('totalverplant-36'), 'tv36-waitlist.acmecon.test', party
    )


@pytest.fixture(scope='module')
def gv_site(party) -> Iterator[Site]:
    yield from _bind_site(
        SiteID('genial-verplant'), 'gv-waitlist.acmecon.test', party
    )


@pytest.fixture(scope='module')
def tv36_app(database, make_site_app, tv36_site: Site) -> BycepsApp:
    app = make_site_app(tv36_site.server_name, tv36_site.id)
    with app.app_context():
        return app


@pytest.fixture(scope='module')
def gv_app(database, make_site_app, gv_site: Site) -> BycepsApp:
    app = make_site_app(gv_site.server_name, gv_site.id)
    with app.app_context():
        return app


@pytest.fixture(
    scope='module', params=['generic', 'totalverplant-36', 'genial-verplant']
)
def any_site_app(request, site_app, tv36_app, gv_app) -> BycepsApp:
    """Provide each site app that renders the tournament templates."""
    app = {
        'generic': site_app,
        'totalverplant-36': tv36_app,
        'genial-verplant': gv_app,
    }[request.param]
    assert app.jinja_env.undefined is StrictUndefined
    return app


@pytest.fixture(scope='module')
def german_translations(tmp_path_factory) -> Path:
    """Compile `messages.po` into a temporary catalogue (no `.mo` in the repo)."""
    target = tmp_path_factory.mktemp('waitlist_routes_translations')
    for po_path in sorted(TRANSLATIONS_DIR.glob('*/LC_MESSAGES/messages.po')):
        locale = po_path.parent.parent.name
        with po_path.open('rb') as f:
            catalog = read_po(f, locale=locale)
        mo_path = target / locale / 'LC_MESSAGES' / 'messages.mo'
        mo_path.parent.mkdir(parents=True)
        with mo_path.open('wb') as f:
            write_mo(f, catalog)
    return target


@pytest.fixture(scope='module')
def german(german_translations: Path) -> Translations:
    return Translations.load(str(german_translations), ['de'])


@pytest.fixture(scope='module')
def german_site_app(
    database, make_site_app, site: Site, german_translations: Path
) -> BycepsApp:
    app = make_site_app('de-waitlist.acmecon.test', site.id)
    babel = get_babel(app)
    babel.default_directories = [str(german_translations)]
    babel.translation_directories = [str(german_translations)]
    app.babel_instance.domain_instance.cache.clear()
    with app.app_context():
        return app


# ------------------------------------------------------------------- users


@pytest.fixture(scope='module')
def ticket_category(make_ticket_category, party):
    return make_ticket_category(
        party.id, f'Waitlist Routes Entry {uuid4().hex[:8]}'
    )


@pytest.fixture(scope='module')
def make_player(make_user, ticket_category):
    """Create a logged-in user, with a ticket unless told otherwise."""

    def _make(name='Player', *, ticket=True, locale='en'):
        user = make_user(
            f'{name}{uuid4().hex[:8]}',
            locale=Locale(locale) if locale else None,
        )
        log_in_user(user.id)
        if ticket:
            ticket_creation_service.create_ticket(
                ticket_category, user, user=user
            )
        return user

    return _make


@pytest.fixture(scope='module')
def administrator(make_admin):
    user = make_admin(
        {
            'admin.access',
            'lan_tournament.administrate',
            'lan_tournament.view',
        },
        screen_name=f'WlAdmin{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture(scope='module')
def view_only_admin(make_admin):
    user = make_admin(
        {'admin.access', 'lan_tournament.view'},
        screen_name=f'WlViewer{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(user.id)
    return user


@pytest.fixture
def sent_mails(monkeypatch):
    """Record every mail a waitlist change would send, and send none."""
    mails = []

    def record(kind):
        def _record(*args, **kwargs):
            mails.append((kind, args))

        return _record

    for name in ('send_waitlist_promoted_email', 'send_waitlist_skipped_email'):
        monkeypatch.setattr(tournament_notification_service, name, record(name))
    monkeypatch.setattr(email_service, 'enqueue_message', record('enqueue'))
    return mails


# ------------------------------------------------------------- tournaments


def _set_status(tournament, status):
    changed = tournament_service.change_status(
        tournament.id, status, ack_open_matches=True
    )
    assert changed.is_ok(), changed.unwrap_err()


def _open_tournament(party, *, max_players, **kwargs):
    created = tournament_service.create_tournament(
        party.id,
        f'Waitlist routes {uuid4().hex[:8]}',
        max_players=max_players,
        **kwargs,
    )
    assert created.is_ok(), created.unwrap_err()
    tournament, _ = created.unwrap()
    _set_status(tournament, S.REGISTRATION_OPEN)
    return tournament


def _register(tournament, user):
    joined = tournament_participant_service.join_tournament(
        tournament.id, user.id
    )
    assert joined.is_ok(), joined.unwrap_err()


def _wait(tournament, user):
    joined = SERVICE.join_waitlist(tournament.id, user.id)
    assert joined.is_ok(), joined.unwrap_err()


def _full_tournament(party, make_player, *, waiting, **kwargs):
    """Open a tournament with one place, taken, and `waiting` users queued."""
    tournament = _open_tournament(party, max_players=1, **kwargs)
    holder = make_player('Holder')
    _register(tournament, holder)
    queued = []
    for index in range(waiting):
        user = make_player(f'Wait{index}')
        _wait(tournament, user)
        queued.append(user)
    return tournament, holder, queued


def _assign_orga(make_player, tournament):
    orga = make_player('Orga', ticket=False)
    assigned = tournament_orga_service.assign_orga(
        tournament.id, orga.id, orga.id
    )
    assert assigned.is_ok(), assigned.unwrap_err()
    return orga


def _queue(tournament):
    return tournament_waitlist_repository.get_open_entries(tournament.id)


def _queued_users(tournament):
    return [entry.user_id for entry in _queue(tournament)]


def _is_participant(tournament, user) -> bool:
    found = tournament_repository.find_participant_by_user(
        tournament.id, user.id
    )
    return found is not None


def _audit(tournament, *event_types):
    entries = tournament_log_service.get_recent_entries_for_tournament(
        tournament.id, ('participant-',), limit=100
    )
    return [entry for entry in entries if entry.event_type in event_types]


def _queue_changes(tournament):
    return _audit(
        tournament,
        'participant-waitlist-prioritized',
        'participant-waitlist-removed',
    )


# ------------------------------------------------------------------ client


def _get(app, path, user=None, *, headers=EN) -> str:
    with http_client(app, user_id=None if user is None else user.id) as client:
        response = client.get(path, headers=headers)
    assert response.status_code == 200, (path, response.status_code)
    return response.get_data(as_text=True)


def _post(app, user, path, *, headers=EN, **data):
    """Return the response and the flashed messages as `(category, text)`."""
    with http_client(app, user_id=None if user is None else user.id) as client:
        response = client.post(path, data=data, headers=headers)
        with client.session_transaction() as session:
            flashes = [
                (message['category'], message['text'])
                for _, message in session.get('_flashes', [])
            ]
    return response, flashes


def _index_card(html: str, tournament) -> str:
    """Return the part of the index page that holds the tournament's card."""
    marker = f'href="{SITE}/{tournament.id}"'
    start = html.index(marker) + len(marker)
    following = re.search(rf'href="{SITE}/(?!{tournament.id}")', html[start:])
    return html[start : start + following.start() if following else None]


def _personal_card(html: str, tournament) -> str:
    start = html.index(f'data-personal-waitlist="{tournament.id}"')
    return html[start : html.index('</article>', start)]


def _orga_url(tournament, entry, verb) -> str:
    return f'{SITE}/orga/tournaments/{tournament.id}/waitlist/{entry.id}/{verb}'


def _admin_url(tournament, entry, verb) -> str:
    return f'{ADMIN}/tournaments/{tournament.id}/waitlist/{entry.id}/{verb}'


# ------------------------------------------------------------------- site


@pytest.mark.usefixtures('sent_mails')
def test_site_join_and_leave_waitlist_routes(any_site_app, party, make_player):
    app = any_site_app
    tournament = _open_tournament(party, max_players=1)
    url = f'{SITE}/{tournament.id}'
    join = f'{url}/waitlist/join'
    leave = f'{url}/waitlist/leave'
    holder = make_player('Holder')
    first, second, third = (
        make_player(n) for n in ('First', 'Second', 'Third')
    )
    no_ticket = make_player('NoTicket', ticket=False)
    _register(tournament, holder)

    joined_message = (
        f'You are on the waitlist of the tournament "{tournament.name}".'
    )
    left_message = (
        f'You have left the waitlist of the tournament "{tournament.name}".'
    )

    # The full tournament offers the waitlist, through a form to the route.
    page = _get(app, url, first)
    assert 'Join waitlist' in page
    assert f'action="{join}"' in page
    assert 'Leave waitlist' not in page

    # Nobody gets in without logging in.
    response, flashes = _post(app, None, join)
    assert response.status_code == 302
    assert '/authentication/log_in' in response.headers['Location']
    assert not [text for _, text in flashes if 'waitlist' in text]
    assert _queue(tournament) == []

    # Users line up in the order they join, and see their place. The user
    # comes from the session: a forged form field changes nothing.
    for user, place in ((first, 1), (second, 2), (third, 3)):
        response, flashes = _post(app, user, join, user_id=str(holder.id))
        assert response.status_code == 302
        assert response.headers['Location'].endswith(url)
        assert flashes == [('success', joined_message)]
        page = _get(app, url, user)
        assert f'Waitlist #{place}' in page
        assert f'action="{leave}"' in page
        assert 'Join waitlist' not in page
    assert _queued_users(tournament) == [first.id, second.id, third.id]

    # Every refusal reaches the user as a flashed message, and changes nothing.
    for user, error in (
        (first, SERVICE.WAITLIST_ALREADY_ERROR),
        (no_ticket, SERVICE.WAITLIST_TICKET_REQUIRED_ERROR),
        (holder, SERVICE.WAITLIST_ALREADY_REGISTERED_ERROR),
    ):
        response, flashes = _post(app, user, join)
        assert response.status_code == 302
        assert flashes == [
            ('danger', f'Could not join the waitlist: {error}')
        ], user.screen_name
    assert _queued_users(tournament) == [first.id, second.id, third.id]

    free = _open_tournament(party, max_players=5)
    response, flashes = _post(app, first, f'{SITE}/{free.id}/waitlist/join')
    assert flashes == [
        (
            'danger',
            f'Could not join the waitlist: {SERVICE.WAITLIST_NOT_FULL_ERROR}',
        )
    ]
    assert _queue(free) == []
    assert 'Join waitlist' not in _get(app, f'{SITE}/{free.id}', first)

    # Leaving moves everybody behind up one place.
    response, flashes = _post(app, first, leave)
    assert response.status_code == 302
    assert flashes == [('success', left_message)]
    assert _queued_users(tournament) == [second.id, third.id]
    assert 'Waitlist #1' in _get(app, url, second)
    page = _get(app, url, first)
    assert 'Join waitlist' in page
    assert 'Waitlist #' not in page

    response, flashes = _post(app, first, leave)
    assert flashes == [
        (
            'danger',
            f'Could not leave the waitlist: {SERVICE.WAITLIST_NO_ENTRY_ERROR}',
        )
    ]

    # A promotion can overtake the click: the user holds a place by now, and
    # is never told that the entry is gone.
    participant = tournament_repository.find_participant_by_user(
        tournament.id, holder.id
    )
    left = tournament_participant_service.leave_tournament(
        tournament.id, participant.id
    )
    assert left.is_ok(), left.unwrap_err()
    assert _is_participant(tournament, second)
    response, flashes = _post(app, second, leave)
    assert flashes == [('info', 'You are registered for this tournament.')]
    assert _is_participant(tournament, second)
    assert _queued_users(tournament) == [third.id]


def test_site_waitlist_routes_stay_in_the_party_and_published_tournaments(
    site_app, party, brand, make_party, make_player
):
    user = make_player('Joiner')
    other_party = make_party(
        brand, PartyID(f'waitlist-routes-{uuid4().hex[:10]}'), 'Other party'
    )
    foreign = _open_tournament(other_party, max_players=1)
    draft = tournament_service.create_tournament(
        party.id,
        f'Waitlist routes draft {uuid4().hex[:8]}',
        max_players=1,
        tournament_status=S.DRAFT,
    ).unwrap()[0]

    for verb in ('join', 'leave'):
        # Another party's tournament and a malformed id do not exist here.
        for tournament_id in (foreign.id, 'not-a-uuid'):
            response, flashes = _post(
                site_app, user, f'{SITE}/{tournament_id}/waitlist/{verb}'
            )
            assert response.status_code == 404, (verb, tournament_id)
            assert flashes == []
    assert _queue(foreign) == []

    # A draft is not open: nobody queues for it.
    response, flashes = _post(
        site_app, user, f'{SITE}/{draft.id}/waitlist/join'
    )
    assert flashes == [
        (
            'danger',
            f'Could not join the waitlist: {SERVICE.WAITLIST_NOT_OPEN_ERROR}',
        )
    ]
    assert _queue(draft) == []


def test_site_waitlist_errors_are_translated(
    german_site_app, german, party, make_player
):
    tournament, _holder, _waiting = _full_tournament(
        party, make_player, waiting=0
    )
    user = make_player('Deutsch', locale=None)
    url = f'{SITE}/{tournament.id}'
    join = f'{url}/waitlist/join'
    leave = f'{url}/waitlist/leave'

    def translated(msgid, **values):
        text = german.gettext(msgid) % values
        assert text != msgid % values, msgid
        return text

    response, flashes = _post(german_site_app, user, join, headers=DE)
    assert response.status_code == 302
    assert [category for category, _ in flashes] == ['success']
    page = _get(german_site_app, url, user, headers=DE)
    assert 'Warteliste #1' in page
    assert 'Waitlist #' not in page

    # The frame and the service message are both translated.
    response, flashes = _post(german_site_app, user, join, headers=DE)
    assert flashes == [
        (
            'danger',
            translated(
                'Could not join the waitlist: %(error)s',
                error=translated(SERVICE.WAITLIST_ALREADY_ERROR),
            ),
        )
    ]

    response, flashes = _post(german_site_app, user, leave, headers=DE)
    assert [category for category, _ in flashes] == ['success']
    response, flashes = _post(german_site_app, user, leave, headers=DE)
    assert flashes == [
        (
            'danger',
            translated(
                'Could not leave the waitlist: %(error)s',
                error=translated(SERVICE.WAITLIST_NO_ENTRY_ERROR),
            ),
        )
    ]


def test_waitlist_count_shown_on_index_and_view(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament, holder, waiting = _full_tournament(
        party, make_player, waiting=3
    )
    quiet = _open_tournament(party, max_players=5)
    team = _open_tournament(
        party, max_players=1, contestant_type=ContestantType.TEAM, max_teams=4
    )
    added = tournament_participant_service.admin_add_participant(
        team.id, make_player('TeamHolder').id
    )
    assert added.is_ok(), added.unwrap_err()
    # An individual entry of old: team tournaments take no new ones.
    tournament_waitlist_repository.create_entry_flush(
        team.id, make_player('TeamWaiter').id, datetime.now(UTC)
    )
    db.session.commit()
    outsider = make_player('Outsider')
    url = f'{SITE}/{tournament.id}'

    for viewer in (None, outsider, holder, waiting[0]):
        index = _get(app, f'{SITE}/', viewer)
        assert re.search(
            r'tournament-waiting">3 waiting</div>',
            _index_card(index, tournament),
        ), viewer
        assert '<p class="ov-cap__wait">3 waiting</p>' in _get(app, url, viewer)

        # Nothing is shown where nobody waits.
        assert 'waiting' not in _index_card(index, quiet)
        assert 'ov-cap__wait' not in _get(app, f'{SITE}/{quiet.id}', viewer)

        # A team tournament counts players, not teams, on its page.
        assert 'tournament-waiting">1 waiting</div>' in _index_card(index, team)
        assert '<p class="ov-cap__wait">1 Players waiting</p>' in _get(
            app, f'{SITE}/{team.id}', viewer
        )

    # The count follows the queue.
    left = SERVICE.leave_waitlist(tournament.id, waiting[0].id)
    assert left.is_ok(), left.unwrap_err()
    assert '<p class="ov-cap__wait">2 waiting</p>' in _get(app, url)
    assert 'tournament-waiting">2 waiting</div>' in _index_card(
        _get(app, f'{SITE}/'), tournament
    )
    for user in waiting[1:]:
        assert SERVICE.leave_waitlist(tournament.id, user.id).is_ok()
    assert 'ov-cap__wait' not in _get(app, url)
    assert 'waiting' not in _index_card(_get(app, f'{SITE}/'), tournament)


def test_expired_entry_notice_on_tournament_page(
    any_site_app, party, make_player, sent_mails
):
    app = any_site_app
    started, holder, (waiting, withdrawn) = _full_tournament(
        party, make_player, waiting=2
    )
    cancelled, _holder, (cancelled_waiting,) = _full_tournament(
        party, make_player, waiting=1
    )
    outsider = make_player('Outsider')
    assert SERVICE.leave_waitlist(started.id, withdrawn.id).is_ok()
    started_notice = 'Your waitlist place ended when the tournament started.'
    cancelled_notice = (
        'Your waitlist place ended when the tournament was cancelled.'
    )
    assert started_notice not in _get(app, f'{SITE}/{started.id}', waiting)

    _set_status(started, S.REGISTRATION_CLOSED)
    _set_status(started, S.ONGOING)
    _set_status(cancelled, S.CANCELLED)

    for tournament, user, notice in (
        (started, waiting, started_notice),
        (cancelled, cancelled_waiting, cancelled_notice),
    ):
        entry = tournament_waitlist_repository.find_latest_closed_entry_by_user(
            tournament.id, user.id
        )
        assert entry.close_reason == WaitlistCloseReason.EXPIRED
        page = _get(app, f'{SITE}/{tournament.id}', user)
        assert notice in page
        assert 'Waitlist #' not in page
        assert 'Join waitlist' not in page

        # Only the user whose place ended is told.
        for other in (None, outsider, holder, withdrawn):
            assert notice not in _get(app, f'{SITE}/{tournament.id}', other)

        # The tournament page is the only place that says so.
        for path in (f'{SITE}/', f'{SITE}/mine'):
            page = _get(app, path, user)
            assert notice not in page
            assert f'data-personal-waitlist="{tournament.id}"' not in page

    assert sent_mails == []


def test_waitlist_shown_in_my_tournaments(any_site_app, party, make_player):
    app = any_site_app
    main, _holder, (ahead, user) = _full_tournament(
        party, make_player, waiting=2
    )
    fun, _fun_holder, _ = _full_tournament(
        party, make_player, waiting=0, category=TournamentCategory.FUN
    )
    _wait(fun, user)
    newcomer = make_player('Newcomer', ticket=False)

    page = _get(app, f'{SITE}/mine', user)
    assert 'Waitlist #2' in _personal_card(page, main)
    assert 'Waitlist #1' in _personal_card(page, fun)
    assert 'You are not participating in any tournaments' not in page
    assert 'Waitlist #1' in _personal_card(
        _get(app, f'{SITE}/mine', ahead), main
    )
    assert f'data-personal-waitlist="{fun.id}"' not in _get(
        app, f'{SITE}/mine', ahead
    )

    # Somebody without an entry sees none.
    page = _get(app, f'{SITE}/mine', newcomer)
    assert 'data-personal-waitlist' not in page
    assert 'You are not participating in any tournaments' in page

    # The category filter hides the cards of other categories.
    page = _get(app, f'{SITE}/mine?category=FUN', user)
    assert f'data-personal-waitlist="{fun.id}"' in page
    assert f'data-personal-waitlist="{main.id}"' not in page
    page = _get(app, f'{SITE}/mine?category=STAGE', user)
    assert 'data-personal-waitlist' not in page
    assert 'You are not participating in any tournaments' not in page

    # The place moves with the queue, and the card goes with the entry.
    assert SERVICE.leave_waitlist(main.id, ahead.id).is_ok()
    assert 'Waitlist #1' in _personal_card(
        _get(app, f'{SITE}/mine', user), main
    )
    assert SERVICE.leave_waitlist(main.id, user.id).is_ok()
    assert f'data-personal-waitlist="{main.id}"' not in _get(
        app, f'{SITE}/mine', user
    )

    # The supervised overview shares the template, and has no waitlist.
    assert _get(app, f'{SITE}/supervised', user)


def test_waitlist_place_shown_in_german_in_my_tournaments(
    german_site_app, party, make_player
):
    tournament, _holder, (_ahead, user) = _full_tournament(
        party, make_player, waiting=2
    )
    german_user = make_player('Deutsch', locale=None)
    _wait(tournament, german_user)

    page = _get(german_site_app, f'{SITE}/mine', german_user, headers=DE)
    assert 'Warteliste #3' in _personal_card(page, tournament)
    assert 'Waitlist #' not in page


# ------------------------------------------------------------------ admin


def test_admin_promote_requires_administrate(
    admin_app, party, make_player, administrator, view_only_admin
):
    assert admin_app.jinja_env.undefined is StrictUndefined
    tournament, _holder, (first, second, third) = _full_tournament(
        party, make_player, waiting=3
    )
    first_entry, second_entry, third_entry = queue = _queue(tournament)
    page_url = f'{ADMIN}/tournaments/{tournament.id}/participants'

    # Viewing the tournament is not enough, and nobody gets in unauthenticated.
    assert first.screen_name in _get(admin_app, page_url, view_only_admin)
    for verb in ('prioritize', 'remove'):
        for actor in (view_only_admin, None):
            response, flashes = _post(
                admin_app,
                actor,
                _admin_url(tournament, first_entry, verb),
                reason='Not allowed',
            )
            assert response.status_code == 403, (verb, actor)
            assert flashes == []
    assert _queue(tournament) == queue
    assert _queue_changes(tournament) == []

    # The page lists the queue in order, and every control posts to its route.
    page = _get(admin_app, page_url, administrator)
    names = [user.screen_name for user in (first, second, third)]
    assert [page.index(name) for name in names] == sorted(
        page.index(name) for name in names
    )
    assert 'Prioritized' not in page
    for entry in queue:
        base = (
            f'/lan-tournaments/tournaments/{tournament.id}/waitlist/{entry.id}'
        )
        assert f'action="{base}/prioritize"' in page
        assert f'formaction="{base}/remove"' in page

    # The administrator moves the last user to the head of the queue.
    response, flashes = _post(
        admin_app,
        administrator,
        _admin_url(tournament, third_entry, 'prioritize'),
        reason='  Needs a seat  ',
    )
    assert response.status_code == 302
    assert response.headers['Location'].endswith(
        f'/lan-tournaments/tournaments/{tournament.id}/participants'
    )
    assert flashes == [
        ('success', 'Waitlist entry has been moved to the head of the queue.')
    ]
    assert _queued_users(tournament) == [third.id, first.id, second.id]
    [logged] = _audit(tournament, 'participant-waitlist-prioritized')
    assert logged.initiator_id == administrator.id
    assert logged.data['entry_id'] == str(third_entry.id)
    assert logged.data['reason'] == 'Needs a seat'
    assert _get(admin_app, page_url, administrator).count('>Prioritized<') == 1

    # ... and takes another off the waitlist.
    response, flashes = _post(
        admin_app,
        administrator,
        _admin_url(tournament, second_entry, 'remove'),
        reason='Left the party',
    )
    assert response.status_code == 302
    assert flashes == [('success', 'Waitlist entry has been removed.')]
    assert _queued_users(tournament) == [third.id, first.id]
    [logged] = _audit(tournament, 'participant-waitlist-removed')
    assert logged.initiator_id == administrator.id
    assert logged.data['reason'] == 'Left the party'
    removed = tournament_waitlist_repository.find_latest_closed_entry_by_user(
        tournament.id, second.id
    )
    assert removed.close_reason == WaitlistCloseReason.REMOVED
    assert removed.closed_by == administrator.id


def test_admin_waitlist_routes_validate_the_reason_and_the_ids(
    admin_app, party, make_player, administrator
):
    tournament, _holder, _waiting = _full_tournament(
        party, make_player, waiting=2
    )
    foreign, _foreign_holder, _foreign_waiting = _full_tournament(
        party, make_player, waiting=1
    )
    queue, foreign_queue = _queue(tournament), _queue(foreign)
    entry, foreign_entry = queue[0], foreign_queue[0]
    messages = {
        'prioritize': 'Could not move the waitlist entry: %s',
        'remove': 'Could not remove the waitlist entry: %s',
    }

    for verb, message in messages.items():
        path = _admin_url(tournament, entry, verb)

        # The reason is required, trimmed and bounded.
        for reason in ('', '   '):
            response, flashes = _post(
                admin_app, administrator, path, reason=reason
            )
            assert response.status_code == 302
            assert [category for category, _ in flashes] == ['danger']
            assert SERVICE.WAITLIST_REASON_REQUIRED_ERROR in flashes[0][1]
        response, flashes = _post(
            admin_app, administrator, path, reason='x' * 2001
        )
        assert [category for category, _ in flashes] == ['danger']
        assert '2000' in flashes[0][1]
        response, flashes = _post(admin_app, administrator, path)
        assert [category for category, _ in flashes] == ['danger']
        assert SERVICE.WAITLIST_REASON_REQUIRED_ERROR in flashes[0][1]

        # An entry of another tournament is not found under this URL.
        response, flashes = _post(
            admin_app,
            administrator,
            _admin_url(tournament, foreign_entry, verb),
            reason='Wrong tournament',
        )
        assert response.status_code == 302
        assert flashes == [
            ('danger', message % SERVICE.WAITLIST_NO_ENTRY_ERROR)
        ]

        # A malformed id is a 404, and the routes accept nothing but POST.
        response, _ = _post(
            admin_app,
            administrator,
            f'{ADMIN}/tournaments/{tournament.id}/waitlist/not-a-uuid/{verb}',
            reason='Malformed',
        )
        assert response.status_code == 404
        with http_client(admin_app, user_id=administrator.id) as client:
            assert client.get(path).status_code == 405

    assert _queue(tournament) == queue
    assert _queue(foreign) == foreign_queue
    assert _queue_changes(tournament) == []
    assert _queue_changes(foreign) == []


# ------------------------------------------------------------------- orga


def test_orga_prioritize_requires_scoped_orga(site_app, party, make_player):
    tournament, _holder, waiting = _full_tournament(
        party, make_player, waiting=3
    )
    other, _other_holder, _other_waiting = _full_tournament(
        party, make_player, waiting=1
    )
    orga = _assign_orga(make_player, tournament)
    other_orga = _assign_orga(make_player, other)
    outsider = make_player('Outsider', ticket=False)
    queue = _queue(tournament)
    last = queue[-1]

    # A plain user, the orga of another tournament and the waiting user
    # themself are refused, and so is anybody who is not logged in.
    for verb in ('prioritize', 'remove'):
        path = _orga_url(tournament, last, verb)
        for actor in (outsider, other_orga, waiting[-1]):
            response, flashes = _post(site_app, actor, path, reason='Not mine')
            assert response.status_code == 403, (verb, actor.screen_name)
            assert flashes == []
        response, flashes = _post(site_app, None, path, reason='Anonymous')
        assert response.status_code == 302
        assert '/authentication/log_in' in response.headers['Location']
        assert not [text for _, text in flashes if 'waitlist' in text]
    assert _queue(tournament) == queue
    assert _queue_changes(tournament) == []

    # The orga of the tournament may.
    response, flashes = _post(
        site_app,
        orga,
        _orga_url(tournament, last, 'prioritize'),
        reason='  Called ahead  ',
    )
    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'{SITE}/{tournament.id}')
    assert flashes == [
        ('success', 'Waitlist entry has been moved to the head of the queue.')
    ]
    assert _queued_users(tournament) == [
        waiting[2].id,
        waiting[0].id,
        waiting[1].id,
    ]
    [logged] = _audit(tournament, 'participant-waitlist-prioritized')
    assert logged.initiator_id == orga.id
    assert logged.data['reason'] == 'Called ahead'
    assert _queue(tournament)[0].prioritized_by == orga.id

    response, flashes = _post(
        site_app,
        orga,
        _orga_url(tournament, queue[1], 'remove'),
        reason='No show',
    )
    assert flashes == [('success', 'Waitlist entry has been removed.')]
    assert _queued_users(tournament) == [waiting[2].id, waiting[0].id]
    [logged] = _audit(tournament, 'participant-waitlist-removed')
    assert logged.initiator_id == orga.id
    assert logged.data['reason'] == 'No show'

    # The other tournament did not notice.
    assert _queue_changes(other) == []


@pytest.mark.parametrize(
    ('verb', 'message'),
    [
        (
            'prioritize',
            'Could not move the waitlist entry: '
            + SERVICE.WAITLIST_NO_ENTRY_ERROR,
        ),
        (
            'remove',
            'Could not remove the waitlist entry: '
            + SERVICE.WAITLIST_NO_ENTRY_ERROR,
        ),
    ],
    ids=['prioritize', 'remove'],
)
def test_orga_of_other_tournament_cannot_act_on_entry(
    site_app, party, make_player, verb, message
):
    own, _own_holder, _own_waiting = _full_tournament(
        party, make_player, waiting=2
    )
    foreign, _foreign_holder, _foreign_waiting = _full_tournament(
        party, make_player, waiting=2
    )
    orga = _assign_orga(make_player, own)
    own_queue, foreign_queue = _queue(own), _queue(foreign)
    foreign_entry = foreign_queue[1]

    # The orga owns the URL's tournament, but not the entry's.
    response, flashes = _post(
        site_app,
        orga,
        _orga_url(own, foreign_entry, verb),
        reason='Probing another tournament',
    )

    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'{SITE}/{own.id}')
    assert flashes == [('danger', message)]
    assert _queue(foreign) == foreign_queue
    assert _queue(own) == own_queue
    assert _queue_changes(foreign) == []
    assert _queue_changes(own) == []

    # Nor can they use the other tournament's URL for it.
    response, flashes = _post(
        site_app,
        orga,
        _orga_url(foreign, foreign_entry, verb),
        reason='Probing another tournament',
    )
    assert response.status_code == 403
    assert flashes == []
    assert _queue(foreign) == foreign_queue
    assert _queue_changes(foreign) == []


def test_orga_waitlist_routes_validate_the_reason_and_the_ids(
    site_app, party, make_player
):
    tournament, _holder, _waiting = _full_tournament(
        party, make_player, waiting=2
    )
    orga = _assign_orga(make_player, tournament)
    queue = _queue(tournament)

    for verb in ('prioritize', 'remove'):
        path = _orga_url(tournament, queue[1], verb)

        for data in ({}, {'reason': ''}, {'reason': '   '}):
            response, flashes = _post(site_app, orga, path, **data)
            assert response.status_code == 302
            assert [category for category, _ in flashes] == ['danger']
            assert SERVICE.WAITLIST_REASON_REQUIRED_ERROR in flashes[0][1]
        for reason in ('x' * 2001, 'a\x00b'):
            response, flashes = _post(site_app, orga, path, reason=reason)
            assert [category for category, _ in flashes] == ['danger']

        # A malformed id is a 404, and the routes accept nothing but POST.
        for malformed in (
            f'{SITE}/orga/tournaments/{tournament.id}/waitlist/not-a-uuid/{verb}',
            f'{SITE}/orga/tournaments/not-a-uuid/waitlist/{queue[1].id}/{verb}',
        ):
            response, _ = _post(site_app, orga, malformed, reason='Malformed')
            assert response.status_code == 404
        with http_client(site_app, user_id=orga.id) as client:
            assert client.get(path).status_code in (404, 405)

    assert _queue(tournament) == queue
    assert _queue_changes(tournament) == []


def test_orga_waitlist_panel_posts_to_the_orga_routes(
    any_site_app, party, make_player
):
    app = any_site_app
    tournament, _holder, waiting = _full_tournament(
        party, make_player, waiting=3
    )
    orga = _assign_orga(make_player, tournament)
    outsider = make_player('Outsider')
    queue = _queue(tournament)
    url = f'{SITE}/{tournament.id}'

    # Orgas get the panel; nobody else does.
    for viewer in (None, outsider, waiting[0]):
        page = _get(app, url, viewer)
        assert 'orga-waitlist' not in page
        assert '/waitlist/' + str(queue[0].id) not in page

    page = _get(app, url, orga)
    panel = page[page.index('id="orga-waitlist"') :]
    controls = [
        (kind, target)
        for kind, target in re.findall(r'\b(form)?action="([^"]+)"', panel)
        if target.startswith(f'{SITE}/orga/tournaments/{tournament.id}/')
    ]
    assert controls == [
        pair
        for entry in queue
        for pair in (
            ('', _orga_url(tournament, entry, 'prioritize')),
            ('form', _orga_url(tournament, entry, 'remove')),
        )
    ]
    for user in waiting:
        assert user.screen_name in panel
    assert [panel.index(user.screen_name) for user in waiting] == sorted(
        panel.index(user.screen_name) for user in waiting
    )

    # The rendered controls do what their labels say. They come in pairs,
    # prioritize then remove, one pair per entry in queue order.
    (_, remove_first), (_, prioritize_last) = controls[1], controls[4]
    response, _ = _post(app, orga, prioritize_last, reason='Page click')
    assert response.status_code == 302
    assert _queued_users(tournament) == [
        waiting[2].id,
        waiting[0].id,
        waiting[1].id,
    ]
    response, _ = _post(app, orga, remove_first, reason='Page click')
    assert response.status_code == 302
    assert _queued_users(tournament) == [waiting[2].id, waiting[1].id]


# -------------------------------------------------------------------- hints


COIN_HINT = 'The waitlist skips you until enough coins are free.'


@pytest.fixture
def coins(party, administrator):
    """Set the party's coins, and switch them off again afterwards."""

    def _set(default, *, enabled=True):
        current = tournament_coin_repository.find_settings(party.id)
        changed = tournament_coin_service.set_party_coin_settings(
            party.id,
            enabled=enabled,
            default_coins=default,
            expected_revision=0 if current is None else current.revision,
            confirm_overbook=True,
            initiator=administrator,
        )
        assert changed.is_ok(), changed.unwrap_err()

    yield _set
    _set(0, enabled=False)


@pytest.mark.usefixtures('sent_mails')
def test_site_waitlist_warns_a_user_without_enough_coins(
    any_site_app, party, make_player, coins
):
    app = any_site_app
    coins(10)
    tournament, _, (waiting,) = _full_tournament(
        party, make_player, waiting=1, coin_cost=3
    )
    newcomer = make_player('Newcomer')
    url = f'{SITE}/{tournament.id}'
    pages = {'join': (newcomer, 'Join waitlist'), 'wait': (waiting, '#1')}

    for user, marker in pages.values():
        page = _get(app, url, user)
        assert marker in page
        assert COIN_HINT not in page

    coins(2)
    for user, marker in pages.values():
        page = _get(app, url, user)
        assert marker in page
        assert page.count(COIN_HINT) == 1

    coins(2, enabled=False)
    for user, _ in pages.values():
        assert COIN_HINT not in _get(app, url, user)


@pytest.mark.parametrize(
    ('reason', 'english', 'german_text'),
    [
        (
            SERVICE.SKIP_NO_COINS,
            'Not enough free coins.',
            'Nicht genügend freie Coins.',
        ),
        (
            SERVICE.SKIP_NO_TICKET,
            'No valid ticket for this party.',
            'Kein gültiges Ticket für diese Party.',
        ),
        (
            SERVICE.SKIP_ACCOUNT_INACTIVE,
            'The account is not active.',
            'Das Konto ist nicht aktiv.',
        ),
        (
            SERVICE.SKIP_HELD_ORIGINAL,
            'The user was substituted out and may still return.',
            'Der Nutzer wurde ausgewechselt und kann noch zurückkehren.',
        ),
        (
            'Not checked in at the party.',
            'Not checked in at the party.',
            'Nicht auf der Party eingecheckt.',
        ),
        (
            'A member of the team is not checked in at the party.',
            'A member of the team is not checked in at the party.',
            'Ein Teammitglied ist nicht auf der Party eingecheckt.',
        ),
    ],
)
@pytest.mark.usefixtures('sent_mails')
def test_queues_show_why_an_entry_was_skipped(
    german_site_app,
    admin_app,
    party,
    make_player,
    make_admin,
    reason,
    english,
    german_text,
):
    tournament, _, (waiting,) = _full_tournament(party, make_player, waiting=1)
    orga = make_player('OrgaDe', ticket=False, locale='de')
    assigned = tournament_orga_service.assign_orga(
        tournament.id, orga.id, orga.id
    )
    assert assigned.is_ok(), assigned.unwrap_err()
    administrator = make_admin(
        {'admin.access', 'lan_tournament.view'},
        screen_name=f'WlSkip{uuid4().hex[:8]}',
        locale=Locale('en'),
    )
    log_in_user(administrator.id)
    site_url = f'{SITE}/{tournament.id}'
    admin_url = f'{ADMIN}/tournaments/{tournament.id}/participants'
    assert 'übersprungen' not in _get(german_site_app, site_url, orga)
    assert 'Last skipped' not in _get(admin_app, admin_url, administrator)

    (entry,) = _queue(tournament)
    tournament_waitlist_repository.set_entry_skip_flush(
        entry.id, reason=reason, at=datetime.now(UTC)
    )
    db.session.commit()

    page = _get(german_site_app, site_url, orga, headers=DE)
    assert 'Zuletzt übersprungen am ' in page
    assert german_text in page
    page = _get(admin_app, admin_url, administrator)
    assert 'Last skipped on ' in page
    assert english in page
