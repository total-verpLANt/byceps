"""
byceps.services.menu_card.blueprints.admin.editor_views
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
"""

from itertools import chain, zip_longest
import re
from uuid import UUID

from flask import abort, render_template, request
from flask_babel import force_locale, gettext
from markupsafe import Markup
import structlog

from byceps.services.menu_card import (
    menu_card_domain_service as rules,
    menu_card_repository,
    menu_card_service,
)
from byceps.services.menu_card.menu_card_image_service import (
    find_state,
    get_image_paths,
    ImageState,
    sync_images,
)
from byceps.services.menu_card.menu_card_layout_service import (
    LayoutProblem,
    LayoutProblemKind,
)
from byceps.services.menu_card.menu_card_page_service import (
    build_landscape_pages,
    build_portrait_pages,
    build_poster_pages,
    MenuPage,
)
from byceps.services.menu_card.models import (
    MenuCard,
    MenuCardTheme,
    MenuItem,
    MenuItemID,
    MenuSection,
    MenuSectionIcon,
    MenuSectionID,
    MenuSectionKind,
)
from byceps.util.framework.flash import flash_error, flash_success
from byceps.util.result import Err, Ok
from byceps.util.views import permission_required, redirect_to

from .views import (
    _describe_last_change,
    _find_server_name,
    _get_card_or_404,
    _get_party_or_404,
    blueprint,
)


log = structlog.get_logger()


_UNKNOWN_CHOICE_ERROR = 'Choose a value from the list.'
_CODE_NUMBER_PATTERN = re.compile(r'[0-9]{1,2}')
_POSITION_PATTERN = re.compile(r'[0-9]{1,2}')
_PREVIEWS = {
    'poster': build_poster_pages,
    'landscape': build_landscape_pages,
    'portrait': build_portrait_pages,
}
_SPARE_CODE_ROWS = 3
_QUOTED_TEXT_LENGTH = 28


@blueprint.get('/<uuid:card_id>')
@permission_required('menu_card.administrate')
def edit(card_id):
    """Show the editor of a menu."""
    card = _get_card_or_404(card_id)

    open_form = None
    values = None
    if (arg := request.args.get('item')) is not None:
        _, item = _get_item_of_card_or_404(card, arg)
        open_form = ('item', item.id)
        values = _item_values(item)
    elif (arg := request.args.get('section')) is not None:
        section = _get_section_of_card_or_404(card, arg)
        open_form = ('section', section.id)
        values = _section_values(section)
    elif (arg := request.args.get('add')) is not None:
        if arg == 'section':
            open_form = ('new_section', None)
            values = _section_values(None)
        else:
            section = _get_section_of_card_or_404(card, arg)
            open_form = ('new_item', section.id)
            values = _item_values(None)

    section_to_delete = None
    if (arg := request.args.get('delete_section')) is not None:
        section_to_delete = _get_section_of_card_or_404(card, arg)

    return _render_editor(
        card,
        open_form=open_form,
        values=values,
        section_to_delete=section_to_delete,
    )


@blueprint.post('/<uuid:card_id>/head')
@permission_required('menu_card.administrate')
def update_head(card_id):
    """Update the head of a menu."""
    card = _get_card_or_404(card_id)

    values = {
        name: request.form.get(name, '')
        for name in ('title', 'ribbon_text', 'theme', 'notice')
    }
    values['compact_header'] = 'compact_header' in request.form
    values['legend_for_extras'] = 'legend_for_extras' in request.form

    errors = _check_texts(
        values,
        ('title', rules.MAX_TITLE_LENGTH, True),
        ('ribbon_text', rules.MAX_RIBBON_TEXT_LENGTH, False),
        ('notice', rules.MAX_NOTICE_LENGTH, False),
    )
    theme = _parse_enum(MenuCardTheme, values['theme'])
    if theme is None:
        errors['theme'] = gettext(_UNKNOWN_CHOICE_ERROR)

    if errors:
        return _render_editor(
            card,
            tab='head',
            head_values=values,
            head_errors=errors,
            loaded=request.form.get('loaded'),
        )

    match menu_card_service.update_head(
        card.id,
        title=values['title'],
        ribbon_text=values['ribbon_text'],
        theme=theme,
        compact_header=values['compact_header'],
        legend_for_extras=values['legend_for_extras'],
        notice=values['notice'],
        loaded=request.form.get('loaded'),
    ):
        case Ok(_):
            flash_success(gettext('The changes have been saved.'))
            return redirect_to('.edit', card_id=card.id, tab='head')
        case Err(error):
            card, loaded = _reload_if_stale(card, error)
            return _render_editor(
                card,
                tab='head',
                head_values=values,
                head_error=gettext(error),
                loaded=loaded,
            )


