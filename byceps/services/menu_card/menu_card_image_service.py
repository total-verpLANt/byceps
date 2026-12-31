"""
byceps.services.menu_card.menu_card_image_service
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Keep the image files of published menus in the data directory.
"""

from collections.abc import Sequence
from enum import Enum
from pathlib import Path
import re
from uuid import uuid4

from flask_babel import force_locale, gettext
from sqlalchemy import func, select
import structlog

from byceps.byceps_app import get_current_byceps_app
from byceps.database import db
from byceps.services.party.models import PartyID

from . import menu_card_repository
from .menu_card_page_service import build_poster_pages
from .menu_card_svg_service import get_version, render_page
from .models import MenuCard
from .svg_primitives import SvgLabels


log = structlog.get_logger()


_SLUG_REGEX = re.compile('[a-z0-9-]+')
_VERSION_REGEX = re.compile(rb'<svg\s[^>]*?\bdata-version="([^"]+)"')
_VERSION_HEAD_SIZE = 512


class ImageState(Enum):
    current = 'current'
    outdated = 'outdated'  # published, but a file is missing or old
    leftover = 'leftover'  # draft, but a file is still there


def get_image_dir(party_id: PartyID) -> Path:
    """Return the directory holding the party's menu images."""
    data_path = get_current_byceps_app().byceps_config.data_path
    return data_path / 'parties' / party_id / 'menus'


def get_image_paths(party_id: PartyID, slug: str, page_count: int) -> list[str]:
    """Return the served paths of the menu's pages."""
    return [
        f'/data/parties/{party_id}/menus/{_get_file_name(slug, number)}'
        for number in range(1, page_count + 1)
    ]


def find_remaining_paths(party_id: PartyID, slug: str) -> list[str]:
    """Return the served paths of the files a removal has left."""
    try:
        pages = _find_pages(get_image_dir(party_id), slug)
    except OSError:
        log.exception(
            'Could not read the images of a menu.',
            party_id=party_id,
            slug=slug,
        )
        # Unknown, so better name the first page than claim success.
        return get_image_paths(party_id, slug, 1)

    return [f'/data/parties/{party_id}/menus/{path.name}' for _, path in pages]


def write_files(directory: Path, slug: str, documents: Sequence[str]) -> None:
    """Replace the menu's files with one file per document."""
    targets = [
        directory / _get_file_name(slug, number)
        for number in range(1, len(documents) + 1)
    ]
    directory.mkdir(parents=True, exist_ok=True)

    temporary_files: list[Path] = []
    try:
        for document in documents:
            temporary_file = directory / f'.{slug}.{uuid4().hex}.tmp'
            # `open` keeps the file readable for the web server.
            with temporary_file.open('x', encoding='utf-8') as f:
                temporary_files.append(temporary_file)
                f.write(document)

        # Page 1 comes last, so its version vouches for all pages.
        for temporary_file, target in reversed(
            list(zip(temporary_files, targets, strict=True))
        ):
            temporary_file.replace(target)
    finally:
        for temporary_file in temporary_files:
            temporary_file.unlink(missing_ok=True)

    remove_files(directory, slug, keep=len(documents))


def remove_files(directory: Path, slug: str, *, keep: int = 0) -> None:
    """Remove the menu's pages after the first `keep` ones."""
    if not directory.is_dir():
        return

    temporary_regex = re.compile(rf'\.{re.escape(slug)}\.[0-9a-f]+\.tmp')

    for path in directory.iterdir():
        if temporary_regex.fullmatch(path.name):
            # Left behind by a process that died while writing.
            path.unlink(missing_ok=True)

    # Page 1 goes first.
    for number, path in _find_pages(directory, slug):
        if number > keep:
            path.unlink(missing_ok=True)


def read_version(path: Path) -> str | None:
    """Return the version noted at the start of the image file."""
    try:
        with path.open('rb') as f:
            head = f.read(_VERSION_HEAD_SIZE)
    except FileNotFoundError:
        return None

    match = _VERSION_REGEX.search(head)
    return match.group(1).decode('utf-8', 'replace') if match else None


def find_state(card: MenuCard, page_count: int) -> ImageState | None:
    """Return how the files on disk relate to the menu."""
    directory = get_image_dir(card.party_id)
    pages = _find_pages(directory, card.slug)

    if not card.published:
        return ImageState.leftover if pages else None

    numbers = [number for number, _ in pages]
    first_page = directory / _get_file_name(card.slug, 1)
    is_current = numbers == list(range(1, page_count + 1)) and (
        read_version(first_page) == get_version(card)
    )
    return ImageState.current if is_current else ImageState.outdated


def sync_images(party_id: PartyID, slug: str) -> bool:
    """Bring the menu's files in line with the database.

    Call it only after a commit, as it rolls back the session.
    """
    try:
        _lock_images(party_id, slug)
        # Nothing read before the lock may count.
        db.session.expire_all()
        card = menu_card_repository.find_card_by_slug(party_id, slug)
        directory = get_image_dir(party_id)

        if card is None or not card.published:
            remove_files(directory, slug)
        else:
            labels = _get_labels()
            documents = [
                render_page(page, labels) for page in build_poster_pages(card)
            ]
            write_files(directory, slug, documents)
    except Exception:
        log.exception(
            'Could not write the images of a menu.',
            party_id=party_id,
            slug=slug,
        )
        return False
    finally:
        _release_lock()

    return True


def _lock_images(party_id: PartyID, slug: str) -> None:
    """Let only one request at a time touch the menu's files."""
    db.session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f'menu_card_images:{party_id}:{slug}', 0)
            )
        )
    )


def _release_lock() -> None:
    # A lost connection must not turn a stored change into an error.
    try:
        db.session.rollback()  # Nothing was changed.
    except Exception:
        log.exception('Could not release the lock of menu images.')


def _get_labels() -> SvgLabels:
    with force_locale('de'):
        return SvgLabels(
            sold_out=gettext('Sold out'),
            legend=gettext('Legend:'),
            virgin=gettext('Also available alcohol-free – as'),
            vegan=gettext('Completely vegan'),
            vegan_drink=gettext('This drink is completely vegan'),
            codes=gettext('Additives & allergens:'),
        )


def _find_pages(directory: Path, slug: str) -> list[tuple[int, Path]]:
    """Return the menu's files with their page numbers, in page order."""
    if not directory.is_dir():
        return []

    page_regex = re.compile(rf'{re.escape(slug)}(?:_(\d+))?\.svg')
    return sorted(
        (int(match.group(1) or 1), path)
        for path in directory.iterdir()
        if (match := page_regex.fullmatch(path.name))
    )


def _get_file_name(slug: str, page_number: int) -> str:
    if not _SLUG_REGEX.fullmatch(slug):
        raise ValueError(f'Invalid slug: {slug!r}')

    suffix = f'_{page_number}' if page_number > 1 else ''
    return f'{slug}{suffix}.svg'
