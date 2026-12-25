import pytest

from nx_engine.modules.sources.parsing.reader.direction import as_read


@pytest.mark.parametrize(
    ("on_the_page", "read"),
    [
        ("Claim SM-1001", "Claim SM-1001"),
        ("水损索赔 12", "水损索赔 12"),
        ("هايملا رارضأ ةبلاطم", "مطالبة أضرار المياه"),
        (".سرام 23 يف", "في 23 مارس."),
        ("1,284.50 غلبملا", "المبلغ 1,284.50"),
        ("٢٥ موي", "يوم ٢٥"),
        ("SM-1001 ةبلاطملا", "المطالبة SM-1001"),
        ("Sample Mutual 7 ةكرش", "شركة Sample Mutual 7"),
        ("(راد) تيب", "بيت (دار)"),
        ("The word راد means house here.", "The word دار means house here."),
        ("", ""),
    ],
)
def test_puts_right_to_left_lines_in_reading_order(on_the_page: str, read: str) -> None:
    assert as_read(on_the_page) == read