@blueprint.get('/<uuid:card_id>/codes')
@permission_required('menu_card.administrate')
def codes(card_id):
    """Show the code legend."""
    card = _get_card_or_404(card_id)

    rows = [(str(entry.code), entry.text) for entry in card.codes]

    return _render_editor(card, tab='codes', code_rows=rows)


@blueprint.post('/<uuid:card_id>/codes')
@permission_required('menu_card.administrate')
def update_codes(card_id):
    """Update the code legend."""
    card = _get_card_or_404(card_id)

    rows = [
        (number.strip(), text)
        for number, text in zip_longest(
            request.form.getlist('code'),
            request.form.getlist('text'),
            fillvalue='',
        )
        if number.strip() or text.strip()
    ]

    entries = []
    errors = {}
    seen = set()
    for index, (number, text) in enumerate(rows):
        code = None
        if _CODE_NUMBER_PATTERN.fullmatch(number):
            code = int(number)

        if code is None or code < menu_card_service.MIN_CODE:
            errors[index, 'code'] = gettext(
                menu_card_service.CODE_OUT_OF_RANGE_ERROR
            )
        elif code in seen:
            errors[index, 'code'] = gettext(
                menu_card_service.DUPLICATE_CODE_ERROR
            )
        seen.add(code)

        cleaned = rules.clean_text(
            text, rules.MAX_CODE_TEXT_LENGTH, required=True
        )
        if cleaned.is_err():
            errors[index, 'text'] = gettext(cleaned.unwrap_err())

        entries.append((code, text))

    if errors:
        return _render_editor(
            card,
            tab='codes',
            code_rows=rows,
            code_errors=errors,
            loaded=request.form.get('loaded'),
        )

    match menu_card_service.update_codes(
        card.id, entries, loaded=request.form.get('loaded')
    ):
        case Ok(_):
            flash_success(gettext('The changes have been saved.'))
            return redirect_to('.codes', card_id=card.id)
        case Err(error):
            card, loaded = _reload_if_stale(card, error)
            return _render_editor(
                card,
                tab='codes',
                code_rows=rows,
                code_form_error=gettext(error),
                loaded=loaded,
            )


@blueprint.post('/<uuid:card_id>/images')
@permission_required('menu_card.administrate')
def write_images(card_id):
    """Write the image files of a menu again."""
    card = _get_card_or_404(card_id)

    # Last database step, as it rolls back the session.
    if sync_images(card.party_id, card.slug):
        flash_success(
            gettext('The image has been written again.')
            if card.published
            else gettext('The image has been removed.')
        )
    else:
        flash_error(
            gettext('The image could not be written.')
            if card.published
            else gettext('The image could not be removed.')
        )

    return redirect_to('.edit', card_id=card.id)


@blueprint.post('/<uuid:card_id>/sections')
@permission_required('menu_card.administrate')
def create_section(card_id):
    """Add a section."""
    card = _get_card_or_404(card_id)

    values, errors, fields = _read_section_form()
    open_form = ('new_section', None)

    if errors:
        return _render_editor(
            card, open_form=open_form, values=values, errors=errors
        )

    match menu_card_service.add_section(card.id, **fields):
        case Ok(changed):
            flash_success(gettext('The section has been added.'))
            return _back_to_section(changed.id, changed.sections[-1].id)
        case Err(error):
            return _render_editor(
                card,
                open_form=open_form,
                values=values,
                form_error=gettext(error),
            )


