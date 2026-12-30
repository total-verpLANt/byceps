from html.parser import HTMLParser

from flask_babel import force_locale, get_locale, gettext
import pytest

from byceps.services.menu_card import menu_card_service
from byceps.services.menu_card.blueprints.admin import editor_views
from byceps.util.templating import load_template

from tests.helpers import log_in_user


BASE_URL = 'http://admin.acmecon.test/menu-cards'


@pytest.fixture()
def card(menu_party, make_card):
    return make_card(menu_party, template_key='catering')


@pytest.fixture()
def published_card(card):
    menu_card_service.set_published(card.id, True).unwrap()
    return card


def test_editor_shows_the_code_of_a_published_menu(
    menu_admin_client, admin_app, published_card
):
    card = published_card

    elements = _get_editor_elements(menu_admin_client, card)

    path = f'/data/parties/{card.party_id}/menus/{card.slug}.svg'
    [image] = _parse_codes(elements)
    assert _parse_codes(elements, 'mce-embed') == [image]
    assert image == {
        'src': path,
        'alt': _in_german(admin_app, 'Menu %(title)s', title='Bar'),
        'style': 'max-width: 100%',
    }
    links = [a.get('href') for tag, a in elements if tag == 'a']
    assert links.count(path) == 2
    assert [b['data-mca-copy'] for b in _find_copy_buttons(elements)] == [
        'mce-image-1',
        'mce-embed-1',
    ]
    assert _count_duplicate_ids(elements) == 0
    assert not _has_write_button(elements, card)


def test_editor_names_each_page_of_a_long_menu(
    menu_admin_client, admin_app, published_card, monkeypatch
):
    monkeypatch.setitem(
        editor_views._PREVIEWS,
        'poster',
        _repeat_pages(editor_views._PREVIEWS['poster'], 3),
    )

    elements = _get_editor_elements(menu_admin_client, published_card)

    base = (
        f'/data/parties/{published_card.party_id}/menus/{published_card.slug}'
    )
    menu = _in_german(admin_app, 'Menu %(title)s', title='Bar')
    pages = [
        _in_german(
            admin_app, 'Page %(number)s of %(count)s', number=number, count=3
        )
        for number in (1, 2, 3)
    ]
    assert [(i['src'], i['alt']) for i in _parse_codes(elements)] == [
        (f'{base}.svg', f'{menu}, {pages[0]}'),
        (f'{base}_2.svg', f'{menu}, {pages[1]}'),
        (f'{base}_3.svg', f'{menu}, {pages[2]}'),
    ]
    assert _parse_codes(elements, 'mce-embed') == _parse_codes(elements)
    assert [b['data-mca-copy'] for b in _find_copy_buttons(elements)] == [
        f'{prefix}-{number}'
        for prefix in ('mce-image', 'mce-embed')
        for number in (1, 2, 3)
    ]
    assert _count_duplicate_ids(elements) == 0


def test_editor_shows_no_code_for_a_draft(menu_admin_client, card):
    elements = _get_editor_elements(menu_admin_client, card)

    assert _parse_codes(elements) == []
    assert _find_copy_buttons(elements) == []
    assert not _has_write_button(elements, card)


def test_the_alternative_text_is_built_in_german(
    menu_admin_client, published_card, monkeypatch
):
    locales = []

    def record(msgid, **variables):
        if msgid == 'Menu %(title)s':
            locales.append(str(get_locale()))
        return gettext(msgid, **variables)

    monkeypatch.setattr(editor_views, 'gettext', record)

    _get_editor_elements(menu_admin_client, published_card)

    assert locales == ['de']


def test_title_in_the_code_is_escaped(
    menu_admin_client, admin_app, menu_party, make_card
):
    title = 'A "B" <i> & onerror=x'
    card = make_card(menu_party, title, 'catering')
    menu_card_service.set_published(card.id, True).unwrap()

    elements = _get_editor_elements(menu_admin_client, card)

    [image] = _parse_codes(elements)
    assert set(image) == {'src', 'alt', 'style'}
    assert image['alt'] == _in_german(admin_app, 'Menu %(title)s', title=title)
    assert title in image['alt']


def test_code_is_safe_in_a_page_that_is_rendered_as_a_template(
    menu_admin_client, admin_app, menu_party, make_card
):
    title = '{{ 7 * 7 }} {% raw %} {# x'
    card = make_card(menu_party, title, 'catering')
    menu_card_service.set_published(card.id, True).unwrap()

    elements = _get_editor_elements(menu_admin_client, card)

    code, dialog_code = [
        attrs['text']
        for tag, attrs in elements
        if attrs.get('class') == 'mce-image-code'
    ]
    assert dialog_code == code
    with admin_app.app_context():
        assert load_template(code).render() == code
    [image] = _parse_codes(elements)
    assert title in image['alt']


