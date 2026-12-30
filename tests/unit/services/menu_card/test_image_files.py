import os
from pathlib import Path
import stat

import pytest

from byceps.services.menu_card import menu_card_image_service as image_service
from byceps.services.party.models import PartyID


def _document(version: str, text: str = '') -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'data-version="{version}">{text}</svg>'
    )


def _names(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_writes_one_file_per_page(tmp_path):
    directory = tmp_path / 'parties' / 'party' / 'menus'

    image_service.write_files(directory, 'pizza', ['eins', 'zwei'])

    assert _names(directory) == ['pizza.svg', 'pizza_2.svg']
    assert (directory / 'pizza.svg').read_text(encoding='utf-8') == 'eins'
    assert (directory / 'pizza_2.svg').read_text(encoding='utf-8') == 'zwei'


def test_removes_pages_that_no_longer_exist(tmp_path):
    image_service.write_files(tmp_path, 'pizza', ['1', '2', '3'])
    (tmp_path / f'.pizza.{"a" * 32}.tmp').write_text('left by a crash')

    image_service.write_files(tmp_path, 'pizza', ['neu'])

    assert _names(tmp_path) == ['pizza.svg']

    image_service.remove_files(tmp_path, 'pizza')

    assert _names(tmp_path) == []


def test_does_not_touch_the_files_of_another_slug(tmp_path):
    others = [f'.pizza-2.{"a" * 32}.tmp', 'pizza-2.svg', 'pizza-2_2.svg']
    for name in others:
        (tmp_path / name).write_text('other')

    image_service.write_files(tmp_path, 'pizza', ['1', '2'])
    image_service.remove_files(tmp_path, 'pizza')

    assert _names(tmp_path) == others


def test_removing_without_a_directory_does_nothing(tmp_path):
    image_service.remove_files(tmp_path / 'menus', 'pizza')

    assert _names(tmp_path) == []


@pytest.mark.parametrize('failing_step', ['write', 'replace'])
def test_failed_write_keeps_the_old_file_and_leaves_no_temporary_file(
    tmp_path, monkeypatch, failing_step
):
    image_service.write_files(tmp_path, 'pizza', ['alt'])

    documents = ['neu', 'zwei']
    if failing_step == 'write':
        # A lone surrogate cannot be encoded.
        documents = ['neu', '\ud800']
        expected_error: type[Exception] = UnicodeEncodeError
    else:

        def fail(self, target):
            raise OSError('disk')

        monkeypatch.setattr(Path, 'replace', fail)
        expected_error = OSError

    with pytest.raises(expected_error):
        image_service.write_files(tmp_path, 'pizza', documents)

    assert _names(tmp_path) == ['pizza.svg']
    assert (tmp_path / 'pizza.svg').read_text(encoding='utf-8') == 'alt'


def test_page_one_is_written_last_and_removed_first(tmp_path, monkeypatch):
    calls = []
    replace, unlink = Path.replace, Path.unlink

    def record_replace(self, target):
        calls.append(('replace', Path(target).name))
        return replace(self, target)

    def record_unlink(self, missing_ok=False):
        if self.suffix == '.svg':
            calls.append(('unlink', self.name))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'replace', record_replace)
    monkeypatch.setattr(Path, 'unlink', record_unlink)

    image_service.write_files(tmp_path, 'pizza', ['1', '2', '3'])
    image_service.remove_files(tmp_path, 'pizza')

    assert calls == [
        ('replace', 'pizza_3.svg'),
        ('replace', 'pizza_2.svg'),
        ('replace', 'pizza.svg'),
        ('unlink', 'pizza.svg'),
        ('unlink', 'pizza_2.svg'),
        ('unlink', 'pizza_3.svg'),
    ]


def test_files_are_readable_for_the_web_server(tmp_path):
    previous_umask = os.umask(0o022)
    try:
        image_service.write_files(tmp_path, 'pizza', ['1'])
    finally:
        os.umask(previous_umask)

    mode = stat.S_IMODE((tmp_path / 'pizza.svg').stat().st_mode)
    assert mode & 0o044 == 0o044


def test_read_version(tmp_path):
    image_service.write_files(tmp_path, 'pizza', [_document('1.abc.7')])
    (tmp_path / 'empty.svg').write_bytes(b'')
    (tmp_path / 'foreign.svg').write_bytes(b'\x89PNG\r\n\x1a\n\x00\xff')
    (tmp_path / 'late.svg').write_text(
        ' ' * 512 + _document('1.abc.7'), encoding='utf-8'
    )

    assert image_service.read_version(tmp_path / 'pizza.svg') == '1.abc.7'
    assert image_service.read_version(tmp_path / 'missing.svg') is None
    assert image_service.read_version(tmp_path / 'empty.svg') is None
    assert image_service.read_version(tmp_path / 'foreign.svg') is None
    assert image_service.read_version(tmp_path / 'late.svg') is None


def test_image_paths_are_served_from_the_data_directory():
    paths = image_service.get_image_paths(PartyID('party'), 'pizza', 2)

    assert paths == [
        '/data/parties/party/menus/pizza.svg',
        '/data/parties/party/menus/pizza_2.svg',
    ]


@pytest.mark.parametrize('slug', ['', '..', '../pizza', 'a/b', 'pizza_2'])
def test_refuses_a_slug_that_is_not_one(tmp_path, slug):
    with pytest.raises(ValueError):
        image_service.write_files(tmp_path / 'menus', slug, ['1'])

    assert _names(tmp_path) == []