@blueprint.post('/sections/<uuid:section_id>')
@permission_required('menu_card.administrate')
def update_section(section_id):
    """Update a section."""
    card, section = _get_section_or_404(section_id)

    values, errors, fields = _read_section_form()
    open_form = ('section', section.id)

    if errors:
        return _render_editor(
            card,
            open_form=open_form,
            values=values,
            errors=errors,
            loaded=request.form.get('loaded'),
        )

    match menu_card_service.update_section(
        section.id, **fields, loaded=request.form.get('loaded')
    ):
        case Ok(_):
            flash_success(gettext('The changes have been saved.'))
            return _back_to_section(card.id, section.id)
        case Err(error):
            card, loaded = _reload_if_stale(card, error)
            return _render_editor(
                card,
                open_form=open_form,
                values=values,
                form_error=gettext(error),
                loaded=loaded,
            )


@blueprint.post('/sections/<uuid:section_id>/delete')
@permission_required('menu_card.administrate')
def delete_section(section_id):
    """Delete a section."""
    card, section = _get_section_or_404(section_id)

    match menu_card_service.delete_section(section.id):
        case Ok(_):
            flash_success(gettext('The section has been deleted.'))
        case Err(error):
            flash_error(gettext(error))

    return redirect_to('.edit', card_id=card.id)


@blueprint.post('/sections/<uuid:section_id>/up')
@permission_required('menu_card.administrate')
def move_section_up(section_id):
    """Move a section up."""
    return _move_section(section_id, up=True)


@blueprint.post('/sections/<uuid:section_id>/down')
@permission_required('menu_card.administrate')
def move_section_down(section_id):
    """Move a section down."""
    return _move_section(section_id, up=False)


@blueprint.post('/sections/<uuid:section_id>/items')
@permission_required('menu_card.administrate')
def create_item(section_id):
    """Add an entry."""
    card, section = _get_section_or_404(section_id)

    values, errors, fields = _read_item_form()
    open_form = ('new_item', section.id)

    if not errors and fields is not None:
        match menu_card_service.add_item(section.id, **fields):
            case Ok(changed):
                flash_success(gettext('The entry has been added.'))
                items = _get_section_of_card_or_404(
                    changed, str(section.id)
                ).items
                return _back_to_item(changed.id, items[-1].id)
            case Err(error):
                form_error = gettext(error)
    else:
        form_error = _unknown_code_message(fields)

    return _render_editor(
        card,
        open_form=open_form,
        values=values,
        errors=errors,
        form_error=form_error,
    )


@blueprint.post('/items/<uuid:item_id>')
@permission_required('menu_card.administrate')
def update_item(item_id):
    """Update an entry."""
    card, item = _get_item_or_404(item_id)

    values, errors, fields = _read_item_form()
    loaded = request.form.get('loaded')

    if not errors and fields is not None:
        match menu_card_service.update_item(item.id, **fields, loaded=loaded):
            case Ok(_):
                flash_success(gettext('The changes have been saved.'))
                return _back_to_item(card.id, item.id)
            case Err(error):
                form_error = gettext(error)
                card, loaded = _reload_if_stale(card, error)
    else:
        form_error = _unknown_code_message(fields)

    return _render_editor(
        card,
        open_form=('item', item.id),
        values=values,
        errors=errors,
        form_error=form_error,
        loaded=loaded,
    )


@blueprint.post('/items/<uuid:item_id>/delete')
@permission_required('menu_card.administrate')
def delete_item(item_id):
    """Delete an entry."""
    card, item = _get_item_or_404(item_id)
    section_id = next(s.id for s in card.sections if item in s.items)

    match menu_card_service.delete_item(item.id):
        case Ok(_):
            flash_success(gettext('The entry has been deleted.'))
        case Err(error):
            flash_error(gettext(error))

    return _back_to_section(card.id, section_id)


@blueprint.post('/items/<uuid:item_id>/up')
@permission_required('menu_card.administrate')
def move_item_up(item_id):
    """Move an entry up."""
    return _move_item(item_id, up=True)


@blueprint.post('/items/<uuid:item_id>/down')
@permission_required('menu_card.administrate')
def move_item_down(item_id):
    """Move an entry down."""
    return _move_item(item_id, up=False)


@blueprint.post('/items/<uuid:item_id>/position')
@permission_required('menu_card.administrate')
def move_item_to(item_id):
    """Move an entry to a position within its section."""
    card, item = _get_item_or_404(item_id)

    position = request.form.get('position', '')
    if _POSITION_PATTERN.fullmatch(position):
        result = menu_card_service.move_item_to(item.id, int(position))
    else:
        result = Err(menu_card_service.UNKNOWN_POSITION_ERROR)

    match result:
        case Err(error):
            flash_error(gettext(error))

    return _back_to_item(card.id, item.id)


