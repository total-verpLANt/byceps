import pytest

from byceps.services.menu_card.font_metrics import (
    BRUSH_WIDTHS,
    measure,
    SPARTAN_BLACK_WIDTHS,
    SPARTAN_WIDTHS,
)


TABLES = [BRUSH_WIDTHS, SPARTAN_WIDTHS, SPARTAN_BLACK_WIDTHS]


@pytest.mark.parametrize('widths', TABLES)
def test_german_letters_are_covered(widths):
    assert set('ÄÖÜäöüßS') <= widths.keys()


@pytest.mark.parametrize('widths', TABLES)
def test_sharp_s_is_measured_as_double_s(widths):
    assert measure('Straße', widths) == measure('STRASSE', widths)
    assert measure('ß', widths, 10) == 2 * (widths['S'] + 10)