def test_missing_file_is_reported_and_can_be_written_again(
    menu_admin_client, published_card, menu_image_dir
):
    card = published_card
    file = menu_image_dir(card.party_id) / f'{card.slug}.svg'
    file.unlink()

    elements = _get_editor_elements(menu_admin_client, card)

    assert _has_alert(elements)
    assert _has_write_button(elements, card)
    assert _is_notice_always_visible(elements)

    response = menu_admin_client.post(f'{BASE_URL}/{card.id}/images')

    assert response.status_code == 302
    assert response.location.endswith(f'/menu-cards/{card.id}')
    assert file.is_file()
    elements = _get_editor_elements(menu_admin_client, card)
    assert not _has_alert(elements)
    assert not _has_write_button(elements, card)


def test_leftover_file_of_a_draft_is_reported_and_removed(
    menu_admin_client, card, menu_image_dir
):
    directory = menu_image_dir(card.party_id)
    directory.mkdir(parents=True)
    file = directory / f'{card.slug}.svg'
    file.write_text('<svg/>')

    elements = _get_editor_elements(menu_admin_client, card)

    assert _has_alert(elements)
    assert _has_write_button(elements, card)
    assert _is_notice_always_visible(elements)
    assert _parse_codes(elements) == []

    menu_admin_client.post(f'{BASE_URL}/{card.id}/images')

    assert not file.exists()


def test_unreadable_folder_shows_the_image_as_outdated(
    menu_admin_client, published_card, monkeypatch
):
    def find_state(card, page_count):
        raise PermissionError('menus')

    monkeypatch.setattr(editor_views, 'find_state', find_state)

    elements = _get_editor_elements(menu_admin_client, published_card)

    assert _has_alert(elements)
    assert _has_write_button(elements, published_card)


def test_writing_again_needs_the_permission(
    make_client, admin_app, make_admin, published_card, menu_image_dir
):
    card = published_card
    file = menu_image_dir(card.party_id) / f'{card.slug}.svg'
    file.unlink()
    admin = make_admin({'admin.access'})
    log_in_user(admin.id)
    client = make_client(admin_app, user_id=admin.id)

    response = client.post(f'{BASE_URL}/{card.id}/images')

    assert response.status_code == 403
    assert not file.exists()


def _in_german(app, msgid, **variables) -> str:
    with app.test_request_context(), force_locale('de'):
        return gettext(msgid, **variables)


class _ElementCollector(HTMLParser):
    """Collect elements, text areas with their text, and what hides them."""

    def __init__(self):
        super().__init__()
        self.elements = []
        self._hiding = []
        self._text_area = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        attrs['hidden_in'] = tuple(self._hiding)
        self.elements.append((tag, attrs))
        if tag in ('details', 'dialog'):
            self._hiding.append(tag)
        elif tag == 'textarea':
            attrs['text'] = ''
            self._text_area = attrs

    def handle_endtag(self, tag):
        if tag in ('details', 'dialog'):
            self._hiding.pop()
        elif tag == 'textarea':
            self._text_area = None

    def handle_data(self, data):
        if self._text_area is not None:
            self._text_area['text'] += data


def _parse(html: str) -> list[tuple[str, dict]]:
    collector = _ElementCollector()
    collector.feed(html)
    return collector.elements


def _get_editor_elements(client, card) -> list[tuple[str, dict]]:
    response = client.get(f'{BASE_URL}/{card.id}')
    assert response.status_code == 200
    return _parse(response.get_data(as_text=True))


def _parse_codes(elements, prefix='mce-image') -> list[dict]:
    """Return the attributes of the image tag in each code field."""
    codes = [
        attrs['text']
        for tag, attrs in elements
        if tag == 'textarea' and attrs.get('id', '').startswith(f'{prefix}-')
    ]
    images = []
    for code in codes:
        [(tag, attrs)] = _parse(code)
        assert tag == 'img'
        del attrs['hidden_in']
        images.append(attrs)
    return images


def _find_copy_buttons(elements) -> list[dict]:
    return [attrs for _, attrs in elements if 'data-mca-copy' in attrs]


def _count_duplicate_ids(elements) -> int:
    ids = [attrs['id'] for _, attrs in elements if 'id' in attrs]
    return len(ids) - len(set(ids))


def _is_notice_always_visible(elements) -> bool:
    notice = [
        attrs
        for tag, attrs in elements
        if attrs.get('role') == 'alert'
        or (tag == 'form' and attrs.get('action', '').endswith('/images'))
    ]
    return len(notice) == 2 and all(not a['hidden_in'] for a in notice)


def _has_alert(elements) -> bool:
    return any(attrs.get('role') == 'alert' for _, attrs in elements)


def _has_write_button(elements, card) -> bool:
    return any(
        attrs.get('action', '').endswith(f'/menu-cards/{card.id}/images')
        for tag, attrs in elements
        if tag == 'form'
    )


def _repeat_pages(build, count):
    return lambda card: build(card)[:1] * count