@blueprint.get('/<uuid:card_id>/print')
@permission_required('menu_card.administrate')
def print_card(card_id):
    """Show the print page of a menu."""
    card = _get_card_or_404(card_id)

    paper = request.args.get('paper')
    if paper not in ('a4', 'a3'):
        paper = 'a4'

    return _render_card_page(
        card=card,
        pages=build_poster_pages(card),
        view='poster',
        paper=paper,
        live=False,
    )


@blueprint.get(
    '/<uuid:card_id>/preview/<any(poster, landscape, portrait):view>'
)
@permission_required('menu_card.administrate')
def preview(card_id, view):
    """Show a preview of a menu."""
    card = _get_card_or_404(card_id)

    return _render_card_page(
        card=card,
        pages=_PREVIEWS[view](card),
        view=view,
        paper=None,
        live=True,
    )


def _render_card_page(**context) -> str:
    """Render in German, whatever the language of the admin is."""
    with force_locale('de'):
        return render_template('admin/menu_card/print.html', **context)


def _move_section(section_id, *, up: bool):
    card, section = _get_section_or_404(section_id)

    match menu_card_service.move_section(section.id, up=up):
        case Err(error):
            flash_error(gettext(error))

    return _back_to_section(card.id, section.id)


def _move_item(item_id, *, up: bool):
    card, item = _get_item_or_404(item_id)

    match menu_card_service.move_item(item.id, up=up):
        case Err(error):
            flash_error(gettext(error))

    return _back_to_item(card.id, item.id)


def _back_to_section(card_id, section_id):
    return redirect_to(
        '.edit', card_id=card_id, _anchor=f'section-{section_id}'
    )


def _back_to_item(card_id, item_id):
    return redirect_to('.edit', card_id=card_id, _anchor=f'item-{item_id}')


def _reload_if_stale(card: MenuCard, error: str):
    """Return the menu and the fingerprint for the form shown again.

    Only after a conflict may the next save overwrite the current values.
    """
    if error != menu_card_service.STALE_FORM_ERROR:
        return card, request.form.get('loaded')

    return _get_card_or_404(card.id), None


# -------------------------------------------------------------------- #
# lookups


def _get_section_or_404(section_id) -> tuple[MenuCard, MenuSection]:
    card_id = menu_card_repository.find_card_id_for_section(
        MenuSectionID(section_id)
    )
    if card_id is None:
        abort(404)

    card = _get_card_or_404(card_id)
    return card, _get_section_of_card_or_404(card, str(section_id))


def _get_item_or_404(item_id) -> tuple[MenuCard, MenuItem]:
    card_id = menu_card_repository.find_card_id_for_item(MenuItemID(item_id))
    if card_id is None:
        abort(404)

    card = _get_card_or_404(card_id)
    _, item = _get_item_of_card_or_404(card, str(item_id))
    return card, item


def _get_section_of_card_or_404(card: MenuCard, value: str) -> MenuSection:
    wanted = _parse_uuid(value)
    for section in card.sections:
        if section.id == wanted:
            return section

    abort(404)


def _get_item_of_card_or_404(
    card: MenuCard, value: str
) -> tuple[MenuSection, MenuItem]:
    wanted = _parse_uuid(value)
    for section in card.sections:
        for item in section.items:
            if item.id == wanted:
                return section, item

    abort(404)


def _parse_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


# -------------------------------------------------------------------- #
# forms


def _check_texts(
    values: dict, *fields: tuple[str, int, bool]
) -> dict[str, str]:
    errors = {}
    for name, max_length, required in fields:
        result = rules.clean_text(values[name], max_length, required=required)
        if result.is_err():
            errors[name] = gettext(result.unwrap_err())

    return errors


def _parse_enum(enum, value: str):
    return next((member for member in enum if member.value == value), None)


def _section_values(section: MenuSection | None) -> dict:
    if section is None:
        return {
            'title': '',
            'kind': MenuSectionKind.list.value,
            'icon': '',
            'size_note': '',
            'deposit_note': '',
            'has_deposit': False,
            'hidden': False,
        }

    return {
        'title': section.title,
        'kind': section.kind.value,
        'icon': section.icon.value if section.icon else '',
        'size_note': section.size_note,
        'deposit_note': section.deposit_note,
        'has_deposit': section.has_deposit,
        'hidden': section.hidden,
    }


def _read_section_form() -> tuple[dict, dict, dict]:
    """Return the entered values, the field errors and the service arguments."""
    values: dict = {
        name: request.form.get(name, '')
        for name in ('title', 'kind', 'icon', 'size_note', 'deposit_note')
    }
    values['has_deposit'] = 'has_deposit' in request.form
    values['hidden'] = 'hidden' in request.form

    errors = _check_texts(
        values,
        ('title', rules.MAX_SECTION_TITLE_LENGTH, True),
        ('size_note', rules.MAX_SIZE_NOTE_LENGTH, False),
        ('deposit_note', rules.MAX_DEPOSIT_NOTE_LENGTH, False),
    )
    kind = _parse_enum(MenuSectionKind, values['kind'])
    if kind is None:
        errors['kind'] = gettext(_UNKNOWN_CHOICE_ERROR)

    icon = _parse_enum(MenuSectionIcon, values['icon'])
    if values['icon'] and icon is None:
        errors['icon'] = gettext(_UNKNOWN_CHOICE_ERROR)

    return values, errors, dict(values, kind=kind, icon=icon)


def _item_values(item: MenuItem | None) -> dict:
    if item is None:
        return {
            'name': '',
            'description': '',
            'price': '',
            'remark': '',
            'is_virgin': False,
            'is_vegan': False,
            'has_deposit': False,
            'hidden': False,
            'codes': set(),
        }

    return {
        'name': item.name,
        'description': item.description,
        'price': rules.format_price(item.price),
        'remark': item.remark,
        'is_virgin': item.is_virgin,
        'is_vegan': item.is_vegan,
        'has_deposit': item.has_deposit,
        'hidden': item.hidden,
        'codes': set(item.codes),
    }


def _read_item_form() -> tuple[dict, dict, dict | None]:
    """Return the entered values, the field errors and the service arguments.

    The arguments are `None` if a code is not a number.
    """
    values: dict = {
        name: request.form.get(name, '')
        for name in ('name', 'description', 'price', 'remark')
    }
    for name in 'is_virgin', 'is_vegan', 'has_deposit', 'hidden':
        values[name] = name in request.form

    sent_codes = request.form.getlist('code')
    codes = [
        int(code) for code in sent_codes if _CODE_NUMBER_PATTERN.fullmatch(code)
    ]
    values['codes'] = set(codes)

    errors = _check_texts(
        values,
        ('name', rules.MAX_ITEM_NAME_LENGTH, True),
        ('description', rules.MAX_DESCRIPTION_LENGTH, False),
        ('remark', rules.MAX_REMARK_LENGTH, False),
    )
    price = rules.parse_price(values['price'])
    if price.is_err():
        errors['price'] = gettext(price.unwrap_err())

    if len(codes) != len(sent_codes):
        return values, errors, None

    return values, errors, dict(values, codes=codes)


def _unknown_code_message(fields: dict | None) -> str | None:
    if fields is not None:
        return None

    return gettext(menu_card_service.UNKNOWN_CODE_ERROR)


# -------------------------------------------------------------------- #
# pages


def _render_editor(card: MenuCard, **state):
    party = _get_party_or_404(card.party_id)
    server_name = _find_server_name(party)

    view = request.args.get('view')
    if view not in _PREVIEWS:
        view = 'poster'

    pages = {name: build(card) for name, build in _PREVIEWS.items()}

    tab = 'head' if request.args.get('tab') == 'head' else 'entries'

    context = {
        'card': card,
        'party': party,
        'tab': tab,
        'item_count': sum(len(section.items) for section in card.sections),
        'status': gettext('Published') if card.published else gettext('Draft'),
        'changed': _describe_last_change(card),
        'view': view,
        'shows_sold_out': any(
            item.sold_out_at and not item.hidden
            for section in card.sections
            if not section.hidden
            for item in section.items
        ),
        'views': [
            ('poster', gettext('Print · A4 / A3')),
            ('landscape', gettext('Landscape')),
            ('portrait', gettext('Portrait')),
        ],
        'website_url': f'https://{server_name}/menu/' if server_name else None,
        'problems': _describe_problems(card, pages),
        'page_notes': _describe_pages(pages),
        'image': _describe_image(card, len(pages['poster'])),
        'themes': [
            (MenuCardTheme.blue, gettext('Blue')),
            (MenuCardTheme.green, gettext('Green')),
            (MenuCardTheme.red, gettext('Red')),
        ],
        'kinds': [
            (MenuSectionKind.list.value, gettext('List')),
            (MenuSectionKind.extras.value, gettext('Extras below the list')),
        ],
        'icons': [
            ('', gettext('No icon')),
            (MenuSectionIcon.cocktail.value, gettext('Cocktail glass')),
            (MenuSectionIcon.shot.value, gettext('Shot glass')),
            (MenuSectionIcon.softdrink.value, gettext('Soft drink glass')),
        ],
        'head_values': {
            'title': card.title,
            'ribbon_text': card.ribbon_text,
            'theme': card.theme.value,
            'compact_header': card.compact_header,
            'legend_for_extras': card.legend_for_extras,
            'notice': card.notice,
        },
        'head_errors': {},
        'head_error': None,
        'open_form': None,
        'values': None,
        'errors': {},
        'form_error': None,
        'section_to_delete': None,
        'code_rows': [],
        'used': {},
        'code_errors': {},
        'code_form_error': None,
        # Set if a form is shown again with its input.
        'loaded': None,
        'fingerprint_form': rules.fingerprint_form,
        'fingerprint_codes': rules.fingerprint_codes,
    }
    context.update(state)

    # A form or question of a section is part of the entries.
    if context['open_form'] or context['section_to_delete']:
        context['tab'] = 'entries'

    if context['tab'] == 'codes':
        rows = context['code_rows']
        spare = min(
            _SPARE_CODE_ROWS,
            max(menu_card_service.MAX_CODES_PER_CARD - len(rows), 0),
        )
        context['code_rows'] = list(rows) + [('', '')] * spare
        context['used'] = _count_code_uses(card)

    return render_template('admin/menu_card/edit.html', **context)


def _count_code_uses(card: MenuCard) -> dict[str, int]:
    used: dict[str, int] = {}
    for section in card.sections:
        for item in section.items:
            for code in item.codes:
                used[str(code)] = used.get(str(code), 0) + 1

    return used


def _describe_pages(pages: dict[str, tuple[MenuPage, ...]]) -> list[str]:
    """Tell how many pages a long menu has."""
    poster, landscape, portrait = (
        len(pages[name]) for name in ('poster', 'landscape', 'portrait')
    )

    notes = []
    if poster > 1:
        notes.append(gettext('The print has %(count)s pages.', count=poster))
    if landscape == portrait > 1:
        notes.append(
            gettext(
                'The screen shows %(count)s pages in turn, 15 seconds each.',
                count=landscape,
            )
        )
        return notes

    if landscape > 1:
        notes.append(
            gettext(
                'The landscape screen shows %(count)s pages in turn,'
                ' 15 seconds each.',
                count=landscape,
            )
        )
    if portrait > 1:
        notes.append(
            gettext(
                'The portrait screen shows %(count)s pages in turn,'
                ' 15 seconds each.',
                count=portrait,
            )
        )
    return notes


def _describe_image(card: MenuCard, page_count: int) -> dict:
    """Return the state of the image files and the code to embed them."""
    try:
        state = find_state(card, page_count)
    except OSError:
        log.exception(
            'Could not read the images of a menu.',
            party_id=card.party_id,
            slug=card.slug,
        )
        state = ImageState.outdated

    pages = []
    if card.published:
        paths = get_image_paths(card.party_id, card.slug, page_count)
        for number, path in enumerate(paths, start=1):
            pages.append(
                {
                    'number': number,
                    'path': path,
                    'code': _build_image_code(card, path, number, page_count),
                }
            )

    return {'state': state.value if state else None, 'pages': pages}


def _build_image_code(
    card: MenuCard, path: str, number: int, page_count: int
) -> str:
    """Return the HTML that embeds one page, with a German alternative text."""
    with force_locale('de'):
        alt = gettext('Menu %(title)s', title=card.title)
        if page_count > 1:
            page = gettext(
                'Page %(number)s of %(count)s',
                number=number,
                count=page_count,
            )
            alt = f'{alt}, {page}'

    code = Markup('<img src="{}" alt="{}" style="max-width: 100%">').format(
        path, alt
    )
    # Pages and news posts are rendered as templates.
    return code.replace('{', Markup('&#123;'))


def _describe_problems(
    card: MenuCard, pages: dict[str, tuple[MenuPage, ...]]
) -> list[tuple[str, str]]:
    """Return headline and advice for each reason the menu does not fit."""
    problems = {
        name: [p for page in its_pages for p in page.layout.problems]
        for name, its_pages in pages.items()
    }
    poster_problems = problems['poster']

    worst: dict[tuple[LayoutProblemKind, str], LayoutProblem] = {}
    for problem in chain.from_iterable(problems.values()):
        key = problem.kind, problem.text
        if key not in worst or problem.amount > worst[key].amount:
            worst[key] = problem

    names = {item.name for section in card.sections for item in section.items}
    on_poster = {(p.kind, p.text) for p in poster_problems}

    return [
        _describe_problem(problem, names, key in on_poster)
        for key, problem in worst.items()
    ]


def _describe_problem(
    problem: LayoutProblem, names: set[str], on_poster: bool
) -> tuple[str, str]:
    amount = problem.amount

    if problem.kind == LayoutProblemKind.too_many_rows:
        headline = (
            gettext('The menu does not fit on one page.')
            if on_poster
            else gettext('The menu does not fit on the screen.')
        )
        space = (
            gettext('There is no room for 1 entry.')
            if amount == 1
            else gettext(
                'There is no room for %(count)s entries.', count=amount
            )
        )
        advice = gettext(
            'Hide entries, shorten a section or split the menu into two.'
        )
        return headline, f'{space} {advice}'

    text = problem.text
    if len(text) > _QUOTED_TEXT_LENGTH:
        text = text[:_QUOTED_TEXT_LENGTH].rstrip() + ' …'

    one = amount == 1
    match problem.kind:
        case LayoutProblemKind.title_too_long:
            headline = gettext('The title "%(text)s" is too long.', text=text)
            advice = (
                gettext('Shorten the title by about 1 character.')
                if one
                else gettext(
                    'Shorten the title by about %(count)s characters.',
                    count=amount,
                )
            )
        case LayoutProblemKind.ribbon_too_long:
            headline = gettext(
                'The ribbon text "%(text)s" is too long.', text=text
            )
            advice = (
                gettext('Shorten the ribbon text by about 1 character.')
                if one
                else gettext(
                    'Shorten the ribbon text by about %(count)s characters.',
                    count=amount,
                )
            )
        case _:
            headline = gettext(
                '"%(text)s" is too long for the line.', text=text
            )
            if problem.kind == LayoutProblemKind.heading_too_long:
                advice = (
                    gettext(
                        'Shorten the section title or the deposit note by'
                        ' about 1 character.'
                    )
                    if one
                    else gettext(
                        'Shorten the section title or the deposit note by'
                        ' about %(count)s characters.',
                        count=amount,
                    )
                )
            elif problem.kind == LayoutProblemKind.notice_too_long:
                advice = (
                    gettext(
                        'Shorten the notice on the menu by about 1 character.'
                    )
                    if one
                    else gettext(
                        'Shorten the notice on the menu by about %(count)s'
                        ' characters.',
                        count=amount,
                    )
                )
            elif problem.kind == LayoutProblemKind.remark_too_long:
                advice = (
                    gettext('Shorten the remark by about 1 character.')
                    if one
                    else gettext(
                        'Shorten the remark by about %(count)s characters.',
                        count=amount,
                    )
                )
            elif problem.text in names:
                advice = (
                    gettext('Shorten the name by about 1 character.')
                    if one
                    else gettext(
                        'Shorten the name by about %(count)s characters.',
                        count=amount,
                    )
                )
            else:
                advice = (
                    gettext('Shorten the description by about 1 character.')
                    if one
                    else gettext(
                        'Shorten the description by about %(count)s characters.',
                        count=amount,
                    )
                )

    return headline, advice
